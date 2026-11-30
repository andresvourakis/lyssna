"""The native window behaviour behind host.window: the floating panel hands every native setting to
the platform twin (at creation, on show, on every order-front, after every Qt window flag change),
the twins find the native window from the QWindow even after Qt has rebuilt it, the twins keep the
same names, the Windows twin sets the same extended styles as before, the Mac twin carries
on when the undocumented call is missing, and a panel the window server dropped is rebuilt
(after an order-front and after a wake).

The last section runs only on a Mac with a window server: it starts a fresh Python with Qt's
Cocoa platform (the other tests share an offscreen QApplication, which cannot switch platform),
shows a real FloatingPanel for a moment and reads the NSWindow behind it, also after Qt has
destroyed and re-created the native window."""

import json
import logging
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, Qt

from lyssna import host
from lyssna.mac import window as mac_window
from lyssna.win import window as win_window

REPO = Path(__file__).resolve().parent.parent


def pump(seconds: float = 0.0, until=None) -> None:
    end = time.monotonic() + (seconds if until is None else 2.0)
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if until is not None and until():
            return
        time.sleep(0.005)


class FakeTwin:
    """Stands in for host.window and records what the interface asks of it."""

    POINTS_ARE_PHYSICAL = False

    def __init__(self, on_screen=None):
        self.calls: list[tuple] = []
        self.on_screen = on_screen

    def make_floating(self, widget):
        handle = widget.windowHandle()
        through = bool(handle is not None and handle.flags() & Qt.WindowType.WindowTransparentForInput)
        self.calls.append(("make_floating", widget, through))

    def set_click_through(self, widget, on):
        self.calls.append(("set_click_through", widget, on))

    def set_capture_hidden(self, widget, on):
        self.calls.append(("set_capture_hidden", widget, on))

    def bring_to_top(self, widget):
        self.calls.append(("bring_to_top", widget))

    def is_on_screen(self, widget):
        """`on_screen` is the answer, or a list of answers in turn (the last one kept)."""
        self.calls.append(("is_on_screen", widget))
        if isinstance(self.on_screen, list):
            return self.on_screen.pop(0) if len(self.on_screen) > 1 else self.on_screen[0]
        return self.on_screen

    def watch_wake(self, callback):
        self.calls.append(("watch_wake", callback))

    def prepare_app(self):
        self.calls.append(("prepare_app",))

    def hide_dock_icon(self):
        self.calls.append(("hide_dock_icon",))

    def activate_app(self):
        self.calls.append(("activate_app",))

    def set_dark_title_bar(self, widget, dark):
        self.calls.append(("set_dark_title_bar", widget, dark))
        return False

    def left_button_down(self):
        self.calls.append(("left_button_down",))
        return False

    def names(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def twin(monkeypatch):
    fake = FakeTwin()
    monkeypatch.setattr(host, "window", fake)
    return fake


def _panel():
    from lyssna.ui.panel import FloatingPanel

    return type("NativeTestPanel", (FloatingPanel,), {"width": 120.0, "height": 40.0})()


# -- the panel goes through the twin ---------------------------------------------------------


def test_the_panel_applies_the_native_settings_at_creation(qapp, twin):
    fp = _panel()
    assert ("make_floating", fp.panel, False) in twin.calls
    assert ("set_click_through", fp.panel, False) in twin.calls


def test_every_flag_change_is_followed_by_the_native_settings(qapp, twin):
    fp = _panel()
    fp.panel.winId()
    twin.calls.clear()
    fp.set_click_through(True)
    # make_floating ran after Qt's flag had changed, so it saw click-through already on.
    assert twin.calls[0] == ("make_floating", fp.panel, True)
    assert ("set_click_through", fp.panel, True) in twin.calls
    twin.calls.clear()
    fp.set_click_through(False)
    assert twin.calls[0] == ("make_floating", fp.panel, False)
    assert ("set_click_through", fp.panel, False) in twin.calls


def test_the_panel_changes_window_flags_in_one_place():
    """Only _set_window_flag may call setFlag/setWindowFlags, so the re-apply cannot be forgotten."""
    import ast

    from lyssna.ui import panel

    tree = ast.parse(Path(panel.__file__).read_text(encoding="utf-8"))
    callers = set()
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Attribute) and node.attr in ("setFlag", "setFlags", "setWindowFlags", "setWindowFlag"):
                    callers.add(fn.name)
    assert callers == {"_set_window_flag"}


def test_order_front_brings_to_top_through_the_twin(qapp, twin):
    fp = _panel()
    twin.calls.clear()
    fp.order_front()
    assert ("bring_to_top", fp.panel) in twin.calls
    fp.hide()


def test_order_front_applies_the_native_settings_every_time(qapp, twin):
    """A native window Qt rebuilt without telling the panel is put right at the next order-front."""
    fp = _panel()
    for _ in range(3):
        twin.calls.clear()
        fp.order_front()
        assert ("make_floating", fp.panel, False) in twin.calls
        assert twin.names().index("make_floating") < twin.names().index("bring_to_top")
    fp.hide()


def test_a_window_missing_from_the_screen_is_logged(qapp, monkeypatch, caplog):
    from lyssna.ui import panel

    monkeypatch.setattr(panel, "VERIFY_SECS", 0.0)
    for answer, logged in ((False, True), (True, False), (None, False)):
        fake = FakeTwin(on_screen=answer)
        monkeypatch.setattr(host, "window", fake)
        fp = _panel()
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="lyssna.ui.panel"):
            fp.order_front()
            pump(until=lambda f=fake: "is_on_screen" in f.names())
            pump(0.02)
        assert "is_on_screen" in fake.names()
        assert any("not on screen" in r.message for r in caplog.records) is logged, answer
        fp.hide()


# -- leaving the panels out of screen sharing ------------------------------------------------


@pytest.fixture
def capture(qapp, monkeypatch):
    """The panel module with its capture setting off at the start and back off at the end."""
    from lyssna.ui import panel

    monkeypatch.setattr(panel, "_capture_hidden", False)
    yield panel
    panel._capture_hidden = False


def test_hiding_from_capture_reaches_every_panel_and_the_ones_made_later(capture, twin):
    a, b = _panel(), _panel()
    assert "set_capture_hidden" not in twin.names()  # nothing asked while it is off
    capture.hide_from_capture(True)
    assert ("set_capture_hidden", a.panel, True) in twin.calls and ("set_capture_hidden", b.panel, True) in twin.calls
    assert capture.capture_hidden()
    c = _panel()
    assert ("set_capture_hidden", c.panel, True) in twin.calls  # made during a meeting
    twin.calls.clear()
    a.order_front()
    assert ("set_capture_hidden", a.panel, True) in twin.calls  # with every re-apply of the native settings
    a.hide()
    twin.calls.clear()
    capture.hide_from_capture(False)
    assert {(c[1], c[2]) for c in twin.calls if c[0] == "set_capture_hidden"} >= {(a.panel, False), (b.panel, False),
                                                                                (c.panel, False)}
    twin.calls.clear()
    b.order_front()
    assert "set_capture_hidden" not in twin.names()
    b.hide()


