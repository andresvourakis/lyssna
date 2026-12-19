"""The Mac microphone (lyssna/mac/mic.py) without a microphone or AVFoundation: fake
AVFoundation and Foundation modules stand in for the engine and the notification centre, and
the default-input read and the device bind are faked, so this runs on any OS. Covers the bind
to the default input, the rebuild when the default input changes, and the one retry when the
engine does not start."""

import sys
import types

import pytest

from lyssna.dictation.recorder import RecorderError
from lyssna.mac import mic
from lyssna.mac.mic import EngineInput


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


class FakeNode:
    def __init__(self, calls):
        self.calls = calls

    def outputFormatForBus_(self, bus):
        self.calls.append("format")
        return FakeFormat()

    def installTapOnBus_bufferSize_format_block_(self, bus, size, fmt, block):
        self.calls.append("tap")

    def removeTapOnBus_(self, bus):
        pass


class FakeEngine:
    def __init__(self, world):
        self.world = world
        self.node = FakeNode(world.calls)
        self.starts = self.stops = 0

    def inputNode(self):
        return self.node

    def prepare(self):
        pass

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

    monkeypatch.setattr(mic, "_default_input", lambda: w.default)
    monkeypatch.setattr(mic, "_bind", bind)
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
