"""Supertonic 3 by Supertone running on this computer through onnxruntime (CPU): the voice for
languages Kokoro cannot read. Lyssna uses it for Swedish once Swedish is added
(lyssna.languages); it is never the engine picked in the menu, the reading path chooses it
for a text in that language (see lyssna.providers.language_for_reading).

The model files are not bundled: they are downloaded once, when the language is added, with
pinned URLs, sizes and SHA-256 hashes (lyssna.dictation.models.ModelSet), together with the
model's LICENSE. Supertonic 3 is licensed under BigScience OpenRAIL-M, whose use restrictions
must be passed on to the people using it, so the licence file lives next to the weights.

The model reads plain characters, no phonemes, so the text front end is small. It mirrors
the MIT-licensed `supertonic` Python package (1.3.1): normalise the text, wrap it in a
language tag, map each character through the model's index, then run four ONNX models
(duration, text encoder, a few denoising steps, vocoder). Nothing here imports onnxruntime
until a reading needs it."""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import threading
import unicodedata
from collections.abc import Callable
from functools import lru_cache
from typing import ClassVar

from .. import host
from ..dictation.models import ModelFile, ModelSet
from .base import Audio, Provider, ProviderError
from .kokoro import _wav

log = logging.getLogger("lyssna.supertonic")

_REPO = "https://huggingface.co/Supertone/supertonic-3/resolve/3cadd1ee6394adea1bd021217a0e650ede09a323"

# Only what reading needs: the four models, their settings, the character index, the two
# voices Lyssna offers (F1, M1) and the licence. The other eight voices are not downloaded.
MODEL = ModelSet(
    name="supertonic-3",
    label="Supertonic 3",
    maker="Supertone",
    files=(
        ModelFile("duration_predictor.onnx", f"{_REPO}/onnx/duration_predictor.onnx",
                  "c3eb91414d5ff8a7a239b7fe9e34e7e2bf8a8140d8375ffb14718b1c639325db", 3_700_147),
        ModelFile("text_encoder.onnx", f"{_REPO}/onnx/text_encoder.onnx",
                  "c7befd5ea8c3119769e8a6c1486c4edc6a3bc8365c67621c881bbb774b9902ff", 36_416_150),
        ModelFile("vector_estimator.onnx", f"{_REPO}/onnx/vector_estimator.onnx",
                  "883ac868ea0275ef0e991524dc64f16b3c0376efd7c320af6b53f5b780d7c61c", 256_534_781),
        ModelFile("vocoder.onnx", f"{_REPO}/onnx/vocoder.onnx",
                  "085de76dd8e8d5836d6ca66826601f615939218f90e519f70ee8a36ed2a4c4ba", 101_424_195),
        ModelFile("tts.json", f"{_REPO}/onnx/tts.json",
                  "42078d3aef1cd43ab43021f3c54f47d2d75ceb4e75f627f118890128b06a0d09", 8_253),
        ModelFile("unicode_indexer.json", f"{_REPO}/onnx/unicode_indexer.json",
                  "9bf7346e43883a81f8645c81224f786d43c5b57f3641f6e7671a7d6c493cb24f", 277_676),
        ModelFile("F1.json", f"{_REPO}/voice_styles/F1.json",
                  "bbdec6ee00231c2c742ad05483df5334cab3b52fda3ba38e6a07059c4563dbc2", 292_046),
        ModelFile("M1.json", f"{_REPO}/voice_styles/M1.json",
                  "e35604687f5d23694b8e91593a93eec0e4eca6c0b02bb8ed69139ab2ea6b0a5b", 291_748),
        ModelFile("LICENSE", f"{_REPO}/LICENSE",
                  "0d944a9110fed9a9602d60e0423a272903e7bd21ab060490774efc77c2275e9f", 15_007),
    ),
    license="BigScience OpenRAIL-M",
    license_url=f"{_REPO.replace('/resolve/', '/blob/')}/LICENSE",
    source_url="https://huggingface.co/Supertone/supertonic-3",
)

