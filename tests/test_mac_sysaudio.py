"""The Mac's computer sound (lyssna/mac/sysaudio.py) without Core Audio: the format conversion,
the permission answer, and the open, close, lost and stall bookkeeping with its worker thread on
a fake tap. Nothing here starts a real tap, so macOS never asks for System Audio Recording.
Only the last test touches the system (on a Mac): TCC's preflight, which never asks."""

import sys
import threading
import time

import numpy as np
import pytest

from lyssna.dictation.recorder import RecorderError
from lyssna.mac import sysaudio
from lyssna.mac.sysaudio import EngineInput, _Format, _format_from_asbd, _samples, _to_mono

FLOAT_48K = _Format(48000.0, "<f4")
LPCM = int.from_bytes(b"lpcm", "big")
FLOAT, BIG, SIGNED = 1, 2, 4


@pytest.fixture(autouse=True)
def available(monkeypatch):
    """Every test runs as if on macOS 14.2 or later, with nothing heard yet."""
    monkeypatch.setattr(sysaudio, "AVAILABLE", True)
    monkeypatch.setattr(sysaudio, "_heard", threading.Event())


class FakeTap:
    """Stands in for _TapBackend: records the calls and lets a test push buffers or lose the tap."""

    def __init__(self, fmt=FLOAT_48K, fail: Exception | None = None):
        self.fmt, self.fail = fmt, fail
        self.starts = 0
        self.stops = 0
        self.on_data = self.on_lost = None

    def start(self, on_data, on_lost):
        if self.fail is not None:
            raise self.fail
        self.starts += 1
        self.on_data, self.on_lost = on_data, on_lost
        return self.fmt

    def stop(self):
        self.stops += 1

    def feed(self, samples, channels=1, fmt=None):
        self.on_data([(np.asarray(samples, dtype=np.float32).tobytes(), channels)], fmt or self.fmt)

    def lose(self):
        self.on_lost()


class Sink:
    """Collects chunks from the worker thread; wait(n) blocks until n have come."""

    def __init__(self):
        self.chunks: list[tuple[np.ndarray, float, str]] = []
        self.lost = 0
        self._cond = threading.Condition()

    def chunk(self, samples, rate):
        with self._cond:
            self.chunks.append((samples, rate, threading.current_thread().name))
            self._cond.notify_all()

    def on_lost(self):
        with self._cond:
            self.lost += 1
            self._cond.notify_all()

    def wait(self, n=1, timeout=2.0):
        with self._cond:
            return self._cond.wait_for(lambda: len(self.chunks) >= n, timeout)

    def wait_lost(self, timeout=2.0):
        with self._cond:
            return self._cond.wait_for(lambda: self.lost > 0, timeout)


def workers():
    return [t for t in threading.enumerate() if t.name == "lyssna-sysaudio"]


# -- which macOS ------------------------------------------------------------------------------

@pytest.mark.parametrize("version, ok", [("14.1", False), ("14.2", True), ("14.2.1", True), ("15", True),
                                         ("26.5.2", True), ("13.6", False), ("", False)])
def test_process_taps_need_macos_14_2(version, ok):
    assert sysaudio._supported(version) is ok


# -- the formats ------------------------------------------------------------------------------

def test_the_tap_s_usual_format_is_little_endian_float32():
    assert _format_from_asbd(48000.0, LPCM, FLOAT | 8, 32) == _Format(48000.0, "<f4")  # 8: packed


def test_integer_and_big_endian_formats_are_read():
    assert _format_from_asbd(44100.0, LPCM, SIGNED, 16).sample == "<i2"
    assert _format_from_asbd(44100.0, LPCM, SIGNED | BIG, 32).sample == ">i4"
    assert _format_from_asbd(44100.0, LPCM, SIGNED, 24).sample == "<i3"
    assert _format_from_asbd(44100.0, LPCM, 0, 8).sample == "<u1"
    assert _format_from_asbd(96000.0, LPCM, FLOAT, 64).sample == "<f8"


@pytest.mark.parametrize("args", [(48000.0, int.from_bytes(b"aac ", "big"), 0, 0), (48000.0, LPCM, FLOAT, 16),
                                  (48000.0, LPCM, SIGNED, 12), (0.0, LPCM, FLOAT, 32)])
