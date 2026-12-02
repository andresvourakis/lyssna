"""The Swedish voice (Supertonic 3): its pinned download with the licence, the text front end,
synthesis through fake ONNX sessions, and which voice reads a text: Supertonic for Swedish
text once Swedish is added and downloaded, the chosen engine for everything else, an online
engine left alone, and the offer when Swedish text is read without Swedish. Nothing here
downloads or loads onnxruntime; the model folder is under the temp home."""

import io
import json
import re
import wave
from pathlib import Path

import numpy as np
import pytest

from lyssna import config, languages
from lyssna.controller import Controller
from lyssna.player import Reader
from lyssna.providers import REGISTRY, SupertonicProvider, get_provider, language_for_reading, reading_provider, supertonic
from lyssna.providers.base import ProviderError

SV = "Hej Anna, tack för ditt mejl om mötet på torsdag. Jag skickar rapporten till dig innan lunch."
EN = "Hi Anna, thanks for your email about the meeting on Thursday. I will send you the report before lunch."


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch):
    def refuse():
        raise AssertionError("a test tried to load the real Supertonic model")

    monkeypatch.setattr(supertonic, "_make_engine", refuse)
    monkeypatch.setattr(supertonic, "_engine", None)


def put_files(*models) -> None:
    """Make every file of these models exist (empty), so present() is True."""
    for m in models:
        m.directory.mkdir(parents=True, exist_ok=True)
        for f in m.files:
            m.path(f.name).write_bytes(b"")


def swedish_ready() -> None:
    put_files(*languages.models(languages.SWEDISH))


def cfg(provider="kokoro", added=()):
    c = config.load()
    c["provider"] = provider
    c["languages"] = {"added": list(added), "offered": []}
    return c


# -- the download ----------------------------------------------------------------------------


def test_model_is_pinned_and_carries_its_licence():
    m = supertonic.model()
    assert (m.label, m.maker) == ("Supertonic 3", "Supertone")
    assert m.credit() == "Supertonic 3 by Supertone"
    assert "OpenRAIL-M" in m.license and m.license_url.endswith("/LICENSE")
    for f in m.files:
        assert re.fullmatch(r"https://huggingface\.co/Supertone/supertonic-3/resolve/[0-9a-f]{40}/.+", f.url), f.url
        assert re.fullmatch(r"[0-9a-f]{64}", f.sha256) and f.size > 0
    names = [f.name for f in m.files]
    assert "LICENSE" in names
    assert [n for n in names if n[:1] in "FM" and n.endswith(".json")] == ["F1.json", "M1.json"]
    assert m.total_bytes == 398_960_003 and supertonic.DOWNLOAD_SIZE_TEXT == "400 MB"


def test_swedish_downloads_the_voice():
    assert supertonic.model() in languages.models(languages.SWEDISH)


def test_not_an_engine_in_the_menu():
    assert "supertonic" not in REGISTRY
    p = SupertonicProvider({})
    assert not p.needs_key and not p.sends_text_off_device and p.configured() is False


# -- voices ----------------------------------------------------------------------------------


def test_voices_default_and_names():
    assert SupertonicProvider.voices == [("F1", "Female · Swedish"), ("M1", "Male · Swedish")]
    assert SupertonicProvider({}).voice == "F1"
    assert SupertonicProvider({"voice": "M1"}).voice == "M1"
    assert SupertonicProvider({"voice": "F3"}).voice == "F1"  # not downloaded: the default instead
    assert config.DEFAULTS["supertonic"]["voice"] == "F1"
    import tomllib

    assert tomllib.loads(config.TEMPLATE)["supertonic"]["voice"] == "F1"


# -- text front end --------------------------------------------------------------------------


def test_normalize_wraps_in_the_language_tag_and_ends_the_sentence():
    assert supertonic.normalize("Hej  du", "sv") == "<sv>Hej du.</sv>"
    assert supertonic.normalize("A — b “c” !", "sv") == '<sv>A - b "c"!</sv>'
    assert supertonic.normalize("Å", "sv") == "<sv>Å.</sv>"  # decomposed, as the model was trained


