"""The app wiring (lyssna/app.py), built for real around a real Controller on the temp
config, but kept off the machine: the keyboard and mouse taps, the selection probes, the control
channel, the single-instance mutex and every deferred call are fakes, and the Qt event loop never
runs (queued calls are pumped by hand). Runs on the offscreen platform."""

import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication

from lyssna import config, host, hotkeys
from lyssna.controller import Controller, Notice
from lyssna.gestures import Point
from lyssna.player import Status
from lyssna.providers import kokoro


def pump(until, seconds: float = 3.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if until():
            return
        time.sleep(0.005)
    assert until(), "the queued call never ran"


class FakeKeyboard:
    def __init__(self, ok: bool):
        self.ok = ok
        self.bound: dict[str, object] = {}
        self.on_any_key = None
        self.push_to_talk = None
        self.started = 0
        self.stopped = 0

    def bind(self, spec, fn):
        hotkeys.parse(spec)  # raises ValueError on a bad spec, like the real taps
        self.bound[spec] = fn

    def start(self):
        self.started += 1
        return self.ok

    def stop(self):
        self.stopped += 1


class FakeMouse:
    def __init__(self, detector, ok: bool):
        self.detector = detector
        self.ok = ok
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1
        return self.ok

    def stop(self):
        self.stopped += 1


class FakeServer:
    fail = False

    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.started = 0
        self.closed = 0

    def start(self):
        if self.fail:
            raise OSError("the pipe exists")
        self.started += 1

    def close(self):
        self.closed += 1


class TakenServer(FakeServer):
    fail = True


class FakeInstance:
    def __init__(self, free: bool = True):
        self.free = free
        self.released = 0

    def acquire(self):
        return self.free

    def release(self):
        self.released += 1


def fake_events(kb_ok: bool = True, mouse_ok: bool = True):
    made = SimpleNamespace(keyboard=None, mouse=None)

    def keyboard():
        made.keyboard = FakeKeyboard(kb_ok)
        return made.keyboard

    def mouse(detector):
        made.mouse = FakeMouse(detector, mouse_ok)
        return made.mouse

    return SimpleNamespace(KeyboardTap=keyboard, MouseTap=mouse, accessibility_trusted=lambda prompt=False: True)


FAKE_CAPTURE = SimpleNamespace(
    ax_selection=lambda: None, clipboard_change_count=lambda: 0, copied_since=lambda count: "",
    wake_accessibility=lambda pid: None, front_app_pid=lambda: None,
)


@pytest.fixture
def make_app(qapp, monkeypatch):
    from lyssna import app as app_mod

    monkeypatch.setattr(kokoro.KokoroProvider, "can_run", classmethod(lambda cls: True))
    monkeypatch.setattr(kokoro.KokoroProvider, "prepare", lambda self, on_error=None: None)  # no download
    warmed = []
    monkeypatch.setattr(Controller, "warm_dictation", lambda self: warmed.append(True))
    config.ensure_dirs()
    config.CONFIG_PATH.write_text(config.TEMPLATE, encoding="utf-8")
    deferred = []
    monkeypatch.setattr(app_mod, "later", lambda delay, fn, *args: deferred.append((delay, fn)))
    made = []

    def make(kb_ok=True, mouse_ok=True, server_cls=FakeServer, template=None):
        if template is not None:
            config.CONFIG_PATH.write_text(template, encoding="utf-8")
        events = fake_events(kb_ok, mouse_ok)
        a = app_mod.LyssnaApp(FakeInstance(), events=events, capture=FAKE_CAPTURE, control_server=server_cls)
        a.deferred, a.warmed = deferred, warmed
        made.append(a)
        return a

    yield make
    for a in made:
        a.shutdown()
        a.tray._unsubscribe()
        for panel in (a.mini_player, a.toast, a.selection_button):
            if panel is not None:
                panel.hide()
        for window in (a.setup_window, a.library_window):
            if window is not None and hasattr(window, "deleteLater"):
                window.hide()
                window.deleteLater()  # not left for interpreter exit, where its theme hook would complain


@pytest.fixture
def lyssna(make_app):
    return make_app()


def test_the_ten_hotkeys_are_bound_to_the_controller(lyssna):
    hk = lyssna.ctl.cfg["hotkeys"]
    ctl = lyssna.ctl
    want = {"speak": lyssna._speak_from_hotkey, "pause": ctl.toggle_pause, "stop": ctl.stop, "next": ctl.next,
            "prev": ctl.prev, "faster": ctl.faster, "slower": ctl.slower, "button": lyssna._toggle_button_from_hotkey,
            "paste_last": ctl.paste_last, "meeting": ctl.meeting_toggle}
    bound = lyssna.keyboard.bound
    assert len(bound) == 10
    for action, fn in want.items():
        assert bound[hk[action]] == fn, action
    assert lyssna.keyboard.on_any_key == lyssna._dismiss_button


def test_a_bad_hotkey_is_logged_and_skipped(make_app, caplog):
    template = config.TEMPLATE.replace('speak  = "ctrl+alt+s"', 'speak  = "ctrl+alt+nosuchkey"')
    assert template != config.TEMPLATE
    a = make_app(template=template)
    assert "bad hotkey for speak" in caplog.text
    assert len(a.keyboard.bound) == 9 and "ctrl+alt+nosuchkey" not in a.keyboard.bound


def test_the_speak_hotkey_dismisses_the_play_button(lyssna, monkeypatch):
    calls = []
    monkeypatch.setattr(lyssna.selection_button, "dismiss", lambda: calls.append("dismiss"))
    monkeypatch.setattr(lyssna.ctl, "speak_selection", lambda: calls.append("speak"))
    lyssna._speak_from_hotkey()
    assert calls == ["dismiss", "speak"]


def test_taps_failing_shows_the_tray_warning(make_app):
    a = make_app(kb_ok=False)
    assert a.taps_ok is False and a.tray.warning is True
    assert a.tray.item_warning.isVisible()
    a.show_setup()
    assert a.setup_window.taps_ok() is False


def test_the_mouse_tap_failing_also_counts(make_app):
    a = make_app(mouse_ok=False)
    assert a.taps_ok is False and a.tray.warning is True


def test_taps_starting_shows_no_warning(lyssna):
    assert lyssna.taps_ok is True and lyssna.tray.warning is False
    assert lyssna.keyboard.started == 1 and lyssna.mouse.started == 1


def test_the_selection_gesture_presents_the_button_on_the_gui_thread(lyssna, monkeypatch):
    shown = []
    monkeypatch.setattr(lyssna.selection_button, "present",
                        lambda x, y, avoid, bounds: shown.append((x, y, avoid, bounds, threading.current_thread())))
    monkeypatch.setattr(lyssna.mini_player, "visible", lambda: True)
    monkeypatch.setattr(lyssna.mini_player, "frame", lambda: (10.0, 20.0, 400.0, 156.0))
    worker = threading.Thread(target=lyssna._on_selection_gesture, args=(Point(500.0, 600.0), (1, 2, 3, 4), "selection"))
    worker.start()
    worker.join()
    pump(lambda: shown)
    assert shown == [(500.0, 600.0, (10.0, 20.0, 400.0, 156.0), (1, 2, 3, 4), threading.main_thread())]


def test_the_button_stays_away_when_it_is_switched_off(lyssna, monkeypatch):
    shown = []
    monkeypatch.setattr(lyssna.selection_button, "present", lambda *args: shown.append(args))
    lyssna.ctl.selection_button_enabled = False
    lyssna._present_button(Point(1.0, 2.0), None, "selection")
    assert shown == []


@pytest.mark.parametrize(("source", "want"), [("clipboard", "clipboard"), ("selection", "selection")])
def test_play_reads_what_the_button_was_offered_for(lyssna, monkeypatch, source, want):
    read = []
    monkeypatch.setattr(lyssna.selection_button, "present", lambda *args: None)
    monkeypatch.setattr(lyssna.ctl, "speak_clipboard", lambda: read.append("clipboard"))
    monkeypatch.setattr(lyssna.ctl, "speak_selection", lambda: read.append("selection"))
    lyssna._present_button(Point(1.0, 2.0), None, source)
    lyssna.selection_button.on_play()
    assert read == [want]


def test_over_our_ui_takes_physical_points(lyssna, monkeypatch):
    from lyssna.ui import coords

    # One screen at 200 percent: physical (230, 230) is logical (115, 115).
    table = [((0.0, 0.0, 1000.0, 800.0), 2.0)]
    monkeypatch.setattr(coords, "physical_to_logical", lambda x, y: coords.map_physical_to_logical(x, y, table))
    button = lyssna.selection_button
    monkeypatch.setattr(button, "visible", lambda: True)
    monkeypatch.setattr(button, "frame", lambda: (100.0, 100.0, 34.0, 34.0))
    assert lyssna._is_over_our_ui(Point(230.0, 230.0))
    assert not lyssna._is_over_our_ui(Point(115.0, 115.0))  # a logical point inside would be a miss in physical pixels


def test_our_own_window_is_read_from_qt_and_any_other_from_capture(lyssna, monkeypatch):
    from lyssna.selection import AXSelection
    from lyssna.ui import own_selection

    assert lyssna.ctl.own_selection == own_selection.selected_text
    ours = AXSelection(True, "From the transcript", ("qt", 1, 0, 19))
    theirs = AXSelection(True, "From another app", ("plain", 0, 16))
    monkeypatch.setattr(lyssna._capture, "ax_selection", lambda: theirs)
    monkeypatch.setattr(own_selection, "probe", lambda: ours)
    assert lyssna._probe_selection() is ours
    monkeypatch.setattr(own_selection, "probe", lambda: None)
    assert lyssna._probe_selection() is theirs


def test_presses_on_the_button_the_player_and_a_toast_never_start_a_selection_check(lyssna, monkeypatch):
    pressed, gestures = [], []
    detector = lyssna.mouse.detector
    assert (detector.on_press, detector.on_select) == (lyssna.selection_watcher.press, lyssna.selection_watcher.gesture)
    monkeypatch.setattr(detector, "on_press", lambda p, click_state=1: pressed.append(p))
    monkeypatch.setattr(detector, "on_select", gestures.append)
    for panel in (lyssna.selection_button, lyssna.mini_player, lyssna.toast):
        monkeypatch.setattr(panel, "contains_screen_point", lambda x, y, physical=True: True)
        detector.mouse_down(Point(5.0, 5.0), click_state=2)
        detector.mouse_dragged(Point(80.0, 5.0))
        detector.mouse_up(Point(80.0, 5.0))
        monkeypatch.setattr(panel, "contains_screen_point", lambda x, y, physical=True: False)
    assert pressed == [] and gestures == []
    detector.mouse_down(Point(5.0, 5.0))  # anywhere else, a window of ours included, counts
    detector.mouse_dragged(Point(80.0, 5.0))
    detector.mouse_up(Point(80.0, 5.0))
    assert len(pressed) == 1 and len(gestures) == 1


def test_controller_status_reaches_the_player(lyssna, monkeypatch):
    playing = Status(state="playing", index=1, total=3, session=1)
    monkeypatch.setattr(Controller, "status", property(lambda self: playing))
    seen = []
    monkeypatch.setattr(lyssna.mini_player, "_update", lambda st: seen.append(st))
    lyssna.ctl._changed(playing)
    pump(lambda: seen)
    assert seen[0].state == "playing" and seen[0].index == 1


def test_a_toast_is_presented_beside_the_player(lyssna, monkeypatch):
    shown = []
    monkeypatch.setattr(lyssna.toast, "present", lambda notice, screen=None, anchor=None: shown.append((notice.text, screen, anchor)))
    monkeypatch.setattr(lyssna.mini_player, "visible", lambda: True)
    anchor = ((6.0, 400.0, 34.0, 118.0), "left")
    monkeypatch.setattr(lyssna.mini_player, "toast_anchor", lambda: anchor)
    lyssna.ctl.toast(Notice("Hello"))
    assert shown == []  # queued, never inline
    pump(lambda: shown)
    assert shown == [("Hello", lyssna.mini_player.panel.screen(), anchor)]


def test_a_toast_goes_where_the_tucked_squiggle_comes_out(lyssna, monkeypatch):
    """Auto-hide has the squiggle off screen: the toast still goes beside its spot, on the screen
    under the mouse (where it comes out), not at the bottom centre."""
    shown = []
    monkeypatch.setattr(lyssna.toast, "present", lambda notice, screen=None, anchor=None: shown.append((screen, anchor)))
    monkeypatch.setattr(lyssna.mini_player, "visible", lambda: False)
    anchor = ((1414.0, 400.0, 26.0, 64.0), "right")
    monkeypatch.setattr(lyssna.mini_player, "toast_anchor", lambda: anchor)
    lyssna.ctl.toast(Notice("Call in Zoom. Record it?"))
    pump(lambda: shown)
    assert shown == [(None, anchor)]


def test_the_control_channel_gets_ui_and_quit(lyssna, monkeypatch):
    assert set(lyssna.ctl.extensions) == {"ui", "quit"}
    assert lyssna.server.started == 1 and lyssna.server.dispatch == lyssna.ctl.dispatch
    reply = lyssna.ctl.dispatch({"cmd": "ui"})
    assert reply["ok"] is True and reply["mini_player"] is None and reply["selection_button"] is None
    meeting = reply["meeting"]  # the computer's sound and the call watch, never recorded unless probed
    assert meeting["sysaudio"] == host.sysaudio.__name__ and "probe" not in meeting
    assert meeting["calls_available"] is False and meeting["callers"] == 0  # conftest: no call watch here
    opened = []
    monkeypatch.setattr(lyssna, "show_setup", lambda: opened.append(True))
    lyssna.ctl.dispatch({"cmd": "ui", "show": "setup"})
    assert opened == [True]
    assert lyssna.ctl.dispatch({"cmd": "quit"})["ok"] is True
    assert (0.2, lyssna.tray.quit) in lyssna.deferred


def test_first_launch_opens_setup_once(lyssna, monkeypatch):
    opened = []
    monkeypatch.setattr(lyssna, "show_setup", lambda *args: opened.append(True))
    welcome = [fn for delay, fn in lyssna.deferred if delay == 1.0]
    assert welcome == [lyssna._welcome_once]
    assert (0.5, lyssna.mini_player.show_idle) in lyssna.deferred
    assert lyssna.tray.whats_new_pending is False  # a first install has no update note
    lyssna._welcome_once()
    assert (config.STATE_DIR / "welcomed").exists()
    lyssna._welcome_once()
    assert opened == [True]


class FakePushToTalk:
    """Stands in for host.pushtotalk and records what attach() was given."""

    def __init__(self, error: str = ""):
        self.error = error
        self.calls = []
        self.made = object()

    def attach(self, keyboard, cfg, on_start, on_stop, on_lock, on_cancel):
        if self.error:
            raise ValueError(self.error)
        self.calls.append((keyboard, cfg, on_start, on_stop, on_lock, on_cancel))
        keyboard.push_to_talk = self.made
        return self.made


def test_the_dictation_keys_attach_through_the_host_with_the_controllers_methods(make_app, monkeypatch):
    fake = FakePushToTalk()
    monkeypatch.setattr(host, "pushtotalk", fake, raising=False)
    a = make_app()
    [(keyboard, cfg, on_start, on_stop, on_lock, on_cancel)] = fake.calls
    assert keyboard is a.keyboard and cfg is a.ctl.cfg
    assert (on_start, on_stop, on_lock) == (a.ctl.dictation_start, a.ctl.dictation_stop, a.ctl.dictation_lock)
    cancelled = []
    monkeypatch.setattr(a.ctl, "dictation_cancel", lambda quiet=False: cancelled.append(quiet))
    on_cancel(True)
    on_cancel(False)
    assert cancelled == [True, False]
    assert a.ctl.push_to_talk is fake.made and a.keyboard.push_to_talk is fake.made


def test_the_real_dictation_keys_attach_to_the_keyboard(lyssna):
    """This computer's own host.pushtotalk, from the template's [dictation] section."""
    assert lyssna.ctl.push_to_talk is not None and lyssna.keyboard.push_to_talk is lyssna.ctl.push_to_talk


def test_a_bad_dictation_key_is_logged_and_toasted_and_the_app_still_starts(make_app, monkeypatch, caplog):
    toasts = []
    monkeypatch.setattr(Controller, "toast", lambda self, notice: toasts.append((notice.text, notice.seconds)))
    key_line = f'hotkey = "{host.DICTATION_KEY_DEFAULT}"'
    template = config.TEMPLATE.replace(key_line, 'hotkey = "nosuchkey"')
    assert template != config.TEMPLATE
    a = make_app(template=template)
    assert "bad dictation key" in caplog.text
    [(text, seconds)] = toasts
    assert "nosuchkey" in text and seconds == 8.0
    assert a.ctl.push_to_talk is None and a.keyboard.push_to_talk is None
    assert a.taps_ok is True and len(a.keyboard.bound) == 10  # everything else runs as usual
    assert (1.0, a._welcome_once) in a.deferred


def test_dictation_status_reaches_the_player(lyssna, monkeypatch):
    seen = []
    monkeypatch.setattr(lyssna.mini_player, "_set_dictation", lambda state: seen.append(state))
    worker = threading.Thread(target=lambda: lyssna.ctl.dictation._set_if(None, state="recording"))
    worker.start()
    worker.join()
    pump(lambda: seen)
    assert seen == ["recording"]


def test_the_player_has_the_dictation_and_history_actions(lyssna, monkeypatch):
    ctl, actions = lyssna.ctl, lyssna.mini_player.actions
    assert actions["dictate_stop"] == ctl.dictation_stop and actions["dictate_cancel"] == ctl.dictation_cancel
    assert actions["dictation_layout"] == ctl.save_dictation_layout and actions["history"] == lyssna.show_history
    started = []
    monkeypatch.setattr(ctl, "dictation_start", lambda hands_free=False: started.append(hands_free))
    actions["dictate"]()
    assert started == [True]  # the player's Dictate starts hands-free
    from lyssna.menu import key_name

    hotkey = ctl.cfg["dictation"].get("hotkey", host.DICTATION_KEY_DEFAULT)
    assert lyssna.mini_player.key_name == key_name(hotkey)


class FakeLibrary:
    """The one window, as the app drives it."""

    def __init__(self, made, **kw):
        self.kw, self.ctl, self.calls = kw, None, []
        made.append(self)

    def show(self, section=None):
        self.calls.append(("show", section))

    def show_meeting(self, meeting_id=""):
        self.calls.append(("meeting", meeting_id))


@pytest.fixture
def library(lyssna, monkeypatch):
    from lyssna.ui import library_window

    made = []
    monkeypatch.setattr(library_window, "LibraryWindow", lambda **kw: FakeLibrary(made, **kw))
    return made


def test_one_window_is_made_once_on_the_shared_stores(lyssna, library):
    from lyssna.meeting import store as meeting_store

    lyssna.tray.item_history.trigger()
    lyssna.mini_player.actions["history"]()
    lyssna.show_meetings()
    assert len(library) == 1 and lyssna.library_window is library[0]
    w = library[0]
    assert w.ctl is lyssna.ctl and w.kw["meetings"] is meeting_store.shared()
    assert w.kw["progress"]("m1") is None  # nothing is being written
    assert w.kw["on_start"] == lyssna.ctl.meeting_start  # the empty section's Start Meeting
    assert w.kw["section"] == lyssna.ctl.history_section()
    assert w.kw["on_section"] == lyssna.ctl.save_history_section


def test_each_entry_point_opens_its_section(lyssna, library, monkeypatch):
    lyssna.tray.item_history.trigger()  # History… in the menu: Dictations
    lyssna.tray.on_meetings()  # Meetings…: Meetings
    lyssna.mini_player.actions["history"]()  # the pill's History: the section used last
    lyssna.show_meetings("m7")  # the toast's Open: that meeting
    assert library[0].calls == [("show", "dictations"), ("show", "meetings"), ("show", None), ("meeting", "m7")]


@pytest.mark.parametrize("state", ["recording", "processing"])
def test_the_pills_history_opens_meetings_while_a_meeting_is_on(lyssna, library, monkeypatch, state):
    monkeypatch.setattr(type(lyssna.ctl), "meeting_status", property(lambda self: _meeting(state, meeting_id="m3")))
    lyssna.mini_player.actions["history"]()
    assert library[0].calls == [("meeting", "m3")]
    monkeypatch.setattr(type(lyssna.ctl), "meeting_status", property(lambda self: _meeting(state, meeting_id="")))
    lyssna.show_history()
    assert library[0].calls[-1] == ("meeting", "")  # the window finds the meeting being recorded


def test_the_section_shown_last_is_remembered(lyssna, monkeypatch):
    from lyssna import config

    written = []
    monkeypatch.setattr(config, "update", lambda **kw: (written.append(kw), lyssna.ctl.cfg)[1])
    assert lyssna.ctl.history_section() == "dictations"
    lyssna.ctl.save_history_section("dictations")
    assert written == []  # no change, no write
    lyssna.ctl.save_history_section("meetings")
    assert written == [{"ui.history_section": "meetings"}]
    lyssna.ctl.cfg["ui"]["history_section"] = "nonsense"
    assert lyssna.ctl.history_section() == "dictations"


def test_the_tray_opens_setup_at_the_dictation_keys(lyssna, monkeypatch):
    opened = []
    monkeypatch.setattr(lyssna, "show_setup", lambda engine=None, dictation=None: opened.append((engine, dictation)))
    lyssna.tray.on_setup_dictation("openai")
    assert opened == [(None, "openai")]


def test_the_menu_and_the_offer_open_setup_on_languages(lyssna, monkeypatch):
    opened = []
    monkeypatch.setattr(lyssna, "show_languages", lambda: opened.append("languages"))
    lyssna.tray.on_languages()
    assert opened == ["languages"]
    lyssna.ctl.open_languages()  # the offer's button: on the GUI thread
    pump(lambda: len(opened) == 2)
    assert opened == ["languages", "languages"]


def test_show_languages_brings_setup_up_on_its_languages_view(lyssna):
    lyssna.show_languages()
    try:
        w = lyssna.setup_window
        assert w.isVisible() and w.languages_open == bool(w.lang_cards)
    finally:
        lyssna.setup_window.hide()


def test_the_microphone_is_warmed_once_at_launch(lyssna):
    assert lyssna.warmed == [True]


def test_the_ui_command_says_whether_dictation_is_ready(lyssna):
    reply = lyssna.ctl.dispatch({"cmd": "ui"})
    assert reply["dictation"]["keys"] is True
    pieces = reply["dictation"]["pieces"]
    assert set(pieces) == {"mic", "insert", "field_probe", "pushtotalk"}
    assert all(name.startswith(("lyssna.mac.", "lyssna.win.")) for name in pieces.values()), pieces
    cleanup = reply["dictation"]["cleanup_model"]
    assert cleanup["route"] == host.LOCAL_CLEANUP and isinstance(cleanup["can_run"], bool), cleanup
    assert cleanup["llama_cpp"].startswith(("imported ", "missing: ", "not used")), cleanup
    assert "shown" not in reply
    assert lyssna.ctl.dispatch({"cmd": "ui", "show": "setup"})["shown"] == "setup"


def test_the_ui_command_checks_the_swedish_code_only_when_asked(lyssna):
    assert "languages" not in lyssna.ctl.dispatch({"cmd": "ui"})
    reply = lyssna.ctl.dispatch({"cmd": "ui", "probe": "languages"})
    assert reply["languages"]["ok"] is True, reply["languages"]


def test_shutdown_cancels_the_timers_still_waiting(lyssna):
    from lyssna.ui import mainthread

    fired = []
    mainthread.later(0.05, lambda: fired.append(True))
    lyssna.shutdown()
    time.sleep(0.15)
    QCoreApplication.processEvents()
    assert fired == []


def test_the_app_has_no_feature_switch_left():
    """Dictation and history ship: the switch that held them back is gone from the package."""
    import re
    from pathlib import Path

    package = Path(__file__).resolve().parent.parent / "lyssna"
    hits = [f"{path.relative_to(package)}:{n}" for path in package.rglob("*.py") if "legacy" not in path.parts
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"\bfeatures\b|FEATURES", line)]
    assert hits == []


