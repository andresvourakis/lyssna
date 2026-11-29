"""The controller's meeting side: first use (the microphone, the models, the consent reminder),
starting and stopping, the toasts, dictation and reading during a meeting, the capture it
builds on each system, the socket command and shutdown. The session is real, with a fake
capture and processor; nothing records, downloads, opens System Settings or touches the
clipboard."""

import threading
import types

import pytest
from test_dictation_controller import FakePipeline, FakeReader, FakeRecorder, FakeWatcher, Timers

from lyssna import config, controller, host
from lyssna.controller import (
    CALL_ENDED,
    CALL_KEY,
    CALL_OFFER_SECONDS,
    COPY_MESSAGE,
    MEETING_ASK_MIC,
    MEETING_BUSY,
    MEETING_CHAT_MESSAGE,
    MEETING_CONSENT_MARKER,
    MEETING_MODELS_READY,
    MEETING_NO_ENGINE,
    MEETING_TOLD,
    MESSAGE_COPIED,
    NO_MIC,
    OPEN_SETTINGS,
    RECORD,
    START_MEETING,
    Controller,
)
from lyssna.dictation import models
from lyssna.dictation.transcribers import parakeet
from lyssna.meeting import session as meeting_session
from lyssna.meeting.capture import ME, OTHERS
from lyssna.meeting.store import MeetingStore
from lyssna.player import Status


class FakeCapture:
    def __init__(self, folder, on_lost=None, on_silence=None, on_limit=None):
        self.folder, self.on_lost, self.on_silence, self.on_limit = folder, on_lost, on_silence, on_limit
        self.started = self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1
        return 12.0

    def seconds(self):
        return 3.0

    def level(self):
        return 0.5


@pytest.fixture
def models_here(monkeypatch):
    monkeypatch.setattr(models.ModelSet, "present", lambda self: True)
    monkeypatch.setattr(parakeet.ParakeetTranscriber, "can_run", classmethod(lambda cls: True))


@pytest.fixture
def ctl(monkeypatch, models_here, tmp_path):
    config.ensure_dirs()
    config.CONFIG_PATH.write_text(config.TEMPLATE, encoding="utf-8")
    opened: list[str] = []
    monkeypatch.setattr(controller, "open_url", lambda url: opened.append(url))
    c = Controller()
    c.reader = FakeReader()
    c.toasts = []
    c.opened = opened
    c.subscribe_toast(c.toasts.append)
    c.mic = "granted"
    c.asked = []
    c.timers = Timers()
    c.dictation = c._make_dictation(pipeline=FakePipeline(), recorder=FakeRecorder(), inserter=lambda text: "pasted",
                                    watcher=FakeWatcher(), mic_status=lambda: c.mic, request_mic=c.asked.append,
                                    timer=c.timers)
    c.captures = []

    def capture(folder, **kw):
        cap = FakeCapture(folder, **kw)
        c.captures.append(cap)
        return cap

    c.meeting.close()
    c.meeting = c._make_meeting(store=MeetingStore(tmp_path / "meetings"), capture_factory=capture,
                                processor=lambda folder, progress, cancel: [], timer=lambda delay, fn: None)
    c.copied = []
    c.copy_text = c.copied.append
    return c


def settle(c):
    done = threading.Event()
    c.meeting._jobs.put(done.set)
    assert done.wait(2)


def texts(c):
    return [t.text for t in c.toasts]


def seen_before():
    (config.STATE_DIR / MEETING_CONSENT_MARKER).write_text("")


# -- the consent reminder -----------------------------------------------------------------------


def test_the_first_meeting_waits_for_the_reminder_and_starting_it_is_remembered(ctl):
    asked = []
    ctl.on_meeting_consent = asked.append
    assert ctl.meeting_start() is False
    assert ctl.meeting.state == "idle" and len(asked) == 1 and texts(ctl) == []
    assert asked[0]() is True  # the reminder's Start Recording
    settle(ctl)
    assert ctl.meeting.state == "recording" and ctl.captures[0].started == 1
    assert texts(ctl) == []  # the reminder itself said it
    assert (config.STATE_DIR / MEETING_CONSENT_MARKER).exists()


