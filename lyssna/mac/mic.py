"""The microphone on the Mac: its permission, and the default input device read directly through
Core Audio, at whatever rate and channel count the hardware gives. lyssna.dictation.recorder
turns what this delivers into 16 kHz samples; it reaches this module through lyssna.host.

An IO proc on the device receives the sound. It runs on Core Audio's real-time thread, so it
only copies the buffers and queues them; a worker thread of ours ("lyssna-mic") mixes them down
to mono float32 and hands them on at the rate they were recorded at. The rate conversion happens
in numpy in the recorder. The Core Audio calls go through ctypes, with the layer that
lyssna/mac/sysaudio.py has for the computer's sound.

The device is looked up, opened and let go for every recording. Nothing runs or is kept between
recordings, so the orange indicator goes off after each one.

Why not AVAudioEngine, which this module used up to version 0.6.5: it reaches the microphone
through a private device of its own that joins the default input and output, and once a Bluetooth
headset has come and gone that device can stay broken for the whole process. It failed three
ways, and only a restart of the app cured the first and the last:
- every start failed with avfaudio error 560227702 ('!dev');
- with AirPods as the input, an engine built while the headset's microphone was idle started
  and never called its tap;
- after AirPods were removed, a new engine kept a placeholder format (2 channels, 44100 Hz) for
  the built-in microphone (1 channel, 48000 Hz), so its tap was never made and it was silent.

A start is still not taken as proof of sound: each one is watched, and a microphone that gives
no buffer is opened again (see EngineInput). AVFoundation, used for the permission only, loads
inside the functions."""

from __future__ import annotations

import ctypes
import itertools
import logging
import queue
import threading
from collections.abc import Callable

import numpy as np

from ..dictation.recorder import RecorderError
from .sysaudio import (
    _ASBD,
    _BUFFER_FRAME_SIZE,
    _DEVICE_ALIVE,
    _DEVICE_STREAMS,
    _NOMINAL_RATE,
    _SCOPE_INPUT,
    _STREAM_FORMAT,
    _SYSTEM_OBJECT,
    _address,
    _AudioBuffer,
    _check,
    _code,
    _core_audio,
    _Format,
    _format_from_asbd,
    _get,
    _get_ids,
    _IOProc,
    _Listener,
    _to_mono,
)

log = logging.getLogger("lyssna.mac.mic")

_DEFAULT_INPUT = _code(b"dIn ")  # kAudioHardwarePropertyDefaultInputDevice
_TIME_FLAGS_OFFSET = 56          # of mFlags in an AudioTimeStamp, which starts with mSampleTime
_SAMPLE_TIME_VALID = 1           # kAudioTimeStampSampleTimeValid

# Frames per buffer asked of the device: about 43 ms at 48 kHz. The IO proc needs Python's lock
# before the next buffer is due, or that sound is lost. Measured on an M3 Pro with two other
# Python threads busy all the time: 1024 frames lost 9 % of the sound, 2048 none. AirPods keep
# their own size (480) whatever is asked.
BUFFER_FRAMES = 2048
# A live start delivers its first buffer well within this time. No buffer by then means the
# microphone is not going to give any and is opened again. The margin is wide because a needless
# restart costs the user the audio spoken so far.
FIRST_BUFFER_SECONDS = 0.6
RESTARTS = 2          # captures replaced per open() before the recording ends as a lost device
# An input that goes away or stops being the default before the recording has this much sound is
# replaced by the new default input. macOS is still moving the default input for a moment after a
# headset is taken off, and a recording started then would otherwise end at once.
START_GRACE_SECONDS = 1.0


def _watchdog(delay: float, fn: Callable[[], None]) -> threading.Timer:
    """A daemon timer calling fn after `delay` seconds; tests replace it to fire by hand."""
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.name = "lyssna-mic-watchdog"
    t.start()
    return t


def _default_input() -> int:
    """The system's default input device id, or 0 when there is none or it cannot be read.
    One CoreAudio property read; never raises."""
    try:
        device = ctypes.c_uint32(0)
        if _get(_SYSTEM_OBJECT, _DEFAULT_INPUT, device) != 0:
            return 0
        return int(device.value)
    except Exception:
        log.debug("reading the default input device failed", exc_info=True)
        return 0


def microphone_status() -> str:
    """"granted", "denied" or "undetermined" for this app's microphone access. A device
    restricted by an administrator counts as denied (the user cannot change it)."""
    from AVFoundation import AVCaptureDevice, AVMediaTypeAudio

    status = int(AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio))
    if status == 3:  # AVAuthorizationStatusAuthorized
        return "granted"
    if status == 0:  # AVAuthorizationStatusNotDetermined
        return "undetermined"
    return "denied"  # 1 restricted, 2 denied