def test_a_rebuilt_window_is_left_out_of_capture_again(capture, checks, monkeypatch):
    fake = FakeTwin(on_screen=True)
    monkeypatch.setattr(host, "window", fake)
    fp = _panel()
    fp.show_at(400, 400)
    capture.hide_from_capture(True)
    fake.calls.clear()
    fp._rebuild_window()
    try:
        names = fake.names()
        assert ("set_capture_hidden", fp.panel, True) in fake.calls
        assert names.index("set_capture_hidden") < len(names) - 1 and names[-1] == "bring_to_top"
    finally:
        fp.hide()


def test_the_mac_twin_sets_the_sharing_type(monkeypatch):
    win = FakeNSWindow()
    monkeypatch.setattr(mac_window, "_native_window", lambda widget: win)
    mac_window.set_capture_hidden(FakeWidget(), True)
    assert win.state["sharingType"] == mac_window.SHARING_NONE == 0
    mac_window.set_capture_hidden(FakeWidget(), False)
    assert win.state["sharingType"] == mac_window.SHARING_READ_ONLY == 1
    monkeypatch.setattr(mac_window, "_native_window", lambda widget: None)
    mac_window.set_capture_hidden(FakeWidget(), True)  # no Cocoa window: nothing to do


def test_the_windows_twin_sets_the_display_affinity(monkeypatch, caplog):
    u = FakeUser32(style=0)
    monkeypatch.setattr(win_window, "_user32", lambda: u)
    win_window.set_capture_hidden(FakeWidget(), True)
    win_window.set_capture_hidden(FakeWidget(), False)
    assert u.affinity == [(4242, 0x11), (4242, 0)]
    assert win_window.WDA_EXCLUDEFROMCAPTURE == 0x11 and win_window.WDA_NONE == 0
    u.refuse = True  # older Windows: refused, said in the log, nothing raised
    with caplog.at_level(logging.WARNING, logger="lyssna.win.window"):
        win_window.set_capture_hidden(FakeWidget(), True)
    assert any("captured" in r.message for r in caplog.records)


# -- rebuilding a window the window server dropped -------------------------------------------


@pytest.fixture
def checks(qapp, monkeypatch):
    """The panel module with its looks at once and a clock the test sets."""
    from types import SimpleNamespace

    from lyssna.ui import panel

    monkeypatch.setattr(panel, "VERIFY_SECS", 0.0)
    clock = [1000.0]
    monkeypatch.setattr(panel, "_clock", lambda: clock[0])
    return SimpleNamespace(panel=panel, clock=clock)


def _spied(fp) -> list:
    """Count the panel's rebuilds, still doing them."""
    rebuilds = []
    real = fp._rebuild_window

    def spy():
        rebuilds.append(1)
        real()
    fp._rebuild_window = spy
    return rebuilds


def test_a_window_missing_from_the_screen_is_rebuilt_once_and_checked_again(checks, monkeypatch, caplog):
    for after, level, text in ((True, logging.INFO, "rebuilt and on screen"),
                               (False, logging.ERROR, "still not on screen after rebuild")):
        fake = FakeTwin(on_screen=[False, after])
        monkeypatch.setattr(host, "window", fake)
        fp = _panel()
        rebuilds = _spied(fp)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="lyssna.ui.panel"):
            fp.order_front()
            pump(until=lambda text=text: any(text in r.message for r in caplog.records))
            pump(0.02)
        assert rebuilds == [1], after
        assert fake.names().count("is_on_screen") == 2  # the check and the one confirming look, no more
        messages = [(r.levelno, r.message) for r in caplog.records]
        assert (logging.WARNING, "NativeTestPanel window not on screen after order-front; rebuilding") in messages
        assert (level, f"NativeTestPanel window {text}") in messages
        assert fp.visible()
        fp.hide()


def test_a_window_on_screen_or_that_cannot_be_asked_about_is_not_rebuilt(checks, monkeypatch, caplog):
    for answer in (True, None):
        fake = FakeTwin(on_screen=answer)
        monkeypatch.setattr(host, "window", fake)
        fp = _panel()
        rebuilds = _spied(fp)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="lyssna.ui.panel"):
            fp.order_front()
            pump(until=lambda f=fake: "is_on_screen" in f.names())
            pump(0.02)
        assert rebuilds == [], answer
        assert not any("rebuil" in r.message for r in caplog.records)
        fp.hide()


def test_the_cooldown_stops_a_second_rebuild_within_two_seconds(checks, monkeypatch, caplog):
    monkeypatch.setattr(host, "window", FakeTwin(on_screen=False))
    fp = _panel()
    rebuilds = _spied(fp)
    fp.panel.show()
    with caplog.at_level(logging.WARNING, logger="lyssna.ui.panel"):
        fp._check_on_screen()
        assert rebuilds == [1]
        checks.clock[0] += 1.9
        fp._check_on_screen()
        assert rebuilds == [1]
        assert any("rebuilt 1.9s ago, not rebuilding again" in r.message for r in caplog.records)
        checks.clock[0] += 0.2
        fp._check_on_screen()
        assert rebuilds == [1, 1]
    fp.hide()


def test_a_hidden_window_or_one_being_dragged_is_not_rebuilt(checks, monkeypatch):
    fake = FakeTwin(on_screen=False)
    monkeypatch.setattr(host, "window", fake)
    fp = _panel()
    rebuilds = _spied(fp)
    fp._check_on_screen()  # never shown
    assert rebuilds == [] and "is_on_screen" not in fake.names()
    fp.order_front()
    fp.hide()  # hidden before the look
    pump(0.05)
    assert rebuilds == []
    fp.panel.show()
    fp._press = ((0.0, 0.0), (0.0, 0.0), None)  # a drag is live: not this time
    fp._check_on_screen()
    assert rebuilds == []
    fp._press = None
    fp._check_on_screen()  # and the next check does it
    assert rebuilds == [1]
    fp.hide()


def test_a_rebuilt_window_keeps_its_frame_alpha_and_click_through(checks, monkeypatch):
    watching = FakeWatchingTwin(on_screen=True)
    monkeypatch.setattr(host, "window", watching)
    fp = _panel()
    fp.show_at(400, 400)
    fp.set_alpha(0.6)
    fp.set_click_through(True)
    frame = fp.frame()
    handle = fp.panel.windowHandle()
    watching.calls.clear()
    fp._rebuild_window()
    try:
        assert fp.visible() and fp.panel.windowHandle() is handle
        assert fp.frame() == frame
        assert fp.alpha() == 0.6 and abs(fp.panel.windowOpacity() - 0.6) < 0.01
        assert fp.click_through() and handle.flags() & Qt.WindowType.WindowTransparentForInput
        assert fp.panel.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert ("make_floating", fp.panel, True) in watching.calls
        assert ("set_click_through", fp.panel, True) in watching.calls
        assert watching.watched(fp.panel)  # the mouse watch went back on the new window
        assert watching.names()[-1] == "bring_to_top"  # on top again, after the settings
    finally:
        fp.set_click_through(False)
        fp.hide()


