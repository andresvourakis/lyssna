"""The Mac microphone (lyssna/mac/mic.py) without a microphone: a fake Core Audio library stands
in for the framework behind the ctypes layer, so the real calls, C callbacks and buffer reads run
on any OS. Covers the formats, the format and device changes mid-recording, the one retry when
the device does not start, the watchdog that opens a silent microphone again (its timer is faked
too and fired by hand), and that nothing stays running or arrives late."""

import ctypes
import struct
import threading
import time

import numpy as np
import pytest

from lyssna.dictation.recorder import RecorderError
from lyssna.mac import mic, sysaudio
from lyssna.mac.mic import EngineInput
from lyssna.mac.sysaudio import _ASBD, _FLAG_FLOAT, _FLAG_SIGNED, _LPCM, _AudioBuffer, _AudioBufferList

REAL_WATCHDOG = mic._watchdog  # kept before the fixture replaces it

SYSTEM = sysaudio._SYSTEM_OBJECT
BUILT_IN, HEADSET = 91, 120
FLOAT, INT = _FLAG_FLOAT, _FLAG_SIGNED


class FakeDevice:
    def __init__(self, rate=48000.0, channels=1, flags=FLOAT, bits=32):
        self.rate, self.channels, self.flags, self.bits = rate, channels, flags, bits
        self.alive = True


class FakeTimer:
    def __init__(self, delay, fn):
        self.delay, self.fn = delay, fn
        self.cancelled = False

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn()


class FakeCoreAudio:
    """The CoreAudio functions the microphone calls, on made-up devices. A device's one input
    stream has the device's id plus 1000."""

    def __init__(self):
        self.devices = {BUILT_IN: FakeDevice(), HEADSET: FakeDevice(rate=24000.0)}
        self.default = BUILT_IN
        self.start_results: list[int] = []         # the OSStatus of each start; 0 when empty
        self.procs: dict[int, tuple] = {}          # IOProcID -> (device, callback, client)
        self.running: list[int] = []               # IOProcIDs started and not stopped
        self.listeners: list[tuple] = []           # (object, selector, callback, client)
        self.opened: list[tuple] = []              # every (device, callback, client) ever started
        self.stops = 0
        self.timers: list[FakeTimer] = []

    # the functions, called with the arguments ctypes would convert

    def AudioObjectGetPropertyDataSize(self, obj, address, qsize, qualifier, size):
        assert address._obj.scope == sysaudio._SCOPE_INPUT
        size._obj.value = 4 if self.devices[obj].channels else 0
        return 0

    def AudioObjectGetPropertyData(self, obj, address, qsize, qualifier, size, out):
        selector = address._obj.selector
        if selector == mic._DEFAULT_INPUT:
            assert obj == SYSTEM
            out._obj.value = self.default
        elif selector == sysaudio._DEVICE_STREAMS:
            out[0] = obj + 1000
        elif selector == sysaudio._STREAM_FORMAT:
            d = self.devices[obj - 1000]
            ctypes.pointer(out._obj)[0] = _ASBD(d.rate, _LPCM, d.flags, 0, 1, 0, d.channels, d.bits, 0)
        elif selector == sysaudio._DEVICE_ALIVE:
            out._obj.value = int(self.devices[obj].alive)
        else:
            raise AssertionError(f"unexpected property {selector:#x}")
        return 0

    def AudioObjectSetPropertyData(self, obj, address, qsize, qualifier, size, value):
        assert address._obj.selector == sysaudio._BUFFER_FRAME_SIZE
        return 0

    def AudioObjectAddPropertyListener(self, obj, address, callback, client):
        self.listeners.append((obj, address._obj.selector, callback, client))
        return 0

    def AudioObjectRemovePropertyListener(self, obj, address, callback, client):
        self.listeners.remove((obj, address._obj.selector, callback, client))
        return 0

    def AudioDeviceCreateIOProcID(self, device, callback, client, proc):
        proc._obj.value = 7000 + len(self.opened) + len(self.procs)
        self.procs[proc._obj.value] = (device, callback, client)
        return 0

    def AudioDeviceDestroyIOProcID(self, device, proc):
        assert proc.value not in self.running
        assert self.procs.pop(proc.value)[0] == device
        return 0

    def AudioDeviceStart(self, device, proc):
        status = self.start_results.pop(0) if self.start_results else 0
        self.opened.append(self.procs[proc.value])
        if status == 0:
            self.running.append(proc.value)
        return status

    def AudioDeviceStop(self, device, proc):
        self.stops += 1
        if proc.value in self.running:
            self.running.remove(proc.value)
        return 0

    # what the tests make happen

    def deliver(self, *buffers, to=-1, when=None):
        """One IO cycle for the start number `to`: each buffer is (array, channels). `when` is the
        cycle's sample time; without it the time stamp says it has none."""
        buffers = buffers or ((np.full(480, 0.5, dtype=np.float32), 1),)
        device, callback, client = self.opened[to]
        data = [x.tobytes() for x, _ in buffers]
        keep = [ctypes.create_string_buffer(d, len(d)) for d in data]
        size = _AudioBufferList.mBuffers.offset + ctypes.sizeof(_AudioBuffer) * len(buffers)
        raw = ctypes.create_string_buffer(size)
        abl = ctypes.cast(raw, ctypes.POINTER(_AudioBufferList))
        abl.contents.mNumberBuffers = len(buffers)
        array = (_AudioBuffer * len(buffers)).from_buffer(raw, _AudioBufferList.mBuffers.offset)
        for i, (_, channels) in enumerate(buffers):
            array[i] = _AudioBuffer(channels, len(data[i]), ctypes.addressof(keep[i]))
        stamp = ctypes.create_string_buffer(struct.pack("<dQdQ24xII", when or 0.0, 0, 0.0, 0, when is not None, 0), 64)
        assert callback(device, None, abl, ctypes.addressof(stamp), None, None, client) == 0

    def notify(self, obj, selector):
        for o, s, callback, client in list(self.listeners):
            if (o, s) == (obj, selector):
                assert callback(obj, 1, None, client) == 0

    def fire(self):
        """Fire the watchdog timers due now (as if FIRST_BUFFER_SECONDS had passed)."""
        due, self.timers = self.timers, []
        for t in due:
            t.fire()

    @property
    def let_go(self):
        """Nothing runs, and nothing of ours is left on any device."""
        return not (self.running or self.procs or self.listeners or mic._captures)