def test_the_window_titles_have_no_suffix(qapp, monkeypatch):
    """Qt on Windows writes a title as "<title> - <display name>" unless the title ends with the
    display name; the app's display name is empty, so the titles stay exactly the Mac's."""
    from lyssna import app as app_mod
    from lyssna.ui.library_window import LibraryWindow
    from lyssna.ui.setup_window import SetupWindow
    from lyssna.ui.whats_new_window import WhatsNewWindow

    calls = []
    monkeypatch.setattr(host, "window", SimpleNamespace(prepare_app=lambda: calls.append("prepare_app"),
                                                       hide_dock_icon=lambda: calls.append("hide_dock_icon")), raising=False)
    shown_name = qapp.applicationDisplayName()
    try:
        assert app_mod._qapplication() is qapp
        assert calls == ["prepare_app", "hide_dock_icon"]
        assert qapp.applicationName() == "Lyssna" and qapp.applicationDisplayName() == ""
        windows = [SetupWindow(None), LibraryWindow(), WhatsNewWindow()]
        assert [w.windowTitle() for w in windows] == ["Lyssna Setup", "Lyssna", "What's New in Lyssna"]
        for w in windows:
            assert w.windowTitle().endswith(qapp.applicationDisplayName())  # Qt's own test for adding nothing
            w.deleteLater()
    finally:
        qapp.setApplicationDisplayName(shown_name)
        QCoreApplication.processEvents()


