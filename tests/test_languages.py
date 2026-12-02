"""Languages beside English (lyssna.languages): the registry and its config, the text language
rule, the routing of dictations and meeting pieces to the Swedish model, the Swedish rules,
the offer to add Swedish, and the controller's language state. Fake engines and a fake
language helper throughout: no model loads and nothing goes online (conftest)."""

import numpy as np
import pytest

from lyssna import config, controller, languages
from lyssna.controller import Controller, LanguageState, Notice
from lyssna.dictation import models, route
from lyssna.dictation.cleaners.rules import light_clean
from lyssna.dictation.pipeline import DictationPipeline
from lyssna.dictation.transcribers import Transcriber, TranscriberError
from lyssna.dictation.types import DictationResult
from lyssna.dictation.vocabulary import Vocabulary
from lyssna.meeting import process


def speech(seconds=1.0, rate=16000):
    t = np.arange(int(seconds * rate)) / rate
    return (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def put_files(model):
    model.directory.mkdir(parents=True, exist_ok=True)
    for f in model.files:
        model.path(f.name).write_bytes(b"x")


class FakeEngine(Transcriber):
    needs_key = False
    sends_audio_off_device = False

    def __init__(self, name, text):
        super().__init__({})
        self.name, self.text, self.calls = name, text, []

    def transcribe(self, samples, language="en", hints=()):
        self.calls.append(language)
        return self.text


class FakeHelper:
    def __init__(self, code="en", p=0.99, error=None):
        self.code, self.p, self.error, self.calls = code, p, error, []

    def __call__(self, audio, among):
        self.calls.append(list(among))
        if self.error:
            raise self.error
        return self.code, self.p


def cfg_with(added=(), cleanup=True):
    return {"dictation": {"language": "en", "cleanup": cleanup}, "languages": {"added": list(added), "offered": []}}


@pytest.fixture
def swedish_here():
    put_files(models.KB_WHISPER_SMALL)
    put_files(models.WHISPER_TINY)


def run(cfg, helper, english_text="hello there my friend", swedish_text="eh jag tänkte, typ, att vi ses", cleaner=None):
    english = FakeEngine("parakeet", english_text)
    swedish = FakeEngine("kb-whisper", swedish_text)
    p = DictationPipeline(cfg, vocabulary=Vocabulary(), transcriber=english, cleaner=cleaner or "",
                          cleanup=cleaner is not None, swedish=swedish, detect=helper)
    return p.run(speech()), english, swedish


# -- registry and config ------------------------------------------------------------------------


def test_swedish_is_registered_with_its_downloads():
    sv = languages.OPTIONAL["sv"]
    assert (sv.name, sv.native) == ("Swedish", "Svenska")
    assert sv.note == "Swedish dictation is rougher than English. Filler words are removed, but the text is not polished."
    assert "—" not in sv.note
    ms = languages.models("sv")
    assert models.KB_WHISPER_SMALL in ms and models.WHISPER_TINY in ms
    assert sv.download_mb == round(sum(m.total_bytes for m in ms) / 1_000_000) > 400
    assert languages.models("xx") == [] and not languages.ready("xx")


def test_added_keeps_known_codes_once():
    assert languages.added({"languages": {"added": ["sv", "SV", "xx", 3]}}) == ["sv"]
    assert languages.added({}) == [] and languages.added({"languages": {"added": "sv"}}) == []


def test_languages_round_trip_through_the_config_file():
    cfg = config.load()
    assert cfg["languages"] == {"added": [], "offered": []}
    cfg = config.update(**{"languages.added": ["sv"], "languages.offered": ["sv"]})
    assert languages.added(cfg) == ["sv"] and languages.offered(cfg) == ["sv"]
    assert "# Languages added beside English" in config.CONFIG_PATH.read_text(encoding="utf-8")


def test_ready_needs_every_file(swedish_here):
    assert languages.listening_ready("sv")
    assert languages.ready("sv") == all(m.present() for m in languages.models("sv"))
    assert languages.active({"languages": {"added": ["sv"]}}) == ["sv"]
    assert languages.active({"languages": {"added": []}}) == []


# -- text language ------------------------------------------------------------------------------


@pytest.mark.parametrize("text, expected", [
    ("Hej, jag heter Anna och jag bor i Stockholm.", "sv"),
    ("Kan du skicka rapporten till mig idag?", "sv"),
    ("Hello, could you send me the report today?", "en"),
    ("We met Åsa Lindström in Malmö for the launch of the new product.", "en"),
    ("", "en"),
    ("Q3 OKR", "en"),
])
def test_text_language(text, expected):
    assert languages.text_language(text, ("en", "sv")) == expected


def test_text_language_with_one_language_is_english():
    assert languages.text_language("Hej, jag heter Anna och bor i Stockholm.", ("en",)) == "en"


def test_sounds_swedish_needs_many_unknown_words():
    assert languages.sounds_swedish("Mon ins utah eaves are stenar och stoft, mon ins utah lager kallas skorpan")
    assert not languages.sounds_swedish("Please send the quarterly report to the whole team before Friday")
    assert not languages.sounds_swedish("Kubernetes Grafana")  # too short to judge


# -- routing in dictation -----------------------------------------------------------------------


def test_without_swedish_added_nothing_changes(swedish_here):
    helper = FakeHelper("sv")
    result, english, swedish = run(cfg_with(()), helper)
    assert helper.calls == [] and swedish.calls == [] and english.calls == ["en"]
    assert result.text == "Hello there my friend." and result.transcriber == "parakeet"


def test_swedish_added_but_not_downloaded_stays_english():
    helper = FakeHelper("sv")
    _, english, swedish = run(cfg_with(["sv"]), helper)
    assert helper.calls == [] and swedish.calls == [] and english.calls == ["en"]


def test_english_speech_goes_to_the_english_engine(swedish_here):
    helper = FakeHelper("en")
    out, english, swedish = run(cfg_with(["sv"]), helper)
    assert helper.calls == [["en", "sv"]] and english.calls == ["en"] and swedish.calls == []
    assert out.transcriber == "parakeet" and out.text == "Hello there my friend."


def test_swedish_speech_goes_to_kb_whisper_and_skips_cleanup(swedish_here):
    from tests.test_dictation_pipeline import FakeCleaner

    cleaner = FakeCleaner(output="SHOULD NOT BE USED")
    result, english, swedish = run(cfg_with(["sv"]), FakeHelper("sv"), cleaner=cleaner)
    assert swedish.calls == ["sv"] and english.calls == [] and cleaner.calls == []
    assert result.transcriber == "kb-whisper" and result.source == "rules:swedish" and result.cleaner == "rules"
    assert result.text == "Jag tänkte, att vi ses."
    assert result.raw == "eh jag tänkte, typ, att vi ses"


def test_an_unsure_or_failing_helper_means_english(swedish_here):
    for helper in (FakeHelper("sv", p=0.4), FakeHelper(error=TranscriberError("boom")), FakeHelper(error=RuntimeError())):
        _, english, swedish = run(cfg_with(["sv"]), helper)
        assert english.calls == ["en"] and swedish.calls == []


def test_no_routing_for_other_engines_or_languages(swedish_here):
    assert route.listening_for(cfg_with(["sv"]), FakeEngine("parakeet", "")) == ["en", "sv"]
    assert route.listening_for(cfg_with(["sv"]), FakeEngine("openai", "")) == []
    cfg = cfg_with(["sv"])
    cfg["dictation"]["language"] = "es"
    assert route.listening_for(cfg, FakeEngine("parakeet", "")) == []


# -- Swedish rules ------------------------------------------------------------------------------


@pytest.mark.parametrize("raw, expected", [
    ("eh jag tänkte öhm att vi kunde ses", "Jag tänkte att vi kunde ses."),
    ("Det var, typ, tre personer där.", "Det var, tre personer där."),
    ("Alltså, vi måste prata om budgeten.", "Vi måste prata om budgeten."),
    ("Vilken typ av bil har du?", "Vilken typ av bil har du?"),
    ("Han är alltså sjuk idag", "Han är alltså sjuk idag."),
    ("Det är liksom samma sak", "Det är liksom samma sak."),
    ("Jag ba nej", "Jag ba nej."),
    ("ja ja det är bra bra", "Ja ja det är bra bra."),
    ("vi var tre tre personer", "Vi var tre tre personer."),
    ("vi ses imorgon. åsa kommer också. ölet är kallt", "Vi ses imorgon. Åsa kommer också. Ölet är kallt."),
    ("ehm", ""),
])
def test_swedish_rules(raw, expected):
    assert light_clean(raw, language="sv") == expected


def test_english_rules_are_unchanged():
    assert light_clean("um so the the plan. ok then") == "So the plan. Ok then."
    assert light_clean("we said typ, alltså. åh") == "We said typ, alltså. åh."  # English: å is not capitalized, Swedish words stay


# -- meetings -----------------------------------------------------------------------------------


def test_meeting_pieces_are_routed_one_by_one():
    english_calls = []

    def english(samples):
        english_calls.append(len(samples))
        return [" Hello", " there"], [0.0, 0.5]

    swedish = FakeEngine("kb-whisper", "hej på dig")
    helper = FakeHelper("sv")
    rec = process.LanguageRecognizer(english, ["en", "sv"], detect=helper, swedish=swedish)
    tokens, times = rec(speech(2.0))
    assert tokens == [" hej", " på", " dig"] and times[0] == 0.0 and times == sorted(times) and times[-1] < 2.0
    assert english_calls == [] and swedish.calls == ["sv"]
    helper.code = "en"
    assert rec(speech(2.0)) == ([" Hello", " there"], [0.0, 0.5])
    assert rec(speech(0.5)) == ([" Hello", " there"], [0.0, 0.5])  # too short to judge: English
    assert len(helper.calls) == 2


def test_meetings_without_a_language_use_the_recognizer_as_before(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(process, "run", lambda **kw: seen.append(kw["recognizer"]) or process.Outcome([]))
    (tmp_path / "mixed.wav").write_bytes(b"")
    process.process(tmp_path, recognizer="R")
    process.process(tmp_path, recognizer="R", among=["en", "sv"])
    assert seen[0] == "R" and isinstance(seen[1], process.LanguageRecognizer)


# -- the controller: state and the offer ------------------------------------------------------------


@pytest.fixture
def ctl():
    config.ensure_dirs()
    config.CONFIG_PATH.write_text(config.TEMPLATE, encoding="utf-8")
    c = Controller()
    c.toasts = []
    c.subscribe_toast(c.toasts.append)
    return c


def result(raw, transcriber="parakeet"):
    return DictationResult(text=raw, raw=raw, source="model", transcriber=transcriber, cleaner="rules",
                           audio_seconds=3.0, seconds={}, words=len(raw.split()))


SWEDISH_AS_ENGLISH = "Mon ins utah eaves are stenar och stoft, mon ins utah lager kallas skorpan"
ENGLISH = "Please send the quarterly report to the whole team before Friday"


def offers(c):
    return [n for n in c.toasts if n.key == controller.LANGUAGE_OFFER_KEY]


def test_the_offer_comes_after_two_of_three_and_only_once(ctl):
    opened = []
    ctl.open_languages = lambda: opened.append(True)
    ctl._notice_language(result(SWEDISH_AS_ENGLISH))
    ctl._notice_language(result(ENGLISH))
    assert offers(ctl) == []
    ctl._notice_language(result(SWEDISH_AS_ENGLISH))
    [notice] = offers(ctl)
    assert notice.text == "This sounds like Swedish. Lyssna can add Swedish."
    assert notice.action == "Add Swedish" and notice.seconds == 12.0
    notice.on_action()
    assert opened == [True]
    assert languages.offered(config.load()) == ["sv"]
    for _ in range(4):
        ctl._notice_language(result(SWEDISH_AS_ENGLISH))
    assert len(offers(ctl)) == 1


def test_no_offer_for_english_or_when_swedish_is_added(ctl):
    for _ in range(5):
        ctl._notice_language(result(ENGLISH))
    assert offers(ctl) == []
    config.update(**{"languages.added": ["sv"]})
    ctl.reload_config()
    for _ in range(3):
        ctl._notice_language(result(SWEDISH_AS_ENGLISH))
    assert offers(ctl) == []


def test_the_offer_runs_from_the_dictation_result(ctl):
    for _ in range(2):
        ctl._record_result(result(SWEDISH_AS_ENGLISH))
    assert len(offers(ctl)) == 1


def test_swedish_text_read_aloud_offers_a_voice_once(ctl):
    assert ctl.offer_language_for_text("Please read this English text aloud for me.") is False
    assert ctl.offer_language_for_text("Hej, kan du läsa den här texten för mig?") is True
    assert offers(ctl)[-1].text == "This text is Swedish. Lyssna can add a Swedish voice."
    assert ctl.offer_language_for_text("Hej, kan du läsa den här texten för mig?") is False
    assert len(offers(ctl)) == 1


def test_language_state_add_and_remove(ctl, monkeypatch):
    seen = []
    ctl.language_observers.append(seen.append)
    assert ctl.language_state("sv") == LanguageState("absent")
    started = []
    monkeypatch.setattr(models.ModelDownload, "start", lambda self, on_done=None: started.append(self.model.name))
    ctl.language_add("sv")
    assert languages.added(config.load()) == ["sv"]
    assert set(started) >= {"kb-whisper-small", "whisper-tiny"} and "sv" in seen
    state = ctl.language_state("sv")
    assert state.status == "error" and state.error  # nothing downloaded and nothing running
    ms = languages.models("sv")
    monkeypatch.setattr(models.ModelDownload, "active", lambda self: self.model is ms[0])
    ms[0].download().done_bytes = ms[0].total_bytes // 2
    state = ctl.language_state("sv")
    total = sum(m.total_bytes for m in ms)
    assert state.status == "downloading" and state.fraction == pytest.approx((ms[0].total_bytes // 2) / total)
    monkeypatch.setattr(models.ModelDownload, "active", lambda self: False)
    for m in ms:
        if hasattr(m, "files"):
            put_files(m)
        else:
            monkeypatch.setattr(type(m), "present", lambda self: True)
    assert ctl.language_state("sv") == LanguageState("ready", 1.0)
    ctl.language_remove("sv")
    assert languages.added(config.load()) == [] and ctl.language_state("sv").status == "absent"


def test_unknown_language_is_refused(ctl):
    with pytest.raises(ValueError):
        ctl.language_add("xx")


def test_notice_type_is_the_shared_one():
    assert controller.Notice is Notice
