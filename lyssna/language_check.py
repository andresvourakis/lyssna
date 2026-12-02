"""Whether the Swedish add-on's code works in this app, for the built app's smoke test (the `ui`
command with "probe": "languages", scripts/smoke_win.py). Nothing is downloaded and no model
is loaded: it imports the language modules, opens the Whisper audio preprocessor that onnx-asr
ships as package data, runs the Swedish voice's text front end against a tiny stub index, asks
the text language rule two sentences and lists the optional languages with their sizes.

Every part is reported as "ok" (with a short detail) or "error: <type>: <message>"; nothing
here raises. The modules are imported by name on purpose, so this check does not itself pull
them into a build: a module the build left out shows up as an error."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from types import SimpleNamespace

MODULES = ("lyssna.languages", "lyssna.dictation.route", "lyssna.dictation.transcribers.whisper",
           "onnx_asr.models.whisper")
WHISPER_PREPROCESSOR = "data/whisper80.onnx"  # under onnx_asr.preprocessors, read by onnx-asr for 80-bin Whisper
SWEDISH_TEXT = "Hej då, klockan är 13.30."
SWEDISH_SENTENCE = "Jag kommer på mötet i morgon och tar med rapporten."
ENGLISH_SENTENCE = "I will come to the meeting tomorrow and bring the report."
STUB_INDEX = list(range(1024))  # every character below U+0400 maps to itself


def _whisper_preprocessor() -> str:
    from importlib.resources import files

    data = files("onnx_asr.preprocessors").joinpath(WHISPER_PREPROCESSOR).read_bytes()
    if not data:
        raise ValueError(f"{WHISPER_PREPROCESSOR} is empty")
    return f"{len(data)} bytes"


def _voice_front_end() -> str:
    supertonic = importlib.import_module("lyssna.providers.supertonic")
    text = supertonic.normalize(SWEDISH_TEXT, "sv")
    if not (text.startswith("<sv>") and text.endswith("</sv>")):
        raise ValueError(f"unexpected normalised text {text!r}")
    ids = supertonic.Engine.ids(SimpleNamespace(index=STUB_INDEX), SWEDISH_TEXT, "sv")
    if len(ids) != len(text):
        raise ValueError(f"{len(ids)} ids for {len(text)} characters")
    return f"{len(ids)} ids"


def _text_language() -> str:
    languages = importlib.import_module("lyssna.languages")
    sv = languages.text_language(SWEDISH_SENTENCE, ["en", "sv"])
    en = languages.text_language(ENGLISH_SENTENCE, ["en", "sv"])
    if (sv, en) != ("sv", "en"):
        raise ValueError(f"Swedish sentence read as {sv!r}, English sentence as {en!r}")
    return "sv and en"


def _optional_languages() -> str:
    languages = importlib.import_module("lyssna.languages")
    sizes = {code: lang.download_mb for code, lang in languages.OPTIONAL.items()}
    if not sizes:
        raise ValueError("no optional languages")
    zero = [code for code, mb in sizes.items() if mb <= 0]
    if zero:
        raise ValueError(f"no download size for {', '.join(zero)}")
    return ", ".join(f"{code} {mb} MB" for code, mb in sizes.items())


def _run(part: Callable[[], str]) -> str:
    try:
        detail = part()
        return f"ok: {detail}" if detail else "ok"
    except Exception as e:
        return f"error: {type(e).__name__}: {e}"


def _importer(name: str) -> Callable[[], str]:
    def load() -> str:
        importlib.import_module(name)
        return ""
    return load


def check() -> dict:
    """{"ok": every part is ok, "parts": {name: "ok..." | "error: ..."}}."""
    parts = {f"import {name}": _run(_importer(name)) for name in MODULES}
    parts["onnx_asr whisper80 preprocessor"] = _run(_whisper_preprocessor)
    parts["Swedish voice text front end"] = _run(_voice_front_end)
    parts["text language"] = _run(_text_language)
    parts["optional languages"] = _run(_optional_languages)
    return {"ok": all(v.startswith("ok") for v in parts.values()), "parts": parts}
