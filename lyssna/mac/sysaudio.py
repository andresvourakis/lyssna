"""The computer's sound on the Mac: everything the other apps play (the other people in a video
call), mixed, through a Core Audio process tap (macOS 14.2 and later). The meeting recorder
reaches this module through lyssna.host; the Windows twin is lyssna/win/sysaudio.py.

How it is built. A global tap of every process except Lyssna itself (CATapDescription, mono,
unmuted, private), so Lyssna's own read-aloud voice is never recorded and the user still hears
everything as before. The tap sits in a private aggregate device whose clock is the default
output device, and an IO proc on that device receives the tapped sound. The IO proc runs on
Core Audio's real-time thread, so it only copies the buffers and queues them; a worker thread
of ours ("lyssna-sysaudio") turns them into mono float32 and calls on_chunk at the tap's rate.
Everything goes through ctypes on the system's CoreAudio framework plus pyobjc for
CATapDescription, so there is no library of our own to build, bundle or sign. The aggregate's
buffer is asked to be twice the usual size (BUFFER_FRAMES), so the IO proc, which needs
Python's lock, runs about 47 times a second rather than 94 (measured on an M3 Pro, macOS 26).

Lyssna must be in the tap's exclusion list, but Core Audio knows a process only once it has
used audio. If it does not know Lyssna yet when the tap is made, the tap starts with no
exclusion, and the exclusion is filled in as soon as Lyssna appears: after our own IO proc has
started (which makes Lyssna a Core Audio client), or later when the process list changes.

The tap follows the processes, not a device, so plugging in headphones or switching the output
mid-recording should not end it: the aggregate keeps the clock of the device that was the
output at open() and the tap is drift-corrected against it. on_lost fires when Core Audio says
the aggregate is gone, or when no buffer has come for STALL_SECONDS (for example when the
clock device was unplugged). If the format changes, the new rate comes with the next chunk.
With the output muted or the volume at zero the tap should still hear the apps, since it taps
them before the device's volume. Neither is measured yet: scripts/check_sysaudio.py is the
manual check.

The permission. macOS asks "System Audio Recording" (TCC's kTCCServiceAudioCapture) the first
time a tap starts, with the text of NSAudioCaptureUsageDescription in the app's Info.plist; an
app without that key is refused without a prompt (seen in the system log for a terminal app).
There is no public way to read the answer, and a refusal is not an error: the tap delivers
silence, or no buffers at all, which the stall check above turns into on_lost. status() reads
TCC's private preflight call, which answers without asking; if that ever goes away, it can only
say "granted" once a capture in this process has heard sound, and "undetermined" otherwise
(never "denied", which silence alone cannot prove). request() starts a short capture, which is
what makes macOS ask. Core Audio and the TCC framework load inside the functions."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from ..dictation.recorder import RecorderError

log = logging.getLogger("lyssna.mac.sysaudio")


def _supported(version: str) -> bool:
    """Process taps exist from macOS 14.2."""
    try:
        parts = [int(p) for p in version.split(".")[:2]]
    except ValueError:
        return False
    return tuple(parts + [0] * (2 - len(parts))) >= (14, 2)


AVAILABLE = _supported(platform.mac_ver()[0])

BUFFER_FRAMES = 1024    # asked of the aggregate device: about 21 ms at 48 kHz
MAX_QUEUED = 64         # buffers waiting for the worker (several seconds); older ones are dropped
SILENCE_PEAK = 1e-4     # a chunk whose peak stays under this counts as silence
REQUEST_SECONDS = 1.0   # how long request() keeps its capture open
STALL_SECONDS = 3.0     # no buffer for this long after start counts as a lost capture
CLOSE_TIMEOUT = 2.0     # seconds close() waits for the worker to finish the chunk in hand

_heard = threading.Event()  # a capture in this process has delivered sound: the permission is granted


# -- the permission ----------------------------------------------------------------------------

_TCC_SERVICE = "kTCCServiceAudioCapture"
_tcc: dict | None = None


def _tcc_functions() -> dict:
    """TCCAccessPreflight from the private TCC framework, loaded once; {} where it cannot load."""
    global _tcc
    if _tcc is None:
        found: dict = {}
        try:
            import objc
            from Foundation import NSBundle

            bundle = NSBundle.bundleWithPath_("/System/Library/PrivateFrameworks/TCC.framework")
            if bundle is not None:
                objc.loadBundleFunctions(bundle, found, [("TCCAccessPreflight", b"i@@")])
        except Exception:
            log.debug("the TCC framework did not load", exc_info=True)
            found = {}
        _tcc = found
    return _tcc


def _preflight() -> int | None:
    """TCC's answer for this app: 0 granted, 1 denied, 2 not asked yet; None when unknown."""
    preflight = _tcc_functions().get("TCCAccessPreflight")
    if preflight is None:
        return None
    try:
        return int(preflight(_TCC_SERVICE, None))
    except Exception:
        log.debug("TCCAccessPreflight failed", exc_info=True)
        return None