@pytest.fixture
def ca(monkeypatch):
    fake = FakeCoreAudio()

    def watchdog(delay, fn):
        t = FakeTimer(delay, fn)
        fake.timers.append(t)
        return t

    monkeypatch.setattr(sysaudio, "_ca", fake)
    monkeypatch.setattr(mic, "_watchdog", watchdog)
    return fake


class Sink:
    def __init__(self):
        self.chunks: list[np.ndarray] = []
        self.rates: list[float] = []
        self.threads: set[str] = set()
        self.lost = 0

    def chunk(self, samples, rate):
        self.chunks.append(samples)
        self.rates.append(rate)
        self.threads.add(threading.current_thread().name)

    def on_lost(self):
        self.lost += 1


# Enough sound that the recording is past START_GRACE_SECONDS.
A_SECOND = (np.full(48000, 0.5, dtype=np.float32), 1)


def wait_for(condition):
    deadline = time.monotonic() + 2
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.002)


def settle(inp):
    """Wait until the worker has handled everything queued so far."""
    wait_for(lambda: inp._events is None or inp._events.empty())
    time.sleep(0.02)


def opened(sink):
    inp = EngineInput()
    inp.open(sink.chunk, sink.on_lost)
    return inp


# -- a normal recording -------------------------------------------------------------------------

def test_a_recording_delivers_mono_chunks_at_the_device_rate(ca, caplog):
    sink = Sink()
    inp = EngineInput()
    with caplog.at_level("INFO", logger="lyssna.mac.mic"):
        assert inp.open(sink.chunk, sink.on_lost) == 48000.0
    assert ca.timers[0].delay == mic.FIRST_BUFFER_SECONDS
    ca.deliver()
    ca.deliver()
    wait_for(lambda: len(sink.chunks) == 2)
    ca.fire()  # the watchdog: there is sound, so nothing happens
    assert sink.rates == [48000.0, 48000.0] and sink.lost == 0
    assert sink.chunks[0].dtype == np.float32
    assert np.array_equal(sink.chunks[0], np.full(480, 0.5, dtype=np.float32))
    assert sink.threads == {"lyssna-mic"}  # not Core Audio's thread
    assert len(ca.opened) == 1 and ca.timers == []
    assert "microphone opened: device 91, 48000 Hz, 1 channel(s)" in caplog.text
    inp.close()