def test_cancelling_the_reminder_starts_nothing_and_it_shows_again(ctl):
    asked = []
    ctl.on_meeting_consent = asked.append
    ctl.meeting_start()
    ctl.meeting_start()
    assert len(asked) == 2 and ctl.meeting.state == "idle"
    assert not (config.STATE_DIR / MEETING_CONSENT_MARKER).exists()


def test_later_meetings_start_at_once_with_a_toast_that_copies_the_chat_message(ctl):
    seen_before()
    ctl.on_meeting_consent = lambda start: pytest.fail("the reminder showed again")
    assert ctl.meeting_start() is True
    [notice] = ctl.toasts
    assert notice.text == MEETING_TOLD and notice.action == COPY_MESSAGE
    notice.on_action()
    assert ctl.copied == [MEETING_CHAT_MESSAGE] and texts(ctl)[-1] == MESSAGE_COPIED


def test_without_a_reminder_window_it_starts_and_says_so(ctl):
    assert ctl.on_meeting_consent is None
    assert ctl.meeting_start() is True and texts(ctl) == [MEETING_TOLD]


# -- first use: the microphone and the models ---------------------------------------------------


def test_the_microphone_is_asked_for_first(ctl):
    seen_before()
    ctl.mic = "undetermined"
    assert ctl.meeting_start() is False
    assert len(ctl.asked) == 1 and texts(ctl) == [MEETING_ASK_MIC] and ctl.meeting.state == "idle"
    ctl.mic = "denied"
    assert ctl.meeting_start() is False
    notice = ctl.toasts[-1]
    assert notice.text == NO_MIC and notice.action == OPEN_SETTINGS
    notice.on_action()
    assert ctl.opened == [host.MIC_SETTINGS_URL]


def test_meetings_need_the_local_speech_engine(ctl, monkeypatch):
    monkeypatch.setattr(parakeet.ParakeetTranscriber, "can_run", classmethod(lambda cls: False))
    assert ctl.meeting_models() is None
    assert ctl.meeting_start() is False and texts(ctl) == [MEETING_NO_ENGINE]


def test_the_models_are_the_speech_model_for_the_language_and_the_two_speaker_models(ctl):
    assert ctl.meeting_models() == [models.PARAKEET_V2, models.SPEAKER_SEGMENTATION, models.SPEAKER_EMBEDDING]
    ctl.cfg["dictation"]["language"] = "sv"
    assert ctl.meeting_models()[0] is models.PARAKEET_V3


class FakeDownload:
    def __init__(self, model, here):
        self.model, self.here = model, here
        self.started = 0
        self.total_bytes, self.done_bytes, self.error = 100, 0, ""

    def start(self, on_done=None):
        self.started += 1
        self.here.add(self.model.name)  # lands at once

    def active(self):
        return False


def test_missing_models_download_and_then_offer_to_start_never_starting_by_themselves(ctl, monkeypatch):
    seen_before()
    here: set[str] = {models.PARAKEET_V2.name}
    downloads: dict[str, FakeDownload] = {}
    monkeypatch.setattr(models.ModelSet, "present", lambda self: self.name in here)
    monkeypatch.setattr(models.ModelSet, "download",
                        lambda self: downloads.setdefault(self.name, FakeDownload(self, here)))
    assert ctl.meeting_start() is False
    assert set(downloads) == {models.SPEAKER_SEGMENTATION.name, models.SPEAKER_EMBEDDING.name}
    assert all(d.started == 1 for d in downloads.values())
    assert texts(ctl)[0].startswith("Getting the meeting models ready")
    deadline = threading.Event()
    for _ in range(200):
        if MEETING_MODELS_READY in texts(ctl):
            break
        deadline.wait(0.01)
    ready = next(t for t in ctl.toasts if t.text == MEETING_MODELS_READY)
    assert ready.action == START_MEETING and ctl.meeting.state == "idle"
    ready.on_action()
    assert ctl.meeting.state == "recording"