def status(preflight: Callable[[], int | None] = _preflight) -> str:
    """"granted", "denied", "undetermined" or "unavailable" (older than macOS 14.2) for
    recording the computer's sound. Best effort, see the module docstring: TCC's private
    preflight when it answers, else what this process has heard. `preflight` is for tests."""
    if not AVAILABLE:
        return "unavailable"
    answer = preflight()
    if answer == 0:
        return "granted"
    if answer == 1:
        return "denied"
    if answer is None and _heard.is_set():
        return "granted"
    return "undetermined"


def request(callback: Callable[[bool], None], source: EngineInput | None = None) -> None:
    """Make macOS ask for "System Audio Recording" (it asks only while undetermined) by running
    a capture for REQUEST_SECONDS on a thread of its own. The callback then gets True when the
    answer is known to be yes, False otherwise, on that thread. The user may still be reading
    the prompt by then: ask status() again later. `source` is for tests."""
    if not AVAILABLE:
        callback(False)
        return

    def run() -> None:
        stop = threading.Event()
        inp = source if source is not None else EngineInput()
        try:
            inp.open(lambda chunk, rate: None, stop.set)
            stop.wait(REQUEST_SECONDS)
        except RecorderError:
            log.info("the request capture did not start")
        finally:
            inp.close()
        callback(status() == "granted")

    threading.Thread(target=run, daemon=True, name="lyssna-sysaudio-request").start()


# -- buffers to mono float32 -------------------------------------------------------------------

@dataclass(frozen=True)
class _Format:
    """What the tap delivers: the rate in Hz and the sample type as a numpy dtype string ("<f4",
    "<i2", ">i4"... or "<i3" for packed 24-bit). Whether the channels come interleaved in one
    buffer or one buffer each does not matter here: each buffer carries its channel count."""

    rate: float
    sample: str


# AudioStreamBasicDescription flags and the linear PCM format ID.
_LPCM = int.from_bytes(b"lpcm", "big")
_FLAG_FLOAT, _FLAG_BIG_ENDIAN, _FLAG_SIGNED = 1 << 0, 1 << 1, 1 << 2


def _format_from_asbd(rate: float, format_id: int, flags: int, bits: int) -> _Format:
    """A _Format from the fields of an AudioStreamBasicDescription. Raises ValueError for
    anything other than linear PCM in a sample size numpy can read."""
    if format_id != _LPCM or rate <= 0:
        raise ValueError(f"unsupported audio format {format_id:#x} at {rate} Hz")
    order = ">" if flags & _FLAG_BIG_ENDIAN else "<"
    if flags & _FLAG_FLOAT:
        if bits not in (32, 64):
            raise ValueError(f"unsupported float size {bits}")
        sample = f"{order}f{bits // 8}"
    elif bits == 24:
        sample = f"{order}i3"
    elif bits in (8, 16, 32):
        sample = f"{order}{'i' if flags & _FLAG_SIGNED else 'u'}{bits // 8}"
    else:
        raise ValueError(f"unsupported integer size {bits}")
    return _Format(float(rate), sample)


