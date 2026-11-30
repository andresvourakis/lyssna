"""The computer's sound on Windows: everything the other apps play (the other people in a video
call), through WASAPI process loopback. The meeting recorder reaches this module through
lyssna.host; the Mac twin is lyssna/mac/sysaudio.py.

How it is built. Process loopback (ActivateAudioInterfaceAsync on the virtual device
"VAD\\Process_Loopback" with AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK, Microsoft's
"application loopback" API, its ApplicationLoopback sample) records the sound of every app
except Lyssna's own process tree, so Lyssna's own read-aloud voice is never recorded, as on the
Mac. Microsoft's sample says the capture "is not tied to a specific audio endpoint": plugging
in headphones or changing the default output mid-meeting changes nothing for it, and when no app
plays, it delivers silence (both seen on GitHub's Windows machines, Windows Server 2022 and
2025, by scripts/check_meeting_win.py). Microsoft documents it from Windows 10 build 20348; OBS Studio
offers its application capture, built on the same call, from build 19041 (Windows 10 2004), and
so does Lyssna (MIN_BUILD). Older Windows records the microphone alone (AVAILABLE is False).
The format is asked for (48 kHz, stereo, 16-bit, converted by Windows), as Microsoft's sample
does. The call answers on a thread of the system's, so a small COM object of ours (an
IActivateAudioInterfaceCompletionHandler that is also an IAgileObject) is told when it is done.

Why not endpoint loopback (the default output's own loopback stream) as well, for older
Windows: it records Lyssna's own voice too, follows one device only, and on GitHub's Windows
machine it delivered nothing but zeros from the virtual sound card while process loopback heard
every sound, so it could not be proven. Windows before 10 2004 is out of support.

Losing it. When a read fails mid-recording (the audio service restarted), the capture is opened
again for up to REOPEN_SECONDS; if that fails, on_lost fires, which the meeting turns into
"Lyssna can't hear the computer's sound". Since silence arrives as buffers, no buffer at all for
STALL_SECONDS counts as lost too, so a capture never records nothing unnoticed.

Timing. Each buffer carries the time it was recorded (WASAPI's QPC position, in 100 ns units).
The start of the track, and any later hole longer than GAP_SECONDS (a reopened capture), is
filled with silence up to that time, so the computer's sound stays in step with the microphone
track, as the Mac's aggregate device clock does there.

The thread. One worker thread of ours ("lyssna-sysaudio") does everything: it joins COM's
multithreaded apartment, opens the capture, reads it when its event fires (or after POLL
seconds), turns the buffers into mono float32 and calls on_chunk at the capture's rate. close()
stops that thread and waits for it, and the thread releases every COM object before it ends,
so nothing holds the capture after close() returns.

Everything goes through ctypes on Windows' own Mmdevapi.dll, ole32.dll and kernel32.dll, so
there is no library to install, bundle or sign, and nothing to allow: Windows asks no
permission for loopback capture and shows no indicator for it. The DLLs load inside the
functions, so this module imports on any system."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from ..dictation.recorder import RecorderError

log = logging.getLogger("lyssna.win.sysaudio")

MIN_BUILD = 19041  # Windows 10 2004: process loopback, as OBS Studio has it


def _windows_build() -> int:
    """This Windows's build number; 0 where there is none (another system, or a test that only
    pretends to be Windows)."""
    version = getattr(sys, "getwindowsversion", None)
    return int(version().build) if version is not None else 0


AVAILABLE = sys.platform == "win32" and _windows_build() >= MIN_BUILD

RATE = 48000             # process loopback: the format asked of Windows
CHANNELS = 2
BUFFER_HNS = 2_000_000   # the capture buffer, in 100 ns units: 200 ms, roomy for a busy Python
POLL = 0.01              # seconds a read waits for its event
OPEN_TIMEOUT = 5.0       # seconds open() waits for the capture to start
CLOSE_TIMEOUT = 2.0      # seconds close() waits for the worker to let the capture go
STALL_SECONDS = 3.0      # no buffer for this long counts as a lost capture
REOPEN_SECONDS = 3.0     # how long a failed capture is tried again before on_lost
GAP_SECONDS = 0.05       # a later hole in the timing longer than this is filled with silence


def status() -> str:
    """"granted": Windows asks no permission to record the computer's sound ("unavailable"
    before Windows 10 2004, or off Windows)."""
    return "granted" if AVAILABLE else "unavailable"


def request(callback: Callable[[bool], None]) -> None:
    """Nothing to ask: the callback gets True at once (False where it cannot be recorded)."""
    callback(AVAILABLE)


# -- buffers to mono float32 -------------------------------------------------------------------

@dataclass(frozen=True)
class _Format:
    """What the capture delivers: the rate in Hz, the channel count and the sample type as a
    numpy type code without its byte order ("i2" or "f4")."""

    rate: int
    channels: int
    sample: str

    @property
    def block(self) -> int:
        """Bytes per frame."""
        return int(self.sample[1:]) * self.channels


def _to_mono(data: bytes, fmt: _Format) -> np.ndarray:
    """Interleaved little-endian frames as mono float32 in -1..1, the channels averaged. A
    partial frame at the end is dropped."""
    if fmt.sample not in ("i2", "f4"):
        raise ValueError(f"unsupported sample type {fmt.sample!r}")
    channels = max(1, fmt.channels)
    data = data[: len(data) - len(data) % fmt.block]
    if fmt.sample == "f4":
        x = np.frombuffer(data, dtype="<f4").astype(np.float32)
    else:
        x = (np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0).astype(np.float32)
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1, dtype=np.float32)
    return x


# -- the input the meeting recorder holds ------------------------------------------------------

class _Gone(Exception):
    """The capture stopped working mid-recording (the audio service restarted)."""


class _Started:
    """open()'s wait for the worker: the format once the capture runs, or why it did not."""

    def __init__(self):
        self.event = threading.Event()
        self.fmt: _Format | None = None
        self.error: BaseException | None = None