def test_shutdown_stops_everything_once(lyssna, monkeypatch):
    hidden = []
    monkeypatch.setattr(lyssna.tray.tray, "hide", lambda: hidden.append(True))
    stopped = []
    monkeypatch.setattr(lyssna.ctl, "shutdown", lambda: stopped.append(True))
    lyssna.shutdown()
    lyssna.shutdown()
    assert lyssna.keyboard.stopped == 1 and lyssna.mouse.stopped == 1
    assert lyssna.server.closed == 1 and stopped == [True] and hidden == [True]
    assert lyssna.instance.released == 1
    assert not lyssna.tray.timer.isActive()


def test_a_second_launch_asks_the_running_copy_to_show_itself(qapp, monkeypatch):
    from lyssna import app as app_mod

    sent = []
    monkeypatch.setattr(host.ipc, "send", lambda req, timeout=5.0: sent.append(req) or {"ok": True})
    monkeypatch.setattr(host.instance, "SingleInstance", lambda: FakeInstance(free=False))

    def refuse(*args, **kwargs):
        raise AssertionError("built an app although another copy runs")

    monkeypatch.setattr(app_mod, "LyssnaApp", refuse)
    monkeypatch.setattr(app_mod, "_qapplication", refuse)
    app_mod.run()
    assert sent == [app_mod.SHOW_REQUEST]