def _samples(data: bytes, sample: str) -> np.ndarray:
    """One buffer's samples as float32 in -1..1."""
    order, kind, size = sample[0], sample[1], int(sample[2:] or 0)
    if (kind, size) not in {("f", 4), ("f", 8), ("i", 1), ("i", 2), ("i", 3), ("i", 4), ("u", 1), ("u", 2), ("u", 4)}:
        raise ValueError(f"unsupported sample type {sample!r}")
    if kind == "i" and size == 3:  # packed 24-bit: widen each sample to 32 bits
        raw = np.frombuffer(data, dtype=np.uint8)[: len(data) - len(data) % 3].reshape(-1, 3).astype(np.uint32)
        if order == ">":
            raw = raw[:, ::-1]
        value = (raw[:, 0] | (raw[:, 1] << 8) | (raw[:, 2] << 16)).astype(np.int32)
        value = np.where(value >= 1 << 23, value - (1 << 24), value)
        return (value / float(1 << 23)).astype(np.float32)
    dtype = np.dtype(f"{order}{kind}{size}")
    raw = np.frombuffer(data, dtype=dtype, count=len(data) // size)
    if kind == "f":
        return raw.astype(np.float32)
    if kind == "u":
        half = float(1 << (8 * size - 1))
        return ((raw.astype(np.float64) - half) / half).astype(np.float32)
    return (raw.astype(np.float64) / float(1 << (8 * size - 1))).astype(np.float32)


def _to_mono(buffers: list[tuple[bytes, int]], fmt: _Format) -> np.ndarray:
    """The buffers of one IO cycle, each (bytes, channel count), as one mono float32 chunk: all
    channels of all buffers averaged. Interleaved audio comes as one buffer of N channels,
    planar audio as N buffers of one; a buffer of either shape works."""
    columns = []
    for data, channels in buffers:
        x = _samples(data, fmt.sample)
        channels = max(1, int(channels))
        x = x[: len(x) - len(x) % channels]
        columns.append(x.reshape(-1, channels))
    if not columns:
        return np.zeros(0, dtype=np.float32)
    frames = min(c.shape[0] for c in columns)
    total = sum(c.shape[1] for c in columns)
    mono = np.zeros(frames, dtype=np.float32)
    for c in columns:
        mono += c[:frames].sum(axis=1, dtype=np.float32)
    if total > 1:
        mono /= total
    return mono


# -- the input the meeting recorder holds ------------------------------------------------------

_LOST = object()  # the worker's signal that the capture died


class EngineInput:
    """The computer's sound through a process tap. open() starts delivering mono float32 chunks
    at the tap's rate to `on_chunk` (on a worker thread of ours, "lyssna-sysaudio") and returns
    that rate; close() stops the tap and with it the system's recording indicator. `on_lost`
    fires once if the capture dies mid-recording. Safe to open and close again and again.

    `backend` is the part that talks to Core Audio (_TapBackend unless a test passes a fake);
    this class keeps the bookkeeping and the thread handoff, so a late buffer or a second loss
    after close() never gets through."""

    def __init__(self, backend=None):
        self._backend = backend if backend is not None else _TapBackend()
        self._lock = threading.RLock()  # close() can be called from inside on_chunk or on_lost
        self._generation = 0
        self._sink: Callable[[np.ndarray, float], None] | None = None
        self._on_lost: Callable[[], None] | None = None
        self._queue: deque = deque()
        self._wake = threading.Condition(threading.Lock())
        self._worker: threading.Thread | None = None
        self._dropped = 0
        self._last: float | None = None  # when the worker last had a buffer; None until started
        self._got_any = False

    def open(self, on_chunk: Callable[[np.ndarray, float], None], on_lost: Callable[[], None]) -> float:
        if not AVAILABLE:
            raise RecorderError("Recording the computer's sound needs macOS 14.2 or later")
        with self._lock:
            self._generation += 1  # a worker from an earlier open() ends at its next wake-up
            gen = self._generation
            self._sink, self._on_lost = on_chunk, on_lost
            self._dropped = 0
            self._queue = deque()
            worker = threading.Thread(target=self._run, args=(gen, self._queue), daemon=True, name="lyssna-sysaudio")
            self._worker = worker
        with self._wake:
            self._last, self._got_any = None, False
            self._wake.notify_all()
        worker.start()
        try:
            fmt = self._backend.start(lambda buffers, fmt: self._push(gen, (buffers, fmt)), lambda: self._push(gen, _LOST))
        except Exception as e:
            self.close()
            if isinstance(e, RecorderError):
                raise
            log.warning("the computer's sound did not start: %s", type(e).__name__)
            raise RecorderError("The computer's sound could not be recorded") from e
        with self._wake:
            if gen == self._generation:
                self._last = time.monotonic()  # the stall watch starts now
        return float(fmt.rate)

    def close(self) -> None:
        with self._lock:
            self._generation += 1
            self._sink = self._on_lost = None
            worker, self._worker = self._worker, None
        try:
            self._backend.stop()  # the tap and its device go; the recording indicator goes off
        except Exception:
            log.debug("closing the computer's sound failed", exc_info=True)
        with self._wake:
            self._wake.notify_all()
        if worker is not None and worker is not threading.current_thread():
            worker.join(CLOSE_TIMEOUT)

    def _push(self, gen: int, item) -> None:
        """From Core Audio's threads: queue a cycle's buffers (or the loss) for the worker."""
        with self._wake:
            if gen != self._generation:
                return
            queue = self._queue
            if item is not _LOST and len(queue) >= MAX_QUEUED:
                queue.popleft()
                self._dropped += 1
                if self._dropped == 1:
                    log.warning("the computer's sound is arriving faster than it is used; dropping the oldest")
            queue.append(item)
            self._wake.notify()

    def _run(self, gen: int, queue: deque) -> None:
        while True:
            with self._wake:
                while not queue and gen == self._generation:
                    last = self._last
                    if last is not None and time.monotonic() - last > STALL_SECONDS:
                        break
                    self._wake.wait(STALL_SECONDS / 4)
                if gen != self._generation:
                    return
                if queue:
                    item = queue.popleft()
                    self._last, self._got_any = time.monotonic(), True
                else:
                    log.warning("no sound buffers for %.0f s%s", STALL_SECONDS, "" if self._got_any else
                                " since the start: System Audio Recording may not be allowed")
                    item = _LOST
            if item is _LOST:
                self._lost(gen)
                return
            buffers, fmt = item
            try:
                chunk = _to_mono(buffers, fmt)
            except ValueError:
                log.warning("the computer's sound came in a format Lyssna cannot read: %s", fmt.sample)
                self._lost(gen)
                return
            if not chunk.size:
                continue
            if not _heard.is_set() and float(np.max(np.abs(chunk))) > SILENCE_PEAK:
                _heard.set()
            with self._lock:  # held while the sink runs, so nothing arrives once close() has returned
                sink = self._sink
                if gen != self._generation or sink is None:
                    return
                sink(chunk, fmt.rate)

    def _lost(self, gen: int) -> None:
        with self._lock:
            if gen != self._generation or self._sink is None:
                return
            self._generation += 1
            self._sink = None
            on_lost, self._on_lost = self._on_lost, None
            self._worker = None
        log.info("the computer's sound stopped mid-recording")
        try:
            self._backend.stop()
        except Exception:
            log.debug("letting the lost tap go failed", exc_info=True)
        if on_lost is not None:
            on_lost()


# -- Core Audio --------------------------------------------------------------------------------

def _code(name: bytes) -> int:
    return int.from_bytes(name, "big")


_SYSTEM_OBJECT = 1
_SCOPE_GLOBAL = _code(b"glob")
_SCOPE_INPUT = _code(b"inpt")
_ELEMENT_MAIN = 0
_PID_TO_PROCESS = _code(b"id2p")       # kAudioHardwarePropertyTranslatePIDToProcessObject
_PROCESS_LIST = _code(b"prs#")         # kAudioHardwarePropertyProcessObjectList
_DEFAULT_OUTPUT = _code(b"dOut")       # kAudioHardwarePropertyDefaultOutputDevice
_DEVICE_UID = _code(b"uid ")           # kAudioDevicePropertyDeviceUID
_DEVICE_STREAMS = _code(b"stm#")       # kAudioDevicePropertyStreams
_STREAM_FORMAT = _code(b"sfmt")        # kAudioStreamPropertyVirtualFormat
_NOMINAL_RATE = _code(b"nsrt")         # kAudioDevicePropertyNominalSampleRate
_TAP_DESCRIPTION = _code(b"tdsc")      # kAudioTapPropertyDescription
_DEVICE_ALIVE = _code(b"livn")         # kAudioDevicePropertyDeviceIsAlive
_BUFFER_FRAME_SIZE = _code(b"fsiz")    # kAudioDevicePropertyBufferFrameSize
_STREAM_USAGE = _code(b"suse")         # kAudioDevicePropertyIOProcStreamUsage


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


class _ASBD(ctypes.Structure):
    _fields_ = [("mSampleRate", ctypes.c_double), ("mFormatID", ctypes.c_uint32), ("mFormatFlags", ctypes.c_uint32),
                ("mBytesPerPacket", ctypes.c_uint32), ("mFramesPerPacket", ctypes.c_uint32),
                ("mBytesPerFrame", ctypes.c_uint32), ("mChannelsPerFrame", ctypes.c_uint32),
                ("mBitsPerChannel", ctypes.c_uint32), ("mReserved", ctypes.c_uint32)]


class _AudioBuffer(ctypes.Structure):
    _fields_ = [("mNumberChannels", ctypes.c_uint32), ("mDataByteSize", ctypes.c_uint32), ("mData", ctypes.c_void_p)]


class _AudioBufferList(ctypes.Structure):
    _fields_ = [("mNumberBuffers", ctypes.c_uint32), ("mBuffers", _AudioBuffer * 1)]


_IOProc = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(_AudioBufferList),
                           ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
_Listener = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_void_p)