@pytest.mark.parametrize("device, buffers, expected", [
    (FakeDevice(channels=2), [(np.array([0.5, 0.1, -0.5, -0.1], dtype="<f4"), 2)], [0.3, -0.3]),
    (FakeDevice(channels=2), [(np.array([0.5, -0.5], dtype="<f4"), 1), (np.array([0.1, -0.1], dtype="<f4"), 1)], [0.3, -0.3]),
    (FakeDevice(flags=INT, bits=16), [(np.array([16384, -32768], dtype="<i2"), 1)], [0.5, -1.0]),
    (FakeDevice(flags=INT, bits=32, channels=2), [(np.array([1 << 30, 0, -(1 << 30), 0], dtype="<i4"), 2)], [0.25, -0.25]),
    (FakeDevice(flags=INT, bits=24), [(np.array([0, 0, 0x40, 0, 0, 0xC0], dtype=np.uint8), 1)], [0.5, -0.5]),
], ids=["interleaved", "one buffer per channel", "16 bit", "32 bit stereo", "24 bit"])
def test_every_format_comes_out_as_mono_float32(ca, device, buffers, expected):
    ca.devices[BUILT_IN] = device
    sink = Sink()
    inp = opened(sink)
    ca.deliver(*buffers)
    wait_for(lambda: sink.chunks)
    inp.close()
    assert sink.chunks[0].dtype == np.float32
    assert sink.chunks[0] == pytest.approx(expected)


def test_close_stops_and_destroys_and_nothing_arrives_after_it(ca):
    sink = Sink()
    inp = opened(sink)
    ca.deliver()
    wait_for(lambda: sink.chunks)
    pending = list(ca.timers)
    assert ca.running and not ca.let_go
    inp.close()
    assert ca.stops == 1 and ca.let_go
    assert all(t.cancelled for t in pending)
    ca.deliver()  # a cycle that was already under way
    time.sleep(0.02)
    assert len(sink.chunks) == 1 and sink.lost == 0
    inp.close()  # twice does no harm
    assert ca.stops == 1


def test_close_from_inside_the_chunk_callback(ca):
    inp = EngineInput()
    inp.open(lambda chunk, rate: inp.close(), lambda: None)
    ca.deliver()
    wait_for(lambda: ca.let_go)


def test_the_worker_ends_with_the_recording(ca):
    inp = opened(Sink())
    inp.close()
    wait_for(lambda: not any(t.name == "lyssna-mic" for t in threading.enumerate()))


def test_every_open_reads_the_default_input_again(ca):
    sink = Sink()
    inp = opened(sink)
    inp.close()
    ca.default = HEADSET
    assert inp.open(sink.chunk, sink.on_lost) == 24000.0
    ca.deliver()
    wait_for(lambda: sink.rates == [24000.0])
    inp.close()
    assert [device for device, _, _ in ca.opened] == [BUILT_IN, HEADSET]


def test_warm_does_not_touch_the_microphone(ca):
    EngineInput().warm()
    assert ca.opened == [] and ca.let_go


# -- a start that fails ---------------------------------------------------------------------------

def test_a_failed_start_is_tried_once_more(ca, caplog):
    ca.start_results = [560227702, 0]
    inp = EngineInput()
    with caplog.at_level("WARNING", logger="lyssna.mac.mic"):
        assert inp.open(lambda *a: None, lambda: None) == 48000.0
    assert len(ca.opened) == 2 and len(ca.running) == 1 and len(ca.procs) == 1
    assert "AudioDeviceStart failed with OSStatus 560227702" in caplog.text
    inp.close()
    assert ca.let_go


def test_two_failed_starts_raise_and_leave_nothing(ca):
    ca.start_results = [-1, -1]
    with pytest.raises(RecorderError, match="The microphone could not start"):
        EngineInput().open(lambda *a: None, lambda: None)
    assert len(ca.opened) == 2 and ca.let_go and ca.timers == []


def test_no_default_input_raises(ca):
    ca.default = 0
    with pytest.raises(RecorderError, match="No microphone found"):
        EngineInput().open(lambda *a: None, lambda: None)
    assert ca.opened == [] and ca.let_go


