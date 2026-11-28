"""Recording a meeting: the microphone ("me") and the computer's sound ("others"), each to its
own 16 kHz 16-bit WAV in the meeting's folder as the audio arrives.

Each track's input has the microphone's contract (lyssna/mac/mic.py): open(on_chunk, on_lost)
returns the rate, on_chunk(samples, rate) gets mono float32 chunks on an audio thread, on_lost()
says the device went away, close() ends it. The inputs come in through the constructor, so
tests use fakes and the app passes host.mic and host.sysaudio.

The audio threads only queue the chunks. One worker thread resamples them to 16 kHz (the
streaming Resampler dictation uses), appends them to the tracks, feeds the level meters and
watches the time: after `silence_seconds` with nothing at speech level on either track it calls
on_silence, at `max_seconds` it stops writing and calls on_limit. Both are called once; the
owner decides to stop. Nothing is kept in memory past the queue, and the files' headers are
rewritten every few seconds, so a crash leaves the tracks readable.

A lost computer sound track ends that track only; the recording goes on with the microphone.
A lost microphone is reported the same way (on_lost("me")); the owner decides what follows.
The callbacks run on the worker thread: the owner must not call stop() from inside one (hand it
to another thread), since stop() waits for that thread.

Nothing here logs audio; the log gets durations and rates."""

from __future__ import annotations

import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from ..dictation.recorder import TARGET_RATE, LevelMeter, Resampler
from .wavfile import WavWriter

log = logging.getLogger("lyssna.meeting.capture")

ME, OTHERS = "me", "others"
FILES = {ME: "me.wav", OTHERS: "others.wav"}
SILENCE_SECONDS = 600.0      # stop after ten minutes with nobody talking
MAX_SECONDS = 3 * 60 * 60.0  # and after three hours in any case
SPEECH_DB = -42.0            # a 0.1 s block louder than this counts as someone talking
TICK = 0.25                  # seconds between the worker's checks when no audio arrives


def loud(samples: np.ndarray, rate: float) -> bool:
    """Whether any 0.1 s block of `samples` is at speech level (SPEECH_DB or louder)."""
    block = max(1, int(rate / 10))
    x = np.asarray(samples, dtype=np.float64)
    n = max(1, math.ceil(x.size / block))
    padded = np.zeros(n * block)
    padded[: x.size] = x
    power = np.mean(np.square(padded.reshape(n, block)), axis=1)
    return bool(np.any(power > 10 ** (SPEECH_DB / 10)))


class CaptureError(Exception):
    """A short, user-facing reason the recording could not start."""


class _Track:
    def __init__(self, name: str, source, path: Path):
        self.name = name
        self.source = source
        self.path = path
        self.writer: WavWriter | None = None
        self.resampler: Resampler | None = None
        self.meter = LevelMeter()
        self.alive = False
        self.rate = 0.0

    def write(self, samples: np.ndarray, room: int) -> int:
        samples = samples[: max(0, room)]
        if samples.size and self.writer is not None:
            self.writer.write(samples)
        return samples.size

    @property
    def frames(self) -> int:
        return self.writer.frames if self.writer is not None else 0


