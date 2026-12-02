"""The Swedish add-on's check for the built app's smoke test (lyssna.language_check): every part
is ok here, a part that fails is reported as an error and nothing raises. No model loads and
nothing goes online."""

import importlib

from lyssna import language_check


def test_every_part_is_ok_in_this_environment():
    result = language_check.check()
    assert result["ok"] is True, result
    parts = result["parts"]
    assert set(parts) == {
        "import lyssna.languages", "import lyssna.dictation.route", "import lyssna.dictation.transcribers.whisper",
        "import onnx_asr.models.whisper", "onnx_asr whisper80 preprocessor", "Swedish voice text front end",
        "text language", "optional languages",
    }
    assert all(v.startswith("ok") for v in parts.values()), parts
    assert parts["text language"] == "ok: sv and en"
    assert parts["optional languages"].startswith("ok: sv ") and parts["optional languages"].endswith(" MB")


def test_a_failed_import_is_an_error_and_does_not_raise(monkeypatch):
    real = importlib.import_module

    def import_module(name, *args, **kwargs):
        if name in ("onnx_asr.models.whisper", "lyssna.providers.supertonic"):
            raise ImportError(f"No module named {name!r}")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(language_check.importlib, "import_module", import_module)
    result = language_check.check()
    assert result["ok"] is False
    parts = result["parts"]
    assert parts["import onnx_asr.models.whisper"] == "error: ImportError: No module named 'onnx_asr.models.whisper'"
    assert parts["Swedish voice text front end"].startswith("error: ImportError: ")
    assert parts["import lyssna.languages"] == "ok"


def test_a_wrong_answer_is_an_error(monkeypatch):
    from lyssna import languages

    monkeypatch.setattr(languages, "text_language", lambda text, among=(): "en")
    parts = language_check.check()["parts"]
    assert parts["text language"] == "error: ValueError: Swedish sentence read as 'en', English sentence as 'en'"


def test_a_missing_preprocessor_is_an_error(monkeypatch):
    monkeypatch.setattr(language_check, "WHISPER_PREPROCESSOR", "data/nothing.onnx")
    result = language_check.check()
    assert result["ok"] is False and result["parts"]["onnx_asr whisper80 preprocessor"].startswith("error: ")

