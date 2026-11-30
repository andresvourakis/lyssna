"""The Windows call watch (lyssna/win/calls.py) without Windows' audio sessions: which recording
processes become callers (Lyssna left out, a WebView2 page named by its app), and the watcher's
thread on a fake backend. The real session reading is proven on GitHub's Windows machine by
scripts/check_meeting_win.py (.github/workflows/windows-meeting.yml)."""

import os
import threading

import pytest

from lyssna.win import calls
from lyssna.win.calls import Caller, Watcher, _SessionBackend


@pytest.fixture(autouse=True)
def available(monkeypatch):
    monkeypatch.setattr(calls, "AVAILABLE", True)


def backend(pids, executables, parents=None):
    reads = []

    def read_parents():
        reads.append(1)
        return parents or {}

    b = _SessionBackend(read_pids=lambda: list(pids), executable=lambda pid: executables.get(pid, ""),
                        parents=read_parents)
    return b, reads


def test_each_recording_process_once_by_its_executable_and_lyssna_left_out():
    own = os.getpid()
    b, parent_reads = backend([500, own, 500, 501, 502], {500: "Zoom.exe", own: "Lyssna.exe", 501: "chrome.exe"})
    assert b.callers() == [Caller("zoom.exe", 500, "Zoom.exe"), Caller("chrome.exe", 501, "chrome.exe"),
                           Caller("", 502, "")]  # a process that cannot be read still counts as someone
    assert parent_reads == []  # no WebView2 page: the process list is never read


def test_a_webview2_page_carries_its_app_and_lyssna_s_own_is_left_out():
    own = os.getpid()
    b, parent_reads = backend([600, 601], {600: "msedgewebview2.exe", 601: "msedgewebview2.exe", 700: "ms-teams.exe"},
                              {600: 700, 601: own})
    assert b.callers() == [Caller("msedgewebview2.exe", 600, "msedgewebview2.exe", "ms-teams.exe")]
    assert parent_reads == [1]  # one snapshot for the poll


def test_off_windows_or_on_a_failure_nobody_is_listed(monkeypatch):
    class Broken:
        def callers(self):
            raise OSError("audio service gone")

    assert calls.current(Broken()) == []
    monkeypatch.setattr(calls, "AVAILABLE", False)
    assert calls.current(backend([500], {500: "Zoom.exe"})[0]) == []


# -- the watcher --------------------------------------------------------------------------------


class FakeBackend:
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


ZOOM = Caller("zoom.exe", 42, "Zoom.exe")


def test_the_watcher_reports_only_changes_on_its_own_thread():
    reports = Reports()
    fake = FakeBackend([[], [], [ZOOM], [ZOOM], [ZOOM], []])
    w = Watcher(reports, interval=0.01, backend=fake)
    w.start()
    assert reports.wait(3)
    w.stop()
    assert reports.lists[:3] == [[], [ZOOM], []] and fake.reads >= 6
    assert reports.threads == {"lyssna-calls"}
    assert not [t for t in threading.enumerate() if t.name == "lyssna-calls"]


def test_every_poll_reports_every_reading_and_a_failed_one_is_skipped():
    reports = Reports()
    w = Watcher(reports, interval=0.01, every_poll=True, backend=FakeBackend([OSError("busy"), [ZOOM]]))
    w.start()
    assert reports.wait(3)
    w.stop()
    assert all(r == [ZOOM] for r in reports.lists)


def test_off_windows_the_watcher_never_starts(monkeypatch):
    monkeypatch.setattr(calls, "AVAILABLE", False)
    w = Watcher(Reports(), interval=0.01, backend=FakeBackend([[ZOOM]]))
    w.start()
    assert w._thread is None
    w.stop()