# -- changes during a recording -------------------------------------------------------------------

@pytest.mark.parametrize("obj, selector", [(BUILT_IN, sysaudio._NOMINAL_RATE), (BUILT_IN + 1000, sysaudio._STREAM_FORMAT)])
def test_a_format_change_changes_the_delivered_rate(ca, obj, selector):
    sink = Sink()
    inp = opened(sink)
    ca.deliver()
    ca.devices[BUILT_IN].rate = 16000.0
    ca.notify(obj, selector)
    ca.deliver()
    wait_for(lambda: len(sink.rates) == 2)
    assert sink.rates == [48000.0, 16000.0] and sink.lost == 0
    assert len(ca.opened) == 1
    inp.close()


def test_a_format_that_cannot_be_read_keeps_the_last_one(ca, caplog):
    sink = Sink()
    inp = opened(sink)
    ca.devices[BUILT_IN].rate = 0.0  # a device in the middle of a change
    ca.notify(BUILT_IN, sysaudio._NOMINAL_RATE)
    ca.deliver()
    wait_for(lambda: sink.rates == [48000.0])
    assert "new format could not be read" in caplog.text and sink.lost == 0
    inp.close()


def change_default(ca):
    ca.default = HEADSET
    ca.notify(SYSTEM, mic._DEFAULT_INPUT)


def remove_device(ca):
    ca.devices[BUILT_IN].alive = False
    ca.default = HEADSET
    ca.notify(BUILT_IN, sysaudio._DEVICE_ALIVE)
    ca.notify(SYSTEM, mic._DEFAULT_INPUT)


@pytest.mark.parametrize("change", [change_default, remove_device])
def test_a_lost_device_ends_the_recording_once(ca, change):
    sink = Sink()
    inp = opened(sink)
    ca.deliver(A_SECOND)
    change(ca)
    wait_for(lambda: sink.lost)
    time.sleep(0.02)
    assert sink.lost == 1 and len(sink.chunks) == 1  # what was recorded before the change is kept
    assert ca.let_go
    ca.fire()
    assert sink.lost == 1 and len(ca.opened) == 1
    assert inp.open(sink.chunk, sink.on_lost) == 24000.0  # the next recording uses the new default
    inp.close()


@pytest.mark.parametrize("change", [change_default, remove_device])
def test_a_change_as_the_recording_starts_is_followed(ca, caplog, change):
    sink = Sink()
    with caplog.at_level("INFO", logger="lyssna.mac.mic"):
        inp = opened(sink)
        first_timer = ca.timers[0]
        ca.deliver()
        change(ca)
        wait_for(lambda: len(ca.opened) == 2)
        settle(inp)
    assert [device for device, _, _ in ca.opened] == [BUILT_IN, HEADSET]
    assert len(ca.running) == 1 and len(ca.procs) == 1
    first_timer.fn()  # the first capture's watchdog, late: the new capture gets its own time
    assert len(ca.opened) == 2
    ca.deliver(to=0)  # a late cycle of the first device
    ca.deliver()
    wait_for(lambda: len(sink.chunks) == 2)
    settle(inp)
    assert sink.rates == [48000.0, 24000.0] and sink.lost == 0
    assert "the input changed as the recording started; opening the new one (restart 1)" in caplog.text
    inp.close()
    assert ca.let_go


def test_an_input_that_keeps_changing_ends_the_recording_once(ca, caplog):
    sink = Sink()
    inp = opened(sink)
    for n in range(mic.RESTARTS):
        ca.default = HEADSET if n % 2 == 0 else BUILT_IN
        ca.notify(SYSTEM, mic._DEFAULT_INPUT)
        wait_for(lambda n=n: len(ca.opened) == n + 2)
        settle(inp)
        assert sink.lost == 0
    ca.default = HEADSET
    ca.notify(SYSTEM, mic._DEFAULT_INPUT)
    wait_for(lambda: sink.lost)
    time.sleep(0.02)
    assert sink.lost == 1 and len(ca.opened) == 1 + mic.RESTARTS and ca.let_go
    assert "the input kept changing as the recording started; ending the recording" in caplog.text