def request_microphone(callback: Callable[[bool], None]) -> None:
    """Ask for microphone access (macOS shows its prompt only while undetermined). The
    callback gets True or False, on an arbitrary thread."""
    from AVFoundation import AVCaptureDevice, AVMediaTypeAudio

    AVCaptureDevice.requestAccessForMediaType_completionHandler_(AVMediaTypeAudio, lambda granted: callback(bool(granted)))


# -- one started device ------------------------------------------------------------------------

# Core Audio calls the two functions below for every capture and names the capture by its token,
# so a call that arrives late, for a capture already stopped, finds nothing and does nothing. The
# C callbacks live as long as the module: a late call never lands in freed memory.
_tokens = itertools.count(1)
_captures: dict[int, _Capture] = {}


def _io(device, now, input_data, input_time, output_data, output_time, token) -> int:
    try:
        capture = _captures.get(token)
        if capture is not None and input_data:
            abl = input_data.contents
            array = (_AudioBuffer * int(abl.mNumberBuffers)).from_address(ctypes.addressof(abl.mBuffers))
            buffers = [(ctypes.string_at(b.mData, b.mDataByteSize), int(b.mNumberChannels))
                       for b in array if b.mData and b.mDataByteSize]
            if buffers:
                when = None
                if input_time and ctypes.c_uint32.from_address(input_time + _TIME_FLAGS_OFFSET).value & _SAMPLE_TIME_VALID:
                    when = ctypes.c_double.from_address(input_time).value
                capture.received(buffers, when)
    except Exception:  # never let an exception unwind into Core Audio
        log.debug("the microphone's IO proc failed", exc_info=True)
    return 0


def _property_changed(obj, count, addresses, token) -> int:
    try:
        capture = _captures.get(token)
        if capture is not None:
            capture.changed()
    except Exception:
        log.debug("a microphone listener failed", exc_info=True)
    return 0


_io_proc = _IOProc(_io)
_listener = _Listener(_property_changed)


