"""Recording a meeting without audio hardware: the track files (written as the audio arrives,
readable after a crash, owner-only), the reader, and MeetingCapture on fake inputs (two tracks,
a lost track, the silence watchdog, the length limit, chunks from several threads)."""

import os
import stat
import struct
import threading

import numpy as np
import pytest

from lyssna.meeting import capture as capture_mod
from lyssna.meeting.capture import CaptureError, MeetingCapture, loud
from lyssna.meeting.wavfile import HEADER_BYTES, WavReader, WavWriter, repair

POSIX_MODES = os.name == "posix"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeInput:
    """The microphone's contract: open(on_chunk, on_lost) -> rate, close()."""

    def __init__(self, rate=48000, fail=None):
        self.rate, self.fail = rate, fail
        self.on_chunk = self.on_lost = None
        self.opened = self.closed = 0

    def open(self, on_chunk, on_lost):
        if self.fail is not None:
            raise self.fail
        self.on_chunk, self.on_lost = on_chunk, on_lost
        self.opened += 1
        return self.rate

    def close(self):
        self.closed += 1

    def feed(self, samples, rate=None):
        self.on_chunk(np.asarray(samples, dtype=np.float32), rate or self.rate)


def tone(seconds, rate=48000, amp=0.3, freq=440.0):
    t = np.arange(int(rate * seconds)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def feed_in_chunks(inp, samples, chunk=4800):
    for k in range(0, len(samples), chunk):
        inp.feed(samples[k:k + chunk])


@pytest.fixture
def made(tmp_path):
    """Builds captures and makes sure each one is stopped, so no thread outlives the test."""
    built = []

    def make(mic=None, sound=None, **kwargs):
        cap = MeetingCapture(tmp_path / "m", mic or FakeInput(), sound, **kwargs)
        built.append(cap)
        return cap
    yield make
    for cap in built:
        cap.stop()


# -- the track files ---------------------------------------------------------------------------


def test_the_writer_makes_an_owner_only_wav_that_reads_back(tmp_path):
    path = tmp_path / "t.wav"
    w = WavWriter(path)
    samples = np.linspace(-0.5, 0.5, 16000, dtype=np.float32)
    w.write(samples[:6000])
    w.write(samples[6000:])
    w.close()
    if POSIX_MODES:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    r = WavReader(path)
    assert r.length == 16000 and r.seconds == 1.0
    assert np.allclose(r.read(0, 16000), samples, atol=1e-4)


def test_the_header_is_rewritten_while_writing_so_a_crash_leaves_a_readable_file(tmp_path):
    clock = Clock()
    path = tmp_path / "t.wav"
    w = WavWriter(path, now=clock, fix_every=5.0)
    w.write(np.zeros(16000, dtype=np.float32))
    declared = lambda: struct.unpack("<I", path.read_bytes()[40:44])[0]  # noqa: E731
    assert declared() == 0  # not rewritten yet; a reader then goes by the file's length
    assert WavReader(path).length == 16000
    clock.t += 5
    w.write(np.zeros(16000, dtype=np.float32))
    assert declared() == 64000  # the crash case: the file was never closed, the header is right
    assert WavReader(path).length == 32000
    w.close()


def test_repair_sets_the_sizes_from_the_files_length(tmp_path):
    path = tmp_path / "t.wav"
    w = WavWriter(path)
    w.write(np.full(8000, 0.25, dtype=np.float32))
    w.close()
    with open(path, "ab") as f:  # audio written after the last header rewrite, then a crash
        f.write(np.full(8000, 8191, dtype="<i2").tobytes() + b"\x01")
    with open(path, "r+b") as f:
        f.seek(40)
        f.write(struct.pack("<I", 0))
    assert repair(path) == 16000
    r = WavReader(path)
    assert r.length == 16000
    assert np.allclose(r.read(8000, 10), 0.25, atol=1e-3)


def test_the_reader_pads_past_the_ends_and_mixes_channels_down(tmp_path):
    path = tmp_path / "stereo.wav"
    left, right = np.full(100, 1000, "<i2"), np.full(100, 3000, "<i2")
    data = np.stack([left, right], axis=1).tobytes()
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 2, 16000, 64000,
                         4, 16, b"data", len(data))
    path.write_bytes(header + data)
    r = WavReader(path)
    assert r.length == 100
    out = r.read(-10, 120)
    assert out.shape == (120,)
    assert np.all(out[:10] == 0) and np.all(out[110:] == 0)
    assert np.allclose(out[10:110], 2000 / 32767)


def test_the_reader_refuses_other_rates_and_non_wav(tmp_path):
    bad = tmp_path / "x.wav"
    bad.write_bytes(b"not a wav at all")
    with pytest.raises(ValueError):
        WavReader(bad)
    other = tmp_path / "44k.wav"
    other.write_bytes(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36, b"WAVE", b"fmt ", 16, 1, 1, 44100, 88200, 2, 16,
                                  b"data", 0))
    with pytest.raises(ValueError):
        WavReader(other)
    assert HEADER_BYTES == 44


# -- MeetingCapture -----------------------------------------------------------------------------------


