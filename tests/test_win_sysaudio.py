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
from lyssna.win.sysaudio import EngineInput, _Format, _Gone, _to_mono

STEREO_48K = _Format(48000, 2, "i2")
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
    test queues, and fails or stalls on request."""

    def __init__(self, fmt=STEREO_48K):
        self.fmt = fmt
        self.calls: list[str] = []
        self.threads: set[str] = set()
        self.packets: queue.Queue = queue.Queue()
        self.start_errors: list[Exception] = []  # raised by the next starts, in order
        self.read_error: Exception | None = None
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

def test_int16_stereo_averages_the_channels():
    out = _to_mono(int16_stereo([16384, -32768, 8192], [0, 32767, 8192]), STEREO_48K)
    assert out.dtype == np.float32
    assert out.tolist() == pytest.approx([0.25, -0.5 / 32768, 0.25])


def test_float_too_and_nothing_else():
    floats = np.array([1.0, 0.0, -0.5, -0.5], dtype="<f4").tobytes()
    assert _to_mono(floats, _Format(48000, 2, "f4")).tolist() == pytest.approx([0.5, -0.5])
    with pytest.raises(ValueError):
        _to_mono(b"\x00" * 6, _Format(48000, 2, "i3"))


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


def test_where_it_is_unavailable_open_fails_with_a_short_reason(monkeypatch):
    monkeypatch.setattr(sysaudio, "AVAILABLE", False)
    with pytest.raises(RecorderError, match="needs Windows 10 version 2004"):
        EngineInput(FakeCapture()).open(lambda c, r: None, lambda: None)


def test_process_loopback_needs_windows_10_2004(monkeypatch):
    """The first build OBS Studio offers application capture on; a pretend Windows has none."""
    assert sysaudio.MIN_BUILD == 19041
    monkeypatch.delattr(sysaudio.sys, "getwindowsversion", raising=False)
    assert sysaudio._windows_build() == 0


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

def test_the_start_of_the_track_is_where_the_capture_opened():
    """The first buffer recorded half a second after the capture opened lands half a second
    into the track, as the microphone heard it."""
    capture, sink = FakeCapture(), Sink()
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


def test_a_later_hole_is_filled_and_jitter_and_nonsense_times_are_not():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    start = capture.now
    capture.now = start + 10 * SECOND
    capture.feed(int16_stereo([1000] * 480), at=start)                     # 10 ms, on time
    capture.feed(int16_stereo([1000] * 480), at=start + SECOND // 25)      # 30 ms late: jitter, kept as it is
    capture.feed(int16_stereo([1000] * 480), at=start + 100 * SECOND)      # in the future: a bad time, ignored
    capture.feed(int16_stereo([1000] * 480), at=start - SECOND)            # before the start: ignored
    capture.feed(int16_stereo([1000] * 480), at=0)                          # no time
    assert wait_for(lambda: len(sink.chunks) == 5)
    assert sink.samples().size == 5 * 480
    capture.feed(int16_stereo([1000] * 480), at=start + SECOND)            # a hole after a reopen: filled
    assert wait_for(lambda: len(sink.chunks) == 6)
    assert sink.samples().size == 48000 + 480
    inp.close()


# -- losing the capture ----------------------------------------------------------------------

def test_a_capture_that_stops_sending_is_lost_once(monkeypatch):
    """Process loopback sends silence while nothing plays, so no buffer at all is a loss."""
    monkeypatch.setattr(sysaudio, "STALL_SECONDS", 0.05)
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    assert wait_for(lambda: sink.lost == 1)
    assert wait_for(lambda: capture.calls[-1:] == ["finish"])  # the worker let the device go by itself
    time.sleep(0.1)
    assert sink.lost == 1
    inp.close()
    assert sink.lost == 1


def test_a_failed_read_opens_the_capture_again_and_goes_on():
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    capture.start_errors = [OSError("activation failed")]  # the audio service takes a moment to come back
    capture.read_error = _Gone("GetBuffer failed with HRESULT 0x88890010")
    assert wait_for(lambda: capture.calls.count("start") == 3, 3)
    capture.feed(int16_stereo([1000] * 480))
    assert sink.got.wait(2) and sink.lost == 0
    inp.close()


def test_a_capture_that_cannot_be_opened_again_is_lost(monkeypatch):
    monkeypatch.setattr(sysaudio, "REOPEN_SECONDS", 0.2)
    capture, sink = FakeCapture(), Sink()
    inp = EngineInput(capture)
    inp.open(sink, sink.on_lost)
    capture.start_errors = [OSError("activation failed")] * 100
    capture.read_error = _Gone("GetBuffer failed with HRESULT 0x88890010")
    assert wait_for(lambda: sink.lost == 1, 3)
    assert wait_for(lambda: capture.calls[-1:] == ["finish"])
    inp.close()
    assert sink.lost == 1
