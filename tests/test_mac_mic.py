"""The Mac microphone (lyssna/mac/mic.py) without a microphone or AVFoundation: fake
AVFoundation and Foundation modules stand in for the engine and the notification centre, and
the default-input read and the device bind are faked, so this runs on any OS. Covers the bind
to the default input, the rebuild when the default input changes, the one retry when the
engine does not start, and the watchdog that restarts an engine which starts but gives no sound
(its timer is faked too and fired by hand)."""

import sys
import time
import types

import numpy as np
import pytest

from lyssna.dictation.recorder import RecorderError
from lyssna.mac import mic
from lyssna.mac.mic import EngineInput

REAL_WATCHDOG = mic._watchdog  # kept before the fixture replaces it


class FakeError:
    def domain(self):
        return "com.apple.coreaudio.avfaudio"

    def code(self):
        return 560227702


class FakeFormat:
    def __init__(self, rate=48000.0, channels=1):
        self.rate, self.channels = rate, channels

    def sampleRate(self):
        return self.rate

    def channelCount(self):
        return self.channels


class FakeChannel:
    def __init__(self, samples):
        self.samples = samples

    def as_buffer(self, frames):
        return self.samples[:frames].tobytes()


class FakeBuffer:
    def __init__(self, frames=480):
        self.samples = np.full(frames, 0.1, dtype=np.float32)

    def frameLength(self):
        return len(self.samples)

    def floatChannelData(self):
        return [FakeChannel(self.samples)]


class FakeNode:
    def __init__(self, calls, rate=48000.0):
        self.calls = calls
        self.rate = rate
        self.tap = None

    def outputFormatForBus_(self, bus):
        self.calls.append("format")
        return FakeFormat(self.rate)

    def installTapOnBus_bufferSize_format_block_(self, bus, size, fmt, block):
        self.calls.append("tap")
        self.tap = block

    def removeTapOnBus_(self, bus):
        pass


class FakeEngine:
    def __init__(self, world):
        self.world = world
        self.node = FakeNode(world.calls, world.rates.pop(0) if world.rates else 48000.0)
        self.starts = self.stops = self.prepares = 0

    def deliver(self):
        """The audio thread hands the tap one buffer."""
        self.node.tap(FakeBuffer(), None)

    def inputNode(self):
        return self.node

    def prepare(self):
        self.prepares += 1

    def isRunning(self):
        return False

    def startAndReturnError_(self, err):
        self.starts += 1
        if self.world.start_results:
            ok = self.world.start_results.pop(0)
            return (True, None) if ok else (False, FakeError())
        return True, None

    def stop(self):
        self.stops += 1


class World:
    """The fake machine: the engines built, the default input, what the bind returns."""

    def __init__(self):
        self.engines: list[FakeEngine] = []
        self.calls: list[str] = []
        self.default = 91
        self.bind_result = True
        self.start_results: list[bool] = []
        self.rates: list[float] = []     # the rate each new engine reads; 48000 when empty
        self.timers: list[FakeTimer] = []

    def fire(self):
        """Fire the watchdog timers due now (as if FIRST_BUFFER_SECONDS had passed)."""
        due, self.timers = self.timers, []
        for t in due:
            t.fire()


class FakeTimer:
    def __init__(self, delay, fn):
        self.delay, self.fn = delay, fn
        self.cancelled = False

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn()


@pytest.fixture
def world(monkeypatch):
    w = World()

    class AVAudioEngine:
        @staticmethod
        def alloc():
            return AVAudioEngine

        @staticmethod
        def init():
            engine = FakeEngine(w)
            w.engines.append(engine)
            return engine

    class Center:
        def addObserverForName_object_queue_usingBlock_(self, name, obj, queue, block):
            return object()

        def removeObserver_(self, observer):
            pass

    center = Center()
    avf = types.SimpleNamespace(AVAudioEngine=AVAudioEngine, AVAudioEngineConfigurationChangeNotification="changed")
    foundation = types.SimpleNamespace(NSNotificationCenter=types.SimpleNamespace(defaultCenter=lambda: center))
    monkeypatch.setitem(sys.modules, "AVFoundation", avf)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)

    def bind(node, device):
        w.calls.append(("bind", device))
        if isinstance(w.bind_result, Exception):
            raise w.bind_result
        return w.bind_result

    def watchdog(delay, fn):
        t = FakeTimer(delay, fn)
        w.timers.append(t)
        return t

    monkeypatch.setattr(mic, "_default_input", lambda: w.default)
    monkeypatch.setattr(mic, "_bind", bind)
    monkeypatch.setattr(mic, "_watchdog", watchdog)
    return w