def test_a_wake_checks_the_shown_panels_only(checks, monkeypatch):
    import weakref

    monkeypatch.setattr(checks.panel, "_wake_watched", False)
    monkeypatch.setattr(checks.panel, "_panels", weakref.WeakSet())
    monkeypatch.setattr(checks.panel, "WAKE_SECS", 0.0)
    fake = FakeTwin(on_screen=True)
    monkeypatch.setattr(host, "window", fake)
    shown, _hidden = _panel(), _panel()  # the second stays hidden and must not be checked
    subscribed = [c for c in fake.calls if c[0] == "watch_wake"]
    assert len(subscribed) == 1  # once, for every panel
    shown.panel.show()
    fake.calls.clear()
    subscribed[0][1]()  # the Mac woke
    pump(until=lambda: "is_on_screen" in fake.names())
    pump(0.02)
    assert [c[1] for c in fake.calls if c[0] == "is_on_screen"] == [shown.panel]
    fake.on_screen = False  # dropped while asleep: the shown panel is rebuilt
    rebuilds = _spied(shown)
    subscribed[0][1]()
    pump(until=lambda: rebuilds)
    assert rebuilds == [1]
    shown.hide()


def test_the_titled_window_asks_the_twin_for_its_title_bar_and_the_front(qapp, twin):
    from lyssna.ui.window import LyssnaWindow

    w = LyssnaWindow("Test")
    w.resize(200, 100)
    w.show_centered()
    assert any(c[0] == "set_dark_title_bar" and c[1] is w for c in twin.calls)
    assert "activate_app" in twin.names()
    w.hide()


def test_coords_converts_only_where_the_twin_says_points_are_physical(qapp, twin, monkeypatch):
    from lyssna.ui import coords

    table = [((0.0, 0.0, 1280.0, 720.0), 1.5)]
    monkeypatch.setattr(coords, "_screen_table", lambda: table)
    assert coords.physical_to_logical(960, 540) == (960.0, 540.0)
    assert coords.physical_rect_to_logical((960, 540, 300, 60)) == (960.0, 540.0, 300.0, 60.0)
    twin.POINTS_ARE_PHYSICAL = True
    assert coords.physical_to_logical(960, 540) == (640.0, 360.0)
    assert coords.logical_to_physical(640, 360) == (960.0, 540.0)
    assert coords.physical_rect_to_logical((960, 540, 300, 60)) == (640.0, 360.0, 200.0, 40.0)


# -- the twins -------------------------------------------------------------------------------


def _public_functions(module) -> set[str]:
    import inspect

    return {n for n, f in vars(module).items() if inspect.isfunction(f) and f.__module__ == module.__name__ and not n.startswith("_")}


def test_the_twins_offer_the_same_functions():
    assert _public_functions(mac_window) == _public_functions(win_window)
    assert {"make_floating", "set_click_through", "bring_to_top", "is_on_screen", "prepare_app", "hide_dock_icon",
            "activate_app", "set_dark_title_bar", "left_button_down", "popups_over", "front_app",
            "watch_mouse_enter", "pop_up_menu", "confirm_sheet", "watch_wake",
            "set_capture_hidden", "forget_mouse_buttons"} == _public_functions(mac_window)
    assert win_window.forget_mouse_buttons(FakeWidget(), force=True) is False  # Qt hears every release there
    assert win_window.watch_wake(lambda: None) is None  # nothing to watch on Windows
    assert win_window.DETECTS_POPUPS is True and mac_window.DETECTS_POPUPS is False
    assert win_window.NATIVE_MENUS is False and mac_window.NATIVE_MENUS is True
    assert win_window.pop_up_menu([("1×", True)], 0, 0, lambda i: None) is False
    assert win_window.confirm_sheet(FakeWidget(), "Delete?", "", "Delete", lambda: None) is False
    assert win_window.WATCHES_MOUSE_ENTER is False and mac_window.WATCHES_MOUSE_ENTER is True
    assert win_window.watch_mouse_enter(FakeWidget(), lambda: None) is False
    assert mac_window.popups_over((0, 0, 100, 100)) == []
    assert mac_window.front_app() is None
    assert host.MODULES["window"] == ("lyssna.mac.window", "lyssna.win.window")


class FakeUser32:
    def __init__(self, style: int):
        self.style = style
        self.set_calls: list[int] = []
        self.pos_calls: list[tuple] = []
        self.affinity: list[tuple] = []
        self.refuse = False

    def GetWindowLongPtrW(self, hwnd, index):
        assert index == win_window.GWL_EXSTYLE
        return self.style

    def SetWindowLongPtrW(self, hwnd, index, value):
        self.set_calls.append(value)
        self.style = value
        return 0

    def SetWindowPos(self, *args):
        self.pos_calls.append(args)
        return 1

    def SetWindowDisplayAffinity(self, hwnd, affinity):
        self.affinity.append((hwnd, affinity))
        return 0 if self.refuse else 1


class FakeWidget:
    """A top-level widget whose QWindow does not exist yet: its own id is the window's."""

    def winId(self):
        return 4242

    def window(self):
        return self

    def windowHandle(self):
        return None


class FakeHandle:
    def __init__(self, win_id):
        self.win_id = win_id

    def winId(self):
        return self.win_id


class RebuiltWidget(FakeWidget):
    """A widget whose QWindow Qt has destroyed and re-created: winId() still answers the old
    native view, the QWindow the new one."""

    def windowHandle(self):
        return FakeHandle(5151)


def test_the_twins_read_the_window_id_from_the_qwindow():
    assert mac_window._view_id(RebuiltWidget()) == 5151
    assert mac_window._view_id(FakeWidget()) == 4242
    assert win_window._hwnd(RebuiltWidget()) == 5151
    assert win_window._hwnd(FakeWidget()) == 4242


def test_the_windows_twin_sets_the_same_extended_styles(monkeypatch):
    w = win_window
    u = FakeUser32(style=0x100)
    monkeypatch.setattr(w, "_user32", lambda: u)
    w.make_floating(FakeWidget())
    assert u.style == 0x100 | w.WS_EX_NOACTIVATE | w.WS_EX_TOOLWINDOW
    flags = w.SWP_NOMOVE | w.SWP_NOSIZE | w.SWP_NOZORDER | w.SWP_NOACTIVATE | w.SWP_FRAMECHANGED
    assert u.pos_calls == [(4242, None, 0, 0, 0, 0, flags)]
    w.make_floating(FakeWidget())  # nothing changes, so no second SetWindowPos
    assert len(u.pos_calls) == 1
    w.set_click_through(FakeWidget(), True)
    assert u.style & w.WS_EX_TRANSPARENT
    w.set_click_through(FakeWidget(), False)
    assert not u.style & w.WS_EX_TRANSPARENT and u.style & w.WS_EX_NOACTIVATE
    u.pos_calls.clear()
    w.bring_to_top(FakeWidget())
    assert u.pos_calls == [(4242, w.HWND_TOPMOST, 0, 0, 0, 0, w.SWP_NOMOVE | w.SWP_NOSIZE | w.SWP_NOACTIVATE | w.SWP_SHOWWINDOW)]
    assert w.is_on_screen(FakeWidget()) is None