class EngineInput:
    """The computer's sound through WASAPI loopback. open() starts delivering mono float32
    chunks at the capture's rate to `on_chunk` (on a worker thread of ours, "lyssna-sysaudio")
    and returns that rate; close() stops the capture and lets the device go. `on_lost` fires
    once if the capture dies mid-recording and cannot be opened again. Safe to open and close
    again and again.

    `backend` is the part that talks to WASAPI (_WasapiBackend unless a test passes a fake). It
    is used on the worker thread only: start() -> _Format; read(timeout) -> a list of (bytes, or
    None for silence; frames; the QPC time it was recorded in 100 ns, or 0), raising when the
    capture stopped working; stop(); finish() when the thread is done with it; and clock() ->
    now in 100 ns. This class keeps the bookkeeping, the timing and the thread, so a late buffer
    or a second loss after close() never gets through."""

    def __init__(self, backend=None):
        self._backend = backend if backend is not None else _WasapiBackend()
        self._lock = threading.RLock()  # close() can be called from inside on_chunk or on_lost
        self._generation = 0
        self._sink: Callable[[np.ndarray, float], None] | None = None
        self._on_lost: Callable[[], None] | None = None
        self._worker: threading.Thread | None = None

    def open(self, on_chunk: Callable[[np.ndarray, float], None], on_lost: Callable[[], None]) -> float:
        if not AVAILABLE:
            raise RecorderError("Recording the computer's sound needs Windows 10 version 2004 or later")
        self.close()  # an earlier capture's worker lets the backend go before this one uses it
        started = _Started()
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._sink, self._on_lost = on_chunk, on_lost
            worker = threading.Thread(target=self._run, args=(gen, started), daemon=True, name="lyssna-sysaudio")
            self._worker = worker
        worker.start()
        if not started.event.wait(OPEN_TIMEOUT):
            log.warning("the computer's sound did not start within %.0f s", OPEN_TIMEOUT)
            self.close()
            raise RecorderError("The computer's sound could not be recorded")
        if started.fmt is None:
            self.close()
            e = started.error
            if isinstance(e, RecorderError):
                raise e
            log.warning("the computer's sound did not start: %s: %s", type(e).__name__, e)
            raise RecorderError("The computer's sound could not be recorded") from e
        return float(started.fmt.rate)

    def close(self) -> None:
        with self._lock:
            self._generation += 1
            self._sink = self._on_lost = None
            worker, self._worker = self._worker, None
        if worker is not None and worker is not threading.current_thread():
            worker.join(CLOSE_TIMEOUT)
            if worker.is_alive():
                log.warning("the computer's sound did not stop within %.0f s", CLOSE_TIMEOUT)

    def _current(self, gen: int) -> bool:
        return gen == self._generation

    def _deliver(self, gen: int, chunk: np.ndarray, rate: float) -> bool:
        """Hand one chunk to the sink; False once this capture is closed or lost."""
        with self._lock:  # held while the sink runs, so nothing arrives once close() has returned
            sink = self._sink
            if gen != self._generation or sink is None:
                return False
            if chunk.size:
                sink(chunk, float(rate))
            return True

    def _lost(self, gen: int) -> None:
        with self._lock:
            if gen != self._generation or self._sink is None:
                return
            self._generation += 1
            self._sink = None
            on_lost, self._on_lost = self._on_lost, None
            self._worker = None  # it ends by itself and lets the device go
        log.info("the computer's sound stopped mid-recording")
        if on_lost is not None:
            on_lost()

    def _reopen(self, gen: int) -> _Format | None:
        """Open the capture again, trying for up to REOPEN_SECONDS. None when it could not, or
        when this capture was closed."""
        backend = self._backend
        try:
            backend.stop()
        except Exception:
            log.debug("letting the old capture go failed", exc_info=True)
        deadline = time.monotonic() + REOPEN_SECONDS
        while self._current(gen):
            try:
                fmt = backend.start()
            except Exception as e:
                if time.monotonic() >= deadline:
                    log.warning("the computer's sound could not be opened again: %s: %s", type(e).__name__, e)
                    return None
                time.sleep(0.25)
                continue
            _log_open(fmt, "again")
            return fmt
        return None

    def _run(self, gen: int, started: _Started) -> None:
        backend = self._backend
        try:
            try:
                fmt = backend.start()
            except BaseException as e:
                started.error = e
                return
            anchor = backend.clock()  # the moment the track starts, in 100 ns
            started.fmt = fmt
            started.event.set()
            _log_open(fmt)
            sent = 0.0  # seconds delivered since the anchor
            last_data = time.monotonic()
            while self._current(gen):
                try:
                    packets = backend.read(POLL)
                except Exception as e:
                    log.warning("the computer's sound stopped (%s); opening it again",
                                e if isinstance(e, _Gone) else type(e).__name__)
                    fmt = self._reopen(gen)
                    if fmt is None:
                        self._lost(gen)
                        return
                    last_data = time.monotonic()
                    continue
                for data, frames, recorded in packets:
                    chunk = np.zeros(int(frames), dtype=np.float32) if data is None else _to_mono(data, fmt)
                    if recorded and recorded >= anchor:
                        gap = (recorded - anchor) / 1e7 - sent
                        least = 0.5 / fmt.rate if sent == 0 else GAP_SECONDS  # the start of the track is exact
                        if least < gap <= (backend.clock() - anchor) / 1e7 - sent + 1.0:
                            chunk = np.concatenate((np.zeros(round(gap * fmt.rate), dtype=np.float32), chunk))
                    if not self._deliver(gen, chunk, fmt.rate):
                        return
                    sent += chunk.size / fmt.rate
                now = time.monotonic()
                if packets:
                    last_data = now
                elif now - last_data > STALL_SECONDS:
                    log.warning("no buffers from the computer's sound for %.0f s", STALL_SECONDS)
                    self._lost(gen)
                    return
        finally:
            for step in (backend.stop, backend.finish):
                try:
                    step()
                except Exception:
                    log.debug("letting the computer's sound go failed", exc_info=True)
            started.event.set()