_ca = None


def _core_audio():
    """The CoreAudio framework through ctypes, with the signatures this module calls."""
    global _ca
    if _ca is None:
        lib = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        u32, i32, vp, addr = ctypes.c_uint32, ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(_Address)
        signatures = {
            "AudioObjectGetPropertyDataSize": [u32, addr, u32, vp, ctypes.POINTER(u32)],
            "AudioObjectGetPropertyData": [u32, addr, u32, vp, ctypes.POINTER(u32), vp],
            "AudioObjectSetPropertyData": [u32, addr, u32, vp, u32, vp],
            "AudioObjectAddPropertyListener": [u32, addr, _Listener, vp],
            "AudioObjectRemovePropertyListener": [u32, addr, _Listener, vp],
            "AudioHardwareCreateProcessTap": [vp, ctypes.POINTER(u32)],
            "AudioHardwareDestroyProcessTap": [u32],
            "AudioHardwareCreateAggregateDevice": [vp, ctypes.POINTER(u32)],
            "AudioHardwareDestroyAggregateDevice": [u32],
            "AudioDeviceCreateIOProcID": [u32, _IOProc, vp, ctypes.POINTER(vp)],
            "AudioDeviceDestroyIOProcID": [u32, vp],
            "AudioDeviceStart": [u32, vp],
            "AudioDeviceStop": [u32, vp],
        }
        for name, args in signatures.items():
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, i32
        _ca = lib
    return _ca