def test_pieces_keep_sentences_whole():
    text = "Ett. Två är längre. Tre."
    assert supertonic.pieces(text) == [text]
    assert supertonic.pieces(text, limit=12) == ["Ett.", "Två är längre.", "Tre."]


# -- synthesis through fake sessions ---------------------------------------------------------


class FakeSession:
    def __init__(self, path):
        self.kind = Path(path).stem
        self.calls = []

    def run(self, _outputs, feeds):
        self.calls.append(feeds)
        if self.kind == "duration_predictor":
            return [np.array([0.5], dtype=np.float32)]
        if self.kind == "text_encoder":
            return [np.zeros((1, 4, feeds["text_ids"].shape[1]), dtype=np.float32)]
        if self.kind == "vector_estimator":
            return [feeds["noisy_latent"]]
        frames = feeds["latent"].shape[2]
        return [np.full((1, frames * 8), 0.1, dtype=np.float32)]


def fake_model_files():
    m = supertonic.MODEL
    put_files(m)
    m.path("tts.json").write_text(json.dumps({"ae": {"sample_rate": 100, "base_chunk_size": 4},
                                              "ttl": {"chunk_compress_factor": 2, "latent_dim": 3}}))
    index = [-1] * 65536
    for i, ch in enumerate("<>/svHejdå.̊ "):
        index[ord(ch)] = i
    m.path("unicode_indexer.json").write_text(json.dumps(index))
    for v in ("F1", "M1"):
        m.path(f"{v}.json").write_text(json.dumps({"style_ttl": {"dims": [1, 2, 2], "data": [0.0] * 4},
                                                   "style_dp": {"dims": [1, 2, 2], "data": [0.0] * 4}}))


def test_engine_runs_the_four_models_and_leaves_unknown_characters_out():
    fake_model_files()
    engine = supertonic.Engine(open_session=FakeSession)
    ids = engine.ids("Hej då!", "sv")
    assert all(i >= 0 for i in ids) and len(ids) < len(supertonic.normalize("Hej då!", "sv"))
    pcm, rate = engine.create("Hej då.", "M1", "sv")
    assert rate == 100 and len(pcm) == int(0.5 / supertonic.SPEED * 100)
    assert len(engine.estimator.calls) == supertonic.TOTAL_STEPS
    assert engine.duration.calls[0]["text_ids"].dtype == np.int64


def test_provider_reads_to_wav(monkeypatch):
    fake_model_files()
    monkeypatch.setattr(supertonic, "_make_engine", lambda: supertonic.Engine(open_session=FakeSession))
    audio = SupertonicProvider({}).synthesize("Hej då.")
    assert audio.ext == "wav"
    with wave.open(io.BytesIO(audio.data)) as w:
        assert w.getframerate() == 100 and w.getnframes() > 0


def test_reading_without_the_files_fails_cleanly():
    with pytest.raises(ProviderError, match="not downloaded"):
        SupertonicProvider({}).synthesize("Hej.")


def test_model_errors_become_provider_errors(monkeypatch):
    class Broken:
        def create(self, *a):
            raise RuntimeError("boom")

    put_files(supertonic.MODEL)
    monkeypatch.setattr(supertonic, "_make_engine", Broken)
    with pytest.raises(ProviderError, match="Supertonic could not read this"):
        SupertonicProvider({}).synthesize("Hej.")


def test_cache_key_names_voice_and_language():
    assert SupertonicProvider({"voice": "M1"}, lang="sv").cache_key() == "supertonic|supertonic-3|M1|sv"


# -- which voice reads a text ----------------------------------------------------------------


def test_swedish_text_with_swedish_added_and_ready_reads_with_supertonic():
    swedish_ready()
    c = cfg(added=["sv"])
    assert language_for_reading(SV, c) == ("sv", False)
    provider, offer = reading_provider(SV, c)
    assert isinstance(provider, SupertonicProvider) and provider.lang == "sv" and not offer