@pytest.mark.parametrize(("reply", "printed"), [({"ok": True, "shown": "setup"}, False), ({"ok": True}, True), (None, True)])
def test_a_second_launch_says_so_unless_the_running_copy_came_forward(qapp, monkeypatch, capsys, reply, printed):
    from lyssna import app as app_mod

    monkeypatch.setattr(host.ipc, "send", lambda req, timeout=5.0: reply)
    app_mod._ask_running_copy_to_show()
    assert ("Another Lyssna is running" in capsys.readouterr().err) is printed


def test_losing_the_pipe_race_counts_as_a_second_launch(make_app, monkeypatch):
    sent = []
    monkeypatch.setattr(host.ipc, "send", lambda req, timeout=5.0: sent.append(req) or {"ok": True})
    a = make_app(server_cls=TakenServer)
    assert a.lost_race is True and a.server is None
    assert a.keyboard is None and a.mouse is None  # the keys stay with the running copy
    assert a.deferred == []  # no setup, no idle squiggle
    assert a.warmed == [] and a.ctl.push_to_talk is None  # nor the microphone or the dictation keys
    a.run()
    assert sent == [{"cmd": "ui", "show": "setup"}]
    assert a._shut is True


# -- meetings ------------------------------------------------------------------------------------


def _meeting(state, session=1, meeting_id="m1", **kw):
    from lyssna.meeting.session import MeetingStatus

    return MeetingStatus(state=state, session=session, meeting_id=meeting_id, **kw)