class FakeDwm:
    def __init__(self, cloaked: set):
        self.cloaked = cloaked

    def DwmGetWindowAttribute(self, hwnd, attr, ref, size):
        assert attr == win_window.DWMWA_CLOAKED
        ref._obj.value = 1 if hwnd in self.cloaked else 0
        return 0


class FakeEnumUser32:
    """Top-level windows as {hwnd: dict(pid, owner, style, visible, rect=(l, t, r, b))}."""

    def __init__(self, windows: dict):
        self.windows = windows

    def EnumWindows(self, callback, lparam):
        for hwnd in self.windows:
            if not callback(hwnd, lparam):
                break
        return 1

    def IsWindowVisible(self, hwnd):
        return self.windows[hwnd].get("visible", True)

    def GetWindowThreadProcessId(self, hwnd, ref):
        ref._obj.value = self.windows[hwnd]["pid"]
        return 1

    def GetWindow(self, hwnd, cmd):
        assert cmd == win_window.GW_OWNER
        return self.windows[hwnd].get("owner", 0)

    def GetWindowLongPtrW(self, hwnd, index):
        assert index == win_window.GWL_STYLE
        return self.windows[hwnd].get("style", 0)

    def GetWindowRect(self, hwnd, ref):
        r = ref._obj
        r.left, r.top, r.right, r.bottom = self.windows[hwnd]["rect"]
        return 1


EDGE_TOOLBAR = (1502, 826, 1662, 1234)  # measured on a Windows 11 PC, physical pixels


def test_popups_over_finds_only_other_apps_owned_visible_pop_ups(monkeypatch):
    from types import SimpleNamespace

    popup = 0x96000000  # WS_POPUP | WS_VISIBLE ..., as Edge's selection toolbar
    other = 4321
    windows = {
        1: {"pid": other, "owner": 99, "style": popup, "rect": EDGE_TOOLBAR},              # Edge's toolbar
        2: {"pid": os.getpid(), "owner": 99, "style": popup, "rect": EDGE_TOOLBAR},       # one of ours
        3: {"pid": other, "owner": 0, "style": popup, "rect": EDGE_TOOLBAR},              # unowned
        4: {"pid": other, "owner": 99, "style": popup, "rect": EDGE_TOOLBAR, "visible": False},
        5: {"pid": other, "owner": 99, "style": popup, "rect": EDGE_TOOLBAR},              # cloaked
        6: {"pid": other, "owner": 99, "style": 0x00CF0000, "rect": EDGE_TOOLBAR},         # not a pop-up
        7: {"pid": other, "owner": 99, "style": popup, "rect": (0, 0, 100, 100)},          # elsewhere
        8: {"pid": other, "owner": 99, "style": popup, "rect": (1500, 1100, 1500, 1300)},  # empty
    }
    api = SimpleNamespace(user32=FakeEnumUser32(windows), dwmapi=FakeDwm({5}), callback=lambda fn: fn)
    monkeypatch.setattr(win_window, "_popup_api", lambda: api)
    button = (1480, 1151, 1514, 1185)  # the play button's default spot beside the cursor at (1497, 1208)
    assert win_window.popups_over(button) == [EDGE_TOOLBAR]
    assert win_window.popups_over((1300, 1151, 1334, 1185)) == []  # left of the toolbar: nothing


def test_popups_over_never_raises(monkeypatch):
    def boom():
        raise OSError("no user32 here")
    monkeypatch.setattr(win_window, "_popup_api", boom)
    assert win_window.popups_over((0, 0, 10, 10)) == []


class FakeProcessUser32:
    def __init__(self, hwnd: int, pid: int):
        self.hwnd, self.pid = hwnd, pid

    def GetForegroundWindow(self):
        return self.hwnd

    def GetWindowThreadProcessId(self, hwnd, ref):
        assert hwnd == self.hwnd
        ref._obj.value = self.pid
        return 1


class FakeKernel32:
    """One process, `path` its executable; records the handles opened and closed."""

    def __init__(self, path: str | None, opens: bool = True):
        self.path, self.opens = path, opens
        self.opened: list = []
        self.closed: list = []

    def OpenProcess(self, access, inherit, pid):
        assert access == win_window.PROCESS_QUERY_LIMITED_INFORMATION and not inherit
        if not self.opens:
            return 0
        self.opened.append(pid)
        return 77

    def QueryFullProcessImageNameW(self, handle, flags, buf, size_ref):
        assert handle == 77 and flags == 0
        if self.path is None:
            return 0
        buf.value = self.path
        size_ref._obj.value = len(self.path)
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return 1


def _process_twin(monkeypatch, user32, kernel32):
    from types import SimpleNamespace

    monkeypatch.setattr(win_window, "_process_api", lambda: SimpleNamespace(user32=user32, kernel32=kernel32))


def test_front_app_is_the_foreground_windows_executable_name(monkeypatch):
    k = FakeKernel32(r"C:\Program Files (x86)\Microsoft\Edge\Application\MSEdge.exe")
    _process_twin(monkeypatch, FakeProcessUser32(hwnd=5, pid=4321), k)
    assert win_window.front_app() == "msedge.exe"
    assert k.opened == [4321] and k.closed == [77]  # the handle is closed again


def test_front_app_is_none_when_it_cannot_be_found(monkeypatch):
    k = FakeKernel32(r"C:\Windows\notepad.exe")
    _process_twin(monkeypatch, FakeProcessUser32(hwnd=0, pid=4321), k)
    assert win_window.front_app() is None  # no foreground window
    _process_twin(monkeypatch, FakeProcessUser32(hwnd=5, pid=0), k)
    assert win_window.front_app() is None  # no process
    k = FakeKernel32(r"C:\Windows\notepad.exe", opens=False)
    _process_twin(monkeypatch, FakeProcessUser32(hwnd=5, pid=4321), k)
    assert win_window.front_app() is None and k.closed == []  # not allowed to open it
    k = FakeKernel32(None)
    _process_twin(monkeypatch, FakeProcessUser32(hwnd=5, pid=4321), k)
    assert win_window.front_app() is None and k.closed == [77]  # no path, handle still closed


def test_front_app_never_raises(monkeypatch):
    def boom():
        raise OSError("no user32 here")
    monkeypatch.setattr(win_window, "_process_api", boom)
    assert win_window.front_app() is None


class FakeNSWindow:
    """An NSPanel stand-in: answers the selectors in `selectors` and records the setters."""

    def __init__(self, selectors=None, prevents_raises=False):
        self.selectors = set(selectors if selectors is not None else
                             {"setBecomesKeyOnlyIfNeeded:", mac_window.PREVENTS_ACTIVATION})
        self.prevents_raises = prevents_raises
        self.state: dict = {}

    def respondsToSelector_(self, name):
        return name in self.selectors

    def setStyleMask_(self, v):
        self.state["styleMask"] = v

    def setBecomesKeyOnlyIfNeeded_(self, v):
        self.state["becomesKeyOnlyIfNeeded"] = v

    def setLevel_(self, v):
        self.state["level"] = v

    def setCollectionBehavior_(self, v):
        self.state["collectionBehavior"] = v

    def setHidesOnDeactivate_(self, v):
        self.state["hidesOnDeactivate"] = v

    def _setPreventsActivation_(self, v):
        if self.prevents_raises:
            raise AttributeError("gone")
        self.state["preventsActivation"] = v

    def setSharingType_(self, v):
        self.state["sharingType"] = v