def test_both_tracks_are_resampled_and_written_as_they_arrive(made, tmp_path):
    mic, sound = FakeInput(48000), FakeInput(44100)
    cap = made(mic, sound)
    cap.start()
    feed_in_chunks(mic, tone(2.0, 48000))
    feed_in_chunks(sound, tone(2.0, 44100), chunk=4410)
    cap.drain()
    assert cap.tracks() == {"me": True, "others": True}
    cap.stop()
    folder = tmp_path / "m"
    if POSIX_MODES:
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    for name in ("me.wav", "others.wav"):
        r = WavReader(folder / name)
        assert abs(r.length - 32000) <= 64
        if POSIX_MODES:
            assert stat.S_IMODE(os.stat(folder / name).st_mode) == 0o600
    assert mic.closed == 1 and sound.closed == 1
    assert cap.stop() == cap.seconds()  # a second stop is harmless


def test_without_a_computer_sound_input_only_the_microphone_is_recorded(made, tmp_path):
    mic = FakeInput(16000)
    cap = made(mic)
    cap.start()
    mic.feed(tone(1.0, 16000))
    cap.stop()
    assert (tmp_path / "m" / "me.wav").is_file() and not (tmp_path / "m" / "others.wav").exists()
    assert WavReader(tmp_path / "m" / "me.wav").length == 16000


def test_a_lost_computer_sound_ends_only_that_track(made, tmp_path):
    lost = []
    mic, sound = FakeInput(16000), FakeInput(16000)
    cap = made(mic, sound, on_lost=lost.append)
    cap.start()
    mic.feed(tone(1.0, 16000))
    sound.feed(tone(1.0, 16000))
    sound.on_lost()
    cap.drain()
    sound.feed(tone(1.0, 16000))  # late buffers after the loss are ignored
    mic.feed(tone(1.0, 16000))
    cap.drain()
    assert lost == ["others"]
    assert cap.recording and cap.tracks() == {"me": True, "others": False}
    cap.stop()
    assert WavReader(tmp_path / "m" / "me.wav").length == 32000
    assert WavReader(tmp_path / "m" / "others.wav").length == 16000


def test_a_lost_microphone_is_reported(made):
    lost = []
    mic = FakeInput(16000)
    cap = made(mic, FakeInput(16000), on_lost=lost.append)
    cap.start()
    mic.on_lost()
    cap.drain()
    assert lost == ["me"] and cap.tracks()["me"] is False


def test_computer_sound_that_cannot_start_is_reported_and_the_microphone_records(made):
    lost = []
    mic = FakeInput(16000)
    cap = made(mic, FakeInput(fail=RuntimeError("no permission")), on_lost=lost.append)
    cap.start()
    mic.feed(tone(0.5, 16000))
    cap.drain()
    assert lost == ["others"] and cap.tracks() == {"me": True, "others": False}


def test_a_microphone_that_cannot_start_raises_and_leaves_nothing_running(made):
    sound = FakeInput(16000)
    cap = made(FakeInput(fail=RuntimeError("The microphone is busy")), sound)
    with pytest.raises(CaptureError, match="busy"):
        cap.start()
    assert not cap.recording
    assert not any(t.name == "lyssna-meeting-capture" and t.is_alive() for t in threading.enumerate())


def test_long_silence_on_both_tracks_calls_on_silence_once(made):
    clock, told = Clock(), []
    mic, sound = FakeInput(16000), FakeInput(16000)
    cap = made(mic, sound, on_silence=lambda: told.append("silence"), silence_seconds=600, now=clock)
    cap.start()
    clock.t += 500
    sound.feed(tone(0.2, 16000, amp=0.2))  # someone in the call talks: the count starts again
    cap.drain()
    clock.t += 500
    mic.feed(np.full(1600, 1e-4, dtype=np.float32))  # room noise is not speech
    cap.drain()
    assert told == []
    clock.t += 101
    mic.feed(np.zeros(1600, dtype=np.float32))
    cap.drain()
    clock.t += 50
    mic.feed(np.zeros(1600, dtype=np.float32))
    cap.drain()
    assert told == ["silence"]


def test_the_length_limit_stops_the_writing_and_calls_on_limit_once(made, tmp_path):
    clock, told = Clock(), []
    mic = FakeInput(16000)
    cap = made(mic, on_limit=lambda: told.append("limit"), max_seconds=1.0, now=clock)
    cap.start()
    mic.feed(tone(0.6, 16000))
    clock.t += 0.6
    mic.feed(tone(0.6, 16000))
    clock.t += 0.6
    mic.feed(tone(0.6, 16000))
    cap.drain()
    assert told == ["limit"]
    assert cap.seconds() == 1.0
    cap.stop()
    assert WavReader(tmp_path / "m" / "me.wav").length == 16000


def test_chunks_from_several_audio_threads_all_arrive(made, tmp_path):
    mic, sound = FakeInput(16000), FakeInput(16000)
    cap = made(mic, sound)
    cap.start()
    threads = [threading.Thread(target=lambda inp=inp: [inp.feed(tone(0.1, 16000)) for _ in range(50)])
               for inp in (mic, sound)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    cap.stop()
    assert WavReader(tmp_path / "m" / "me.wav").length == 80000
    assert WavReader(tmp_path / "m" / "others.wav").length == 80000


def test_levels_follow_each_track(made):
    mic, sound = FakeInput(16000), FakeInput(16000)
    cap = made(mic, sound)
    cap.start()
    mic.feed(tone(0.2, 16000, amp=0.3))
    cap.drain()
    levels = cap.levels()
    assert levels["me"] > 0.5 and levels["others"] == 0.0
    assert cap.level() <= 1.0


def test_speech_level_needs_more_than_room_noise():
    assert loud(tone(0.1, 16000, amp=0.05), 16000)
    assert not loud(np.full(1600, 1e-3, dtype=np.float32), 16000)
    assert capture_mod.SPEECH_DB < 0