# The download size as the app says it: the pinned sizes in MB, rounded to 10 ("400 MB").
DOWNLOAD_SIZE_TEXT = f"{round(MODEL.total_bytes / 1_000_000, -1):.0f} MB"

# Languages the model was trained on (the `supertonic` package's list).
LANGUAGES = frozenset({
    "en", "ko", "ja", "ar", "bg", "cs", "da", "de", "el", "es", "et", "fi", "fr", "hi", "hr", "hu",
    "id", "it", "lt", "lv", "nl", "pl", "pt", "ro", "ru", "sk", "sl", "sv", "tr", "uk", "vi",
})

TOTAL_STEPS = 8  # denoising steps, the package's default
SPEED = 1.05  # the package's default pace; the player changes the listening speed on top
MAX_PIECE_CHARS = 300  # the package's longest piece per run; longer text is split at sentences
PAUSE_SECONDS = 0.3  # silence between pieces, as the package does
THREADS = 4  # as Parakeet and KB-Whisper: nearly all the speed, and cores left for a dictation


def model() -> ModelSet:
    """The Supertonic download: the files above, the LICENSE among them."""
    return MODEL


@lru_cache(maxsize=1)
def packages_installed() -> bool:
    """Whether onnxruntime and numpy are present, without importing them."""
    return all(importlib.util.find_spec(m) is not None for m in ("onnxruntime", "numpy"))


# -- text front end (after supertonic-py's UnicodeProcessor) ---------------------------------

_EMOJI = re.compile(
    "[\U0001f600-\U0001f64f\U0001f300-\U0001f5ff\U0001f680-\U0001f6ff\U0001f700-\U0001f77f"
    "\U0001f780-\U0001f7ff\U0001f800-\U0001f8ff\U0001f900-\U0001f9ff\U0001fa00-\U0001fa6f"
    "\U0001fa70-\U0001faff☀-⛿✀-➿\U0001f1e6-\U0001f1ff]+"
)
_SYMBOLS = {
    "–": "-", "‑": "-", "—": "-", "¯": " ", "_": " ", "“": '"', "”": '"',
    "‘": "'", "’": "'", "´": "'", "`": "'", "[": " ", "]": " ", "|": " ", "/": " ",
    "#": " ", "→": " ", "←": " ",
}
_DECORATIONS = re.compile(r"[♥☆♡©\\]")
_SPACE_BEFORE = re.compile(r" ([,.!?;:'])")
_DOUBLE_QUOTES = re.compile(r"([\"'`])\1+")
_ENDS_WITH_PUNCTUATION = re.compile(r"[.!?;:,'\"')\]}…。」』】〉》›»]$")
_SENTENCE_END = re.compile(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+")


def normalize(text: str, lang: str) -> str:
    """The text as the model wants it: decomposed letters, no emoji, plain quotes and dashes,
    a final full stop, wrapped in the language tag (<sv>...</sv>)."""
    text = unicodedata.normalize("NFKD", text)
    text = _EMOJI.sub("", text)
    for old, new in _SYMBOLS.items():
        text = text.replace(old, new)
    text = _DECORATIONS.sub("", text)
    text = text.replace("@", " at ")
    text = _SPACE_BEFORE.sub(r"\1", text)
    text = _DOUBLE_QUOTES.sub(r"\1", text)
    text = " ".join(text.split())
    if not _ENDS_WITH_PUNCTUATION.search(text):
        text += "."
    return f"<{lang}>{text}</{lang}>"


def pieces(text: str, limit: int = MAX_PIECE_CHARS) -> list[str]:
    """The text in runs of whole sentences of at most `limit` characters (a longer sentence
    is one run on its own). The player already sends one sentence at a time, so this only
    matters for text read in one go."""
    out: list[str] = []
    current = ""
    for sentence in (s.strip() for s in _SENTENCE_END.split(text.strip())):
        if not sentence:
            continue
        if current and len(current) + 1 + len(sentence) > limit:
            out.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        out.append(current)
    return out


# -- the engine ------------------------------------------------------------------------------


def _session(path: str):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    options.intra_op_num_threads = THREADS
    return ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])