def noop(*args):
    pass


# -- the bind --------------------------------------------------------------------------------

def test_the_input_is_bound_to_the_default_device_before_the_format_is_read(world):
    inp = EngineInput()
    assert inp.open(noop, noop) == 48000.0
    assert world.calls.index(("bind", 91)) < world.calls.index("format")
    assert inp._device == 91


@pytest.mark.parametrize("result", [False, RuntimeError("no")])
def test_a_failed_bind_leaves_the_engine_unbound_and_working(world, result):
    world.bind_result = result
    inp = EngineInput()
    assert inp.open(noop, noop) == 48000.0
    assert inp._device == 0
    assert world.engines[0].starts == 1


def test_no_default_input_means_no_bind(world):
    world.default = 0
    inp = EngineInput()
    assert inp.open(noop, noop) == 48000.0
    assert inp._device == 0
    assert not any(isinstance(c, tuple) for c in world.calls)


def test_bind_reads_the_bool_alone_or_from_a_tuple():
    class Unit:
        def __init__(self, result):
            self.result = result

        def setDeviceID_error_(self, device, err):
            return self.result

    class Node:
        def __init__(self, result):
            self.unit = Unit(result)

        def AUAudioUnit(self):
            return self.unit

    assert mic._bind(Node(True), 91) is True
    assert mic._bind(Node((True, None)), 91) is True
    assert mic._bind(Node((False, object())), 91) is False


# -- following the default input ---------------------------------------------------------------

def test_open_rebuilds_when_the_default_input_changed(world):
    inp = EngineInput()
    inp.warm()
    world.default = 120
    inp.open(noop, noop)
    assert len(world.engines) == 2
    assert world.engines[0].starts == 0 and world.engines[1].starts == 1
    assert inp._device == 120


def test_open_keeps_the_engine_when_the_default_input_did_not_change(world):
    inp = EngineInput()
    inp.warm()
    inp.open(noop, noop)
    world.engines[0].deliver()
    inp.close()
    inp.open(noop, noop)
    assert len(world.engines) == 1
    assert world.engines[0].starts == 2


def test_warm_rebuilds_when_the_default_input_changed(world):
    inp = EngineInput()
    inp.warm()
    world.default = 120
    inp.warm()
    assert len(world.engines) == 2
    assert inp._device == 120


def test_an_unbound_engine_is_kept_whatever_the_default_input(world):
    world.bind_result = False
    inp = EngineInput()
    inp.warm()
    world.default = 120
    inp.open(noop, noop)
    assert len(world.engines) == 1


# -- a failed start ----------------------------------------------------------------------------

def test_a_failed_start_is_tried_once_more_on_a_fresh_engine(world, caplog):
    world.start_results = [False, True]
    inp = EngineInput()
    with caplog.at_level("WARNING", logger="lyssna.mac.mic"):
        assert inp.open(noop, noop) == 48000.0
    assert len(world.engines) == 2
    assert world.engines[0].starts == 1 and world.engines[1].starts == 1
    assert inp._sink is noop
    assert "com.apple.coreaudio.avfaudio 560227702" in caplog.text


def test_two_failed_starts_raise_and_clear_the_sink(world):
    world.start_results = [False, False]
    inp = EngineInput()
    with pytest.raises(RecorderError, match="The microphone could not start"):
        inp.open(noop, noop)
    assert len(world.engines) == 2
    assert inp._sink is None
    assert inp._engine is None


# -- an engine that starts but gives no sound ------------------------------------------------------

class Sink:
    def __init__(self):
        self.rates: list[float] = []
        self.lost = 0

    def chunk(self, samples, rate):
        self.rates.append(rate)

    def on_lost(self):
        self.lost += 1