def _log_open(fmt: _Format, again: str = "") -> None:
    log.info("computer's sound open%s: process loopback (every app but Lyssna), %d Hz, %d channels, %s",
             f" {again}" if again else "", fmt.rate, fmt.channels, fmt.sample)


# -- WASAPI through ctypes ---------------------------------------------------------------------

_PROTO = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)  # stdcall on Windows (the same as cdecl on x64)
_HRESULT = ctypes.c_long


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_WAVE_PCM = 1


class _WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", ctypes.c_uint16), ("nChannels", ctypes.c_uint16), ("nSamplesPerSec", ctypes.c_uint32),
                ("nAvgBytesPerSec", ctypes.c_uint32), ("nBlockAlign", ctypes.c_uint16),
                ("wBitsPerSample", ctypes.c_uint16), ("cbSize", ctypes.c_uint16)]


class _BLOB(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("pBlobData", ctypes.c_void_p)]


class _PROPVARIANT(ctypes.Structure):  # only its VT_BLOB member is used
    _fields_ = [("vt", ctypes.c_ushort), ("wReserved1", ctypes.c_ushort), ("wReserved2", ctypes.c_ushort),
                ("wReserved3", ctypes.c_ushort), ("blob", _BLOB)]


class _ACTIVATION_PARAMS(ctypes.Structure):  # AUDIOCLIENT_ACTIVATION_PARAMS with its process loopback member
    _fields_ = [("ActivationType", ctypes.c_int), ("TargetProcessId", ctypes.c_uint32),
                ("ProcessLoopbackMode", ctypes.c_int)]