# -- starting, stopping, one at a time ----------------------------------------------------------


def test_toggle_starts_then_stops_and_the_transcript_is_made(ctl):
    seen_before()
    ctl.meeting_toggle()
    settle(ctl)
    assert ctl.meeting.state == "recording"
    ctl.meeting_toggle()
    settle(ctl)
    assert ctl.meeting.state == "done" and ctl.captures[0].stopped == 1
    assert ctl.meeting_status.meeting_id


def test_a_new_meeting_waits_for_the_transcript_in_hand(ctl):
    seen_before()
    gate = threading.Event()
    ctl.meeting.processor = lambda folder, progress, cancel: (gate.wait(2), [])[1]
    ctl.meeting_start()
    ctl.meeting_stop()
    assert ctl.meeting.state == "processing"
    assert ctl.meeting_start() is False and texts(ctl)[-1] == MEETING_BUSY
    ctl.meeting_toggle()
    assert texts(ctl)[-1] == MEETING_BUSY
    gate.set()
    settle(ctl)


def test_cancel_drops_the_recording(ctl):
    seen_before()
    ctl.meeting_start()
    settle(ctl)
    assert ctl.meeting_cancel() is True
    settle(ctl)
    assert ctl.meeting.state == "idle" and ctl.meeting.store.meetings() == []


def test_dictation_and_reading_go_on_during_a_meeting(ctl):
    seen_before()
    ctl.reader.status = Status(state="playing")
    ctl.meeting_start()
    settle(ctl)
    assert ctl.reader.calls == []  # a meeting never pauses a reading
    assert ctl.speak_text("Hello.") is True
    assert ctl.dictation_start() is True and ctl.dictation.state == "recording"
    assert ctl.meeting.state == "recording"
    ctl.dictation_cancel(quiet=True)


# -- what it says while recording ---------------------------------------------------------------


def test_a_lost_computer_sound_is_said_once_with_open_settings(ctl, monkeypatch):
    seen_before()
    monkeypatch.setattr(host, "SYSAUDIO_SETTINGS_URL", "x-apple.systempreferences:audio-capture")
    ctl.meeting_start()
    settle(ctl)
    ctl.toasts.clear()
    ctl.captures[0].on_lost(OTHERS)
    ctl.meeting._emit()  # another status tick, same message
    [notice] = ctl.toasts
    assert notice.text == meeting_session.SOUND_LOST and notice.action == OPEN_SETTINGS
    notice.on_action()
    assert ctl.opened == ["x-apple.systempreferences:audio-capture"]
    assert ctl.meeting.state == "recording"


def test_a_lost_computer_sound_has_no_settings_where_there_are_none(ctl, monkeypatch):
    seen_before()
    monkeypatch.setattr(host, "SYSAUDIO_SETTINGS_URL", None)
    ctl.meeting_start()
    settle(ctl)
    ctl.toasts.clear()
    ctl.captures[0].on_lost(OTHERS)
    [notice] = ctl.toasts
    assert notice.action == "" and notice.on_action is None


def test_why_a_recording_stopped_by_itself_is_said_once(ctl):
    seen_before()
    ctl.meeting_start()
    settle(ctl)
    ctl.toasts.clear()
    ctl.captures[0].on_silence()
    settle(ctl)
    assert texts(ctl) == [meeting_session.SILENT]


def test_a_lost_microphone_stops_the_meeting(ctl):
    seen_before()
    ctl.meeting_start()
    settle(ctl)
    ctl.captures[0].on_lost(ME)
    settle(ctl)
    assert ctl.meeting.state == "done" and meeting_session.MIC_LOST in texts(ctl)


# -- what it records with -----------------------------------------------------------------------


class FakeInput:
    def __init__(self, kind):
        self.kind = kind


def fake_platform(monkeypatch, available: bool):
    mic = types.SimpleNamespace(EngineInput=lambda: FakeInput("mic"))
    sysaudio = types.SimpleNamespace(AVAILABLE=available, EngineInput=lambda: FakeInput("sound"))
    monkeypatch.setattr(host, "mic", mic, raising=False)
    monkeypatch.setattr(host, "sysaudio", sysaudio, raising=False)