def test_formats_numpy_cannot_read_are_refused(args):
    with pytest.raises(ValueError):
        _format_from_asbd(*args)


def test_int16_maps_to_minus_one_to_one():
    data = np.array([0, 16384, -16384, 32767, -32768], dtype="<i2").tobytes()
    out = _samples(data, "<i2")
    assert out.dtype == np.float32
    assert out.tolist() == pytest.approx([0.0, 0.5, -0.5, 32767 / 32768, -1.0])


def test_big_endian_int32_is_read_the_right_way_round():
    data = np.array([1 << 30, -(1 << 31)], dtype=">i4").tobytes()
    assert _samples(data, ">i4").tolist() == pytest.approx([0.5, -1.0])


def test_packed_24_bit_is_widened():
    values = [0, 1 << 22, -(1 << 22), -(1 << 23), (1 << 23) - 1]
    little = b"".join(v.to_bytes(3, "little", signed=True) for v in values)
    big = b"".join(v.to_bytes(3, "big", signed=True) for v in values)
    expected = [0.0, 0.5, -0.5, -1.0, ((1 << 23) - 1) / (1 << 23)]
    assert _samples(little, "<i3").tolist() == pytest.approx(expected)
    assert _samples(big, ">i3").tolist() == pytest.approx(expected)


def test_unsigned_8_bit_is_centred():
    assert _samples(bytes([128, 192, 64, 0]), "<u1").tolist() == pytest.approx([0.0, 0.5, -0.5, -1.0])


def test_float64_becomes_float32():
    out = _samples(np.array([0.25, -1.0], dtype="<f8").tobytes(), "<f8")
    assert out.dtype == np.float32 and out.tolist() == [0.25, -1.0]


# -- to mono ----------------------------------------------------------------------------------

def test_interleaved_stereo_is_averaged():
    data = np.array([1.0, 0.0, -0.5, -0.5, 0.2, 0.4], dtype="<f4").tobytes()
    out = _to_mono([(data, 2)], FLOAT_48K)
    assert out.dtype == np.float32
    assert out.tolist() == pytest.approx([0.5, -0.5, 0.3])


def test_planar_stereo_is_averaged_the_same_way():
    left = np.array([1.0, -0.5, 0.2], dtype="<f4").tobytes()
    right = np.array([0.0, -0.5, 0.4], dtype="<f4").tobytes()
    assert _to_mono([(left, 1), (right, 1)], FLOAT_48K).tolist() == pytest.approx([0.5, -0.5, 0.3])


def test_any_channel_count_and_mixed_buffers_average_every_channel():
    six = np.tile(np.array([0.6, 0.0, 0.0, 0.0, 0.0, 0.0], dtype="<f4"), 4).tobytes()  # 4 frames of 5.1
    assert _to_mono([(six, 6)], FLOAT_48K).tolist() == pytest.approx([0.1] * 4)
    pair = np.array([0.3, 0.3, 0.3, 0.3], dtype="<f4").tobytes()  # 2 frames, 2 channels
    single = np.array([0.0, 0.9], dtype="<f4").tobytes()  # 2 frames, 1 channel
    assert _to_mono([(pair, 2), (single, 1)], FLOAT_48K).tolist() == pytest.approx([0.2, 0.5])


def test_mono_passes_through_and_int16_is_converted():
    samples = np.array([0.0, 0.25, -1.0], dtype="<f4")
    assert _to_mono([(samples.tobytes(), 1)], FLOAT_48K).tolist() == samples.tolist()
    ints = np.array([16384, 16384, -32768, 0], dtype="<i2").tobytes()
    assert _to_mono([(ints, 2)], _Format(44100.0, "<i2")).tolist() == pytest.approx([0.5, -0.5])


def test_a_partial_frame_and_no_buffers_are_handled():
    data = np.array([0.5, 0.5, 0.25], dtype="<f4").tobytes()  # one whole stereo frame and half of one
    assert _to_mono([(data, 2)], FLOAT_48K).tolist() == [0.5]
    empty = _to_mono([], FLOAT_48K)
    assert empty.dtype == np.float32 and empty.size == 0


# -- the input --------------------------------------------------------------------------------

