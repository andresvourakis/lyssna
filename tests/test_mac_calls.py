"""The Mac's call watch (lyssna/mac/calls.py) without Core Audio: reading the process objects
from a fake table, leaving Lyssna out, finding a helper's app, and the watcher's thread on a
fake backend. Only the last test touches the system (on a Mac): one read of who uses the
microphone, which asks for no permission and opens nothing."""

import os
import platform
import plistlib
import sys
import threading

import pytest

from lyssna.mac import calls
from lyssna.mac.calls import Caller, Watcher


@pytest.fixture(autouse=True)
def available(monkeypatch):
    """Every test runs as if on macOS 14.2 or later, with nothing read about apps yet."""
    monkeypatch.setattr(calls, "AVAILABLE", True)
    monkeypatch.setattr(calls, "_app_ids", {})


def watchers():
    return [t for t in threading.enumerate() if t.name == "lyssna-calls"]


# -- the process objects ------------------------------------------------------------------------


class FakeSystem:
    """libSystem's process calls over a dict of pid -> (name, executable path, responsible pid)."""

    def __init__(self, processes, responsibility=True):
        self.processes = processes
        if responsibility:
            self.responsibility_get_pid_responsible_for_pid = lambda pid: processes.get(pid, ("", "", 0))[2]

    def proc_name(self, pid, buf, size):
        buf.value = self.processes.get(pid, ("", "", 0))[0].encode()
        return len(buf.value)

    def proc_pidpath(self, pid, buf, size):
        path = self.processes.get(pid, ("", "", 0))[1]
        buf.value = path.encode()
        return len(buf.value)


def fake_core_audio(monkeypatch, objects):
    """objects: Core Audio object id -> (pid, bundle id or None, running input)."""
    pid_sel, bid_sel, run_sel = calls._PROCESS_PID, calls._BUNDLE_ID, calls._RUNNING_INPUT

    def get(obj, selector, value, *args, **kwargs):
        pid, _, running = objects[obj]
        if selector == run_sel:
            value.value = int(running)
        elif selector == pid_sel:
            value.value = pid
        else:
            return -1
        return 0

    def get_string(obj, selector):
        assert selector == bid_sel
        bundle = objects[obj][1]
        if bundle is None:
            raise OSError("an empty name")
        return bundle

    monkeypatch.setattr(calls, "_get_ids", lambda obj, selector: list(objects))
    monkeypatch.setattr(calls, "_get", get)
    monkeypatch.setattr(calls, "_get_string", get_string)


def make_app(folder, name, bundle_id):
    app = folder / f"{name}.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": bundle_id}, f)
    return str(app / "Contents" / "MacOS" / name)


def test_only_processes_taking_input_are_listed_and_lyssna_is_left_out(monkeypatch, tmp_path):
    own = os.getpid()
    chrome = make_app(tmp_path, "Google Chrome", "com.google.Chrome")
    fake_core_audio(monkeypatch, {
        10: (500, "com.google.Chrome.helper", True),
        11: (501, "com.spotify.client", False),     # plays, does not record
        12: (own, "io.github.andresvourakis.lyssna", True),
        13: (502, None, True),                      # a command-line tool
        14: (503, "com.example.lyssna-helper", True),  # a helper Lyssna is responsible for
    })
    monkeypatch.setattr(calls, "_libc", FakeSystem({
        500: ("Google Chrome Helper", chrome + " Helper", 400),
        400: ("Google Chrome", chrome, 400),
        502: ("python3", "/usr/bin/python3", 502),
        503: ("helper", "/tmp/helper", own),
    }))
    assert calls.current() == [
        Caller("com.google.Chrome.helper", 500, "Google Chrome Helper", "com.google.Chrome"),
        Caller("", 502, "python3", ""),
    ]


def test_safari_s_webkit_process_carries_safari_s_bundle_id(monkeypatch, tmp_path):
    safari = make_app(tmp_path, "Safari", "com.apple.Safari")
    fake_core_audio(monkeypatch, {20: (600, "com.apple.WebKit.GPU", True)})
    monkeypatch.setattr(calls, "_libc", FakeSystem({600: ("com.apple.WebKit.GPU", "/System/x.xpc/x", 700),
                                                    700: ("Safari", safari, 700)}))
    [caller] = calls.current()
    assert caller.bundle_id == "com.apple.WebKit.GPU" and caller.app_bundle_id == "com.apple.Safari"


def test_without_the_responsibility_call_the_app_is_unknown(monkeypatch):
    fake_core_audio(monkeypatch, {30: (800, "com.google.Chrome.helper", True)})
    monkeypatch.setattr(calls, "_libc", FakeSystem({800: ("Google Chrome Helper", "/x", 0)}, responsibility=False))
    assert calls.current() == [Caller("com.google.Chrome.helper", 800, "Google Chrome Helper", "")]