class _Capture:
    """The default input device, read once from start() to stop(). `events` is a queue that gets
    (capture, buffers, format, sample time) for every IO cycle and (capture, None, None, None)
    when the device is gone or no longer the default input. Core Audio's threads only ever touch
    that queue and the fields here, never a lock, so stop() can wait for them.

    The worker reports each cycle to count(), and report() logs the totals: how much sound came,
    how much Core Audio dropped because the IO proc was late, and whether it was all zeros.

    A start() that fails part-way undoes what it did."""

    def __init__(self, events: queue.SimpleQueue):
        self.device = 0
        self.format: _Format | None = None
        self.heard = False  # a buffer has arrived
        self._events = events
        self._token = next(_tokens)
        self._proc: ctypes.c_void_p | None = None  # the IOProcID
        self._listening: list[tuple[int, object]] = []
        self._seconds = 0.0        # sound received
        self._gaps = 0             # times the sample clock jumped ahead between two cycles
        self._lost_seconds = 0.0   # the sound missing in those jumps
        self._nonzero = False      # some sample was not exactly zero
        self._expected: tuple[_Format, float] | None = None  # the format and sample time the next cycle should have

    def start(self) -> None:
        try:
            self._start()
        except BaseException:
            self.stop()
            raise

    def _start(self) -> None:
        ca = _core_audio()
        _captures[self._token] = self
        self._listen(_SYSTEM_OBJECT, _DEFAULT_INPUT)  # before the read, so no change goes unseen
        device = _default_input()
        if not device:
            raise RecorderError("No microphone found")
        self.device = device
        stream, asbd = self._stream()
        self.format = _format_from_asbd(asbd.mSampleRate, asbd.mFormatID, asbd.mFormatFlags, asbd.mBitsPerChannel)
        frames = ctypes.c_uint32(BUFFER_FRAMES)
        status = ca.AudioObjectSetPropertyData(device, ctypes.byref(_address(_BUFFER_FRAME_SIZE)),
                                               0, None, ctypes.sizeof(frames), ctypes.byref(frames))
        if status != 0:
            log.debug("the microphone kept its own buffer size (OSStatus %d)", status)
        proc = ctypes.c_void_p(None)
        _check(ca.AudioDeviceCreateIOProcID(device, _io_proc, self._token, ctypes.byref(proc)), "AudioDeviceCreateIOProcID")
        self._proc = proc
        self._listen(device, _DEVICE_ALIVE)
        self._listen(device, _NOMINAL_RATE)
        self._listen(stream, _STREAM_FORMAT)
        _check(ca.AudioDeviceStart(device, proc), "AudioDeviceStart")
        log.info("microphone opened: device %s, %.0f Hz, %d channel(s), %s",
                 device, asbd.mSampleRate, asbd.mChannelsPerFrame, self.format.sample)
        self.changed()  # a headset can change its rate while it starts

    def _stream(self) -> tuple[int, _ASBD]:
        """The device's first input stream and its format: what the IO proc receives."""
        streams = _get_ids(self.device, _DEVICE_STREAMS, _SCOPE_INPUT)
        if not streams:
            raise OSError("the input device has no input stream")
        asbd = _ASBD()
        _check(_get(streams[0], _STREAM_FORMAT, asbd), "reading the microphone's format")
        return streams[0], asbd

    def _listen(self, obj: int, selector: int) -> None:
        address = _address(selector)
        _check(_core_audio().AudioObjectAddPropertyListener(obj, ctypes.byref(address), _listener, self._token),
               "AudioObjectAddPropertyListener")
        self._listening.append((obj, address))

    def received(self, buffers: list[tuple[bytes, int]], when: float | None) -> None:
        """On Core Audio's real-time thread: queue one cycle's buffers and its sample time."""
        self.heard = True
        self._events.put((self, buffers, self.format, when))

    def count(self, chunk: np.ndarray, fmt: _Format, when: float | None) -> None:
        """On the worker: add one cycle to the totals."""
        if when is not None and self._expected is not None and self._expected[0] == fmt:
            missing = when - self._expected[1]
            if missing > 1:
                self._gaps += 1
                self._lost_seconds += missing / fmt.rate
        self._expected = None if when is None else (fmt, when + chunk.size)
        self._seconds += chunk.size / fmt.rate
        self._nonzero = self._nonzero or bool(chunk.any())

    def report(self) -> None:
        """Log the totals. Numbers only, never the sound."""
        lost = f" ({self._lost_seconds:.2f} s lost)" if self._gaps else ""
        log.info("microphone closed: device %s, %.1f s received, %d gap%s%s",
                 self.device, self._seconds, self._gaps, "" if self._gaps == 1 else "s", lost)
        if self._seconds and not self._nonzero:
            log.warning("the microphone delivered only silence (every sample zero)")

    def changed(self) -> None:
        """One of the listened properties changed: see what is true of the device now."""
        if not self.device:
            return  # still starting: the default input is about to be read
        alive = ctypes.c_uint32(1)
        if _get(self.device, _DEVICE_ALIVE, alive) != 0 or not alive.value:
            log.info("the microphone (device %s) went away", self.device)
            self._events.put((self, None, None, None))
            return
        default = _default_input()
        if default != self.device:
            log.info("the default input changed from device %s to %s", self.device, default or "none")
            self._events.put((self, None, None, None))
            return
        try:
            _, asbd = self._stream()
            fmt = _format_from_asbd(asbd.mSampleRate, asbd.mFormatID, asbd.mFormatFlags, asbd.mBitsPerChannel)
        except (OSError, ValueError) as e:
            log.warning("the microphone's new format could not be read: %s", e)
            return
        if fmt != self.format:
            log.info("the microphone is now %.0f Hz, %d channel(s), %s", fmt.rate, asbd.mChannelsPerFrame, fmt.sample)
            self.format = fmt

    def stop(self) -> None:
        """Let the device go; the microphone indicator goes off. Safe to call twice."""
        _captures.pop(self._token, None)
        ca = _core_audio()
        proc, self._proc = self._proc, None
        if proc is not None:
            ca.AudioDeviceStop(self.device, proc)
        for obj, address in self._listening:
            ca.AudioObjectRemovePropertyListener(obj, ctypes.byref(address), _listener, self._token)
        self._listening = []
        if proc is not None:
            ca.AudioDeviceDestroyIOProcID(self.device, proc)