PUBLIC = {"styleMask": 0x80, "becomesKeyOnlyIfNeeded": True, "level": 25, "collectionBehavior": 0x111,
          "hidesOnDeactivate": False}


def test_the_mac_twin_applies_the_legacy_panel_settings():
    win = FakeNSWindow()
    mac_window._float_window(win)
    assert win.state == {**PUBLIC, "preventsActivation": True}


def test_the_mac_twin_carries_on_without_the_undocumented_call(monkeypatch, caplog):
    monkeypatch.setattr(mac_window, "_warned_no_prevents_activation", False)
    with caplog.at_level(logging.WARNING, logger="lyssna.mac.window"):
        for _ in range(3):
            win = FakeNSWindow(selectors={"setBecomesKeyOnlyIfNeeded:"})
            mac_window._float_window(win)
            assert win.state == PUBLIC
        broken = FakeNSWindow(prevents_raises=True)
        mac_window._float_window(broken)
        assert {k: broken.state[k] for k in PUBLIC} == PUBLIC
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and mac_window.PREVENTS_ACTIVATION in warnings[0].getMessage()


def test_the_mac_twin_does_nothing_without_cocoa(qapp):
    """The offscreen tests and the preview shots have no NSWindow: nothing is touched, and
    bring_to_top falls back to Qt's raise."""
    from PySide6.QtWidgets import QWidget

    assert qapp.platformName() != "cocoa"
    w = QWidget()
    mac_window.make_floating(w)
    mac_window.set_click_through(w, True)
    mac_window.bring_to_top(w)
    mac_window.activate_app()
    assert mac_window.is_on_screen(w) is None
    assert mac_window.set_dark_title_bar(w, True) is False
    assert mac_window.left_button_down() is False  # Qt's own answer: no button is held in a test
    observers = list(mac_window._wake_observers)
    mac_window.watch_wake(lambda: None)
    assert mac_window._wake_observers == observers  # no observer added off Cocoa


def test_the_mac_twin_keeps_qt_from_bringing_the_app_forward_at_launch(monkeypatch):
    monkeypatch.delenv("QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM", raising=False)
    mac_window.prepare_app()
    assert os.environ["QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM"] == "1"
    monkeypatch.delenv("QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM")
    win_window.prepare_app()  # nothing to do on Windows
    assert "QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM" not in os.environ


def test_the_windows_twin_asks_the_system_for_the_mouse_button(monkeypatch):
    import ctypes
    from types import SimpleNamespace

    state = {"bits": 0x8000}
    user32 = SimpleNamespace(GetAsyncKeyState=lambda vk: state["bits"] if vk == 0x01 else 0)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    assert win_window.left_button_down() is True
    state["bits"] = 0x0001  # pressed since the last call, but not held now
    assert win_window.left_button_down() is False


# -- hearing the cursor arrive while the app is in the background ----------------------------


class FakeView:
    """An NSView stand-in: holds tracking areas; `fail` makes adding one raise."""

    def __init__(self, fail: bool = False):
        self.areas: list = []
        self.fail = fail

    def trackingAreas(self):
        return list(self.areas)

    def addTrackingArea_(self, area):
        if self.fail:
            raise RuntimeError("no tracking here")
        self.areas.append(area)

    def removeTrackingArea_(self, area):
        self.areas.remove(area)


class FakeArea:
    def __init__(self, options, owner):
        self.options, self.owner = options, owner


class FakeOwner:
    """Passes the area's events on exactly as the real NSObject owner does."""

    def __init__(self, watch):
        self.watch = watch

    def mouseEntered_(self, event):
        mac_window._owner_event(self, "entered")

    def mouseExited_(self, event):
        mac_window._owner_event(self, "exited")

    def mouseMoved_(self, event):
        mac_window._owner_event(self, "moved")


@pytest.fixture
def watched(qapp, monkeypatch):
    """The Mac twin with AppKit faked: one FakeView per native window, a cursor the test moves,
    and a shown (offscreen) window 200 x 100 at (300, 300) with a 40 x 40 widget at (20, 20)."""
    from types import SimpleNamespace

    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QWidget

    views: dict = {}
    monkeypatch.setattr(mac_window, "_native_view", lambda w: views.setdefault(int(w.window().winId()), FakeView()))
    monkeypatch.setattr(mac_window, "_make_area", FakeArea)
    monkeypatch.setattr(mac_window, "_make_owner", FakeOwner)
    monkeypatch.setattr(mac_window, "_watches", {})
    cursor = [QPoint(-1000, -1000)]
    monkeypatch.setattr(mac_window, "_cursor_pos", lambda: cursor[0])
    win = QWidget()
    win.setGeometry(300, 300, 200, 100)
    child = QWidget(win)
    child.setGeometry(20, 20, 40, 40)
    win.show()
    s = SimpleNamespace(views=views, win=win, child=child, cursor=cursor, calls=[],
                        view=lambda: views[int(win.winId())],
                        move=lambda x, y: cursor.__setitem__(0, QPoint(x, y)))
    yield s
    for w in mac_window._watches.values():
        w.stop()
    win.hide()
    win.deleteLater()
    QCoreApplication.processEvents()


def test_the_mac_watch_adds_one_area_active_always_and_never_a_second(watched):
    assert mac_window.TRACKING_OPTIONS == 0x01 | 0x02 | 0x80 | 0x200  # entered and exited, moves, active always, the visible rect
    assert mac_window.watch_mouse_enter(watched.child, lambda: None) is True
    view = watched.view()
    assert len(view.areas) == 1 and view.areas[0].options == mac_window.TRACKING_OPTIONS
    assert mac_window.watch_mouse_enter(watched.child, lambda: None) is True  # again, as after every show
    assert len(view.areas) == 1
    assert mac_window.watch_mouse_enter(watched.win, lambda: None) is True  # another widget in the same window
    assert len(view.areas) == 2 and len(mac_window._watches) == 2


def test_the_mac_watch_moves_to_a_rebuilt_view(watched):
    mac_window.watch_mouse_enter(watched.child, lambda: None)
    old = watched.view()
    watched.views.clear()  # Qt made a new native view for the window
    mac_window.watch_mouse_enter(watched.child, lambda: None)
    assert old.areas == [] and len(watched.view().areas) == 1
    assert old is not watched.view()


