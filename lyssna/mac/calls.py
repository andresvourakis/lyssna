"""Which other apps are using the microphone right now, on the Mac (macOS 14.2 and later), so
Lyssna can offer to record a call. The controller reaches this module through lyssna.host; the
Windows twin is lyssna/win/calls.py. The rules that decide what counts as a call are in
lyssna/meeting/calls.py; this module only reports who holds the microphone.

How it is read. Core Audio keeps one process object per audio client
(kAudioHardwarePropertyProcessObjectList), and each says whether it is taking input from a
device right now (kAudioProcessPropertyIsRunningInput), with its bundle id and its process id.
This reads only those flags and names, never any sound, and needs no permission: the
microphone's permission covers recording, not asking who records (measured on macOS 26 from a
terminal, with no prompt). It goes through the ctypes helpers of lyssna/mac/sysaudio.py.

Browsers and other apps built from several processes hold the microphone in a helper: Chrome
in "Google Chrome Helper" (com.google.Chrome.helper), Slack in com.tinyspeck.slackmacgap.helper,
Teams in com.microsoft.teams2.helper, Safari in the shared WebKit GPU process
(com.apple.WebKit.GPU), which every app using WebKit has a copy of. So each caller also carries
the bundle id of the app responsible for it (the system's private
responsibility_get_pid_responsible_for_pid, then that app's Info.plist): the Chrome helper's is
com.google.Chrome, and a WebKit GPU process says Safari only when Safari started it. Where the
private call is missing the app's bundle id is "", and the rules fall back to the caller's own.

Watching. A poll every `interval` seconds on a thread of its own ("lyssna-calls"): one list
read and one flag per audio client, about 5 ms, most of it waiting on Core Audio (measured
with 38 clients on an M3 Pro, macOS 26). Core Audio's property listeners would need one listener per process, added and removed
as apps come and go, for no real saving. Lyssna's own process is always left out."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import plistlib
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .sysaudio import _SYSTEM_OBJECT, _code, _get, _get_ids, _get_string, _supported

log = logging.getLogger("lyssna.mac.calls")

AVAILABLE = _supported(platform.mac_ver()[0])  # process objects exist from macOS 14.2, as taps do

INTERVAL = 2.0       # seconds between polls
STOP_TIMEOUT = 2.0   # seconds stop() waits for the poll in hand

_PROCESS_LIST = _code(b"prs#")    # kAudioHardwarePropertyProcessObjectList
_PROCESS_PID = _code(b"ppid")     # kAudioProcessPropertyPID
_BUNDLE_ID = _code(b"pbid")       # kAudioProcessPropertyBundleID
_RUNNING_INPUT = _code(b"piri")   # kAudioProcessPropertyIsRunningInput


@dataclass(frozen=True)
class Caller:
    """One process using the microphone: its bundle id ("" when it has none), its process id,
    its process name for a log line, and the bundle id of the app responsible for it (the
    browser for a browser's helper; "" when unknown)."""

    bundle_id: str
    pid: int
    name: str = ""
    app_bundle_id: str = ""


# -- the process behind a helper --------------------------------------------------------------

_libc = None
_app_ids: dict[str, str] = {}  # an executable's path -> its app's bundle id ("" for none), read once


def _system():
    """libSystem with the three process calls used here; responsibility_... may be missing."""
    global _libc
    if _libc is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.proc_name.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        try:
            fn = lib.responsibility_get_pid_responsible_for_pid
            fn.argtypes, fn.restype = [ctypes.c_int], ctypes.c_int
        except AttributeError:
            log.debug("responsibility_get_pid_responsible_for_pid is missing")
        _libc = lib
    return _libc


def _process_name(pid: int) -> str:
    buf = ctypes.create_string_buffer(64)
    _system().proc_name(pid, buf, len(buf))
    return buf.value.decode("utf-8", "replace")


def _responsible_pid(pid: int) -> int:
    """The process the system holds responsible for `pid` (the app for its helper); 0 if unknown."""
    fn = getattr(_system(), "responsibility_get_pid_responsible_for_pid", None)
    if fn is None:
        return 0
    try:
        return max(0, int(fn(pid)))
    except Exception:
        return 0


def _app_bundle_id(pid: int) -> str:
    """The bundle id of the outermost .app the executable of `pid` sits in, or ""."""
    if pid <= 0:
        return ""
    buf = ctypes.create_string_buffer(4096)
    if _system().proc_pidpath(pid, buf, len(buf)) <= 0:
        return ""
    path = buf.value.decode("utf-8", "replace")
    if path not in _app_ids:
        found = ""
        parts = Path(path).parts
        for i, part in enumerate(parts):
            if part.endswith(".app"):
                try:
                    with open(Path(*parts[: i + 1]) / "Contents" / "Info.plist", "rb") as f:
                        found = str(plistlib.load(f).get("CFBundleIdentifier", ""))
                except (OSError, plistlib.InvalidFileException, ValueError):
                    pass
                break
        _app_ids[path] = found
    return _app_ids[path]


# -- Core Audio ---------------------------------------------------------------------------------

class _ProcessBackend:
    """The Core Audio side: callers() lists the processes taking microphone input now."""

    def callers(self) -> list[Caller]:
        own = os.getpid()
        found = []
        for obj in _get_ids(_SYSTEM_OBJECT, _PROCESS_LIST):
            running = ctypes.c_uint32(0)
            if _get(obj, _RUNNING_INPUT, running) != 0 or not running.value:
                continue
            pid = ctypes.c_int32(0)
            if _get(obj, _PROCESS_PID, pid) != 0 or pid.value <= 0 or pid.value == own:
                continue
            try:
                bundle_id = _get_string(obj, _BUNDLE_ID)
            except OSError:
                bundle_id = ""  # a command-line tool has none
            responsible = _responsible_pid(pid.value)
            if responsible == own:
                continue
            app = _app_bundle_id(responsible) if responsible and responsible != pid.value else ""
            found.append(Caller(bundle_id, int(pid.value), _process_name(pid.value), app))
        return found


def current(backend=None) -> list[Caller]:
    """The other processes using the microphone now; [] before macOS 14.2 or when Core Audio
    cannot be read. `backend` is for tests."""
    if not AVAILABLE:
        return []
    try:
        return list((backend or _ProcessBackend()).callers())
    except Exception:
        log.debug("the microphone's users could not be read", exc_info=True)
        return []


class Watcher:
    """Polls current() every `interval` seconds on a thread of its own ("lyssna-calls") and
    calls on_change(callers) there when the list differs from the last one (the first poll
    always counts). With `every_poll` it calls after every poll instead, for rules that need
    the time to move on while nothing changes. start() and stop() can be called again and
    again; stop() returns once the thread has ended, and nothing is reported after it.
    `backend` is for tests."""

    def __init__(self, on_change: Callable[[list[Caller]], None], interval: float = INTERVAL, *,
                 every_poll: bool = False, backend=None):
        self.on_change = on_change
        self.interval = interval
        self.every_poll = every_poll
        self._backend = backend if backend is not None else _ProcessBackend()
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not AVAILABLE:
            return
        with self._lock:
            if self._thread is not None:
                return
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="lyssna-calls")
            self._thread.start()
        log.debug("watching which apps use the microphone")

    def stop(self) -> None:
        with self._lock:
            stop, thread = self._stop, self._thread
            self._stop = self._thread = None
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_TIMEOUT)

    def _run(self, stop: threading.Event) -> None:
        last: list[Caller] | None = None
        while not stop.is_set():
            try:
                callers = list(self._backend.callers())
            except Exception:
                log.debug("the microphone's users could not be read", exc_info=True)
                callers = None
            if callers is not None and not stop.is_set() and (self.every_poll or callers != last):
                if callers != last:
                    log.debug("apps using the microphone: %s", ", ".join(c.bundle_id or "?" for c in callers) or "none")
                last = callers
                try:
                    self.on_change(callers)
                except Exception:
                    log.exception("the calls observer failed")
            stop.wait(self.interval)