def test_english_text_with_swedish_added_reads_as_today():
    swedish_ready()
    provider, offer = reading_provider(EN, cfg(added=["sv"]))
    assert provider.name == "kokoro" and not offer


def test_swedish_added_but_still_downloading_reads_as_today():
    assert language_for_reading(SV, cfg(added=["sv"])) == ("", False)


def test_swedish_text_without_swedish_offers_it():
    assert language_for_reading(SV, cfg()) == ("", True)
    assert language_for_reading(EN, cfg()) == ("", False)


@pytest.mark.parametrize("name", [n for n, c in REGISTRY.items() if c.sends_text_off_device])
def test_online_engine_is_left_alone(name):
    swedish_ready()
    assert language_for_reading(SV, cfg(provider=name, added=["sv"])) == ("", False)
    assert language_for_reading(SV, cfg(provider=name)) == ("", False)
    provider, _ = reading_provider(SV, cfg(provider=name, added=["sv"]))
    assert provider.name == name


def test_without_the_languages_module_nothing_changes(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_languages(name, globals=None, locals=None, fromlist=(), level=0):
        if level and fromlist and "languages" in fromlist:
            raise ImportError("not there")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", no_languages)
    assert language_for_reading(SV, cfg(added=["sv"])) == ("", False)


# -- the reader and the controller -----------------------------------------------------------


def test_reader_asks_for_the_engine_with_the_text():
    asked = []

    def pick(text, first):
        asked.append((text, first))
        raise ProviderError("stop here")

    r = Reader(lambda: None, provider_for_text=pick)
    assert r.speak(SV) is False
    assert asked == [(SV, True)]


@pytest.fixture
def ctl():
    config.ensure_dirs()
    config.CONFIG_PATH.write_text(config.TEMPLATE, encoding="utf-8")
    return Controller()


def test_controller_reads_swedish_with_supertonic_once_added(ctl):
    swedish_ready()
    config.update(**{"languages.added": ["sv"]})
    assert ctl.reader._new_provider(SV, True).name == "supertonic"
    assert ctl._provider_for_text(EN) is None
    assert ctl.reader._new_provider(EN, True).name == "kokoro"


def test_controller_offers_swedish_once_and_reads_as_today(ctl, monkeypatch):
    offers = []
    monkeypatch.setattr(ctl, "offer_language_for_text", lambda text: offers.append(text))
    assert ctl.reader._new_provider(SV, True).name == "kokoro"
    assert ctl.reader._new_provider(SV, False).name == "kokoro"  # a restart does not offer again
    assert offers == [SV]


def test_swedish_voices_only_once_swedish_is_added(ctl):
    assert ctl.swedish_voices() == []
    config.update(**{"languages.added": ["sv"]})
    ctl.reload_config()
    assert [v for v, _ in ctl.swedish_voices()] == ["F1", "M1"]
    assert ctl.swedish_voice() == "F1"
    ctl.set_swedish_voice("M1")
    assert ctl.swedish_voice() == "M1" and config.load()["supertonic"]["voice"] == "M1"
    with pytest.raises(ValueError):
        ctl.set_swedish_voice("F3")


def test_get_provider_is_unchanged_for_the_chosen_engine(ctl):
    assert get_provider("kokoro", ctl.cfg).name == "kokoro"


# -- the voice the player shows follows the reading ------------------------------------------


class ReadingWith:
    """Stands in for the reader: reading with `provider` (None = nothing is read)."""

    def __init__(self, provider=None):
        self.provider = provider
        self.restarts = 0
        self.status = type("S", (), {"provider": provider.describe() if provider else ""})()

    def reading_provider(self):
        return self.provider

    def is_active(self):
        return self.provider is not None

    def restart_from_current(self):
        self.restarts += 1

    def __getattr__(self, name):  # stop, set_speed, ... when the controller shuts down
        return lambda *args, **kwargs: None


def test_swedish_reading_shows_and_switches_the_swedish_voices(ctl):
    config.update(**{"languages.added": ["sv"]})
    ctl.reload_config()
    ctl.reader = ReadingWith(SupertonicProvider({}, lang="sv"))
    assert ctl.reading_language() == "sv"
    assert ctl.reading_voices() == ([("F1", "Female"), ("M1", "Male")], "F1")
    ctl.set_reading_voice("M1")
    assert config.load()["supertonic"]["voice"] == "M1" and ctl.reader.restarts == 1
    assert config.load()["kokoro"]["voice"] == "af_heart"  # the English voice is untouched
    assert ctl.reading_voices()[1] == "M1"


def test_english_reading_shows_the_engines_voices(ctl):
    ctl.reader = ReadingWith(get_provider("kokoro", ctl.cfg))
    assert ctl.reading_language() == ""
    assert ctl.reading_voices() == (ctl.voices(), "af_heart")
    ctl.set_reading_voice("af_bella")
    assert config.load()["kokoro"]["voice"] == "af_bella"


def test_the_voice_returns_to_the_engines_when_the_swedish_reading_ends(ctl):
    ctl.reader = ReadingWith(SupertonicProvider({}, lang="sv"))
    assert ctl.reading_voices()[1] == "F1"
    ctl.reader = ReadingWith(None)
    assert ctl.reading_language() == "" and ctl.reading_voices() == (ctl.voices(), "af_heart")


def test_the_reader_names_the_engine_reading_now():
    from lyssna.player import Session

    r = Reader(lambda: None)
    assert r.reading_provider() is None
    p = SupertonicProvider({})
    r._session = Session(chunks=["Hej."], provider=p)
    assert r.reading_provider() is p
    r._session.stop.set()
    assert r.reading_provider() is None


def test_describe_ends_with_the_voice_name():
    assert SupertonicProvider({"voice": "M1"}).describe().endswith(" · Male")


# -- warming the Swedish voice ---------------------------------------------------------------


def test_warm_loads_once_swedish_is_ready(ctl, monkeypatch):
    fake_model_files()
    monkeypatch.setattr(supertonic, "_make_engine", lambda: supertonic.Engine(open_session=FakeSession))
    assert ctl.warm_swedish_voice(delay=0) is False  # not added
    config.update(**{"languages.added": ["sv"]})
    ctl.reload_config()
    assert ctl.warm_swedish_voice(delay=0) is False  # added, but the speech models are not here
    swedish_ready()
    fake_model_files()
    assert supertonic.warm() is True and supertonic._engine is not None


def test_warm_never_raises_without_the_files():
    assert supertonic.warm() is False


# -- the first sentence is made alone --------------------------------------------------------


def test_the_sentence_needed_now_is_made_before_any_other():
    import threading
    import time

    from lyssna.cache import AudioCache
    from lyssna.providers.base import Audio

    events = []

    class Slow:
        name = "slow"
        price_per_million = 0.0

        def cache_key(self):
            return "slow"

        def describe(self):
            return "Slow · Voice"

        def synthesize(self, text):
            events.append(("start", text))
            time.sleep(0.15 if text.startswith("One") else 0.01)
            events.append(("end", text))
            return Audio(b"", "wav")

    done = threading.Event()

    class Silent:
        def play(self): pass
        def pause(self): pass
        def stop(self): pass
        def isPlaying(self): return False
        def duration(self): return 1.0
        def currentTime(self): return 0.0

    class Quiet(Reader):
        def _make_player(self, audio):
            if len(events) >= 6:
                done.set()
            return Silent()

    cache = AudioCache()
    cache.enabled = False
    r = Quiet(lambda: Slow(), cache=cache)
    first = "One sentence that is long enough to stand on its own in the reading."
    r.speak(f"{first} Two sentences that are long enough to stand on their own as well. Three is the last one of them all.")
    done.wait(5)
    r.stop()
    assert events[:2] == [("start", first), ("end", first)]