class EngineInput:
    """The default microphone. open() starts delivering mono float32 chunks to `on_chunk`, each
    with the rate it was recorded at, on a worker thread of ours ("lyssna-mic"); close() lets
    the microphone go, and nothing is delivered once it has returned. `on_lost` fires once when
    the device goes away or stops being the default input mid-recording, and when the
    microphone never gives sound. The next open() reads the default input again.

    A start that succeeds is not proof of sound. So open() returns at once after a successful
    start, and a watchdog checks FIRST_BUFFER_SECONDS later that a buffer has arrived. If none
    has, the device is let go, looked up and opened again for the same recording (at most
    RESTARTS times); its chunks carry its own rate, which the recorder handles as a rate change.
    If the last one is silent too, or a restart fails, the recording ends as if the device had
    gone (on_lost). An input that changes before the recording has START_GRACE_SECONDS of sound
    is replaced the same way, within the same limit.

    Threads: open(), close(), the watchdog and the worker take the same lock. The worker holds
    it while on_chunk runs, and not while on_lost runs."""

    def __init__(self):
        self._capture: _Capture | None = None
        self._events: queue.SimpleQueue | None = None  # the current recording's; None when closed
        self._sink: Callable[[np.ndarray, float], None] | None = None
        self._on_lost: Callable[[], None] | None = None
        self._lock = threading.RLock()  # close() can be called from inside on_chunk
        self._restarts = 0     # captures replaced during the current open()
        self._received = 0.0   # seconds of sound received during the current open(), over all its captures
        self._timer: threading.Timer | None = None

    def warm(self) -> None:
        """Nothing to prepare: opening the device is all there is, and that turns the microphone on."""

    def open(self, on_chunk: Callable[[np.ndarray, float], None], on_lost: Callable[[], None]) -> float:
        with self._lock:
            self._end()
            self._restarts, self._received = 0, 0.0
            self._sink, self._on_lost = on_chunk, on_lost
            self._events = queue.SimpleQueue()
            threading.Thread(target=self._run, args=(self._events,), daemon=True, name="lyssna-mic").start()
            for attempt in (1, 2):  # a failed start gets one more try
                try:
                    return self._start()
                except RecorderError:
                    self._end()
                    raise
                except Exception as e:
                    log.warning("microphone did not start (attempt %d): %s", attempt, e)
            self._end()
            raise RecorderError("The microphone could not start")

    def close(self) -> None:
        with self._lock:
            self._end()

    def _start(self) -> float:
        """Open the default input for the current recording and watch it; returns its rate."""
        capture = _Capture(self._events)
        capture.start()
        self._capture = capture
        self._timer = _watchdog(FIRST_BUFFER_SECONDS, lambda: self._check(capture))
        return capture.format.rate

    def _release(self) -> None:
        """Cancel the watchdog and let the device go."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        capture, self._capture = self._capture, None
        if capture is not None:
            capture.stop()
            capture.report()

    def _end(self) -> Callable[[], None] | None:
        """End the recording, if there is one; returns its on_lost."""
        self._release()
        events, self._events = self._events, None
        if events is not None:
            events.put(None)  # the worker ends
        on_lost, self._sink, self._on_lost = self._on_lost, None, None
        return on_lost

    def _run(self, events: queue.SimpleQueue) -> None:
        """The worker of one recording: everything Core Audio's threads queued, in order."""
        while (event := events.get()) is not None:
            capture, buffers, fmt, when = event
            chunk = None
            if buffers is not None:
                try:
                    chunk = _to_mono(buffers, fmt)
                except Exception:
                    log.warning("a microphone buffer could not be read (%s)", fmt.sample, exc_info=True)
                    continue
                if not chunk.size:
                    continue
            with self._lock:  # held while the sink runs, so nothing arrives once close() has returned
                if capture is not self._capture:
                    continue  # closed, or already replaced
                if chunk is not None:
                    capture.count(chunk, fmt, when)
                    self._received += chunk.size / fmt.rate
                    try:
                        self._sink(chunk, fmt.rate)
                    except Exception:
                        log.exception("handling a microphone buffer failed")
                    continue
                if self._received >= START_GRACE_SECONDS:
                    on_lost = self._end()
                else:
                    on_lost = self._replace("the input changed as the recording started; opening the new one",
                                            "the input kept changing as the recording started")
            if on_lost is not None:
                on_lost()

    def _check(self, capture: _Capture) -> None:
        """The watchdog of one capture: replace it if it started but gave no sound."""
        with self._lock:
            if capture is not self._capture or capture.heard:
                return  # closed, lost, already replaced, or the sound is there
            on_lost = self._replace(f"no sound from the microphone after {FIRST_BUFFER_SECONDS:.1f} s; starting it again",
                                    f"no sound from the microphone after {RESTARTS} restarts")
        if on_lost is not None:
            on_lost()

    def _replace(self, why: str, given_up: str) -> Callable[[], None] | None:
        """Let the current capture go and open the default input again for the same recording. When
        that fails, or RESTARTS are used up, the recording ends; returns its on_lost, for the
        caller to call without the lock."""
        self._release()
        if self._restarts >= RESTARTS:
            log.warning("%s; ending the recording", given_up)
            return self._end()
        self._restarts += 1
        log.info("%s (restart %d)", why, self._restarts)
        try:
            self._start()
            return None
        except Exception as e:
            log.warning("the microphone did not start again (restart %d): %s; ending the recording", self._restarts, e)
            return self._end()