def test_the_mac_watch_fires_once_per_arrival_on_the_widget(watched):
    calls = []
    mac_window.watch_mouse_enter(watched.child, lambda: calls.append(1))
    owner = watched.view().areas[0].owner
    w = mac_window._watches[id(watched.child)]
    watched.move(305, 305)  # on the window, beside the widget (the shadow margin)
    owner.mouseEntered_(None)
    assert calls == [] and w.timer.isActive()  # the poll runs while the cursor is on the window
    watched.move(340, 340)  # onto the widget
    w.check()
    assert calls == [1]
    w.check()
    watched.move(345, 345)
    w.check()
    assert calls == [1]  # still the same arrival
    watched.move(310, 390)  # off the widget, still on the window
    w.check()
    watched.move(340, 340)
    w.check()
    assert calls == [1, 1]
    watched.move(900, 900)  # off the window
    owner.mouseExited_(None)
    assert not w.timer.isActive() and w.seen is None
    owner.mouseEntered_(None)  # an arrival straight onto the widget fires at once
    assert calls == [1, 1]  # (the cursor is still away)
    watched.move(340, 340)
    owner.mouseEntered_(None)
    assert calls == [1, 1, 1]
    watched.child.hide()
    w.check()
    watched.child.show()
    w.check()
    assert calls == [1, 1, 1]  # shown again under the cursor is no arrival (the squiggle back after its menu)
    watched.move(341, 341)
    w.check()
    assert calls == [1, 1, 1]  # nor is moving on it: the cursor never crossed onto it
    watched.move(310, 390)
    w.check()
    watched.move(340, 340)
    w.check()
    assert calls == [1, 1, 1, 1]  # off it and back on: an arrival


def test_the_mac_watch_notices_an_arrival_with_the_move_that_makes_it(watched):
    """The area's move events check at once, so an arrival does not wait for the next poll."""
    calls = []
    mac_window.watch_mouse_enter(watched.child, lambda: calls.append(1))
    owner = watched.view().areas[0].owner
    w = mac_window._watches[id(watched.child)]
    watched.move(305, 305)  # onto the window's shadow margin
    owner.mouseEntered_(None)
    watched.move(315, 305)
    owner.mouseMoved_(None)
    assert calls == []
    watched.move(325, 330)  # the move that crosses onto the widget
    owner.mouseMoved_(None)
    assert calls == [1]
    watched.move(330, 330)
    owner.mouseMoved_(None)
    assert calls == [1]  # the same arrival
    watched.move(900, 900)
    owner.mouseMoved_(None)  # a last move reported as the cursor leaves: the watch stops
    assert not w.timer.isActive() and w.seen is None


def test_the_mac_watch_never_raises(watched, caplog):
    def boom():
        raise ValueError("callback failed")

    mac_window.watch_mouse_enter(watched.child, boom)
    w = mac_window._watches[id(watched.child)]
    watched.move(340, 340)
    with caplog.at_level(logging.ERROR, logger="lyssna.mac.window"):
        watched.view().areas[0].owner.mouseEntered_(None)  # the error is logged, not raised into AppKit
    assert any(r.levelno == logging.ERROR and "callback failed" in r.getMessage() for r in caplog.records)
    w.stop()
    watched.views[int(watched.win.winId())] = FakeView(fail=True)
    with caplog.at_level(logging.WARNING, logger="lyssna.mac.window"):
        assert mac_window.watch_mouse_enter(watched.win, lambda: None) is False
    assert any("could not watch" in r.getMessage() for r in caplog.records)


def test_the_mac_watch_does_nothing_without_cocoa(qapp, monkeypatch):
    from PySide6.QtWidgets import QWidget

    monkeypatch.setattr(mac_window, "_watches", {})
    assert qapp.platformName() != "cocoa"
    assert mac_window.watch_mouse_enter(QWidget(), lambda: None) is False
    assert mac_window._watches == {}
    assert mac_window.pop_up_menu([("1×", True)], 0, 0, lambda i: None) is False  # the caller draws its own menu
    assert mac_window.pop_up_menu([("Show Original", False, False)], 0, 0, lambda i: None) is False
    assert mac_window.confirm_sheet(QWidget(), "Delete?", "", "Delete", lambda: None) is False  # the caller asks its own way
    assert mac_window.forget_mouse_buttons(QWidget(), force=True) is False


def test_the_mac_menu_has_symbols_on_every_row_or_none():
    """A row's SF Symbol becomes its template image, but only when every row names one this macOS
    has: never a partly iconed menu."""
    pytest.importorskip("AppKit")
    rows = [("Rename", False, True, "pencil"), None, ("Delete", False, True, "trash")]
    images = mac_window._menu_images(rows)
    assert sorted(images) == [0, 2] and all(i.isTemplate() for i in images.values())
    assert mac_window._menu_images([("Rename", False, True, "pencil"), ("Odd", False, True, "no.such.symbol.here")]) == {}
    assert mac_window._menu_images([("Rename", False, True, "pencil"), ("Plain", False, True)]) == {}
    assert mac_window._menu_images([("1×", True)]) == {}  # the player's menu: as before


def test_the_mac_watch_owner_is_a_real_nsobject_with_the_appkit_options():
    """On a Mac: the AppKit numbers written out match AppKit's, and the real owner passes the
    area's events on (no window needed)."""
    AppKit = pytest.importorskip("AppKit")

    assert mac_window.TRACKING_OPTIONS == (AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingMouseMoved
                                           | AppKit.NSTrackingActiveAlways | AppKit.NSTrackingInVisibleRect)
    seen = []
    watch = type("W", (), {"entered": lambda self: seen.append("in"), "exited": lambda self: seen.append("out"),
                           "moved": lambda self: seen.append("move")})()
    owner = mac_window._make_owner(watch)
    owner.mouseEntered_(None)
    owner.mouseMoved_(None)
    owner.mouseExited_(None)
    assert seen == ["in", "move", "out"]
    area = mac_window._make_area(mac_window.TRACKING_OPTIONS, owner)
    assert int(area.options()) == mac_window.TRACKING_OPTIONS and area.owner() == owner


class FakeWatchingTwin(FakeTwin):
    """A twin whose system sends no enter events to an app in the background (the Mac)."""

    WATCHES_MOUSE_ENTER = True

    def watch_mouse_enter(self, widget, callback):
        self.calls.append(("watch_mouse_enter", widget, callback))
        return True

    def watched(self, widget):
        return [c[2] for c in self.calls if c[0] == "watch_mouse_enter" and c[1] is widget]


def test_the_panel_watches_its_window_only_where_the_twin_does(qapp, monkeypatch, twin):
    fp = _panel()
    assert "watch_mouse_enter" not in twin.names()
    assert fp.watch_enter(fp.content, lambda: None) is False  # Qt's enter events do it here
    watching = FakeWatchingTwin()
    monkeypatch.setattr(host, "window", watching)
    fp = _panel()
    assert watching.watched(fp.panel) and watching.watched(fp.panel)[-1] == fp._hover_arrived
    assert fp.watch_enter(fp.content, lambda: None) is True
    watching.calls.clear()
    fp.set_click_through(True)  # Qt may have rebuilt the native window: the watches go back on
    assert watching.watched(fp.panel) and watching.watched(fp.content)
    fp.set_click_through(False)


