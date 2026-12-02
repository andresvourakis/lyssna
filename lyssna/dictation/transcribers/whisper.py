"""Swedish listening (lyssna.languages): KB-Whisper small for Swedish speech, and Whisper tiny to
tell which language a recording is in. Both are Whisper models in ONNX, run by onnx-asr on the
onnxruntime the app already ships for Parakeet and Kokoro, CPU only, 4 threads. Nothing leaves
this computer.

KB-Whisper (KBLab, Apache-2.0) is Whisper fine-tuned on Swedish; it cannot write English (it
writes English speech as Swedish), so it is only given what Whisper tiny heard as Swedish, with
the language forced to Swedish. Whisper reads at most 30 s at a time, so longer audio is cut
into pieces at the quietest moment near each 28 s mark.

Like parakeet.py: nothing imports onnxruntime or onnx_asr until a model is loaded, each model
loads once and stays loaded, one run at a time."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Sequence

from ... import host
from ..models import KB_WHISPER_SMALL, WHISPER_TINY, ModelSet
from .base import SAMPLE_RATE, Transcriber, TranscriberError, audio_seconds, check_samples
from .parakeet import THREADS, packages_installed

log = logging.getLogger("lyssna.dictation")

PIECE_SECONDS = 28.0  # Whisper's window is 30 s; cut a little before it
SEARCH_SECONDS = 6.0  # look this far back from the cut for the quietest moment
DETECT_SECONDS = 30.0  # the language helper hears at most the first 30 s


def _make_model(model: ModelSet):
    """Load a Whisper model. Tests replace this, so the test suite never loads onnxruntime."""
    import onnx_asr
    import onnxruntime as rt

    options = rt.SessionOptions()
    options.intra_op_num_threads = THREADS
    return onnx_asr.load_model("whisper", str(model.directory), quantization="int8",
                               sess_options=options, providers=["CPUExecutionProvider"])


_loaded: dict[str, object] = {}
_load_lock = threading.Lock()
_run_lock = threading.Lock()


def _get(model: ModelSet):
    with _load_lock:
        if model.name not in _loaded:
            start = time.monotonic()
            try:
                _loaded[model.name] = _make_model(model)
            except Exception as e:
                log.warning("could not load %s: %s", model.name, type(e).__name__)
                raise TranscriberError(f"The speech model could not start: {type(e).__name__}") from e
            log.info("loaded %s in %.2fs", model.name, time.monotonic() - start)
        return _loaded[model.name]


def unload() -> None:
    with _load_lock:
        _loaded.clear()


def warm_up() -> None:
    """Load both models in the background if they are here and not loaded yet."""
    missing = [m for m in (WHISPER_TINY, KB_WHISPER_SMALL) if m.present() and m.name not in _loaded]
    if not missing or not packages_installed():
        return

    def load():
        for m in missing:
            try:
                _get(m)
            except TranscriberError:
                pass  # reported again by the run that needs it

    threading.Thread(target=load, daemon=True, name="lyssna-whisper-load").start()


def pieces(audio, rate: int = SAMPLE_RATE) -> list:
    """Cut audio into pieces Whisper can read whole (at most PIECE_SECONDS), each cut at the
    quietest 0.1 s within SEARCH_SECONDS before the mark."""
    import numpy as np

    size, search, frame = int(PIECE_SECONDS * rate), int(SEARCH_SECONDS * rate), rate // 10
    out, start = [], 0
    while audio.size - start > size:
        lo, hi = start + size - search, start + size
        window = np.abs(audio[lo:hi])
        n = window.size // frame
        energy = window[: n * frame].reshape(n, frame).mean(axis=1)
        cut = lo + int(np.argmin(energy)) * frame + frame // 2
        out.append(audio[start:cut])
        start = cut
    out.append(audio[start:])
    return [p for p in out if p.size]


def detect_language(samples, among: Sequence[str] = ("en", "sv")) -> tuple[str, float]:
    """Which of `among` the recording is in, by Whisper tiny's first decoding step, and the
    probability it gave that language against the others in `among`. English when only one
    language is offered. Raises TranscriberError when the helper is missing or fails."""
    import numpy as np

    among = [c for c in among if c]
    if len(among) < 2:
        return (among[0] if among else "en"), 1.0
    if not WHISPER_TINY.present():
        raise TranscriberError("The language helper is not downloaded yet.")
    adapter = _get(WHISPER_TINY)
    asr = adapter.asr  # onnx_asr's WhisperHf: its encoder and one decoder step
    audio = np.asarray(samples, dtype=np.float32)[: int(DETECT_SECONDS * SAMPLE_RATE)]
    start = time.monotonic()
    with _run_lock:
        try:
            encoded = asr._encode(audio[None, :], np.array([audio.size], dtype=np.int64))
            first = np.array([[asr._bos_token_id]], dtype=np.int64)
            logits, _ = asr._decode(first, asr._create_state(), encoded)
        except Exception as e:
            log.warning("language detection failed: %s", type(e).__name__)
            raise TranscriberError("The language helper could not listen to this recording.") from e
    ids = [asr._tokens[f"<|{c}|>"] for c in among]
    scores = logits[0, -1, ids].astype(np.float64)
    probs = np.exp(scores - scores.max())
    probs /= probs.sum()
    best = int(np.argmax(probs))
    log.info("language helper heard %s (%.2f) in %.1fs of audio in %.2fs", among[best], probs[best],
             audio_seconds(audio), time.monotonic() - start)
    return among[best], float(probs[best])


class KBWhisperTranscriber(Transcriber):
    """Swedish speech on this computer. Not offered in the menu as an engine of its own: the
    pipeline routes Swedish recordings to it once Swedish is added (lyssna.languages)."""

    name = "kb-whisper"
    label = f"On this {host.DEVICE} (KB-Whisper)"
    needs_key = False
    sends_audio_off_device = False
    supports_hints = False
    languages = ("sv",)
    vendor = "KBLab"

    @classmethod
    def can_run(cls) -> bool:
        return packages_installed()

    def model(self, language: str = "") -> ModelSet:
        return KB_WHISPER_SMALL

    def configured(self, wait: bool = True) -> bool:
        return KB_WHISPER_SMALL.present()

    def recipient(self) -> str:
        return f"this {host.DEVICE}"

    def warm_up(self) -> None:
        warm_up()

    def transcribe(self, samples, language: str = "sv", hints: Sequence[str] = ()) -> str:
        check_samples(samples)
        if not KB_WHISPER_SMALL.present():
            raise TranscriberError("The Swedish speech model is still downloading. Try again when it is done.")
        engine = _get(KB_WHISPER_SMALL)
        import numpy as np

        audio = np.asarray(samples, dtype=np.float32)
        start = time.monotonic()
        texts = []
        with _run_lock:
            try:
                for piece in pieces(audio):
                    texts.append((engine.recognize(piece, sample_rate=SAMPLE_RATE, language="sv") or "").strip())
            except Exception as e:
                log.warning("transcription via kb-whisper failed: %s", type(e).__name__)
                raise TranscriberError("The speech model could not transcribe this recording.") from e
        log.info("transcribed %.1fs of audio via kb-whisper in %.2fs", audio_seconds(audio), time.monotonic() - start)
        return " ".join(t for t in texts if t).strip()
