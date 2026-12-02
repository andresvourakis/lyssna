"""A meeting's recording to its transcript: turns of {speaker, start, end, text}.

A meeting folder holds either two tracks, `me.wav` (the microphone) and `others.wav` (the
computer's sound), or one mixed recording, `mixed.wav` (a room recording, or a file added
later). With two tracks the microphone is always "me" and only the others are separated into
speakers; a mixed recording is separated as a whole and has no "me".

1. Speech detection on every track, and speaker separation on the others' (or the mixed) track
   (lyssna.meeting.speakers).
2. Echo rejection on the microphone track: stretches that are only the others coming out of
   the speakers are dropped (lyssna.meeting.echo).
3. Transcription piece by piece (at most MAX_PIECE seconds, cut at pauses) with Parakeet, the
   model dictation uses, with word times. Its lock is taken for one piece at a time, so a
   dictation during processing waits a second or two at most. One piece at a time also keeps
   memory near what dictation itself uses.
   With a language beside English added (lyssna.languages), each piece first goes past the
   language helper, and a Swedish piece is transcribed by KB-Whisper instead (LanguageRecognizer);
   it has no word times, so its words are spread over the piece by their length.
4. The merge (lyssna.meeting.merge): every word to a speaker by its own time, speaker changes
   snapped to sentence ends, "Me" and the others interleaved, long paragraphs broken.

Speaker keys in the turns are "me" and "s1", "s2"... in order of first appearance. The speaker
models are let go before transcription starts. Never logged: words, text, audio. The log gets
durations, counts and timings."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..dictation.models import PARAKEET_V2, SPEAKER_EMBEDDING, SPEAKER_SEGMENTATION, ModelSet
from . import echo, merge, speakers
from .speakers import Cancelled
from .wavfile import SAMPLE_RATE, WavReader

log = logging.getLogger("lyssna.meeting.process")

ME_FILE, OTHERS_FILE, MIXED_FILE = "me.wav", "others.wav", "mixed.wav"
ME = "me"
MAX_PIECE = 20.0   # seconds of audio per transcription call
JOIN_GAP = 1.0     # speech closer than this goes into one piece (while it fits)
PAD = 0.2          # seconds of context kept around each piece
BLOCK = 60 * SAMPLE_RATE  # samples read at a time for the loudness envelopes

NO_SPEECH_MODEL = "The speech model is not downloaded yet."
NO_SPEAKER_MODELS = "The speaker models are not downloaded yet."
UNREADABLE = "The meeting's recording could not be read."
NOTHING = "The meeting's recording is missing."
FAILED = "The transcript could not be made."

__all__ = ["Cancelled", "LanguageRecognizer", "Outcome", "ParakeetRecognizer", "ProcessError", "process", "run"]


class ProcessError(Exception):
    """A transcript that could not be made. The message is short and meant for the screen."""


@dataclass
class Outcome:
    turns: list[dict]
    words: list[merge.Word] = field(default_factory=list)
    segments: list[speakers.Segment] = field(default_factory=list)
    speakers: dict[str, str] = field(default_factory=dict)   # key -> default name, in order
    seconds: dict[str, float] = field(default_factory=dict)  # timings of the steps
    dropped_echo: float = 0.0                                # seconds of microphone speech dropped as echo


# -- the engines ---------------------------------------------------------------------------------


class ParakeetRecognizer:
    """Transcribes one piece with Parakeet (the model dictation keeps loaded), with token times.
    Takes dictation's run lock for that piece only."""

    def __init__(self, model: ModelSet | None = None):
        self.model = model or PARAKEET_V2
        self._timed = None

    def check(self) -> None:
        if not self.model.present():
            raise ProcessError(NO_SPEECH_MODEL)

    def __call__(self, samples: np.ndarray) -> tuple[list[str], list[float]]:
        from ..dictation.transcribers import parakeet
        from ..dictation.transcribers.base import TranscriberError

        if self._timed is None:
            try:
                self._timed = parakeet._get_model(self.model).with_timestamps()
            except TranscriberError as e:
                raise ProcessError(str(e) or FAILED) from e
        with parakeet._run_lock:
            result = self._timed.recognize(np.asarray(samples, dtype=np.float32), sample_rate=SAMPLE_RATE)
        return list(result.tokens or ()), [float(t) for t in (result.timestamps or ())]