def test_meeting_status_reaches_the_pill_and_the_main_thread_once_per_change(lyssna, monkeypatch):
    pill, main = [], []
    monkeypatch.setattr(lyssna.mini_player, "meeting_update", lambda st: pill.append((st.state, st.seconds)))
    monkeypatch.setattr(lyssna, "_meeting_changed", lambda st: main.append((st.state, threading.current_thread())))

    def worker():
        for seconds in (0.1, 0.2, 0.3):  # ticks of one recording
            lyssna._on_meeting(_meeting("recording", seconds=seconds))
        lyssna._on_meeting(_meeting("processing", seconds=0.3))
    t = threading.Thread(target=worker)
    t.start()
    t.join()
    pump(lambda: len(main) == 2)
    assert pill == [("recording", 0.1), ("recording", 0.2), ("recording", 0.3), ("processing", 0.3)]
    assert main == [("recording", threading.main_thread()), ("processing", threading.main_thread())]
    assert lyssna.mini_player.actions["meeting_start"] == lyssna.ctl.meeting_start
    assert lyssna.mini_player.actions["meeting_stop"] == lyssna.ctl.meeting_stop
    assert lyssna.mini_player.meeting_key == hotkeys.pretty(lyssna.ctl.cfg["hotkeys"]["meeting"])