def test_open_returns_the_rate_and_chunks_arrive_on_the_worker():
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    assert inp.open(sink.chunk, sink.on_lost) == 48000.0
    tap.feed([0.1, 0.2, 0.3])
    tap.on_data([(np.array([0.5, 0.0], dtype="<f4").tobytes(), 2)], tap.fmt)
    assert sink.wait(2)
    inp.close()
    (first, rate, thread), (second, _, _) = sink.chunks
    assert first.dtype == np.float32 and first.tolist() == pytest.approx([0.1, 0.2, 0.3])
    assert second.tolist() == pytest.approx([0.25])
    assert rate == 48000.0 and thread == "lyssna-sysaudio"
    assert tap.starts == 1 and tap.stops == 1


def test_a_new_rate_comes_with_the_next_chunk():
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    tap.feed([0.1])
    tap.feed([0.1], fmt=_Format(44100.0, "<f4"))
    assert sink.wait(2)
    inp.close()
    assert [rate for _, rate, _ in sink.chunks] == [48000.0, 44100.0]


def test_nothing_arrives_after_close_and_the_worker_ends():
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    on_data = tap.on_data
    inp.close()
    on_data([(np.zeros(4, dtype="<f4").tobytes(), 1)], tap.fmt)  # a late buffer from Core Audio
    time.sleep(0.05)
    assert sink.chunks == [] and sink.lost == 0
    assert workers() == []


def test_open_and_close_again_and_again():
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    for i in range(5):
        inp.open(sink.chunk, sink.on_lost)
        tap.feed([float(i) / 10])
        assert sink.wait(i + 1)
        inp.close()
    assert [c.tolist() for c, _, _ in sink.chunks] == [[pytest.approx(i / 10)] for i in range(5)]
    assert tap.starts == 5 and tap.stops == 5 and workers() == []


def test_a_second_open_without_close_starts_over():
    tap, first, second = FakeTap(), Sink(), Sink()
    inp = EngineInput(tap)
    inp.open(first.chunk, first.on_lost)
    old = tap.on_data
    inp.open(second.chunk, second.on_lost)
    old([(np.ones(2, dtype="<f4").tobytes(), 1)], tap.fmt)  # the earlier open's buffers no longer count
    tap.feed([0.5])
    assert second.wait(1)
    inp.close()
    assert first.chunks == [] and [c.tolist() for c, _, _ in second.chunks] == [[0.5]]
    assert workers() == []


def test_losing_the_tap_calls_on_lost_once_and_lets_it_go():
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    tap.lose()
    assert sink.wait_lost()
    tap.lose()
    tap.feed([0.5])
    time.sleep(0.05)
    assert sink.lost == 1 and sink.chunks == []
    assert tap.stops == 1
    inp.close()
    assert workers() == []


def test_buffers_queued_before_the_loss_still_arrive():
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    tap.feed([0.1])
    tap.lose()
    assert sink.wait_lost() and sink.wait(1)
    inp.close()


def test_no_buffers_for_too_long_counts_as_lost(monkeypatch):
    monkeypatch.setattr(sysaudio, "STALL_SECONDS", 0.2)
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    assert sink.wait_lost(timeout=3.0)
    assert tap.stops == 1
    inp.close()
    assert workers() == []


def test_steady_buffers_keep_the_stall_check_quiet(monkeypatch):
    monkeypatch.setattr(sysaudio, "STALL_SECONDS", 0.3)
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    for _ in range(8):
        tap.feed([0.0])
        time.sleep(0.1)
    assert sink.wait(8)
    inp.close()
    assert sink.lost == 0


def test_close_from_inside_on_chunk_and_on_lost_does_not_hang():
    tap = FakeTap()
    inp = EngineInput(tap)
    done = threading.Event()

    def chunk(samples, rate):
        inp.close()
        done.set()

    inp.open(chunk, lambda: None)
    tap.feed([0.1])
    assert done.wait(2)
    lost = threading.Event()
    inp.open(lambda s, r: None, lambda: (inp.close(), lost.set()))
    tap.lose()
    assert lost.wait(2)
    time.sleep(0.05)
    assert workers() == []


def test_a_slow_consumer_drops_the_oldest_buffers(monkeypatch):
    monkeypatch.setattr(sysaudio, "MAX_QUEUED", 2)
    tap, sink = FakeTap(), Sink()
    gate = threading.Event()

    def slow(samples, rate):
        gate.wait(2)
        sink.chunk(samples, rate)

    inp = EngineInput(tap)
    inp.open(slow, sink.on_lost)
    tap.feed([0.0])
    time.sleep(0.05)  # the worker holds the first buffer, waiting on the gate
    for value in (0.1, 0.2, 0.3, 0.4):
        tap.feed([value])
    gate.set()
    assert sink.wait(3)
    inp.close()
    assert [c.tolist() for c, _, _ in sink.chunks] == [[0.0], [pytest.approx(0.3)], [pytest.approx(0.4)]]