MIN_DETECT_SECONDS = 1.0  # a shorter piece is too little to tell the language by: it stays English


def spread(text: str, seconds: float) -> tuple[list[str], list[float]]:
    """Tokens and times for a text without word times: each word (with its leading space, as
    Parakeet's tokens have) starts where its share of the letters says, over `seconds`."""
    words = text.split()
    total = sum(len(w) + 1 for w in words) or 1
    tokens, times, at = [], [], 0
    for w in words:
        tokens.append(" " + w)
        times.append(seconds * at / total)
        at += len(w) + 1
    return tokens, times


class LanguageRecognizer:
    """Around the English recognizer: each piece goes past the language helper first, and one
    heard as Swedish goes to KB-Whisper (lyssna.dictation.route). `detect` and `swedish` are for
    tests."""

    def __init__(self, english: Callable[[np.ndarray], tuple[list[str], list[float]]], among: Sequence[str],
                 detect=None, swedish=None):
        self.english = english
        self.among = list(among)
        self.detect = detect
        self.swedish = swedish

    def check(self) -> None:
        if isinstance(self.english, ParakeetRecognizer):
            self.english.check()

    def __call__(self, samples: np.ndarray) -> tuple[list[str], list[float]]:
        from ..dictation import route
        from ..dictation.transcribers.base import TranscriberError

        seconds = len(samples) / SAMPLE_RATE
        if seconds < MIN_DETECT_SECONDS or route.spoken_language(samples, self.among, self.detect) != "sv":
            return self.english(samples)
        engine = self.swedish or route._swedish()
        try:
            text = engine.transcribe(np.asarray(samples, dtype=np.float32), "sv", ())
        except TranscriberError as e:
            raise ProcessError(str(e) or FAILED) from e
        return spread(text, seconds)


def speaker_models_present() -> bool:
    return SPEAKER_SEGMENTATION.present() and SPEAKER_EMBEDDING.present()


def load_speaker_models(embedding: bool = True) -> speakers.Models:
    if not speaker_models_present():
        raise ProcessError(NO_SPEAKER_MODELS)
    try:
        return speakers.Models.load(SPEAKER_SEGMENTATION.path("model.onnx"),
                                    SPEAKER_EMBEDDING.path("model.onnx") if embedding else None)
    except Exception as e:
        log.warning("the speaker models could not load: %s", type(e).__name__)
        raise ProcessError(FAILED) from e


# -- pieces ---------------------------------------------------------------------------------------


def pieces(regions: list[tuple[float, float]], speech: np.ndarray, seconds: float, *,
           max_piece: float = MAX_PIECE, join_gap: float = JOIN_GAP, pad: float = PAD) -> list[tuple[float, float]]:
    """Transcription pieces from speech regions: neighbours closer than `join_gap` are joined
    while they fit in `max_piece`, longer speech is cut where the speech probability is lowest
    in the second half of the piece, and each piece gets `pad` seconds of context (never
    reaching into the next piece)."""
    joined: list[list[float]] = []
    for start, end in regions:
        if joined and start - joined[-1][1] < join_gap and end - joined[-1][0] <= max_piece:
            joined[-1][1] = end
        else:
            joined.append([start, end])
    cut: list[list[float]] = []
    for start, end in joined:
        while end - start > max_piece:
            lo = math.ceil((start + max_piece / 2) * SAMPLE_RATE / speakers.FRAME_STEP)
            hi = int((start + max_piece) * SAMPLE_RATE / speakers.FRAME_STEP)
            window = speech[lo:hi]
            at = start + max_piece if window.size == 0 else float(speakers.frame_start(lo + int(np.argmin(window))))
            cut.append([start, at])
            start = at
        cut.append([start, end])
    out = []
    for i, (start, end) in enumerate(cut):
        before = cut[i - 1][1] if i else 0.0
        after = cut[i + 1][0] if i + 1 < len(cut) else seconds
        lo = max(0.0, start - min(pad, (start - before) / 2))
        hi = min(seconds, end + min(pad, (after - end) / 2))
        if hi - lo > 0.05:
            out.append((lo, hi))
    return out