def test_an_app_outside_a_bundle_or_with_a_broken_plist_has_no_bundle_id(monkeypatch, tmp_path):
    broken = tmp_path / "Broken.app" / "Contents"
    broken.mkdir(parents=True)
    (broken / "Info.plist").write_bytes(b"not a plist")
    monkeypatch.setattr(calls, "_libc", FakeSystem({1: ("a", "/usr/libexec/avconferenced", 1),
                                                    2: ("b", str(broken / "MacOS" / "b"), 2)}))
    assert calls._app_bundle_id(1) == "" and calls._app_bundle_id(2) == "" and calls._app_bundle_id(0) == ""


def test_before_macos_14_2_or_on_a_failure_nobody_is_listed(monkeypatch):
    class Broken:
        def callers(self):
            raise OSError("Core Audio said no")

    assert calls.current(Broken()) == []
    monkeypatch.setattr(calls, "AVAILABLE", False)
    assert calls.current(FakeBackend([[Caller("us.zoom.xos", 1)]])) == []


# -- the watcher --------------------------------------------------------------------------------


class FakeBackend:
    """Returns each list in turn (the last one again and again); a list item that is an
    exception is raised instead."""

    def __init__(self, readings):
        self.readings = list(readings)
        self.reads = 0

    def callers(self):
        self.reads += 1
        reading = self.readings[min(self.reads - 1, len(self.readings) - 1)]
        if isinstance(reading, Exception):
            raise reading
        return reading


class Reports:
    def __init__(self):
        self.lists = []
        self.threads = set()
        self._cond = threading.Condition()

    def __call__(self, callers):
        with self._cond:
            self.lists.append(callers)
            self.threads.add(threading.current_thread().name)
            self._cond.notify_all()

    def wait(self, n, timeout=2.0):
        with self._cond:
            return self._cond.wait_for(lambda: len(self.lists) >= n, timeout)


ZOOM = Caller("us.zoom.xos", 42, "zoom.us")


def test_the_watcher_reports_only_changes_on_its_own_thread():
    reports = Reports()
    backend = FakeBackend([[], [], [ZOOM], [ZOOM], [ZOOM], []])
    w = Watcher(reports, interval=0.01, backend=backend)
    w.start()
    assert reports.wait(3)
    w.stop()
    assert reports.lists[:3] == [[], [ZOOM], []] and backend.reads >= 6
    assert reports.threads == {"lyssna-calls"} and watchers() == []


def test_every_poll_reports_every_reading():
    reports = Reports()
    w = Watcher(reports, interval=0.01, every_poll=True, backend=FakeBackend([[ZOOM]]))
    w.start()
    assert reports.wait(4)
    w.stop()
    assert all(r == [ZOOM] for r in reports.lists)


def test_a_failed_reading_is_skipped_and_watching_goes_on():
    reports = Reports()
    w = Watcher(reports, interval=0.01, backend=FakeBackend([OSError("busy"), [ZOOM]]))
    w.start()
    assert reports.wait(1)
    w.stop()
    assert reports.lists[0] == [ZOOM]


def test_an_observer_that_fails_does_not_end_the_watch():
    calls_seen = []

    def observer(callers):
        calls_seen.append(callers)
        raise RuntimeError("observer bug")

    w = Watcher(observer, interval=0.01, every_poll=True, backend=FakeBackend([[ZOOM]]))
    w.start()
    for _ in range(200):
        if len(calls_seen) >= 3:
            break
        threading.Event().wait(0.01)
    w.stop()
    assert len(calls_seen) >= 3


def test_start_twice_runs_one_thread_and_stop_ends_it_and_reports_nothing_after():
    reports = Reports()
    w = Watcher(reports, interval=0.01, every_poll=True, backend=FakeBackend([[ZOOM]]))
    w.start()
    w.start()
    assert len(watchers()) == 1
    assert reports.wait(1)
    w.stop()
    w.stop()  # again: nothing happens
    count = len(reports.lists)
    threading.Event().wait(0.05)
    assert len(reports.lists) == count and watchers() == []
    w.start()  # and it starts again
    assert reports.wait(count + 1)
    w.stop()
    assert watchers() == []


def test_stop_from_inside_the_observer_does_not_wait_for_itself():
    w = None

    def observer(callers):
        w.stop()

    w = Watcher(observer, interval=0.01, backend=FakeBackend([[ZOOM]]))
    w.start()
    for _ in range(200):
        if not watchers():
            break
        threading.Event().wait(0.01)
    assert watchers() == []


def test_nothing_starts_before_macos_14_2(monkeypatch):
    monkeypatch.setattr(calls, "AVAILABLE", False)
    w = Watcher(lambda c: pytest.fail("reported"), interval=0.01, backend=FakeBackend([[ZOOM]]))
    w.start()
    assert watchers() == []
    w.stop()


# -- the real system ----------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="Core Audio is the Mac's")
def test_reading_who_uses_the_microphone_on_this_mac(monkeypatch):
    """One real read: never this process, and every entry well formed. Asks for nothing."""
    from lyssna.mac import sysaudio

    if not sysaudio._supported(platform.mac_ver()[0]):
        pytest.skip("older than macOS 14.2")
    found = calls.current()
    assert all(isinstance(c, Caller) and c.pid > 0 and c.pid != os.getpid() for c in found)
