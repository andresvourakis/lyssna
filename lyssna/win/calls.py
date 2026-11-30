"""Which other apps are using the microphone right now, on Windows, so Lyssna can offer to record
a call. The controller reaches this module through lyssna.host; the Mac twin is
lyssna/mac/calls.py. The rules that decide what counts as a call are in lyssna/meeting/calls.py;
this module only reports who holds the microphone.

How it is read. Every active input device has audio sessions, one per app that opened it
(IAudioSessionManager2's session enumerator, the list Windows' volume mixer is built from).
A session whose state is AudioSessionStateActive is recording right now, and its
IAudioSessionControl2 says which process it belongs to. This reads only those states and
process ids, never any sound, and needs no permission. The process's executable file name
("zoom.exe", "chrome.exe"), in lower case, is the caller's bundle_id: that is what the call
rules match on Windows. An app built on Microsoft's WebView2 runs its web pages, and so its
microphone, in "msedgewebview2.exe"; for that one the executable of its parent process (the
app, "ms-teams.exe") is the caller's app_bundle_id, as the responsible app is on the Mac. It
goes through the ctypes helpers of lyssna/win/sysaudio.py, in COM's multithreaded apartment.

Watching. A poll every `interval` seconds on a thread of its own ("lyssna-calls"): one list of
input devices and their sessions, a few milliseconds. Lyssna's own process is always left out."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass

from . import sysaudio
from .sysaudio import _CAPTURE, _CLSCTX_ALL, _DEVICE_ACTIVATE, _GUID, _dll, _guid, _ok, _out_ptr, _release, _vcall

log = logging.getLogger("lyssna.win.calls")

AVAILABLE = sys.platform == "win32"

INTERVAL = 2.0       # seconds between polls
STOP_TIMEOUT = 2.0   # seconds stop() waits for the poll in hand

HOSTS = {"msedgewebview2.exe"}  # processes that hold the microphone for the app that started them


@dataclass(frozen=True)
class Caller:
    """One process using the microphone: its executable's file name in lower case (the
    bundle_id the call rules match), its process id, the file name as Windows has it for a log
    line, and, for a WebView2 process, its parent app's executable ("" otherwise)."""

    bundle_id: str
    pid: int
    name: str = ""
    app_bundle_id: str = ""


# -- processes ---------------------------------------------------------------------------------

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SNAPPROCESS = 0x2


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32), ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", ctypes.c_uint32),
                ("cntThreads", ctypes.c_uint32), ("th32ParentProcessID", ctypes.c_uint32),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_uint32), ("szExeFile", ctypes.c_wchar * 260)]


_k32 = None


def _kernel32():
    """kernel32 with the process calls used here, loaded once."""
    global _k32
    if _k32 is None:
        lib = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
        vp, u32 = ctypes.c_void_p, ctypes.c_uint32
        for name, restype, argtypes in (
                ("OpenProcess", vp, [u32, ctypes.c_int, u32]),
                ("QueryFullProcessImageNameW", ctypes.c_int, [vp, u32, ctypes.c_wchar_p, ctypes.POINTER(u32)]),
                ("CloseHandle", ctypes.c_int, [vp]),
                ("CreateToolhelp32Snapshot", vp, [u32, u32]),
                ("Process32FirstW", ctypes.c_int, [vp, ctypes.POINTER(_PROCESSENTRY32W)]),
                ("Process32NextW", ctypes.c_int, [vp, ctypes.POINTER(_PROCESSENTRY32W)])):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = restype, argtypes
        _k32 = lib
    return _k32