@pytest.mark.parametrize("available", [True, False])
def test_the_capture_takes_the_computer_sound_only_where_it_can_be_recorded(ctl, monkeypatch, tmp_path, available):
    fake_platform(monkeypatch, available)
    cap = ctl._meeting_capture(tmp_path / "m")
    assert cap._tracks[ME].source.kind == "mic"
    assert (OTHERS in cap._tracks) is available
    if available:
        assert cap._tracks[OTHERS].source.kind == "sound"


def test_the_limits_come_from_the_config(ctl, monkeypatch, tmp_path):
    fake_platform(monkeypatch, False)
    cap = ctl._meeting_capture(tmp_path / "m")
    assert (cap.silence_seconds, cap.max_seconds) == (600.0, 3 * 3600.0)
    ctl.cfg["meeting"] = {"silence_minutes": 0, "max_hours": 1.5}
    cap = ctl._meeting_capture(tmp_path / "m")
    assert cap.silence_seconds == float("inf") and cap.max_seconds == 5400.0
    ctl.cfg["meeting"] = {"silence_minutes": "soon", "max_hours": -1}
    cap = ctl._meeting_capture(tmp_path / "m")
    assert (cap.silence_seconds, cap.max_seconds) == (600.0, 3 * 3600.0)


def test_keep_audio_follows_the_config(ctl):
    assert ctl._keep_meeting_audio() is False
    ctl.cfg["meeting"]["keep_audio"] = True
    assert ctl._keep_meeting_audio() is True


def test_the_transcript_uses_the_speech_model_for_the_language(ctl, monkeypatch, tmp_path):
    from lyssna.meeting import process

    seen = []
    monkeypatch.setattr(process, "process", lambda folder, model=None, progress=None, cancel=None: seen.append(model) or [])
    ctl.cfg["dictation"]["language"] = "es"
    ctl._meeting_processor(tmp_path, lambda f: None, lambda: False)
    assert seen == [models.PARAKEET_V3]


def test_the_computer_sound_permission_is_asked_through_host(ctl, monkeypatch):
    asked = []
    sysaudio = types.SimpleNamespace(status=lambda: "denied", request=asked.append)
    monkeypatch.setattr(host, "sysaudio", sysaudio, raising=False)
    assert ctl.computer_sound_status() == "denied"
    ctl.request_computer_sound()
    assert len(asked) == 1
    sysaudio.status = lambda: (_ for _ in ()).throw(OSError("no"))
    assert ctl.computer_sound_status() == "unavailable"
    monkeypatch.setattr(host, "sysaudio", None, raising=False)
    assert ctl.computer_sound_status() == "unavailable"


# -- launch, quit, the socket -------------------------------------------------------------------


def test_unfinished_meetings_are_picked_up_at_launch_off_the_main_thread(ctl, monkeypatch):
    done = threading.Event()
    threads = []
    monkeypatch.setattr(ctl.meeting, "resume_unfinished",
                        lambda: (threads.append(threading.current_thread()), done.set(), 0)[2])
    ctl.resume_meetings()
    assert done.wait(2) and threads[0] is not threading.main_thread()


def test_quitting_closes_a_recording_and_keeps_it(ctl):
    seen_before()
    ctl.meeting_start()
    settle(ctl)
    ctl.shutdown()
    assert ctl.captures[0].stopped == 1
    [meeting] = ctl.meeting.store.unfinished()
    assert meeting.status == "processing"


def test_the_socket_command(ctl):
    seen_before()
    reply = ctl.dispatch({"cmd": "meeting", "value": "status"})
    assert reply["ok"] and reply["status"]["meeting"]["state"] == "idle"
    assert ctl.dispatch({"cmd": "meeting", "value": "start"})["ok"] is True
    settle(ctl)
    assert ctl.dispatch({"cmd": "meeting", "value": "stop"})["status"]["meeting"]["state"] in ("processing", "done")
    assert ctl.dispatch({"cmd": "meeting", "value": "stop"})["ok"] is False
    assert ctl.dispatch({"cmd": "meeting", "value": "dance"})["ok"] is False