class Engine:
    """The four models, the character index and the voices, loaded once and shared."""

    def __init__(self, open_session: Callable[[str], object] = _session):
        import numpy as np

        self.np = np
        settings = json.loads(MODEL.path("tts.json").read_text("utf-8"))
        self.sample_rate = int(settings["ae"]["sample_rate"])
        self.chunk = int(settings["ae"]["base_chunk_size"]) * int(settings["ttl"]["chunk_compress_factor"])
        self.latent_dim = int(settings["ttl"]["latent_dim"]) * int(settings["ttl"]["chunk_compress_factor"])
        self.index: list[int] = json.loads(MODEL.path("unicode_indexer.json").read_text("utf-8"))
        self.duration = open_session(str(MODEL.path("duration_predictor.onnx")))
        self.encoder = open_session(str(MODEL.path("text_encoder.onnx")))
        self.estimator = open_session(str(MODEL.path("vector_estimator.onnx")))
        self.vocoder = open_session(str(MODEL.path("vocoder.onnx")))
        self._styles: dict[str, tuple] = {}

    def style(self, voice: str) -> tuple:
        """(text style, duration style) for a voice, read from its file once."""
        if voice not in self._styles:
            data = json.loads(MODEL.path(f"{voice}.json").read_text("utf-8"))
            np = self.np
            self._styles[voice] = tuple(
                np.asarray(data[key]["data"], dtype=np.float32).reshape(*data[key]["dims"])
                for key in ("style_ttl", "style_dp")
            )
        return self._styles[voice]

    def ids(self, text: str, lang: str) -> list[int]:
        """The model's index for every character; characters it does not know are left out."""
        out = []
        for ch in normalize(text, lang):
            code = ord(ch)
            i = self.index[code] if code < len(self.index) else -1
            if i >= 0:
                out.append(i)
        return out

    def run(self, text: str, voice: str, lang: str):
        """One piece of text to float samples at self.sample_rate."""
        np = self.np
        ids = self.ids(text, lang)
        if not ids:
            return np.zeros(0, dtype=np.float32)
        ttl, dp = self.style(voice)
        text_ids = np.asarray([ids], dtype=np.int64)
        text_mask = np.ones((1, 1, len(ids)), dtype=np.float32)
        seconds, *_ = self.duration.run(None, {"text_ids": text_ids, "style_dp": dp, "text_mask": text_mask})
        seconds = np.asarray(seconds, dtype=np.float32).reshape(-1) / SPEED
        text_emb, *_ = self.encoder.run(None, {"text_ids": text_ids, "style_ttl": ttl, "text_mask": text_mask})
        samples = int(seconds[0] * self.sample_rate)
        frames = max(1, (samples + self.chunk - 1) // self.chunk)
        latent = np.random.default_rng().standard_normal((1, self.latent_dim, frames)).astype(np.float32)
        latent_mask = np.ones((1, 1, frames), dtype=np.float32)
        total = np.asarray([TOTAL_STEPS], dtype=np.float32)
        for step in range(TOTAL_STEPS):
            latent, *_ = self.estimator.run(None, {
                "noisy_latent": latent, "text_emb": text_emb, "style_ttl": ttl, "text_mask": text_mask,
                "latent_mask": latent_mask, "current_step": np.asarray([step], dtype=np.float32), "total_step": total,
            })
        wav, *_ = self.vocoder.run(None, {"latent": latent})
        wav = np.asarray(wav, dtype=np.float32).reshape(-1)
        return wav[:samples] if 0 < samples <= len(wav) else wav

    def create(self, text: str, voice: str, lang: str):
        """Any length of text: piece by piece, with a short pause between pieces."""
        np = self.np
        pause = np.zeros(int(PAUSE_SECONDS * self.sample_rate), dtype=np.float32)
        out = []
        for piece in pieces(text):
            if out:
                out.append(pause)
            out.append(self.run(piece, voice, lang))
        return (np.concatenate(out) if out else np.zeros(0, dtype=np.float32)), self.sample_rate


def _make_engine() -> Engine:
    """Load the models. Tests replace this, so nothing in the test suite loads onnxruntime."""
    return Engine()


_engine: Engine | None = None
_load_lock = threading.Lock()
_synth_lock = threading.Lock()  # one reading at a time, as with Kokoro


def _get_engine() -> Engine:
    global _engine
    if not MODEL.present():
        raise ProviderError("The Swedish voice is not downloaded yet. Add Swedish again from Setup to finish it.")
    with _load_lock:
        if _engine is None:
            try:
                _engine = _make_engine()
            except ProviderError:
                raise
            except Exception as e:
                raise ProviderError(f"Supertonic could not start: {e}") from e
        return _engine


def warm() -> bool:
    """Load the models and make one short sentence (thrown away), so the first Swedish reading
    does not wait for that. Keeps about 460 MB in memory on an M-series Mac. Never raises;
    True when the voice is ready."""
    if not MODEL.present() or not packages_installed():
        return False
    try:
        engine = _get_engine()
        with _synth_lock:
            engine.create("Hej.", SupertonicProvider.default_voice, "sv")
    except Exception as e:
        log.warning("could not warm the Swedish voice: %s", type(e).__name__)
        return False
    log.info("Swedish voice loaded")
    return True


class SupertonicProvider(Provider):
    """Supertonic 3 on this computer, reading one language per reading (Swedish by default).
    Not listed among the engines in the menu: the reading path picks it for text in a
    language the user has added."""

    name = "supertonic"
    label = f"On this {host.DEVICE} (Supertonic 3)"
    needs_key = False
    sends_text_off_device = False
    setup_hint = f"{DOWNLOAD_SIZE_TEXT} download"
    max_chars = 1500
    price_per_million = 0.0
    default_voice = "F1"
    default_model = "supertonic-3"
    # Lyssna's own names for Supertonic's F1 (female) and M1 (male) voices.
    voices: ClassVar[list[tuple[str, str]]] = [("F1", "Saga · SE"), ("M1", "Erik · SE")]

    def __init__(self, cfg: dict, api_key: str = "", lang: str = "sv"):
        super().__init__(cfg, api_key)
        self.lang = lang if lang in LANGUAGES else "sv"

    @property
    def voice(self) -> str:
        """The configured voice when it is one Lyssna downloads, else F1."""
        chosen = self.cfg.get("voice") or self.default_voice
        return chosen if chosen in dict(self.voices) else self.default_voice

    @property
    def model(self) -> str:
        return self.default_model

    @classmethod
    def can_run(cls) -> bool:
        return packages_installed()

    def configured(self, wait: bool = True) -> bool:
        return MODEL.present()

    def prepare(self, on_error: Callable[[str], None] | None = None) -> None:
        if not MODEL.present() and self.can_run():
            MODEL.download().start(on_done=lambda err: err and on_error and on_error(err))

    def cache_key(self) -> str:
        return f"{self.name}|{self.model}|{self.voice}|{self.lang}"

    def describe(self) -> str:
        """"On this Mac (Supertonic 3) · Saga": the player's badge shows the last part's initial."""
        return f"{self.label} · {dict(self.voices)[self.voice].split(' · ')[0]}"

    def synthesize(self, text: str) -> Audio:
        engine = _get_engine()
        with _synth_lock:
            try:
                pcm, sample_rate = engine.create(text, self.voice, self.lang)
            except Exception as e:  # anything from the model becomes a readable error
                raise ProviderError(f"Supertonic could not read this: {e}") from e
        if pcm is None or len(pcm) == 0:
            raise ProviderError("Supertonic produced no audio")
        return Audio(_wav(pcm, sample_rate), "wav")