def _executable(pid: int) -> str:
    """The file name of the process's executable ("Zoom.exe"), or "" when it cannot be read."""
    k32 = _kernel32()
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if not handle:
        return ""
    try:
        size = ctypes.c_uint32(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.replace("/", "\\").rsplit("\\", 1)[-1]
    finally:
        k32.CloseHandle(handle)


def _parents() -> dict[int, int]:
    """Every process id -> its parent's, from one snapshot of the process list."""
    k32 = _kernel32()
    snapshot = k32.CreateToolhelp32Snapshot(_SNAPPROCESS, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return {}
    found: dict[int, int] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            more = k32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snapshot)
    return found


# -- audio sessions ----------------------------------------------------------------------------

_IID_SESSION_MANAGER2 = "77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"
_IID_SESSION_CONTROL2 = "BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"
_ACTIVE = 1                                    # AudioSessionStateActive
_DEVICE_STATE_ACTIVE = 1
_ENUM_ENDPOINTS = 3                            # IMMDeviceEnumerator::EnumAudioEndpoints
_COLLECTION_COUNT, _COLLECTION_ITEM = 3, 4     # IMMDeviceCollection
_MANAGER_SESSIONS = 5                          # IAudioSessionManager2::GetSessionEnumerator
_SESSIONS_COUNT, _SESSIONS_GET = 3, 4          # IAudioSessionEnumerator
_SESSION_STATE = 3                             # IAudioSessionControl::GetState
_SESSION_PROCESS, _SESSION_IS_SYSTEM = 14, 15  # IAudioSessionControl2


def _recording_pids() -> list[int]:
    """The process ids of the sessions recording from any input device right now. Call with
    COM set up on this thread."""
    pids: list[int] = []
    enumerator = sysaudio._enumerator()
    devices = 0
    try:
        devices = _out_ptr(enumerator, _ENUM_ENDPOINTS, "EnumAudioEndpoints", (ctypes.c_int, ctypes.c_uint32),
                           _CAPTURE, _DEVICE_STATE_ACTIVE)
        count = ctypes.c_uint32()
        _ok(_vcall(devices, _COLLECTION_COUNT, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(count)),
            "IMMDeviceCollection::GetCount")
        for i in range(count.value):
            device = _out_ptr(devices, _COLLECTION_ITEM, "IMMDeviceCollection::Item", (ctypes.c_uint32,), i)
            try:
                pids += _device_pids(device)
            except OSError:
                log.debug("an input's sessions could not be read", exc_info=True)
            finally:
                _release(device)
    finally:
        _release(devices)
        _release(enumerator)
    return pids


def _device_pids(device: int) -> list[int]:
    manager = _out_ptr(device, _DEVICE_ACTIVATE, "Activate(IAudioSessionManager2)",
                       (ctypes.POINTER(_GUID), ctypes.c_uint32, ctypes.c_void_p),
                       ctypes.byref(_guid(_IID_SESSION_MANAGER2)), _CLSCTX_ALL, None)
    sessions = 0
    pids = []
    try:
        sessions = _out_ptr(manager, _MANAGER_SESSIONS, "GetSessionEnumerator")
        count = ctypes.c_int()
        _ok(_vcall(sessions, _SESSIONS_COUNT, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(count)), "GetCount")
        for i in range(count.value):
            control = _out_ptr(sessions, _SESSIONS_GET, "GetSession", (ctypes.c_int,), i)
            control2 = 0
            try:
                state = ctypes.c_int()
                if _vcall(control, _SESSION_STATE, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(state)) < 0 or \
                        state.value != _ACTIVE:
                    continue
                control2 = _out_ptr(control, 0, "QueryInterface(IAudioSessionControl2)", (ctypes.POINTER(_GUID),),
                                    ctypes.byref(_guid(_IID_SESSION_CONTROL2)))
                if _vcall(control2, _SESSION_IS_SYSTEM) == 0:  # S_OK: the system sounds session
                    continue
                pid = ctypes.c_uint32()
                if _vcall(control2, _SESSION_PROCESS, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(pid)) >= 0 \
                        and pid.value:
                    pids.append(int(pid.value))
            finally:
                _release(control2)
                _release(control)
    finally:
        _release(sessions)
        _release(manager)
    return pids


class _SessionBackend:
    """The Windows side: callers() lists the other processes recording from an input now.
    `read_pids`, `executable` and `parents` are for tests."""

    def __init__(self, read_pids=None, executable=None, parents=None):
        self._read_pids = read_pids or self._pids
        self._executable = executable or _executable
        self._parents = parents or _parents

    @staticmethod
    def _pids() -> list[int]:
        owed = sysaudio._com_enter()
        try:
            return _recording_pids()
        finally:
            if owed:
                _dll("ole32").CoUninitialize()

    def callers(self) -> list[Caller]:
        own = os.getpid()
        found: list[Caller] = []
        parents: dict[int, int] | None = None
        for pid in dict.fromkeys(self._read_pids()):  # in order, once each
            if pid == own:
                continue
            name = self._executable(pid)
            app = ""
            if name.lower() in HOSTS:
                if parents is None:
                    parents = self._parents()
                parent = parents.get(pid, 0)
                if parent == own:
                    continue  # a helper of Lyssna's own
                app = self._executable(parent).lower() if parent else ""
            found.append(Caller(name.lower(), pid, name, app))
        return found


def current(backend=None) -> list[Caller]:
    """The other processes recording from an input now; [] off Windows or when the sessions
    cannot be read. `backend` is for tests."""
    if not AVAILABLE:
        return []
    try:
        return list((backend or _SessionBackend()).callers())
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
        self._backend = backend if backend is not None else _SessionBackend()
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