# -- calls --------------------------------------------------------------------------------------


class FakeCalls:
    """host.calls with a Watcher that records start and stop and never polls."""

    AVAILABLE = True

    def __init__(self):
        self.watchers = []

    def Watcher(self, on_change, interval=2.0, every_poll=False, backend=None):  # named as the module's class
        w = types.SimpleNamespace(on_change=on_change, every_poll=every_poll, started=0, stopped=0)
        w.start = lambda: setattr(w, "started", w.started + 1)
        w.stop = lambda: setattr(w, "stopped", w.stopped + 1)
        self.watchers.append(w)
        return w


ZOOM_CALLER = types.SimpleNamespace(bundle_id="us.zoom.xos", app_bundle_id="")
CHROME_CALLER = types.SimpleNamespace(bundle_id="com.google.Chrome.helper", app_bundle_id="com.google.Chrome")
WISPR_CALLER = types.SimpleNamespace(bundle_id="com.electron.wispr-flow.helper", app_bundle_id="com.electron.wispr-flow")


@pytest.fixture
def fake_calls(monkeypatch):
    calls = FakeCalls()
    monkeypatch.setattr(host, "calls", calls, raising=False)
    return calls


def poll(c, start, stop, callers, step=2.0):
    """What the watcher does: the callers every `step` seconds, from `start` to `stop`."""
    t = start
    while t <= stop + 1e-9:
        c._calls_polled(callers, now=t)
        t += step


def offers(c):
    return [t for t in c.toasts if t.key == CALL_KEY and t.action == RECORD]


def test_the_call_watch_starts_at_launch_and_stops_at_quit(ctl, fake_calls):
    ctl.start_call_watch()
    ctl.start_call_watch()  # once
    [w] = fake_calls.watchers
    assert w.started == 1 and w.every_poll and w.on_change == ctl._calls_polled
    ctl.shutdown()
    assert w.stopped == 1


def test_no_call_watch_where_the_computer_cannot_tell(ctl, fake_calls):
    fake_calls.AVAILABLE = False
    ctl.start_call_watch()
    assert fake_calls.watchers == [] and not ctl.calls_available()


def test_the_option_off_means_no_watch_and_turning_it_on_starts_one(ctl, fake_calls):
    ctl.set_detect_calls(False)
    ctl.start_call_watch()
    assert fake_calls.watchers == []
    assert config.load()["meeting"]["detect_calls"] is False
    ctl.set_detect_calls(True)
    [w] = fake_calls.watchers
    assert w.started == 1 and config.load()["meeting"]["detect_calls"] is True
    ctl.set_detect_calls(False)
    assert w.stopped == 1


def test_the_option_is_read_from_the_config(ctl):
    assert ctl.detect_calls_enabled is True
    config.update(**{"meeting.detect_calls": False})
    assert Controller().detect_calls_enabled is False


def test_a_call_gets_one_offer_whose_record_starts_a_meeting(ctl):
    seen_before()
    poll(ctl, 0.0, 4.0, [ZOOM_CALLER])
    assert offers(ctl) == []
    poll(ctl, 6.0, 120.0, [ZOOM_CALLER])
    [offer] = offers(ctl)
    assert offer.text == "Call in Zoom. Record it?" and offer.seconds == CALL_OFFER_SECONDS
    assert offer.on_action == ctl.meeting_start  # the normal path: consent, permissions, models
    offer.on_action()
    settle(ctl)
    assert ctl.meeting.state == "recording" and MEETING_TOLD in texts(ctl)


def test_a_browser_call_is_named_by_the_browser(ctl):
    poll(ctl, 0.0, 6.0, [CHROME_CALLER])
    assert [t.text for t in offers(ctl)] == ["Call in Chrome. Record it?"]