class MeetingCapture:
    """One recording: start() once, then stop() once. Thread-safe."""

    def __init__(self, folder: Path, microphone, computer_sound=None, *,
                 on_lost: Callable[[str], None] | None = None,
                 on_silence: Callable[[], None] | None = None,
                 on_limit: Callable[[], None] | None = None,
                 silence_seconds: float = SILENCE_SECONDS, max_seconds: float = MAX_SECONDS,
                 now: Callable[[], float] = time.monotonic):
        self.folder = Path(folder)
        self.on_lost, self.on_silence, self.on_limit = on_lost, on_silence, on_limit
        self.silence_seconds, self.max_seconds = silence_seconds, max_seconds
        self._now = now
        self._tracks = {ME: _Track(ME, microphone, self.folder / FILES[ME])}
        if computer_sound is not None:
            self._tracks[OTHERS] = _Track(OTHERS, computer_sound, self.folder / FILES[OTHERS])
        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._state = "idle"  # idle | recording | stopped
        self._started = 0.0
        self._ended: float | None = None
        self._heard = 0.0        # when someone was last at speech level
        self._silence_told = self._limit_told = False
        self._thread: threading.Thread | None = None

    # -- control ------------------------------------------------------------------------------

    def start(self) -> None:
        """Open the tracks. Raises CaptureError when the microphone cannot start; the computer's
        sound failing to start is reported through on_lost("others") instead."""
        with self._lock:
            if self._state != "idle":
                raise CaptureError("Already recording")
            self._state = "recording"
            self._started = self._heard = self._now()
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for track in self._tracks.values():
            track.writer = WavWriter(track.path)
        self._thread = threading.Thread(target=self._worker, daemon=True, name="lyssna-meeting-capture")
        self._thread.start()
        for name, track in self._tracks.items():
            try:
                track.alive = True
                rate = track.source.open(
                    lambda chunk, rate, n=name: self._jobs.put(("chunk", n, np.array(chunk, dtype=np.float32), rate)),
                    lambda n=name: self._jobs.put(("lost", n)))
                log.info("meeting track %s started at %d Hz", name, int(rate or 0))
            except Exception as e:
                track.alive = False
                log.warning("meeting track %s did not start: %s", name, type(e).__name__)
                if name == ME:
                    self._close_all(opened_only=True)
                    raise CaptureError(str(e) if str(e) else "The microphone did not start.") from e
                self._jobs.put(("lost", name))

    def stop(self) -> float:
        """End the recording: close the inputs, write what is queued, close the files. Returns
        the seconds recorded. Safe to call more than once."""
        with self._lock:
            if self._state != "recording":
                return self.seconds()
            self._state = "stopped"
            self._ended = self._now()
        self._close_all()
        return self.seconds()

    def _close_all(self, opened_only: bool = False) -> None:
        for track in self._tracks.values():
            if track.alive:
                try:
                    track.source.close()
                except Exception:
                    log.exception("closing meeting track %s failed", track.name)
        self._jobs.put(None)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(10)
        for track in self._tracks.values():
            track.alive = False
            if track.writer is not None:
                try:
                    track.writer.close()
                except OSError as e:
                    log.warning("meeting track %s could not be closed (%s)", track.name, type(e).__name__)
        with self._lock:
            self._state = "stopped"
            if self._ended is None:
                self._ended = self._now()

    def drain(self) -> None:
        """Wait until everything queued so far is written (for tests and for a clean stop)."""
        if self._thread is not None and self._thread.is_alive():
            self._jobs.join()

    # -- reading ------------------------------------------------------------------------------

    @property
    def recording(self) -> bool:
        return self._state == "recording"

    def tracks(self) -> dict[str, bool]:
        """Which tracks are recording right now."""
        return {name: track.alive for name, track in self._tracks.items()}

    def seconds(self) -> float:
        """How long the meeting has been recording (wall clock, capped at max_seconds)."""
        if not self._started:
            return 0.0
        end = self._ended if self._ended is not None else self._now()
        return min(self.max_seconds, max(0.0, end - self._started))

    def levels(self) -> dict[str, float]:
        """The current 0..1 level of each track, for the meter (call at a steady rate)."""
        with self._lock:
            return {name: track.meter.tick() for name, track in self._tracks.items()}

    def level(self) -> float:
        return max(self.levels().values(), default=0.0)

    # -- the worker ---------------------------------------------------------------------------

    def _worker(self) -> None:
        while True:
            try:
                job = self._jobs.get(timeout=TICK)
            except queue.Empty:
                self._watch()
                continue
            try:
                if job is None:
                    self._flush_tails()
                    return
                if job[0] == "chunk":
                    self._chunk(job[1], job[2], job[3])
                elif job[0] == "lost":
                    self._lost(job[1])
                self._watch()
            except Exception:
                log.exception("meeting capture step failed")
            finally:
                self._jobs.task_done()

    def _room(self) -> int:
        return int(self.max_seconds * TARGET_RATE)

    def _chunk(self, name: str, chunk: np.ndarray, rate: float) -> None:
        track = self._tracks[name]
        if not track.alive or chunk.size == 0:
            return
        if track.resampler is None or track.resampler.source != rate:
            if track.resampler is not None:
                log.info("meeting track %s rate changed from %d Hz to %d Hz", name, int(track.resampler.source), int(rate))
                track.write(track.resampler.flush(), self._room() - track.frames)
            track.resampler = Resampler(rate)
            track.rate = rate
        with self._lock:
            track.meter.feed(chunk, rate)
        if loud(chunk, rate):
            self._heard = self._now()
        track.write(track.resampler.push(chunk), self._room() - track.frames)

    def _lost(self, name: str) -> None:
        track = self._tracks[name]
        was_alive = track.alive
        track.alive = False
        if was_alive:
            try:
                track.source.close()
            except Exception:
                log.exception("closing meeting track %s failed", name)
        log.warning("meeting track %s stopped after %.0f s", name, track.frames / TARGET_RATE)
        if self.on_lost is not None:
            try:
                self.on_lost(name)
            except Exception:
                log.exception("on_lost callback failed")

    def _flush_tails(self) -> None:
        for track in self._tracks.values():
            if track.resampler is not None:
                track.write(track.resampler.flush(), self._room() - track.frames)
                track.resampler = None

    def _watch(self) -> None:
        if self._state != "recording":
            return
        now = self._now()
        if not self._limit_told and now - self._started >= self.max_seconds:
            self._limit_told = True
            log.info("meeting reached its %.0f s limit", self.max_seconds)
            self._call(self.on_limit)
        elif not self._silence_told and now - self._heard >= self.silence_seconds:
            self._silence_told = True
            log.info("meeting silent for %.0f s", now - self._heard)
            self._call(self.on_silence)

    def _call(self, fn: Callable[[], None] | None) -> None:
        if fn is None:
            return
        try:
            fn()
        except Exception:
            log.exception("meeting capture callback failed")