_IID_IUNKNOWN = "00000000-0000-0000-C000-000000000046"
_IID_IAGILEOBJECT = "94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"
_IID_COMPLETION_HANDLER = "41D949AB-9862-444A-80F6-C261334DA5EB"  # IActivateAudioInterfaceCompletionHandler
_IID_IAUDIOCLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
_IID_IAUDIOCAPTURECLIENT = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
_IID_IMMDEVICEENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
_CLSID_MMDEVICEENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"

_PROCESS_LOOPBACK_DEVICE = "VAD\\Process_Loopback"  # VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK
_ACTIVATION_PROCESS_LOOPBACK = 1                     # AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
_EXCLUDE_TARGET_PROCESS_TREE = 1                     # PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE
_VT_BLOB = 65
_COINIT_MULTITHREADED = 0
_CLSCTX_ALL = 0x17
_RENDER, _CAPTURE, _CONSOLE = 0, 1, 0               # EDataFlow eRender, eCapture; ERole eConsole
_SHARED = 0                                          # AUDCLNT_SHAREMODE_SHARED
_LOOPBACK = 0x00020000                               # AUDCLNT_STREAMFLAGS_...
_EVENTCALLBACK = 0x00040000
_SRC_DEFAULT_QUALITY = 0x08000000
_AUTOCONVERTPCM = 0x80000000
_BUFFER_SILENT = 0x2                                 # AUDCLNT_BUFFERFLAGS_...
_BUFFER_TIMESTAMP_ERROR = 0x4
_E_NOINTERFACE = -0x7FFFBFFE                         # 0x80004002
_RPC_E_CHANGED_MODE = -0x7FFEFEFA                    # 0x80010106

# vtable slots, counted with IUnknown's three
_QUERY, _RELEASE = 0, 2
_ENUM_DEFAULT_ENDPOINT = 4                # IMMDeviceEnumerator::GetDefaultAudioEndpoint
_DEVICE_ACTIVATE, _DEVICE_GET_ID = 3, 5   # IMMDevice
_CLIENT_INITIALIZE, _CLIENT_GET_MIX_FORMAT, _CLIENT_START, _CLIENT_STOP = 3, 8, 10, 11  # IAudioClient
_CLIENT_SET_EVENT, _CLIENT_GET_SERVICE = 13, 14
_CAPTURE_GET_BUFFER, _CAPTURE_RELEASE_BUFFER, _CAPTURE_NEXT_PACKET = 3, 4, 5  # IAudioCaptureClient
_OPERATION_GET_RESULT = 3                 # IActivateAudioInterfaceAsyncOperation::GetActivateResult


class _ComError(OSError):
    def __init__(self, what: str, hr: int):
        self.hr = hr & 0xFFFFFFFF
        super().__init__(f"{what} failed with HRESULT {self.hr:#010x}")


def _ok(hr: int, what: str) -> int:
    if hr < 0:
        raise _ComError(what, hr)
    return hr


_prototypes: dict = {}


