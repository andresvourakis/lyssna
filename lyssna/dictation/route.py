"""Which speech model hears a recording, once a language beside English is added
(lyssna.languages). Used by dictation (one recording) and meeting notes (each piece).

A small helper (Whisper tiny) decides the spoken language first: English goes to the English
engine exactly as without the language, Swedish to KB-Whisper with the language forced. When the
helper fails or is unsure, the recording counts as English: English is never sent to the Swedish
model by mistake, a Swedish recording at worst comes out as today."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from .. import languages
from ..providers.base import error_summary
from .transcribers.base import Transcriber, TranscriberError

log = logging.getLogger("lyssna.dictation")

# The helper's probability for Swedish (against English) must reach this before a recording
# goes to the Swedish model.
SWEDISH_MIN = 0.5

Detector = Callable[[object, Sequence[str]], tuple[str, float]]


def listening_for(cfg: dict, engine: Transcriber) -> list[str]:
    """The languages to tell apart for this engine: English plus every added language that is
    downloaded, but only for the English engine on this computer with the dictation language
    left at English. [] means: no routing, exactly as before languages existed."""
    if engine.sends_audio_off_device or engine.name != "parakeet":
        return []
    section = cfg.get("dictation") if isinstance(cfg.get("dictation"), dict) else {}
    if str(section.get("language") or "en").split("-")[0].lower() != "en":
        return []
    extra = languages.active(cfg)
    return [languages.ENGLISH, *extra] if extra else []


def _detect(audio, among: Sequence[str]) -> tuple[str, float]:
    from .transcribers import whisper

    return whisper.detect_language(audio, among)


def _swedish() -> Transcriber:
    from .transcribers.whisper import KBWhisperTranscriber

    return KBWhisperTranscriber()


def spoken_language(audio, among: Sequence[str], detect: Detector | None = None) -> str:
    """The language of `audio` among `among`; English when unsure or when the helper fails."""
    if len(among) < 2:
        return languages.ENGLISH
    try:
        code, p = (detect or _detect)(audio, among)
    except Exception as e:  # a missing or failing helper never stops a dictation
        log.warning("language helper failed, using English: %s", error_summary(e))
        return languages.ENGLISH
    if code == languages.SWEDISH and p >= SWEDISH_MIN:
        return languages.SWEDISH
    return languages.ENGLISH


def transcribe(audio, english: Transcriber, among: Sequence[str], *, language: str = "en",
               hints: Sequence[str] = (), detect: Detector | None = None,
               swedish: Transcriber | None = None) -> tuple[str, str, str]:
    """(text, language code, engine name). Raises TranscriberError like any engine."""
    code = spoken_language(audio, among, detect)
    if code == languages.SWEDISH:
        engine = swedish or _swedish()
        return engine.transcribe(audio, "sv", ()), code, engine.name
    return english.transcribe(audio, language, hints), languages.ENGLISH, english.name


__all__ = ["SWEDISH_MIN", "TranscriberError", "listening_for", "spoken_language", "transcribe"]