def _check(status: int, what: str) -> None:
    if status != 0:
        raise OSError(f"{what} failed with OSStatus {status}")


def _address(selector: int, scope: int = _SCOPE_GLOBAL) -> _Address:
    return _Address(selector, scope, _ELEMENT_MAIN)


def _get(obj: int, selector: int, value, scope: int = _SCOPE_GLOBAL, qualifier=None) -> int:
    """Read one property into the ctypes `value`; returns the OSStatus."""
    size = ctypes.c_uint32(ctypes.sizeof(value))
    qsize, qref = (ctypes.sizeof(qualifier), ctypes.byref(qualifier)) if qualifier is not None else (0, None)
    return _core_audio().AudioObjectGetPropertyData(obj, ctypes.byref(_address(selector, scope)), qsize, qref,
                                                    ctypes.byref(size), ctypes.byref(value))


def _get_ids(obj: int, selector: int, scope: int = _SCOPE_GLOBAL) -> list[int]:
    """A property that is a list of object IDs."""
    ca, address, size = _core_audio(), _address(selector, scope), ctypes.c_uint32(0)
    _check(ca.AudioObjectGetPropertyDataSize(obj, ctypes.byref(address), 0, None, ctypes.byref(size)), "sizing a list")
    ids = (ctypes.c_uint32 * max(1, size.value // 4))()
    if size.value:
        _check(ca.AudioObjectGetPropertyData(obj, ctypes.byref(address), 0, None, ctypes.byref(size), ids), "reading a list")
    return list(ids)[: size.value // 4]


def _get_string(obj: int, selector: int) -> str:
    """A property that is a CFString. Core Audio hands it over retained; it is released here."""
    import objc

    ref = ctypes.c_void_p(None)
    _check(_get(obj, selector, ref), "reading a name")
    if not ref.value:
        raise OSError("an empty name")
    text = str(objc.objc_object(c_void_p=ref.value))
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease(ref)
    return text


def _own_process_object() -> int:
    """Core Audio's object for this process, or 0 while it does not know us."""
    pid, obj = ctypes.c_int32(os.getpid()), ctypes.c_uint32(0)
    return int(obj.value) if _get(_SYSTEM_OBJECT, _PID_TO_PROCESS, obj, qualifier=pid) == 0 else 0


class _TapBackend:
    """The Core Audio side: a tap, a private aggregate device holding it with the default output
    device as its clock, and an IO proc on that device. start() builds them and starts the
    device; stop() takes them down in reverse order. Each piece is remembered as soon as it
    exists, so a start() that fails part-way is undone by the stop() that follows.

    Why the output device is in the aggregate: a tap on its own runs only while some app plays,
    so in a quiet stretch no buffers came at all (measured), and the track would lose its
    timing. With the output device as the clock the IO proc runs all the time and a quiet
    stretch arrives as silence. The aggregate plays nothing on that device: Core Audio zeroes
    the output buffers and the IO proc leaves them so. If that device has inputs of its own (a
    headset's microphone), their buffers come first in each cycle and are skipped."""

    def __init__(self):
        self._lock = threading.RLock()
        self._description = None
        self._tap = 0
        self._device = 0
        self._proc = None           # the IOProcID
        self._proc_fn = None        # the ctypes callback; must live as long as the IO proc
        self._listeners: list[tuple[int, _Address, object]] = []
        self._format: _Format | None = None
        self._skip = 0              # input buffers of the clock device that come before the tap's
        self._excluded = 0          # our process object once it is in the tap's exclusion list

    def start(self, on_data: Callable[[list[tuple[bytes, int]], _Format], None], on_lost: Callable[[], None]) -> _Format:
        with self._lock:
            self.stop()
            try:
                return self._start(on_data, on_lost)
            except Exception:
                self.stop()
                raise

    def _start(self, on_data, on_lost) -> _Format:
        from CoreAudio import CATapDescription, CATapUnmuted
        from Foundation import NSArray, NSDictionary, NSNumber

        ca = _core_audio()
        output = ctypes.c_uint32(0)
        _check(_get(_SYSTEM_OBJECT, _DEFAULT_OUTPUT, output), "finding the output device")
        if not output.value:
            raise RecorderError("No sound output found")
        output_uid = _get_string(output.value, _DEVICE_UID)
        clock_inputs = len(_get_ids(output.value, _DEVICE_STREAMS, _SCOPE_INPUT))

        own = _own_process_object()
        desc = CATapDescription.alloc().initMonoGlobalTapButExcludeProcesses_([own] if own else [])
        desc.setName_("Lyssna meeting")
        desc.setPrivate_(True)
        desc.setMuteBehavior_(CATapUnmuted)  # the user keeps hearing everything
        self._description, self._excluded = desc, own
        tap = ctypes.c_uint32(0)
        _check(ca.AudioHardwareCreateProcessTap(desc.__c_void_p__(), ctypes.byref(tap)), "AudioHardwareCreateProcessTap")
        self._tap = int(tap.value)

        aggregate = NSDictionary.dictionaryWithDictionary_({
            "name": "Lyssna meeting",
            "uid": f"io.github.andresvourakis.lyssna.sysaudio.{uuid.uuid4()}",
            "private": NSNumber.numberWithBool_(True),
            "stacked": NSNumber.numberWithBool_(False),
            "tapautostart": NSNumber.numberWithBool_(True),
            "master": output_uid,
            "subdevices": NSArray.arrayWithArray_([NSDictionary.dictionaryWithDictionary_({"uid": output_uid})]),
            "taps": NSArray.arrayWithArray_([NSDictionary.dictionaryWithDictionary_(
                {"uid": str(desc.UUID().UUIDString()), "drift": NSNumber.numberWithBool_(True)})]),
        })
        device = ctypes.c_uint32(0)
        _check(ca.AudioHardwareCreateAggregateDevice(aggregate.__c_void_p__(), ctypes.byref(device)),
               "AudioHardwareCreateAggregateDevice")
        self._device = int(device.value)
        self._skip = clock_inputs
        self._format = self._read_format()
        frames = ctypes.c_uint32(BUFFER_FRAMES)
        status = ca.AudioObjectSetPropertyData(self._device, ctypes.byref(_address(_BUFFER_FRAME_SIZE)),
                                               0, None, ctypes.sizeof(frames), ctypes.byref(frames))
        if status != 0:
            log.debug("the aggregate kept its own buffer size (OSStatus %d)", status)

        def io(device_id, now, input_data, input_time, output_data, output_time, client) -> int:
            try:
                fmt, skip = self._format, self._skip
                if fmt is None or not input_data:
                    return 0
                abl = input_data.contents
                count = int(abl.mNumberBuffers)
                if count <= skip:
                    return 0
                array = (_AudioBuffer * count).from_address(ctypes.addressof(abl.mBuffers))
                buffers = [(ctypes.string_at(b.mData, b.mDataByteSize), int(b.mNumberChannels))
                           for b in array[skip:] if b.mData and b.mDataByteSize]
                if buffers:
                    on_data(buffers, fmt)
            except Exception:  # never let an exception unwind into Core Audio
                log.debug("the IO proc failed", exc_info=True)
            return 0

        self._proc_fn = _IOProc(io)
        proc = ctypes.c_void_p(None)
        _check(ca.AudioDeviceCreateIOProcID(self._device, self._proc_fn, None, ctypes.byref(proc)), "AudioDeviceCreateIOProcID")
        self._proc = proc
        if clock_inputs:
            self._only_the_tap(clock_inputs)

        self._listen(self._device, _DEVICE_ALIVE, lambda: self._device_changed(on_lost))
        self._listen(self._device, _NOMINAL_RATE, self._format_changed)
        if not own:
            self._listen(_SYSTEM_OBJECT, _PROCESS_LIST, self._exclude_self)

        _check(ca.AudioDeviceStart(self._device, self._proc), "AudioDeviceStart")
        if not own:
            self._exclude_self()  # our IO proc made this process a Core Audio client
        fmt = self._format
        log.info("computer's sound open: %.0f Hz, %s, clocked by the output device (%d of its inputs skipped), %s",
                 fmt.rate, fmt.sample, clock_inputs, "Lyssna excluded" if self._excluded else "Lyssna not excluded yet")
        return fmt

    def _only_the_tap(self, clock_inputs: int) -> None:
        """Turn off the clock device's own inputs for our IO proc, so a headset's microphone is
        never started (on Bluetooth that would switch the headset to its call-quality mode).
        Their buffers then come empty and are skipped anyway."""
        streams = len(_get_ids(self._device, _DEVICE_STREAMS, _SCOPE_INPUT))

        class Usage(ctypes.Structure):  # AudioHardwareIOProcStreamUsage
            _fields_ = [("mIOProc", ctypes.c_void_p), ("mNumberStreams", ctypes.c_uint32),
                        ("mStreamIsOn", ctypes.c_uint32 * streams)]

        usage = Usage(self._proc.value, streams, (ctypes.c_uint32 * streams)(*[int(i >= clock_inputs) for i in range(streams)]))
        status = _core_audio().AudioObjectSetPropertyData(
            self._device, ctypes.byref(_address(_STREAM_USAGE, _SCOPE_INPUT)), 0, None, ctypes.sizeof(usage), ctypes.byref(usage))
        if status != 0:
            log.warning("could not leave the output device's own inputs off (OSStatus %d)", status)

    def _read_format(self) -> _Format:
        """The format of the tap's stream inside the aggregate: what the IO proc receives."""
        streams = _get_ids(self._device, _DEVICE_STREAMS, _SCOPE_INPUT)
        if len(streams) <= self._skip:
            raise OSError(f"the tap's stream is missing ({len(streams)} input streams, {self._skip} from the output device)")
        asbd = _ASBD()
        _check(_get(streams[self._skip], _STREAM_FORMAT, asbd), "reading the tap's format")
        return _format_from_asbd(asbd.mSampleRate, asbd.mFormatID, asbd.mFormatFlags, asbd.mBitsPerChannel)

    def _listen(self, obj: int, selector: int, fn: Callable[[], None]) -> None:
        def listener(obj_id, count, addresses, client) -> int:
            try:
                fn()
            except Exception:
                log.debug("a Core Audio listener failed", exc_info=True)
            return 0

        address, callback = _address(selector), _Listener(listener)
        _check(_core_audio().AudioObjectAddPropertyListener(obj, ctypes.byref(address), callback, None),
               "AudioObjectAddPropertyListener")
        self._listeners.append((obj, address, callback))

    def _device_changed(self, on_lost: Callable[[], None]) -> None:
        alive = ctypes.c_uint32(1)
        if _get(self._device, _DEVICE_ALIVE, alive) != 0 or not alive.value:
            log.warning("the computer's sound device went away")
            on_lost()

    def _format_changed(self) -> None:
        try:
            fmt = self._read_format()
        except (OSError, ValueError):
            log.warning("the computer's sound changed to a format Lyssna cannot read", exc_info=True)
            return
        if fmt != self._format:
            log.info("the computer's sound is now %.0f Hz, %s", fmt.rate, fmt.sample)
        self._format = fmt

    def _exclude_self(self) -> None:
        """Put this process into the tap's exclusion list once Core Audio knows it."""
        if not self._lock.acquire(blocking=False):  # stop() holds it and is taking the tap down
            return
        try:
            if self._excluded or not self._tap or self._description is None:
                return
            own = _own_process_object()
            if not own:
                return
            desc = self._description
            desc.setProcesses_([own])
            ref = ctypes.c_void_p(desc.__c_void_p__().value)
            status = _core_audio().AudioObjectSetPropertyData(
                self._tap, ctypes.byref(_address(_TAP_DESCRIPTION)), 0, None, ctypes.sizeof(ref), ctypes.byref(ref))
            if status == 0:
                self._excluded = own
                log.info("Lyssna's own sound is now left out of the recording")
            else:
                log.warning("could not leave Lyssna's own sound out (OSStatus %d)", status)
        finally:
            self._lock.release()

    def stop(self) -> None:
        with self._lock:
            ca = _ca
            if ca is None:
                return
            device, proc, tap = self._device, self._proc, self._tap
            if device and proc is not None:
                ca.AudioDeviceStop(device, proc)  # first, so no IO proc call runs during the rest
            for obj, address, callback in self._listeners:
                ca.AudioObjectRemovePropertyListener(obj, ctypes.byref(address), callback, None)
            self._listeners = []
            if device and proc is not None:
                ca.AudioDeviceDestroyIOProcID(device, proc)
            if device:
                ca.AudioHardwareDestroyAggregateDevice(device)
            if tap:
                ca.AudioHardwareDestroyProcessTap(tap)  # the system's recording indicator goes off
            self._device, self._proc, self._proc_fn, self._tap = 0, None, None, 0
            self._description, self._format, self._skip, self._excluded = None, None, 0, 0