def _envelope(track: WavReader) -> np.ndarray:
    parts = [echo.envelope(track.read(s, BLOCK)) for s in range(0, track.length, BLOCK)]
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


def _open(path: Path | None) -> WavReader | None:
    if path is None or not Path(path).is_file():
        return None
    try:
        track = WavReader(path)
    except (OSError, ValueError) as e:
        log.warning("a meeting track could not be read: %s", type(e).__name__)
        raise ProcessError(UNREADABLE) from e
    return track if track.length >= SAMPLE_RATE // 2 else None


class _Progress:
    """Maps each step's own 0..1 onto its share of the whole."""

    def __init__(self, report: Callable[[float], None] | None):
        self._report = report
        self._base, self._share, self._last = 0.0, 0.0, -1.0

    def step(self, share: float) -> Callable[[float], None]:
        self._base += self._share
        self._share = share
        return self.at

    def at(self, fraction: float) -> None:
        value = min(1.0, self._base + self._share * max(0.0, min(1.0, fraction)))
        if self._report is not None and value - self._last >= 0.005:
            self._last = value
            try:
                self._report(value)
            except Exception:
                log.exception("progress callback failed")

    def done(self) -> None:
        if self._report is not None:
            self._report(1.0)


# -- the whole run --------------------------------------------------------------------------------


def run(*, me: Path | None = None, others: Path | None = None, mixed: Path | None = None,
        recognizer: Callable[[np.ndarray], tuple[list[str], list[float]]] | None = None,
        models: speakers.Models | None = None, progress: Callable[[float], None] | None = None,
        cancel: Callable[[], bool] | None = None) -> Outcome:
    """Make the transcript of two tracks (`me`, `others`; either may be missing) or of one
    `mixed` recording. `recognizer` and `models` default to Parakeet and the speaker models
    (tests pass fakes). Raises ProcessError, or Cancelled when `cancel()` turned true."""
    stopped = cancel or (lambda: False)
    report = _Progress(progress)
    timings: dict[str, float] = {}
    t0 = time.monotonic()
    if mixed is not None:
        mic, room = None, _open(mixed)
    else:
        mic, room = _open(me), _open(others)
    if mic is None and room is None:
        raise ProcessError(NOTHING)
    recognizer = recognizer or ParakeetRecognizer()
    if isinstance(recognizer, (ParakeetRecognizer, LanguageRecognizer)):
        recognizer.check()
    own_models = models is None
    if own_models:
        models = load_speaker_models(embedding=room is not None)

    total = (room.seconds if room else 0.0) * 1.0 + (mic.seconds if mic else 0.0) * 0.15
    asr_share = 0.55
    segments: list[speakers.Segment] = []
    room_regions: list[tuple[float, float]] = []
    room_speech = np.zeros(0, dtype=np.float32)
    if room is not None:
        found = speakers.scan(room, models, speakers=True, cancel=stopped,
                              progress=report.step((1 - asr_share) * room.seconds / total))
        room_speech = found.speech
        room_regions = speakers.speech_regions(found.speech)
        segments = speakers.diarize(found)
        del found
    timings["speakers"] = time.monotonic() - t0
    mic_regions: list[tuple[float, float]] = []
    mic_speech = np.zeros(0, dtype=np.float32)
    dropped = 0.0
    if mic is not None:
        t = time.monotonic()
        found = speakers.scan(mic, models, speakers=False, cancel=stopped,
                              progress=report.step((1 - asr_share) * 0.15 * mic.seconds / total))
        mic_speech = found.speech
        mic_regions = speakers.speech_regions(found.speech)
        del found
        if room is not None and mic_regions:
            mine = _envelope(mic)
            spoken = np.zeros(len(mine), dtype=bool)
            for start, end in mic_regions:
                spoken[int(start / echo.HOP):int(end / echo.HOP)] = True
            mask = echo.echo_mask(mine, _envelope(room), speech=spoken)
            kept = echo.remove(mic_regions, echo.spans(mask))
            dropped = sum(e - s for s, e in mic_regions) - sum(e - s for s, e in kept)
            mic_regions = kept
        timings["microphone"] = time.monotonic() - t
    if own_models:
        del models  # let the speaker models go before Parakeet needs its memory

    t = time.monotonic()
    jobs: list[tuple[WavReader, tuple[float, float], bool]] = []
    if mic is not None:
        jobs += [(mic, p, True) for p in pieces(mic_regions, mic_speech, mic.seconds)]
    if room is not None:
        jobs += [(room, p, False) for p in pieces(room_regions, room_speech, room.seconds)]
    audio_total = sum(p[1] - p[0] for _, p, _ in jobs) or 1.0
    at = report.step(asr_share)
    done = 0.0
    mine: list[merge.Word] = []
    theirs: list[merge.Word] = []
    for n, (track, (start, end), is_me) in enumerate(jobs):
        if stopped():
            raise Cancelled
        first = round(start * SAMPLE_RATE)
        samples = track.read(first, round(end * SAMPLE_RATE) - first)
        try:
            tokens, times = recognizer(samples)
        except (ProcessError, Cancelled):
            raise
        except Exception as e:
            log.warning("a piece of the meeting could not be transcribed: %s", type(e).__name__)
            raise ProcessError(FAILED) from e
        words = merge.words_from_tokens(tokens, times, first / SAMPLE_RATE, piece=n, end=end)
        if is_me:
            for w in words:
                w.speaker, w.fixed = ME, True
            mine += words
        else:
            theirs += words
        done += end - start
        at(done / audio_total)
    timings["transcribe"] = time.monotonic() - t

    t = time.monotonic()
    if room is not None and not segments:
        segments = [speakers.Segment(0.0, room.seconds, 0)]  # speech but no voice long enough: one speaker
    turns = merge.merge([mine, theirs], segments)
    names = _rename(turns, [*mine, *theirs])
    timings["merge"] = time.monotonic() - t
    timings["total"] = time.monotonic() - t0
    report.done()
    log.info("meeting transcript: %.0f s of audio, %d pieces, %d words, %d turns, %d speakers; %.0f s of echo "
             "dropped; %.1f s (speakers %.1f, transcription %.1f)",
             max(mic.seconds if mic else 0.0, room.seconds if room else 0.0), len(jobs), len(mine) + len(theirs),
             len(turns), len(names), dropped, timings["total"], timings["speakers"], timings["transcribe"])
    return Outcome(turns, [*mine, *theirs], segments, names, timings, dropped)