def test_the_panel_sets_the_glows_from_the_cursor_while_it_is_on_the_window(qapp, monkeypatch):
    from PySide6.QtCore import QPoint

    from lyssna.ui import panel as panel_mod
    from lyssna.ui import widgets
    from lyssna.ui.widgets import HoverView, ScrubBar

    watching = FakeWatchingTwin()
    monkeypatch.setattr(host, "window", watching)
    cursor = [QPoint(-1000, -1000)]
    monkeypatch.setattr(panel_mod, "_cursor_pos", lambda: cursor[0])
    monkeypatch.setattr(widgets, "QCursor", type("C", (), {"pos": staticmethod(lambda: cursor[0])}))
    fp = type("HoverTestPanel", (panel_mod.FloatingPanel,), {"width": 200.0, "height": 60.0})()
    glow = HoverView(fp.content, radius=None)
    glow.setGeometry(10, 10, 30, 30)
    bar = ScrubBar(fp.content)
    bar.setGeometry(60, 20, 100, 16)
    fp.show_at(400, 400)
    try:
        x, y, _, _ = fp.frame()  # the surface's top-left, global
        cursor[0] = QPoint(round(x) + 20, round(y) + 20)
        watching.watched(fp.panel)[-1]()  # the twin heard the cursor arrive on the window
        assert glow.hovering() and not bar.hovering and fp._hover_sync.isActive()
        cursor[0] = QPoint(round(x) + 100, round(y) + 28)
        fp._sync_hovers()
        assert not glow.hovering() and bar.hovering
        cursor[0] = QPoint(10, 10)  # off the window
        fp._sync_hovers()
        assert not glow.hovering() and not bar.hovering and not fp._hover_sync.isActive()
    finally:
        fp.hide()


# -- a real panel on a Mac -------------------------------------------------------------------


def _window_server() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Quartz

        return Quartz.CGSessionCopyCurrentDictionary() is not None
    except Exception:
        return False


REAL_PANEL = textwrap.dedent(
    """
    import json, time
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication(["lyssna-native-window-test"])
    app.setQuitOnLastWindowClosed(False)

    import AppKit
    from lyssna import host
    from lyssna.mac import window as mac_window
    from lyssna.ui.panel import FloatingPanel

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(0.005)

    pump(0.3)  # let the app finish launching first: the accessory policy set before that brings it to the front
    host.window.hide_dock_icon()

    def facts(fp):
        win = mac_window._native_window(fp.panel)
        behaviour = int(win.collectionBehavior())
        return {
            "class": type(win).__name__,
            "is_panel": bool(win.isKindOfClass_(AppKit.NSPanel)),
            "nonactivating": bool(int(win.styleMask()) & AppKit.NSWindowStyleMaskNonactivatingPanel),
            "status_level": int(win.level()) == AppKit.NSStatusWindowLevel,
            "all_spaces": bool(behaviour & AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces),
            "full_screen_auxiliary": bool(behaviour & AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary),
            "stationary": bool(behaviour & AppKit.NSWindowCollectionBehaviorStationary),
            "hides_on_deactivate": bool(win.hidesOnDeactivate()),
            "key_only_if_needed": bool(win.becomesKeyOnlyIfNeeded()),
            "ignores_mouse": bool(win.ignoresMouseEvents()),
        }

    class Panel(FloatingPanel):
        width, height = 120.0, 40.0

    fp = Panel()
    out = {"platform": app.platformName(), "created": facts(fp)}
    try:
        from lyssna.ui import coords

        vx, vy, vw, _vh = coords.visible_frame(coords.primary_screen())
        fp.show_at(vx + vw - 160, vy + 80)
        pump(0.3)
        out["shown"] = facts(fp)
        out["on_screen"] = host.window.is_on_screen(fp.panel)
        fp.set_click_through(True)
        pump(0.05)
        out["click_through_on"] = facts(fp)
        fp.set_click_through(False)
        pump(0.05)
        out["click_through_off"] = facts(fp)
        out["policy_accessory"] = int(AppKit.NSApp.activationPolicy()) == AppKit.NSApplicationActivationPolicyAccessory
    finally:
        fp.hide()
        pump(0.05)
    print("RESULT " + json.dumps(out))
    """
)