def _vcall(ptr: int, slot: int, argtypes: tuple = (), *args, restype=_HRESULT):
    """Call method `slot` of the COM interface at `ptr` through its vtable."""
    key = (restype, argtypes)
    proto = _prototypes.get(key)
    if proto is None:
        proto = _prototypes[key] = _PROTO(restype, ctypes.c_void_p, *argtypes)
    vtable = ctypes.cast(ctypes.c_void_p(ptr), ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return proto(vtable[slot])(ptr, *args)


def _release(ptr: int | None) -> None:
    if ptr:
        _vcall(ptr, _RELEASE, restype=ctypes.c_ulong)


def _out_ptr(ptr: int, slot: int, what: str, argtypes: tuple = (), *args) -> int:
    """Call a method whose last argument receives an interface or memory pointer; returns it."""
    out = ctypes.c_void_p()
    _ok(_vcall(ptr, slot, (*argtypes, ctypes.POINTER(ctypes.c_void_p)), *args, ctypes.byref(out)), what)
    if not out.value:
        raise _ComError(what, -1)
    return int(out.value)


_dlls: dict = {}


def _dll(name: str):
    """ole32, kernel32 or Mmdevapi with the signatures used here, loaded once."""
    if name not in _dlls:
        lib = ctypes.WinDLL(name)  # type: ignore[attr-defined]  # exists on Windows only
        vp, u32, guid = ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_GUID)
        signatures = {
            "ole32": {"CoInitializeEx": (_HRESULT, [vp, u32]), "CoUninitialize": (None, []),
                      "CoCreateInstance": (_HRESULT, [guid, vp, u32, guid, ctypes.POINTER(vp)]),
                      "CoTaskMemFree": (None, [vp])},
            "kernel32": {"CreateEventW": (vp, [vp, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]),
                         "WaitForSingleObject": (u32, [vp, u32]), "CloseHandle": (ctypes.c_int, [vp]),
                         "QueryPerformanceCounter": (ctypes.c_int, [ctypes.POINTER(ctypes.c_int64)]),
                         "QueryPerformanceFrequency": (ctypes.c_int, [ctypes.POINTER(ctypes.c_int64)])},
            "Mmdevapi": {"ActivateAudioInterfaceAsync": (_HRESULT, [ctypes.c_wchar_p, guid, vp, vp, ctypes.POINTER(vp)])},
        }[name]
        for fn_name, (restype, argtypes) in signatures.items():
            fn = getattr(lib, fn_name)
            fn.restype, fn.argtypes = restype, argtypes
        _dlls[name] = lib
    return _dlls[name]


def _qpc_100ns() -> int:
    """Now on the performance counter, in the 100 ns units of WASAPI's QPC positions."""
    k32 = _dll("kernel32")
    count, freq = ctypes.c_int64(), ctypes.c_int64()
    k32.QueryPerformanceCounter(ctypes.byref(count))
    k32.QueryPerformanceFrequency(ctypes.byref(freq))
    return count.value * 10_000_000 // max(1, freq.value)


def _com_enter() -> bool:
    """Join COM's multithreaded apartment on this thread. True when CoUninitialize is owed."""
    hr = _dll("ole32").CoInitializeEx(None, _COINIT_MULTITHREADED)
    if hr == _RPC_E_CHANGED_MODE:  # already single-threaded here: COM works, nothing is owed
        return False
    _ok(hr, "CoInitializeEx")
    return True


def _enumerator() -> int:
    """A new IMMDeviceEnumerator."""
    out = ctypes.c_void_p()
    _ok(_dll("ole32").CoCreateInstance(ctypes.byref(_guid(_CLSID_MMDEVICEENUMERATOR)), None, _CLSCTX_ALL,
                                       ctypes.byref(_guid(_IID_IMMDEVICEENUMERATOR)), ctypes.byref(out)),
        "CoCreateInstance(MMDeviceEnumerator)")
    return int(out.value)


def _device_id(device: int) -> str:
    text = _out_ptr(device, _DEVICE_GET_ID, "IMMDevice::GetId")
    try:
        return ctypes.wstring_at(text)
    finally:
        _dll("ole32").CoTaskMemFree(text)


def _default_device(enumerator: int, flow: int = _RENDER) -> int | None:
    """The default output (or input) device, an IMMDevice, or None when there is none."""
    try:
        return _out_ptr(enumerator, _ENUM_DEFAULT_ENDPOINT, "GetDefaultAudioEndpoint", (ctypes.c_int, ctypes.c_int),
                        flow, _CONSOLE)
    except _ComError:
        return None