def test_record_goes_through_the_first_use_steps(ctl):
    asked = []
    ctl.on_meeting_consent = asked.append
    poll(ctl, 0.0, 6.0, [ZOOM_CALLER])
    offers(ctl)[0].on_action()
    assert len(asked) == 1 and ctl.meeting.state == "idle"  # the reminder shows first


def test_unknown_apps_never_get_an_offer(ctl):
    poll(ctl, 0.0, 300.0, [WISPR_CALLER])
    assert offers(ctl) == []


def test_no_offer_while_the_option_is_off(ctl):
    ctl.set_detect_calls(False)
    poll(ctl, 0.0, 60.0, [ZOOM_CALLER])
    assert offers(ctl) == []


def test_no_offer_while_dictating_and_one_after(ctl, monkeypatch):
    monkeypatch.setattr(ctl, "dictating", lambda: True)
    poll(ctl, 0.0, 20.0, [ZOOM_CALLER])
    assert offers(ctl) == []
    monkeypatch.setattr(ctl, "dictating", lambda: False)
    poll(ctl, 22.0, 30.0, [ZOOM_CALLER])
    assert len(offers(ctl)) == 1


def test_no_offer_while_a_meeting_records(ctl):
    seen_before()
    ctl.meeting_start()
    settle(ctl)
    poll(ctl, 0.0, 60.0, [ZOOM_CALLER])
    assert offers(ctl) == []


def test_no_offer_while_a_transcript_is_written(ctl, monkeypatch):
    monkeypatch.setattr(type(ctl.meeting), "status", property(lambda self: meeting_session.MeetingStatus(state="processing")))
    poll(ctl, 0.0, 60.0, [ZOOM_CALLER])
    assert offers(ctl) == []


def test_a_meeting_recorded_during_a_call_stops_when_the_call_ends(ctl):
    seen_before()
    poll(ctl, 0.0, 6.0, [ZOOM_CALLER])
    offers(ctl)[0].on_action()
    settle(ctl)
    poll(ctl, 8.0, 100.0, [ZOOM_CALLER])
    assert ctl.meeting.state == "recording"
    poll(ctl, 102.0, 118.0, [])  # the call app let go less than 20 s ago
    assert ctl.meeting.state == "recording"
    poll(ctl, 120.0, 120.0, [])
    assert ctl.meeting.state in ("processing", "done")
    assert texts(ctl)[-1] == CALL_ENDED and ctl.toasts[-1].key == CALL_KEY


def test_a_call_that_starts_during_a_meeting_stops_it_when_it_ends(ctl):
    seen_before()
    ctl.meeting_start()
    settle(ctl)
    poll(ctl, 0.0, 30.0, [])
    poll(ctl, 32.0, 60.0, [ZOOM_CALLER])
    poll(ctl, 62.0, 80.0, [])
    assert ctl.meeting.state in ("processing", "done") and texts(ctl)[-1] == CALL_ENDED


def test_a_meeting_with_no_call_in_sight_is_never_stopped(ctl):
    seen_before()
    ctl.meeting_start()
    settle(ctl)
    poll(ctl, 0.0, 600.0, [])
    poll(ctl, 602.0, 700.0, [WISPR_CALLER])
    assert ctl.meeting.state == "recording" and CALL_ENDED not in texts(ctl)


def test_a_meeting_started_after_a_call_ended_is_not_stopped_by_the_next_quiet(ctl):
    seen_before()
    poll(ctl, 0.0, 30.0, [ZOOM_CALLER])
    poll(ctl, 32.0, 60.0, [])  # that call is over
    ctl.meeting_start()
    settle(ctl)
    poll(ctl, 62.0, 200.0, [])
    assert ctl.meeting.state == "recording"


def test_a_meeting_stopped_by_hand_is_left_alone_when_the_call_ends(ctl):
    seen_before()
    poll(ctl, 0.0, 6.0, [ZOOM_CALLER])
    offers(ctl)[0].on_action()
    settle(ctl)
    poll(ctl, 8.0, 20.0, [ZOOM_CALLER])
    ctl.meeting_stop()
    poll(ctl, 22.0, 60.0, [])
    assert CALL_ENDED not in texts(ctl)