@pytest.mark.skipif(not _window_server(), reason="needs a Mac with a window server")
def test_a_real_panel_on_the_mac_has_the_legacy_panel_settings():
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    env["QT_QPA_PLATFORM"] = "cocoa"
    # Run from source Qt would turn the process into a regular app and bring it to the front;
    # this keeps the test from disturbing whatever app the person is using. The test asserts on
    # the window's own settings only, never on which app is in front.
    env["QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM"] = "1"
    result = subprocess.run([sys.executable, "-c", REAL_PANEL], cwd=REPO, env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    line = next(x for x in result.stdout.splitlines() if x.startswith("RESULT "))
    out = json.loads(line[len("RESULT "):])
    assert out["platform"] == "cocoa"
    want = {"is_panel": True, "nonactivating": True, "status_level": True, "all_spaces": True, "full_screen_auxiliary": True,
            "stationary": True, "hides_on_deactivate": False, "key_only_if_needed": True}
    for stage in ("created", "shown", "click_through_on", "click_through_off"):
        assert {k: out[stage][k] for k in want} == want, (stage, out[stage])
    assert out["click_through_on"]["ignores_mouse"] and not out["click_through_off"]["ignores_mouse"]
    assert out["on_screen"] is True
    assert out["policy_accessory"]


REBUILT_PANEL = textwrap.dedent(
    """
    import ctypes, json, time
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication(["lyssna-native-window-test"])
    app.setQuitOnLastWindowClosed(False)

    import objc
    from lyssna import host
    from lyssna.ui.panel import FloatingPanel

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(0.005)

    pump(0.3)
    host.window.hide_dock_icon()

    def facts(fp):
        handle = fp.panel.windowHandle()
        win = objc.objc_object(c_void_p=ctypes.c_void_p(int(handle.winId()))).window()
        return {"behaviour": int(win.collectionBehavior()), "level": int(win.level()), "style": int(win.styleMask()),
                "hides_on_deactivate": bool(win.hidesOnDeactivate())}

    class Panel(FloatingPanel):
        width, height = 120.0, 40.0

    fp = Panel()
    out = {"platform": app.platformName()}
    try:
        from lyssna.ui import coords

        vx, vy, vw, _vh = coords.visible_frame(coords.primary_screen())
        fp.show_at(vx + vw - 160, vy + 80)
        pump(0.3)
        out["shown"] = facts(fp)
        handle = fp.panel.windowHandle()
        handle.destroy()  # what Qt does when the window's screen goes away
        handle.create()
        handle.setVisible(True)
        pump(0.3)
        out["rebuilt"] = facts(fp)
    finally:
        fp.hide()
        pump(0.05)
    print("RESULT " + json.dumps(out))
    """
)


@pytest.mark.skipif(not _window_server(), reason="needs a Mac with a window server")
def test_a_real_panel_keeps_its_settings_when_qt_rebuilds_the_window():
    """The settings go back on the new NSWindow by themselves, without a show or a flag change."""
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    env["QT_QPA_PLATFORM"] = "cocoa"
    env["QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM"] = "1"  # as in the test above
    result = subprocess.run([sys.executable, "-c", REBUILT_PANEL], cwd=REPO, env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    line = next(x for x in result.stdout.splitlines() if x.startswith("RESULT "))
    out = json.loads(line[len("RESULT "):])
    assert out["platform"] == "cocoa"
    want = {"behaviour": 0x111, "level": 25, "style": 0x80, "hides_on_deactivate": False}
    assert out["shown"] == want
    assert out["rebuilt"] == want


PANEL_REBUILDS_ITSELF = textwrap.dedent(
    """
    import json, time
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication(["lyssna-native-window-test"])
    app.setQuitOnLastWindowClosed(False)

    import AppKit
    from lyssna import host
    from lyssna.mac import window as mac_window
    from lyssna.ui import panel

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(0.005)

    pump(0.3)
    host.window.hide_dock_icon()

    def facts(fp):
        win = mac_window._native_window(fp.panel)
        areas = list(mac_window._native_view(fp.panel).trackingAreas())
        watches = [w for w in mac_window._watches.values() if w.widget() is fp.panel]
        return {"number": int(win.windowNumber()), "behaviour": int(win.collectionBehavior()), "level": int(win.level()),
                "style": int(win.styleMask()), "alpha": round(float(win.alphaValue()), 2),
                "ignores_mouse": bool(win.ignoresMouseEvents()), "on_screen": host.window.is_on_screen(fp.panel),
                "watched": bool(watches) and all(w.area in areas for w in watches)}

    class Panel(panel.FloatingPanel):
        width, height = 120.0, 40.0

    fp = Panel()
    out = {"platform": app.platformName()}
    try:
        from lyssna.ui import coords

        vx, vy, vw, _vh = coords.visible_frame(coords.primary_screen())
        fp.show_at(vx + vw - 160, vy + 80)
        fp.set_alpha(0.8)
        pump(0.3)
        out["shown"] = facts(fp)
        fp._rebuild_window()
        pump(0.3)
        out["rebuilt"] = facts(fp)
        fp.set_click_through(True)
        fp._rebuild_window()
        pump(0.3)
        out["rebuilt_click_through"] = facts(fp)
        fp.set_click_through(False)
        woke = []
        panel._check_shown_panels = lambda: woke.append(1)  # what the wake callback runs, a moment later
        center = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        center.postNotificationName_object_(AppKit.NSWorkspaceActiveSpaceDidChangeNotification, None)
        pump(panel.WAKE_SECS + 0.3)
        out["woke"] = len(woke)
        out["observers"] = len(mac_window._wake_observers)
    finally:
        fp.hide()
        pump(0.05)
    print("RESULT " + json.dumps(out))
    """
)


@pytest.mark.skipif(not _window_server(), reason="needs a Mac with a window server")
def test_a_real_panel_rebuilds_itself_as_a_new_window_with_its_settings():
    """The rebuild gives a different NSWindow (as the legacy panel's new NSPanel did), on screen,
    with the floating settings, the alpha, click-through and the mouse watch; the wake hook hears
    the workspace's notifications."""
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    env["QT_QPA_PLATFORM"] = "cocoa"
    env["QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM"] = "1"  # as in the tests above
    result = subprocess.run([sys.executable, "-c", PANEL_REBUILDS_ITSELF], cwd=REPO, env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    line = next(x for x in result.stdout.splitlines() if x.startswith("RESULT "))
    out = json.loads(line[len("RESULT "):])
    assert out["platform"] == "cocoa"
    want = {"behaviour": 0x111, "level": 25, "style": 0x80, "alpha": 0.8, "on_screen": True, "watched": True}
    for stage in ("shown", "rebuilt", "rebuilt_click_through"):
        assert {k: out[stage][k] for k in want} == want, (stage, out[stage])
    assert out["rebuilt"]["number"] != out["shown"]["number"]
    assert out["rebuilt_click_through"]["number"] != out["rebuilt"]["number"]
    assert not out["rebuilt"]["ignores_mouse"] and out["rebuilt_click_through"]["ignores_mouse"]
    assert out["observers"] == 4 and out["woke"] == 1


LOST_RELEASE = textwrap.dedent(
    """
    import json, time
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication, QWidget

    app = QApplication(["lyssna-native-window-test"])
    app.setQuitOnLastWindowClosed(False)
    import AppKit
    from lyssna.mac import window as mac_window

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(0.005)

    class Probe(QWidget):
        def __init__(self):
            super().__init__()
            self.seen = []

        def mousePressEvent(self, ev):
            self.seen.append(["press", ev.button().value, ev.buttons().value])

        def mouseReleaseEvent(self, ev):
            self.seen.append(["release", ev.button().value, ev.buttons().value])

        def contextMenuEvent(self, ev):
            ev.accept()

    w = Probe()
    w.resize(240, 140)
    w.show()
    pump(0.3)
    view = mac_window._native_view(w)
    win = view.window()

    def send(kind, method):
        ev = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
            kind, (60.0, 60.0), 0, AppKit.NSProcessInfo.processInfo().systemUptime(), win.windowNumber(), None, 0, 1, 1.0)
        getattr(view, method)(ev)
        pump(0.05)

    def click():
        w.seen.clear()
        send(AppKit.NSEventTypeLeftMouseDown, "mouseDown_")
        send(AppKit.NSEventTypeLeftMouseUp, "mouseUp_")
        return list(w.seen)

    out = {"platform": app.platformName(), "plain": click()}
    send(AppKit.NSEventTypeRightMouseDown, "rightMouseDown_")  # a native menu's loop takes its release
    out["stuck"] = click()
    out["forgot"] = mac_window.forget_mouse_buttons(w, force=True)
    out["after"] = click()
    w.hide()
    pump(0.05)
    print("RESULT " + json.dumps(out))
    """
)


@pytest.mark.skipif(not _window_server(), reason="needs a Mac with a window server")
def test_a_real_window_forgets_a_right_button_whose_release_was_lost():
    """On Qt's real Mac view: a right press whose release never came (a native menu's loop took
    it) makes every later left click carry the right button too, as the owner's stuck list did;
    forget_mouse_buttons (the view's resetMouseButtons, as Qt calls after its own menus) ends it."""
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    env["QT_QPA_PLATFORM"] = "cocoa"
    env["QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM"] = "1"  # as in the tests above
    result = subprocess.run([sys.executable, "-c", LOST_RELEASE], cwd=REPO, env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    line = next(x for x in result.stdout.splitlines() if x.startswith("RESULT "))
    out = json.loads(line[len("RESULT "):])
    assert out["platform"] == "cocoa"
    left, right = Qt.MouseButton.LeftButton.value, Qt.MouseButton.RightButton.value
    assert out["plain"] == [["press", left, left], ["release", left, 0]]
    assert out["stuck"] == [["press", left, left | right], ["release", left, right]]  # Qt thinks right is still down
    assert out["forgot"] is True
    assert out["after"] == [["press", left, left], ["release", left, 0]]