class _CompletionHandler:
    """A COM object of our own, made with ctypes: IActivateAudioInterfaceCompletionHandler, and
    IAgileObject, which the activation asks of it. ActivateCompleted only sets `done`; the
    result is read on our thread. It keeps no reference count: the one instance lives as long
    as the process, so Windows may release it whenever it likes."""

    def __init__(self):
        query = _PROTO(_HRESULT, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))
        count = _PROTO(ctypes.c_ulong, ctypes.c_void_p)
        completed = _PROTO(_HRESULT, ctypes.c_void_p, ctypes.c_void_p)
        self.done = threading.Event()
        self._iids = {bytes(_guid(i)) for i in (_IID_IUNKNOWN, _IID_COMPLETION_HANDLER, _IID_IAGILEOBJECT)}
        self._functions = (query(self._query), count(lambda this: 1), count(lambda this: 1), completed(self._completed))
        self._vtable = (ctypes.c_void_p * 4)(*[ctypes.cast(f, ctypes.c_void_p).value for f in self._functions])
        self._object = (ctypes.c_void_p * 1)(ctypes.addressof(self._vtable))
        self.pointer = ctypes.addressof(self._object)

    def _query(self, this, iid, out) -> int:
        if bytes(iid.contents) in self._iids:
            out[0] = this
            return 0
        out[0] = None
        return _E_NOINTERFACE

    def _completed(self, this, operation) -> int:
        self.done.set()
        return 0


_handler: _CompletionHandler | None = None
_activate_lock = threading.Lock()  # one activation at a time shares the one handler


def _activate_process_loopback(pid: int) -> int:
    """An IAudioClient for the sound of every process except `pid` and its children."""
    global _handler
    with _activate_lock:
        if _handler is None:
            _handler = _CompletionHandler()
        handler = _handler
        handler.done.clear()
        params = _ACTIVATION_PARAMS(_ACTIVATION_PROCESS_LOOPBACK, pid, _EXCLUDE_TARGET_PROCESS_TREE)
        prop = _PROPVARIANT()
        prop.vt = _VT_BLOB
        prop.blob.cbSize = ctypes.sizeof(params)
        prop.blob.pBlobData = ctypes.addressof(params)
        operation = ctypes.c_void_p()
        _ok(_dll("Mmdevapi").ActivateAudioInterfaceAsync(_PROCESS_LOOPBACK_DEVICE, ctypes.byref(_guid(_IID_IAUDIOCLIENT)),
                                                         ctypes.addressof(prop), handler.pointer, ctypes.byref(operation)),
            "ActivateAudioInterfaceAsync")
        try:
            if not handler.done.wait(OPEN_TIMEOUT):
                raise _ComError("ActivateAudioInterfaceAsync (no answer)", -1)
            result, unknown = _HRESULT(), ctypes.c_void_p()
            _ok(_vcall(operation.value, _OPERATION_GET_RESULT, (ctypes.POINTER(_HRESULT), ctypes.POINTER(ctypes.c_void_p)),
                       ctypes.byref(result), ctypes.byref(unknown)), "GetActivateResult")
            _ok(result.value, "process loopback activation")
            try:
                return _out_ptr(unknown.value, _QUERY, "QueryInterface(IAudioClient)", (ctypes.POINTER(_GUID),),
                                ctypes.byref(_guid(_IID_IAUDIOCLIENT)))
            finally:
                _release(unknown.value)
        finally:
            _release(operation.value)