def test_a_finished_transcript_is_a_toast_with_open_once(lyssna, monkeypatch):
    from lyssna.ui.layout.pill import MEETING_FAILED_SECS, MEETING_OPEN, MEETING_READY, MEETING_READY_SECS

    toasts, opened = [], []
    monkeypatch.setattr(Controller, "toast", lambda self, notice: toasts.append(notice))
    monkeypatch.setattr(lyssna, "show_meetings", lambda meeting_id="": opened.append(meeting_id))
    lyssna._meeting_changed(_meeting("done", meeting_id="m7"))
    lyssna._meeting_changed(_meeting("done", meeting_id="m7"))  # the same again: said once
    assert [(n.text, n.action, n.seconds) for n in toasts] == [(MEETING_READY, MEETING_OPEN, MEETING_READY_SECS)]
    toasts[0].on_action()
    assert opened == ["m7"]
    lyssna._meeting_changed(_meeting("done", session=2, meeting_id="m8", message="Nobody was heard in this meeting."))
    lyssna._meeting_changed(_meeting("failed", session=3, meeting_id="m9", message="The transcript could not be made."))
    lyssna._meeting_changed(_meeting("failed", session=4, meeting_id="", message="The meeting could not start."))
    assert [(n.text, n.action) for n in toasts[1:]] == [("Nobody was heard in this meeting.", MEETING_OPEN),
                                                       ("The transcript could not be made.", MEETING_OPEN),
                                                       ("The meeting could not start.", "")]
    assert toasts[2].seconds == MEETING_FAILED_SECS
    for st in ("recording", "processing", "idle"):
        lyssna._meeting_changed(_meeting(st, session=5))
    assert len(toasts) == 4


