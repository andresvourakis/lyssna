"""The Windows computer sound (lyssna/win/sysaudio.py) without WASAPI: the format conversion, the
permission answer, and the open, close, lost, stall, reopen and timing bookkeeping of its worker
thread on a fake capture. Nothing here opens a real device; the real capture is proven on
GitHub's Windows machine by scripts/check_meeting_win.py (.github/workflows/windows-meeting.yml)."""

import queue
import threading
import time

import numpy as np
import pytest

from lyssna.dictation.recorder import RecorderError
from lyssna.win import sysaudio
from lyssna.win.sysaudio import EngineInput, _Format, _Gone, _sample_type, _to_mono

STEREO_48K = _Format(48000, 2, "i2", "process", "fake")
SECOND = 10_000_000  # 100 ns units


@pytest.fixture(autouse=True)
def available(monkeypatch):
    """Every test runs as if on Windows, with short waits."""
    monkeypatch.setattr(sysaudio, "AVAILABLE", True)
    monkeypatch.setattr(sysaudio, "POLL", 0.005)


def int16_stereo(left, right=None) -> bytes:
    left = np.asarray(left, dtype=np.int16)
    right = left if right is None else np.asarray(right, dtype=np.int16)
    return np.column_stack((left, right)).tobytes()


class FakeCapture:
    """Stands in for _WasapiBackend: records which thread called what, hands out the packets a
    test queues, and fails, moves or stalls on request."""

    def __init__(self, fmt=STEREO_48K, continuous=True):
        self.fmt, self.continuous = fmt, continuous
        self.calls: list[str] = []
        self.threads: set[str] = set()
        self.packets: queue.Queue = queue.Queue()
        self.start_errors: list[Exception] = []  # raised by the next starts, in order
        self.read_error: Exception | None = None
        self.move = False
        self.now = 5 * SECOND  # the performance counter, in 100 ns

    def _note(self, name):
        self.calls.append(name)
        self.threads.add(threading.current_thread().name)

    def start(self):
        self._note("start")
        if self.start_errors:
            raise self.start_errors.pop(0)
        return self.fmt

    def read(self, timeout):
        if self.read_error is not None:
            e, self.read_error = self.read_error, None
            raise e
        try:
            return [self.packets.get(timeout=timeout)]
        except queue.Empty:
            return []

    def moved(self):
        moved, self.move = self.move, False
        return moved

    def stop(self):
        self._note("stop")

    def finish(self):
        self._note("finish")

    def clock(self):
        return self.now

    def feed(self, data, frames=None, at=0):
        self.packets.put((data, frames if frames is not None else len(data) // self.fmt.block, at))


class Sink:
    def __init__(self):
        self.chunks: list[tuple[np.ndarray, float]] = []
        self.lost = 0
        self.got = threading.Event()

    def __call__(self, chunk, rate):
        self.chunks.append((chunk, rate))
        self.got.set()

    def on_lost(self):
        self.lost += 1

    def samples(self) -> np.ndarray:
        return np.concatenate([c for c, _ in self.chunks]) if self.chunks else np.zeros(0, dtype=np.float32)


def wait_for(predicate, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


# -- the conversion ---------------------------------------------------------------------------

def test_the_sample_types_windows_hands_out():
    assert _sample_type(1, 16) == "i2" and _sample_type(1, 24) == "i3" and _sample_type(1, 32) == "i4"
    assert _sample_type(1, 8) == "u1" and _sample_type(3, 32) == "f4"
    assert _sample_type(0xFFFE, 32, subformat=3) == "f4"  # WAVE_FORMAT_EXTENSIBLE, float: the usual mix format
    assert _sample_type(0xFFFE, 32, subformat=1) == "i4"
    for tag, bits in ((3, 16), (1, 12), (0x55, 16)):
        with pytest.raises(ValueError):
            _sample_type(tag, bits)


def test_int16_stereo_averages_the_channels():
    out = _to_mono(int16_stereo([16384, -32768, 8192], [0, 32767, 8192]), STEREO_48K)
    assert out.dtype == np.float32
    assert out.tolist() == pytest.approx([0.25, -0.5 / 32768, 0.25])


def test_float_and_24_and_32_bit_and_8_bit():
    floats = np.array([1.0, 0.0, -0.5, -0.5], dtype="<f4").tobytes()
    assert _to_mono(floats, _Format(48000, 2, "f4")).tolist() == pytest.approx([0.5, -0.5])
    packed = bytes([0x00, 0x00, 0x40, 0x00, 0x00, 0xC0])  # +0.5 and -0.5 in packed 24-bit
    assert _to_mono(packed, _Format(48000, 1, "i3")).tolist() == pytest.approx([0.5, -0.5])
    wide = np.array([1 << 30, -(1 << 30)], dtype="<i4").tobytes()
    assert _to_mono(wide, _Format(44100, 1, "i4")).tolist() == pytest.approx([0.5, -0.5])
    assert _to_mono(bytes([128, 192, 64]), _Format(8000, 1, "u1")).tolist() == pytest.approx([0.0, 0.5, -0.5])


def test_a_partial_frame_is_dropped():
    data = int16_stereo([16384, 16384]) + b"\x01\x02"
    assert len(_to_mono(data, STEREO_48K)) == 2


# -- the permission --------------------------------------------------------------------------

def test_windows_asks_nothing(monkeypatch):
    assert sysaudio.status() == "granted"
    answers = []
    sysaudio.request(answers.append)
    assert answers == [True]
    monkeypatch.setattr(sysaudio, "AVAILABLE", False)
    assert sysaudio.status() == "unavailable"
    sysaudio.request(answers.append)
    assert answers == [True, False]


def test_off_windows_open_fails_with_a_short_reason(monkeypatch):
    monkeypatch.setattr(sysaudio, "AVAILABLE", False)
    with pytest.raises(RecorderError, match="needs Windows"):
        EngineInput(FakeCapture()).open(lambda c, r: None, lambda: None)


# -- open, read, close -----------------------------------------------------------------------

def test_open_returns_the_rate_and_delivers_mono_chunks_on_the_worker():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    threads = []
    assert inp.open(lambda c, r: (threads.append(threading.current_thread().name), sink(c, r)), sink.on_lost) == 48000.0
    capture.feed(int16_stereo([16384] * 480, [0] * 480), at=capture.now)
    assert sink.got.wait(2)
    chunk, rate = sink.chunks[0]
    assert rate == 48000.0 and chunk.dtype == np.float32 and chunk.shape == (480,)
    assert chunk.tolist() == pytest.approx([0.25] * 480)
    assert threads[0] == "lyssna-sysaudio"
    inp.close()
    assert capture.calls == ["start", "stop", "finish"]
    assert capture.threads == {"lyssna-sysaudio"}  # COM objects are made and let go on the worker only


def test_close_lets_the_device_go_before_it_returns_and_nothing_comes_after():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    inp.close()
    assert capture.calls[-2:] == ["stop", "finish"]
    capture.feed(int16_stereo([1000] * 480))
    time.sleep(0.05)
    assert sink.chunks == [] and sink.lost == 0
    inp.close()  # twice is harmless


def test_open_and_close_again_and_again():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    for _ in range(3):
        inp.open(sink, sink.on_lost)
        inp.close()
    assert capture.calls == ["start", "stop", "finish"] * 3


def test_a_second_open_ends_the_first_capture_first():
    capture, first, second = FakeCapture(), Sink(), Sink()
    inp = EngineInput(capture)
    inp.open(first, first.on_lost)
    inp.open(second, second.on_lost)
    assert capture.calls == ["start", "stop", "finish", "start"]
    capture.feed(int16_stereo([1000] * 480), at=capture.now)
    assert second.got.wait(2) and first.chunks == []
    inp.close()


def test_a_start_that_fails_is_a_short_error_and_lets_everything_go():
    capture = FakeCapture()
    capture.start_errors = [OSError("Initialize failed with HRESULT 0x88890008")]
    with pytest.raises(RecorderError, match="could not be recorded"):
        EngineInput(capture).open(lambda c, r: None, lambda: None)
    assert capture.calls == ["start", "stop", "finish"]
    capture.start_errors = [RecorderError("No sound output found")]
    with pytest.raises(RecorderError, match="No sound output found"):
        EngineInput(capture).open(lambda c, r: None, lambda: None)


def test_close_from_inside_on_chunk_does_not_hang():
    capture = FakeCapture()
    inp = EngineInput(capture)
    done = threading.Event()

    def sink(chunk, rate):
        inp.close()
        done.set()

    inp.open(sink, lambda: None)
    capture.feed(int16_stereo([1000] * 48))
    assert done.wait(2)
    assert wait_for(lambda: capture.calls[-1:] == ["finish"])


def test_silent_buffers_arrive_as_zeros():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    capture.feed(None, frames=480, at=capture.now)
    assert sink.got.wait(2)
    assert sink.chunks[0][0].tolist() == [0.0] * 480
    inp.close()


# -- timing ------------------------------------------------------------------------------------

def test_a_quiet_stretch_with_no_buffers_is_filled_with_silence():
    """Endpoint loopback sends nothing while nothing plays: the first sound half a second in
    must land half a second into the track, as the microphone heard it."""
    capture, sink = FakeCapture(continuous=False), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    start = capture.now
    capture.now = start + SECOND  # a second has passed by the time the sound is read
    capture.feed(int16_stereo([16384] * 480), at=start + SECOND // 2)
    assert sink.got.wait(2)
    samples = sink.samples()
    assert samples.size == 24000 + 480
    assert not samples[:24000].any() and samples[24000:].tolist() == pytest.approx([0.5] * 480)
    inp.close()


def test_small_jitter_and_nonsense_times_are_not_filled():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    start = capture.now
    capture.now = start + 10 * SECOND
    capture.feed(int16_stereo([1000] * 480), at=start + SECOND // 20)   # 50 ms late: jitter, kept as it is
    capture.feed(int16_stereo([1000] * 480), at=start + 100 * SECOND)   # in the future: a bad time, ignored
    capture.feed(int16_stereo([1000] * 480), at=start - SECOND)         # before the start: ignored
    capture.feed(int16_stereo([1000] * 480), at=0)                       # no time
    assert wait_for(lambda: len(sink.chunks) == 4)
    assert sink.samples().size == 4 * 480
    inp.close()


# -- losing the capture ----------------------------------------------------------------------

def test_process_loopback_that_stops_sending_is_lost_once(monkeypatch):
    monkeypatch.setattr(sysaudio, "STALL_SECONDS", 0.05)
    capture, sink = FakeCapture(continuous=True), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    assert wait_for(lambda: sink.lost == 1)
    assert wait_for(lambda: capture.calls[-1:] == ["finish"])  # the worker let the device go by itself
    time.sleep(0.1)
    assert sink.lost == 1
    inp.close()
    assert sink.lost == 1


def test_endpoint_loopback_may_stay_quiet(monkeypatch):
    monkeypatch.setattr(sysaudio, "STALL_SECONDS", 0.05)
    capture, sink = FakeCapture(continuous=False), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    time.sleep(0.2)
    assert sink.lost == 0
    inp.close()


def test_a_failed_read_opens_the_capture_again_and_goes_on():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    capture.start_errors = [RecorderError("No sound output found")]  # the new output takes a moment
    capture.read_error = _Gone("GetBuffer failed with HRESULT 0x88890004")
    assert wait_for(lambda: capture.calls.count("start") == 3, 3)
    capture.feed(int16_stereo([1000] * 480))
    assert sink.got.wait(2) and sink.lost == 0
    inp.close()


def test_a_capture_that_cannot_be_opened_again_is_lost(monkeypatch):
    monkeypatch.setattr(sysaudio, "REOPEN_SECONDS", 0.2)
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    capture.start_errors = [RecorderError("No sound output found")] * 100
    capture.read_error = _Gone("GetBuffer failed with HRESULT 0x88890004")
    assert wait_for(lambda: sink.lost == 1, 3)
    assert wait_for(lambda: capture.calls[-1:] == ["finish"])
    inp.close()
    assert sink.lost == 1


def test_a_new_default_output_is_followed(monkeypatch):
    """Headphones plugged in: endpoint loopback moves to the new output, at its own rate."""
    monkeypatch.setattr(sysaudio, "DEVICE_CHECK", 0.01)
    capture, sink = FakeCapture(_Format(48000, 2, "i2", "endpoint"), continuous=False), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    capture.fmt = _Format(44100, 1, "f4", "endpoint")
    capture.move = True
    assert wait_for(lambda: capture.calls.count("start") == 2)
    capture.feed(np.full(441, 0.5, dtype="<f4").tobytes())
    assert sink.got.wait(2)
    chunk, rate = sink.chunks[-1]
    assert rate == 44100.0 and chunk.tolist() == pytest.approx([0.5] * 441)
    assert sink.lost == 0
    inp.close()