def test_an_unreadable_format_ends_the_capture():
    tap, sink = FakeTap(fmt=_Format(48000.0, "<x9")), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    tap.feed([0.1])
    assert sink.wait_lost()
    inp.close()


def test_a_failed_start_raises_a_short_reason_and_leaves_no_worker():
    inp = EngineInput(FakeTap(fail=OSError("AudioHardwareCreateProcessTap failed with OSStatus 560947818")))
    with pytest.raises(RecorderError, match="could not be recorded"):
        inp.open(lambda s, r: None, lambda: None)
    assert workers() == []
    inp = EngineInput(FakeTap(fail=RecorderError("No sound output found")))
    with pytest.raises(RecorderError, match="No sound output found"):
        inp.open(lambda s, r: None, lambda: None)
    assert workers() == []


def test_open_refuses_before_macos_14_2(monkeypatch):
    monkeypatch.setattr(sysaudio, "AVAILABLE", False)
    tap = FakeTap()
    with pytest.raises(RecorderError, match=r"14\.2"):
        EngineInput(tap).open(lambda s, r: None, lambda: None)
    assert tap.starts == 0


# -- the permission ---------------------------------------------------------------------------

@pytest.mark.parametrize("answer, expected", [(0, "granted"), (1, "denied"), (2, "undetermined"), (None, "undetermined")])
def test_status_follows_tcc_s_preflight(answer, expected):
    assert sysaudio.status(lambda: answer) == expected


def test_without_tcc_status_says_granted_only_after_hearing_sound():
    tap, sink = FakeTap(), Sink()
    inp = EngineInput(tap)
    inp.open(sink.chunk, sink.on_lost)
    tap.feed([0.0, 0.00001])  # silence: proves nothing
    assert sink.wait(1)
    assert sysaudio.status(lambda: None) == "undetermined"
    tap.feed([0.0, 0.2])
    assert sink.wait(2)
    inp.close()
    assert sysaudio.status(lambda: None) == "granted"
    assert sysaudio.status(lambda: 1) == "denied"  # TCC's own answer wins when it gives one


def test_status_before_macos_14_2_is_unavailable(monkeypatch):
    monkeypatch.setattr(sysaudio, "AVAILABLE", False)
    assert sysaudio.status(lambda: 0) == "unavailable"


def test_request_runs_a_short_capture_then_answers(monkeypatch):
    monkeypatch.setattr(sysaudio, "REQUEST_SECONDS", 0.05)
    monkeypatch.setattr(sysaudio, "status", lambda: "granted")
    tap = FakeTap()
    answers = []
    done = threading.Event()
    sysaudio.request(lambda ok: (answers.append(ok), done.set()), source=EngineInput(tap))
    assert done.wait(2)
    assert answers == [True] and tap.starts == 1 and tap.stops >= 1
    for t in threading.enumerate():
        if t.name == "lyssna-sysaudio-request":
            t.join(2)
    assert workers() == []


def test_request_answers_no_when_the_capture_cannot_start(monkeypatch):
    monkeypatch.setattr(sysaudio, "status", lambda: "undetermined")
    answers = []
    done = threading.Event()
    sysaudio.request(lambda ok: (answers.append(ok), done.set()), source=EngineInput(FakeTap(fail=OSError("no"))))
    assert done.wait(2) and answers == [False]


def test_request_before_macos_14_2_answers_no_at_once(monkeypatch):
    monkeypatch.setattr(sysaudio, "AVAILABLE", False)
    answers = []
    sysaudio.request(answers.append)
    assert answers == [False]


@pytest.mark.skipif(sys.platform != "darwin", reason="TCC exists only on the Mac")
def test_tcc_s_preflight_answers_on_this_mac():
    """The real private call loads and gives one of its three answers (it never shows a prompt)."""
    assert sysaudio._preflight() in (0, 1, 2)
    assert sysaudio.status() in ("granted", "denied", "undetermined", "unavailable")