def test_changes_and_silent_starts_share_the_limit(ca):
    sink = Sink()
    inp = opened(sink)
    ca.fire()
    change_default(ca)
    wait_for(lambda: len(ca.opened) == 3)
    settle(inp)
    ca.fire()
    assert sink.lost == 1 and len(ca.opened) == 3 and ca.let_go


def test_a_new_input_that_does_not_start_ends_the_recording_once(ca):
    sink = Sink()
    opened(sink)
    ca.start_results = [-1]
    change_default(ca)
    wait_for(lambda: sink.lost)
    time.sleep(0.02)
    assert sink.lost == 1 and ca.let_go


def test_the_sound_of_every_input_counts_toward_the_start(ca):
    sink = Sink()
    inp = opened(sink)
    ca.deliver((A_SECOND[0][:28800], 1))  # 0.6 s
    change_default(ca)
    wait_for(lambda: len(ca.opened) == 2)
    settle(inp)
    ca.deliver((A_SECOND[0][:12000], 1))  # 0.5 s at the headset's 24000 Hz
    ca.default = BUILT_IN
    ca.notify(SYSTEM, mic._DEFAULT_INPUT)
    wait_for(lambda: sink.lost)
    assert sink.lost == 1 and len(ca.opened) == 2 and ca.let_go


def test_a_default_input_notice_without_a_change_does_nothing(ca):
    sink = Sink()
    inp = opened(sink)
    ca.notify(SYSTEM, mic._DEFAULT_INPUT)
    ca.deliver()
    wait_for(lambda: sink.chunks)
    assert sink.lost == 0 and ca.running
    inp.close()


def test_on_lost_can_close_the_input(ca):
    lost = []
    inp = EngineInput()
    inp.open(lambda *a: None, lambda: (inp.close(), lost.append(1)))  # what the recorder does
    ca.deliver(A_SECOND)
    change_default(ca)
    wait_for(lambda: lost)
    assert ca.let_go


def test_a_listener_from_an_earlier_recording_does_nothing(ca):
    sink = Sink()
    inp = opened(sink)
    _, _, callback, client = ca.listeners[0]
    inp.close()
    inp.open(sink.chunk, sink.on_lost)
    ca.default = HEADSET
    assert callback(SYSTEM, 1, None, client) == 0
    settle(inp)
    assert sink.lost == 0 and ca.running
    inp.close()


# -- a microphone that starts but gives no sound ----------------------------------------------------

def test_a_silent_start_is_opened_again_and_reads_the_device_again(ca, caplog):
    sink = Sink()
    with caplog.at_level("INFO", logger="lyssna.mac.mic"):
        inp = opened(sink)
        ca.default = HEADSET  # changed without a notice
        ca.fire()  # no buffer from the first start
    assert "no sound from the microphone after 0.6 s; starting it again (restart 1)" in caplog.text
    assert [device for device, _, _ in ca.opened] == [BUILT_IN, HEADSET]
    assert len(ca.running) == 1 and len(ca.procs) == 1
    ca.deliver(to=0)  # a late cycle of the start that was replaced
    ca.deliver()
    wait_for(lambda: sink.chunks)
    settle(inp)
    assert sink.rates == [24000.0] and sink.lost == 0
    ca.fire()  # the second start's watchdog: it gave sound, so nothing happens
    assert len(ca.opened) == 2
    inp.close()


def test_silence_after_the_restarts_ends_the_recording_once(ca, caplog):
    sink = Sink()
    opened(sink)
    for _ in range(mic.RESTARTS):
        ca.fire()
        assert sink.lost == 0
    ca.fire()  # the last restart gave no sound either
    assert sink.lost == 1
    assert len(ca.opened) == 1 + mic.RESTARTS
    assert ca.let_go and ca.timers == []
    assert "no sound from the microphone after 2 restarts" in caplog.text


def test_a_restart_that_does_not_start_ends_the_recording(ca):
    sink = Sink()
    opened(sink)
    ca.start_results = [-1]
    ca.fire()
    assert sink.lost == 1
    assert ca.let_go and ca.timers == []


def test_a_watchdog_from_an_earlier_recording_does_nothing(ca):
    sink = Sink()
    inp = opened(sink)
    old = ca.timers[0]
    inp.close()
    old.fn()  # fired just as close() ran
    assert len(ca.opened) == 1
    inp.open(sink.chunk, sink.on_lost)
    old.fn()
    assert len(ca.opened) == 2 and sink.lost == 0
    inp.close()


