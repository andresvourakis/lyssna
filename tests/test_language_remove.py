"""Removing a language frees its space (Controller.language_remove, ModelSet.delete_files): the
config loses it, a reading in its voice stops, its models are unloaded and exactly the files its
model sets list are deleted, never another model's or an unrelated file. Everything happens in
the temp home conftest sets up; nothing is downloaded."""

from types import SimpleNamespace

import pytest

from lyssna import config, languages
from lyssna.controller import Controller
from lyssna.dictation import models
from lyssna.providers import SupertonicProvider


@pytest.fixture
def ctl():
    config.ensure_dirs()
    config.CONFIG_PATH.write_text(config.TEMPLATE, encoding="utf-8")
    return Controller()


def put_files(model) -> list:
    paths = []
    for f in model.files:
        p = model.path(f.name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 10)
        paths.append(p)
    return paths


def test_delete_files_removes_only_the_listed_files(tmp_path):
    model = languages.models("sv")[0]
    listed = put_files(model)
    model.path(listed[0].name + ".part").write_bytes(b"half")
    stranger = model.directory.parent / "unrelated.bin"
    stranger.write_bytes(b"keep")
    assert model.delete_files() == 10 * len(listed) + 4
    assert not any(p.exists() for p in listed) and not model.directory.exists()
    assert stranger.read_bytes() == b"keep"


def test_delete_files_keeps_a_folder_with_other_files_in_it():
    model = languages.models("sv")[0]
    put_files(model)
    extra = model.directory / "mine.txt"
    extra.write_text("keep")
    model.delete_files()
    assert extra.exists() and not model.present()


def test_delete_files_never_leaves_the_model_folders(tmp_path):
    outside = models.ModelSet("../../escape", "X", "Y", (models.ModelFile("a.bin", "", "", 1),), "", "", "")
    target = (models.models_dir() / "../../escape").resolve()
    target.mkdir(parents=True, exist_ok=True)
    (target / "a.bin").write_bytes(b"1")
    assert outside.delete_files() == 0 and (target / "a.bin").exists()


def test_remove_takes_it_out_of_the_config_and_deletes_its_files_only(ctl, monkeypatch):
    sv = languages.models("sv")
    assert sv and all(hasattr(m, "delete_files") for m in sv)
    listed = [p for m in sv for p in put_files(m)]
    english = [p for m in ctl.local_dictation_models() for p in put_files(m)]
    stranger = models.models_dir() / "unrelated.bin"
    stranger.write_bytes(b"keep")
    ctl.cfg = config.update(**{"languages.added": ["sv"]})
    assert ctl.language_state("sv").status == "ready"
    seen = []
    ctl.language_observers.append(seen.append)
    ctl.language_remove("sv")
    assert languages.added(config.load()) == [] and seen == ["sv"]
    assert not any(p.exists() for p in listed)
    assert all(p.exists() for p in english) and stranger.exists()
    assert ctl.language_state("sv").status == "absent"


def test_remove_stops_a_swedish_reading_and_unloads_the_models(ctl, monkeypatch):
    from lyssna.dictation.transcribers import whisper
    from lyssna.providers import supertonic

    stopped, unloaded = [], []
    monkeypatch.setattr(ctl.reader, "is_active", lambda: True)
    monkeypatch.setattr(type(ctl.reader), "status", property(lambda self: SimpleNamespace(
        provider=f"{SupertonicProvider.label} · Female")), raising=False)
    monkeypatch.setattr(ctl.reader, "stop", lambda: stopped.append(True))
    monkeypatch.setattr(whisper, "unload", lambda: unloaded.append("whisper"))
    monkeypatch.setattr(supertonic, "_engine", object())
    ctl.cfg = config.update(**{"languages.added": ["sv"]})
    ctl.language_remove("sv")
    assert stopped == [True] and unloaded == ["whisper"] and supertonic._engine is None


def test_an_english_reading_is_not_stopped(ctl, monkeypatch):
    stopped = []
    monkeypatch.setattr(ctl.reader, "is_active", lambda: True)
    monkeypatch.setattr(type(ctl.reader), "status", property(lambda self: SimpleNamespace(provider="Kokoro · Heart")),
                        raising=False)
    monkeypatch.setattr(ctl.reader, "stop", lambda: stopped.append(True))
    ctl.language_remove("sv")
    assert stopped == []


def test_remove_during_a_download_cancels_and_waits_before_deleting(ctl, monkeypatch):
    """A running download is stopped and waited for first, so it cannot hold its .part open
    or put a finished file in place after the delete."""
    events = []

    class FakeDownload:
        def __init__(self, model):
            self.model = model
            self.running = True

        def active(self):
            return self.running

        def cancel(self):
            events.append(("cancel", self.model.name))

        def wait(self):
            events.append(("wait", self.model.name))
            self.running = False
            return ""

    fakes = {}
    monkeypatch.setattr(models.ModelSet, "download", lambda self: fakes.setdefault(self.name, FakeDownload(self)))
    sv = languages.models("sv")
    parts = []
    for m in sv:
        p = m.path(m.files[0].name + ".part")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"half")
        parts.append(p)
    real_delete = models.ModelSet.delete_files

    def delete(self):
        events.append(("delete", self.name))
        return real_delete(self)

    monkeypatch.setattr(models.ModelSet, "delete_files", delete)
    ctl.cfg = config.update(**{"languages.added": ["sv"]})
    ctl.language_remove("sv")
    names = [m.name for m in sv]
    assert events[:2 * len(names)] == [e for n in names for e in (("cancel", n), ("wait", n))]
    assert events[2 * len(names):] == [("delete", n) for n in names]
    assert not any(p.exists() for p in parts) and languages.added(config.load()) == []
