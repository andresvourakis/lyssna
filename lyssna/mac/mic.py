"""The microphone on the Mac: its permission, and AVAudioEngine with a tap on the input node,
at whatever rate and channel count the hardware gives. lyssna.dictation.recorder turns what
this delivers into 16 kHz samples; it reaches this module through lyssna.host.

Each buffer is mixed down to mono in the tap callback and handed on at the hardware rate. The
rate conversion happens in numpy in the recorder rather than in AVAudioConverter, because the
converter's rate conversion only exists in the pull-style
`convertToBuffer:error:withInputFromBlock:` form, whose block returns a buffer through an
out-parameter: fragile across the PyObjC bridge and hard to test.

The engine object is kept between dictations (creating it and its input unit is the slow part
of start-up), but it is stopped after every recording, which releases the microphone so the
orange indicator goes off. When the input device changes mid-recording, AVAudioEngine stops
itself and posts a configuration change: we end the recording there, keep what was captured,
and build a fresh engine next time. AVFoundation loads inside the functions.

The engine's input unit is bound to the system's default input device by hand. Left alone,
AVAudioEngine reaches the microphone through a private device that joins the default input
and output, and once a Bluetooth headset has come and gone that device stays broken for the
whole process: every start fails with avfaudio error 560227702 ('!dev') until a restart.

A start can also succeed and then deliver nothing: with AirPods as the input, an engine built
while the headset's microphone is idle can start cleanly and never call its tap. So every start
is watched, and an engine that gives no sound is replaced (see EngineInput)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import numpy as np

from ..dictation.recorder import RecorderError

log = logging.getLogger("lyssna.mac.mic")

TAP_FRAMES = 1024     # a hint; macOS often delivers bigger buffers (about 0.1 s)
# A live start delivers its first buffer 100 to 200 ms after start (measured on the built-in
# microphone and on AirPods; up to 300 ms counted from before open()). No buffer by this time
# means the engine is dead and is restarted. Twice the slowest live start seen, because a
# needless restart costs the user the audio spoken so far.
FIRST_BUFFER_SECONDS = 0.6
RESTARTS = 2          # dead engines replaced per open() before the recording ends as a lost device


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
        import ctypes

        from .sysaudio import _SYSTEM_OBJECT, _code, _get

        device = ctypes.c_uint32(0)
        if _get(_SYSTEM_OBJECT, _code(b"dIn "), device) != 0:  # kAudioHardwarePropertyDefaultInputDevice
            return 0
        return int(device.value)
    except Exception:
        log.debug("reading the default input device failed", exc_info=True)
        return 0


def _bind(node, device: int) -> bool:
    """Point the input node's unit at `device`. PyObjC hands back the BOOL alone or with the
    error, depending on the bridging."""
    result = node.AUAudioUnit().setDeviceID_error_(device, None)
    if isinstance(result, tuple):
        result = result[0]
    return bool(result)


def _describe(err) -> str:
    """An NSError as "domain code", for the log."""
    if err is None:
        return "unknown"
    try:
        return f"{err.domain()} {int(err.code())}"
    except Exception:
        return type(err).__name__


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



class EngineInput:
    """The default microphone through AVAudioEngine. open() starts delivering mono float32
    chunks at the hardware rate to `on_chunk` (on an audio thread); close() stops the engine
    and with it the microphone. `on_lost` fires when the device goes away mid-recording.

    Measured on an M3 Pro (built-in microphone, 48 kHz): creating the input unit takes about
    150 ms, installing the tap 20 to 50 ms, prepare() about 40 ms, start 45 to 75 ms, and the
    first buffer arrives 100 ms after that (macOS delivers 4800-frame buffers whatever size
    is asked for; the audio in it starts at engine start, so nothing is lost). So the engine,
    its input unit and the tap are built once and the engine is prepared again after every
    recording: start() then only pays for the start itself. A prepared engine does not run
    the device (CoreAudio reports it idle), so the microphone indicator stays off.

    The input unit is bound to the default input device at build (see the module docstring),
    so the engine no longer follows a change of default input by itself: open() and warm()
    build a new one when the default input is not the device the engine was bound to.

    A start that succeeds is not proof of sound. Measured on AirPods: an engine built while the
    headset's microphone is idle reads 48000 Hz, starts in about 25 ms, reports itself running,
    and never delivers a buffer (3 of 10 starts in probes); one built about 1 s later reads the
    device's real 24000 Hz and works. Kept and started again, such an engine fails with avfaudio
    -10868. So open() returns at once after a successful start, as before, and a watchdog checks
    FIRST_BUFFER_SECONDS later that a buffer has arrived. If none has, the engine is dropped and
    a new one is built and started for the same recording (at most RESTARTS times); its chunks
    carry its own rate, which the recorder handles as a rate change. If the last one is silent
    too, or a restart fails, the recording ends as if the device had gone (on_lost). An engine
    that delivered nothing during a recording is dropped at close() rather than kept.

    Threads: open() runs on the dictation worker and warm() on a warm-up thread, so the engine
    was never built on the main thread; the watchdog builds on its own thread the same way, under
    the same lock."""

    def __init__(self):
        self._engine = None
        self._observer = None
        self._rate = 0.0
        self._device = 0  # the input device the engine is bound to; 0 when not bound
        self._sink: Callable[[np.ndarray, float], None] | None = None
        self._on_lost: Callable[[], None] | None = None
        self._lock = threading.RLock()  # a device change can be announced from inside engine.stop()
        self._heard = True     # the engine delivered a buffer since its last start (True before any start)
        self._opened = 0       # bumps on every open() and close(); a watchdog from an older one does nothing
        self._restarts = 0     # silent engines replaced during the current open()
        self._timer: threading.Timer | None = None

    def _build(self) -> None:
        from AVFoundation import AVAudioEngine, AVAudioEngineConfigurationChangeNotification
        from Foundation import NSNotificationCenter

        engine = AVAudioEngine.alloc().init()
        node = engine.inputNode()
        device = _default_input()
        bound = 0
        if device:
            try:
                if _bind(node, device):
                    bound = device
                else:
                    log.warning("binding the microphone to input device %s failed; using the engine's own", device)
            except Exception:
                log.warning("binding the microphone to input device %s failed; using the engine's own", device,
                            exc_info=True)
        else:
            log.warning("no default input device to bind the microphone to; using the engine's own")
        fmt = node.outputFormatForBus_(0)
        rate, channels = float(fmt.sampleRate()), int(fmt.channelCount())
        if rate <= 0 or channels <= 0:
            raise RecorderError("No microphone found")
        log.info("microphone engine built: device %s, %.0f Hz, %d channel(s)", bound or "not bound", rate, channels)

        def tap(buffer, when) -> None:
            sink = self._sink
            frames = int(buffer.frameLength())
            if sink is None or frames <= 0:
                return
            if self._engine is engine:
                self._heard = True
            data = buffer.floatChannelData()
            if data is None:
                return
            n = min(channels, len(data))
            mono = np.frombuffer(data[0].as_buffer(frames), dtype=np.float32).copy()
            for c in range(1, n):
                mono += np.frombuffer(data[c].as_buffer(frames), dtype=np.float32)
            if n > 1:
                mono /= n
            sink(mono, rate)

        def changed(note) -> None:
            # The engine stops itself when the input device changes (unplugged, switched).
            # If it is still running this was some other reconfiguration: ignore it.
            if engine.isRunning():
                return
            with self._lock:
                if self._engine is not engine:
                    return  # an engine already replaced (a silent one restarted): not this recording's
                was_open = self._sink is not None
                self._sink = None
                self._cancel_watchdog()
                self._forget_engine()
                on_lost = self._on_lost
            if was_open and on_lost is not None:
                on_lost()

        node.installTapOnBus_bufferSize_format_block_(0, TAP_FRAMES, fmt, tap)
        engine.prepare()
        self._observer = NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AVAudioEngineConfigurationChangeNotification, engine, None, changed
        )
        self._engine, self._rate, self._device = engine, rate, bound

    def _forget_engine(self) -> None:
        """Drop the engine; the next open() builds a fresh one for whatever device is current."""
        from Foundation import NSNotificationCenter

        engine, self._engine = self._engine, None
        self._device = 0
        if self._observer is not None:
            NSNotificationCenter.defaultCenter().removeObserver_(self._observer)
        self._observer = None
        if engine is not None:
            try:
                engine.inputNode().removeTapOnBus_(0)
                engine.stop()
            except Exception:
                log.debug("releasing the old engine failed", exc_info=True)

    def warm(self) -> None:
        """Build and prepare the engine ahead of time without running the microphone. Needs
        microphone access already granted: creating the input unit otherwise makes macOS ask."""
        with self._lock:
            self._drop_if_moved()
            if self._engine is None:
                self._build()

    def _drop_if_moved(self) -> None:
        """Forget a bound engine when the default input is no longer the device it is bound to."""
        if self._engine is not None and self._device and _default_input() != self._device:
            log.info("the default input device changed; building a new microphone engine")
            self._forget_engine()

    def open(self, on_chunk: Callable[[np.ndarray, float], None], on_lost: Callable[[], None]) -> float:
        with self._lock:
            self._cancel_watchdog()
            self._opened += 1
            self._restarts = 0
            self._drop_if_moved()
            self._on_lost = on_lost
            for attempt in (1, 2):  # a failed start gets one more try on a fresh engine
                if self._engine is None:
                    self._build()
                self._sink = on_chunk
                self._heard = False
                ok, err = self._engine.startAndReturnError_(None)
                if ok:
                    self._arm()
                    return self._rate
                self._sink = None
                self._forget_engine()
                log.warning("microphone did not start (attempt %d): %s", attempt, _describe(err))
            raise RecorderError("The microphone could not start")

    def _arm(self) -> None:
        """Check FIRST_BUFFER_SECONDS from now that the engine just started has given sound."""
        opened = self._opened
        self._timer = _watchdog(FIRST_BUFFER_SECONDS, lambda: self._check(opened))

    def _cancel_watchdog(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _check(self, opened: int) -> None:
        """The watchdog: restart an engine that started but gave no sound, or give up on it."""
        with self._lock:
            if opened != self._opened or self._sink is None or self._heard:
                return  # closed, lost, reopened, or the sound is there
            self._timer = None
            if self._restarts < RESTARTS:
                self._restarts += 1
                log.info("no sound from the microphone after %.1f s; starting it again (restart %d)",
                         FIRST_BUFFER_SECONDS, self._restarts)
                self._forget_engine()
                err = None
                try:
                    self._build()
                    self._heard = False
                    ok, err = self._engine.startAndReturnError_(None)
                except Exception:
                    log.debug("restarting the microphone failed", exc_info=True)
                    ok = False
                if ok:
                    self._arm()
                    return
                log.warning("the microphone did not start again (restart %d): %s; ending the recording",
                            self._restarts, _describe(err))
            else:
                log.warning("no sound from the microphone after %d restarts; ending the recording", RESTARTS)
            self._sink = None
            self._forget_engine()
            on_lost = self._on_lost
        if on_lost is not None:
            on_lost()

    def close(self) -> None:
        with self._lock:
            self._cancel_watchdog()
            self._opened += 1
            self._sink = None
            engine = self._engine
            if engine is None:
                return
            if not self._heard:
                log.info("the microphone gave no sound this recording; building a new engine next time")
                self._forget_engine()
                return
            try:
                engine.stop()     # releases the microphone; the indicator goes off
                engine.prepare()  # ready for a fast start next time, device still idle
            except Exception:
                log.debug("closing the microphone failed", exc_info=True)
                self._forget_engine()