def test_the_real_watchdog_timer_fires_on_its_own(ca, monkeypatch):
    monkeypatch.setattr(mic, "_watchdog", REAL_WATCHDOG)
    monkeypatch.setattr(mic, "FIRST_BUFFER_SECONDS", 0.01)
    sink = Sink()
    opened(sink)
    wait_for(lambda: sink.lost == 1)
    assert len(ca.opened) == 1 + mic.RESTARTS and ca.let_go


# -- the closing log line ---------------------------------------------------------------------------

ZEROS = (np.zeros(480, dtype=np.float32), 1)


@pytest.fixture
def closing(ca, caplog):
    """Record cycles at the given sample times, close, and return the log."""
    def record(*times, buffer=None):
        sink = Sink()
        with caplog.at_level("INFO", logger="lyssna.mac.mic"):
            inp = opened(sink)
            for when in times:
                ca.deliver(*([buffer] if buffer else []), when=when)
            wait_for(lambda: len(sink.chunks) == len(times))
            inp.close()
        return caplog.text
    return record


def test_contiguous_sample_times_are_no_gap(closing):
    text = closing(*(1000.0 + 480 * i for i in range(100)))
    assert "microphone closed: device 91, 1.0 s received, 0 gaps\n" in text
    assert "only silence" not in text  # sound arrived


def test_one_frame_of_jitter_is_no_gap(closing):
    assert "0 gaps\n" in closing(0.0, 481.0, 961.0)


def test_lost_audio_is_counted(closing):
    # 480 frames expected at each step; 2400 (0.05 s) and then 480 (0.01 s) are missing
    text = closing(0.0, 480.0, 3360.0, 3840.0, 4800.0)
    assert "2 gaps (0.06 s lost)" in text


def test_one_gap_is_singular(closing):
    assert "1 gap (0.01 s lost)" in closing(0.0, 960.0)


def test_cycles_without_a_sample_time_are_no_gap(closing):
    assert "0 gaps\n" in closing(0.0, None, 48000.0)


def test_a_format_change_is_no_gap(ca, caplog):
    sink = Sink()
    with caplog.at_level("INFO", logger="lyssna.mac.mic"):
        inp = opened(sink)
        ca.deliver(when=0.0)
        ca.devices[BUILT_IN].rate = 24000.0
        ca.notify(BUILT_IN, sysaudio._NOMINAL_RATE)
        ca.deliver(when=90000.0)  # the device's clock starts somewhere else at the new rate
        ca.deliver(when=90480.0)
        ca.deliver(when=93360.0)  # and is followed from there: 2400 frames at 24000 Hz are missing
        wait_for(lambda: len(sink.chunks) == 4)
        inp.close()
    assert "1 gap (0.10 s lost)" in caplog.text


def test_a_replaced_silent_start_gets_its_own_line_and_is_no_gap(ca, caplog):
    sink = Sink()
    with caplog.at_level("INFO", logger="lyssna.mac.mic"):
        inp = opened(sink)
        ca.fire()
        ca.deliver(when=500000.0)
        wait_for(lambda: sink.chunks)
        inp.close()
    assert caplog.text.count("microphone closed") == 2
    assert caplog.text.count("0.0 s received, 0 gaps\n") == 2
    assert "only silence" not in caplog.text  # no buffer at all is the watchdog's to report


def test_a_lost_device_logs_the_closing_line_once(ca, caplog):
    sink = Sink()
    with caplog.at_level("INFO", logger="lyssna.mac.mic"):
        inp = opened(sink)
        ca.deliver(A_SECOND)
        change_default(ca)
        wait_for(lambda: sink.lost)
        inp.close()
    assert caplog.text.count("microphone closed") == 1


def test_an_all_zero_recording_is_noted(closing, caplog):
    assert "the microphone delivered only silence (every sample zero)" in closing(0.0, 480.0, buffer=ZEROS)
    assert [r.levelname for r in caplog.records if "only silence" in r.message] == ["WARNING"]


def test_zeros_before_the_sound_are_not_noted(ca, caplog):
    sink = Sink()
    inp = opened(sink)
    ca.deliver(ZEROS)
    ca.deliver()
    wait_for(lambda: len(sink.chunks) == 2)
    inp.close()
    assert "only silence" not in caplog.text