def _rename(turns: list[dict], words: list[merge.Word]) -> dict[str, str]:
    """Number the others "s1", "s2"... in order of first appearance; return the default names."""
    order: dict[str, str] = {}
    names: dict[str, str] = {}
    for turn in turns:
        key = turn["speaker"]
        if key == ME:
            names.setdefault(ME, "Me")
            continue
        if key not in order:
            order[key] = f"s{len(order) + 1}"
            names[order[key]] = f"Speaker {len(order)}"
        turn["speaker"] = order[key]
    for w in words:
        if w.speaker != ME and w.speaker in order:
            w.speaker = order[w.speaker]
    return names


def process(meeting_dir: Path, *, model: ModelSet | None = None, progress: Callable[[float], None] | None = None,
            cancel: Callable[[], bool] | None = None, recognizer=None, models: speakers.Models | None = None,
            among: Sequence[str] = ()) -> list[dict]:
    """The turns of the meeting in `meeting_dir`: from its mixed recording if it has one, else
    from its two tracks. `model` is the Parakeet version to use (v2 unless given). `among` are
    the languages to tell apart piece by piece (empty: English only, as before languages).
    Raises ProcessError or Cancelled."""
    folder = Path(meeting_dir)
    if recognizer is None:
        recognizer = ParakeetRecognizer(model)
    if len(among) > 1:
        recognizer = LanguageRecognizer(recognizer, among)
    if (folder / MIXED_FILE).is_file():
        return run(mixed=folder / MIXED_FILE, recognizer=recognizer, models=models, progress=progress,
                   cancel=cancel).turns
    return run(me=folder / ME_FILE, others=folder / OTHERS_FILE, recognizer=recognizer, models=models,
               progress=progress, cancel=cancel).turns