@pytest.mark.parametrize("option", [True, False])
def test_the_panels_leave_screen_sharing_only_while_a_meeting_records(lyssna, monkeypatch, option):
    from lyssna.ui import panel

    calls = []
    monkeypatch.setattr(panel, "hide_from_capture", lambda on: (calls.append(on), monkeypatch.setattr(panel, "_capture_hidden", on)))
    monkeypatch.setattr(panel, "_capture_hidden", False)
    lyssna.ctl.cfg.setdefault("meeting", {})["hide_from_screen_sharing"] = option
    lyssna.ctl.cfg["meeting"]["hide_indicator"] = True
    lyssna._meeting_changed(_meeting("recording"))
    assert lyssna.mini_player.meeting_auto_hide is True  # read when a meeting starts
    lyssna._meeting_changed(_meeting("recording", seconds=4.0))
    lyssna._meeting_changed(_meeting("processing"))
    lyssna._meeting_changed(_meeting("done"))
    assert calls == ([True, False] if option else [])


def test_hide_while_recording_in_the_menu_reaches_the_pill_at_once(lyssna):
    assert lyssna.tray.on_hide_indicator == lyssna.mini_player.set_meeting_auto_hide
    lyssna.tray._toggle_hide_indicator()
    assert lyssna.mini_player.meeting_auto_hide is True and lyssna.ctl.hide_indicator_enabled is True
    lyssna.tray._toggle_hide_indicator()
    assert lyssna.mini_player.meeting_auto_hide is False
    lyssna.tray._toggle_hide_indicator()
    lyssna._meeting_changed(_meeting("recording"))
    assert lyssna.mini_player.meeting_auto_hide is True  # a meeting starting reads the same switch