def _initialize(client: int, flags: int, wave: int) -> None:
    """IAudioClient::Initialize in shared mode with a BUFFER_HNS buffer, or, if Windows refuses
    that size, the size it picks itself."""
    argtypes = (ctypes.c_int, ctypes.c_uint32, ctypes.c_int64, ctypes.c_int64, ctypes.c_void_p, ctypes.c_void_p)
    hr = _vcall(client, _CLIENT_INITIALIZE, argtypes, _SHARED, flags, BUFFER_HNS, 0, wave, None)
    if hr < 0:
        log.debug("IAudioClient::Initialize refused a %d ms buffer (%#010x)", BUFFER_HNS // 10_000, hr & 0xFFFFFFFF)
        _ok(_vcall(client, _CLIENT_INITIALIZE, argtypes, _SHARED, flags, 0, 0, wave, None), "IAudioClient::Initialize")


class _WasapiBackend:
    """The WASAPI side, used only on the EngineInput's worker thread. start() activates process
    loopback for every process but this one's tree and starts it; stop() releases it; finish()
    also leaves COM when the thread is done."""

    def __init__(self):
        self._in_com = False
        self._com_owed = False
        self._client = 0
        self._capture = 0
        self._event = None
        self._fmt: _Format | None = None

    def clock(self) -> int:
        return _qpc_100ns()

    def start(self) -> _Format:
        self.stop()
        if not self._in_com:
            self._com_owed = _com_enter()
            self._in_com = True
        try:
            self._client = _activate_process_loopback(os.getpid())
            wave = _WAVEFORMATEX(_WAVE_PCM, CHANNELS, RATE, RATE * CHANNELS * 2, CHANNELS * 2, 16, 0)
            _initialize(self._client, _LOOPBACK | _EVENTCALLBACK | _AUTOCONVERTPCM | _SRC_DEFAULT_QUALITY,
                        ctypes.addressof(wave))
            self._event = _dll("kernel32").CreateEventW(None, 0, 0, None)
            if not self._event:
                raise OSError("CreateEventW failed")
            _ok(_vcall(self._client, _CLIENT_SET_EVENT, (ctypes.c_void_p,), self._event), "IAudioClient::SetEventHandle")
            self._capture = _out_ptr(self._client, _CLIENT_GET_SERVICE, "IAudioClient::GetService",
                                     (ctypes.POINTER(_GUID),), ctypes.byref(_guid(_IID_IAUDIOCAPTURECLIENT)))
            _ok(_vcall(self._client, _CLIENT_START), "IAudioClient::Start")
        except Exception:
            self.stop()
            raise
        self._fmt = _Format(RATE, CHANNELS, "i2")
        return self._fmt

    def read(self, timeout: float) -> list[tuple[bytes | None, int, int]]:
        """The buffers captured since the last read, after waiting up to `timeout` for the
        event. Raises _Gone when the capture stopped working."""
        if not self._capture or self._fmt is None:
            raise _Gone("not open")
        _dll("kernel32").WaitForSingleObject(self._event, max(1, int(timeout * 1000)))
        packets = []
        size = ctypes.c_uint32()
        data, frames, flags = ctypes.c_void_p(), ctypes.c_uint32(), ctypes.c_uint32()
        position, recorded = ctypes.c_uint64(), ctypes.c_uint64()
        get_args = (ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
                    ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64))
        block = self._fmt.block
        while True:
            hr = _vcall(self._capture, _CAPTURE_NEXT_PACKET, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(size))
            if hr < 0:
                raise _Gone(f"GetNextPacketSize failed with HRESULT {hr & 0xFFFFFFFF:#010x}")
            if not size.value:
                return packets
            hr = _vcall(self._capture, _CAPTURE_GET_BUFFER, get_args, ctypes.byref(data), ctypes.byref(frames),
                        ctypes.byref(flags), ctypes.byref(position), ctypes.byref(recorded))
            if hr < 0:
                raise _Gone(f"GetBuffer failed with HRESULT {hr & 0xFFFFFFFF:#010x}")
            if hr > 0:  # AUDCLNT_S_BUFFER_EMPTY
                return packets
            try:
                count = int(frames.value)
                silent = bool(flags.value & _BUFFER_SILENT) or not data.value
                payload = None if silent else ctypes.string_at(data.value, count * block)
                packets.append((payload, count, 0 if flags.value & _BUFFER_TIMESTAMP_ERROR else int(recorded.value)))
            finally:
                _vcall(self._capture, _CAPTURE_RELEASE_BUFFER, (ctypes.c_uint32,), frames.value)

    def stop(self) -> None:
        client, capture, event = self._client, self._capture, self._event
        self._client = self._capture = 0
        self._event, self._fmt = None, None
        if client:
            try:
                _vcall(client, _CLIENT_STOP)
            except Exception:
                log.debug("IAudioClient::Stop failed", exc_info=True)
        _release(capture)
        _release(client)
        if event:
            _dll("kernel32").CloseHandle(event)

    def finish(self) -> None:
        self.stop()
        if self._com_owed:
            _dll("ole32").CoUninitialize()
        self._in_com = self._com_owed = False