def test_a_silent_start_is_restarted_with_the_same_sink_at_the_new_rate(world, caplog):
    world.rates = [48000.0, 24000.0]
    sink = Sink()
    inp = EngineInput()
    with caplog.at_level("INFO", logger="lyssna.mac.mic"):
        assert inp.open(sink.chunk, sink.on_lost) == 48000.0
        assert world.timers[0].delay == mic.FIRST_BUFFER_SECONDS
        world.fire()  # no buffer from the first engine
    assert len(world.engines) == 2
    assert world.engines[0].stops == 1 and world.engines[1].starts == 1
    assert inp._sink == sink.chunk
    world.engines[1].deliver()
    world.engines[1].deliver()
    assert sink.rates == [24000.0, 24000.0]
    assert sink.lost == 0
    assert "no sound from the microphone after 0.4 s; starting it again (restart 1)" in caplog.text
    world.fire()  # the second engine's watchdog: it gave sound, so nothing happens
    assert len(world.engines) == 2


def test_a_live_start_is_not_restarted(world):
    sink = Sink()
    inp = EngineInput()
    inp.open(sink.chunk, sink.on_lost)
    world.engines[0].deliver()
    world.fire()
    assert len(world.engines) == 1 and world.timers == []
    assert sink.rates == [48000.0] and sink.lost == 0


def test_two_silent_restarts_end_the_recording_once(world, caplog):
    sink = Sink()
    inp = EngineInput()
    inp.open(sink.chunk, sink.on_lost)
    with caplog.at_level("WARNING", logger="lyssna.mac.mic"):
        world.fire()
        world.fire()
        assert sink.lost == 0
        world.fire()  # the last restart gave no sound either
    assert sink.lost == 1
    assert len(world.engines) == 3
    assert inp._sink is None and inp._engine is None
    assert world.timers == []
    assert "no sound from the microphone after 2 restarts" in caplog.text


def test_a_restart_that_does_not_start_ends_the_recording(world):
    sink = Sink()
    inp = EngineInput()
    inp.open(sink.chunk, sink.on_lost)
    world.start_results = [False]
    world.fire()
    assert sink.lost == 1
    assert inp._sink is None and inp._engine is None and world.timers == []


def test_close_before_the_watchdog_means_no_restart(world):
    sink = Sink()
    inp = EngineInput()
    inp.open(sink.chunk, sink.on_lost)
    pending = list(world.timers)
    inp.close()
    assert all(t.cancelled for t in pending)
    for t in pending:
        t.fn()  # even a timer that fired just as close() ran does nothing
    assert len(world.engines) == 1 and sink.lost == 0


def test_a_watchdog_from_an_earlier_recording_does_nothing(world):
    sink = Sink()
    inp = EngineInput()
    inp.open(sink.chunk, sink.on_lost)
    old = world.timers[0]
    world.engines[0].deliver()
    inp.close()
    inp.open(sink.chunk, sink.on_lost)
    old.fn()
    assert len(world.engines) == 1 and sink.lost == 0


def test_close_after_no_sound_forgets_the_engine(world):
    inp = EngineInput()
    inp.open(noop, noop)
    inp.close()
    assert inp._engine is None
    inp.open(noop, noop)
    assert len(world.engines) == 2


def test_close_after_sound_keeps_and_prepares_the_engine(world):
    inp = EngineInput()
    inp.open(noop, noop)
    world.engines[0].deliver()
    prepares = world.engines[0].prepares
    inp.close()
    assert inp._engine is world.engines[0]
    assert world.engines[0].stops == 1 and world.engines[0].prepares == prepares + 1


def test_the_real_watchdog_timer_fires_on_its_own(world, monkeypatch):
    monkeypatch.setattr(mic, "_watchdog", REAL_WATCHDOG)
    monkeypatch.setattr(mic, "FIRST_BUFFER_SECONDS", 0.01)
    inp = EngineInput()
    inp.open(noop, noop)
    deadline = time.monotonic() + 1
    while len(world.engines) < 2 and time.monotonic() < deadline:
        time.sleep(0.005)
    inp.close()
    assert len(world.engines) == 2