def test_the_first_meeting_shows_the_reminder_on_the_main_thread(lyssna, monkeypatch):
    shown = []
    monkeypatch.setattr(lyssna, "show_meeting_consent", lambda start: shown.append(threading.current_thread()))
    threading.Thread(target=lambda: lyssna.ctl.on_meeting_consent(lambda: True)).start()
    pump(lambda: shown)
    assert shown == [threading.main_thread()]


def test_the_reminder_window_starts_the_meeting(lyssna):
    started = []
    lyssna.show_meeting_consent(lambda: started.append(1))
    w = lyssna.consent_window
    assert w.isVisible()
    w.start_button.click()
    assert started == [1] and not w.isVisible()
    w.deleteLater()


def test_a_toast_goes_beside_the_pill_and_its_meeting_form(lyssna, monkeypatch):
    shown = []
    monkeypatch.setattr(lyssna.toast, "present", lambda notice, screen=None, anchor=None: shown.append(anchor))
    monkeypatch.setattr(lyssna.mini_player, "visible", lambda: True)
    anchor = ((1396.0, 400.0, 44.0, 76.0), "right")
    monkeypatch.setattr(lyssna.mini_player, "toast_anchor", lambda: anchor)
    lyssna.ctl.toast(Notice("Hello"))
    pump(lambda: shown)
    assert shown == [anchor]


def test_the_meeting_hotkey_and_the_ui_reply(lyssna):
    assert lyssna.keyboard.bound[lyssna.ctl.cfg["hotkeys"]["meeting"]] == lyssna.ctl.meeting_toggle
    assert lyssna.tray.on_meetings == lyssna.show_meetings
    reply = lyssna.ctl.dispatch({"cmd": "ui"})
    assert "meeting_indicator" not in reply and reply["mini_player"] is None
