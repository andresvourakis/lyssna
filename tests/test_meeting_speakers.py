"""Speaker separation with the models replaced by fakes: the filter bank features, speech regions,
the clustering (speaker count unknown), turns from the windows, and a whole scan of a synthetic
two-voice track. The fakes read the audio the way the real models would, roughly: the
segmentation fake tells a low voice from a high one, the embedding fake describes which mel
bands move."""

import numpy as np
import pytest

from lyssna.meeting import speakers
from lyssna.meeting.speakers import Models, Scan

R = 16000


class Track:
    def __init__(self, samples):
        self.samples = np.asarray(samples, dtype=np.float32)
        self.length = len(self.samples)

    def read(self, start, count):
        out = np.zeros(count, dtype=np.float32)
        lo, hi = max(0, start), min(self.length, start + count)
        if hi > lo:
            out[lo - start:hi - start] = self.samples[lo:hi]
        return out


class FakeSegmentation:
    """Per frame: nobody (quiet), local speaker 1 (a low voice) or local speaker 2 (a high one)."""

    frames = 589
    calls = 0

    def run(self, outputs, feeds):
        FakeSegmentation.calls += 1
        x = feeds["x"][:, 0, :]
        out = np.full((x.shape[0], self.frames, 7), np.log(0.005), dtype=np.float32)
        for b in range(x.shape[0]):
            for j in range(self.frames):
                part = x[b, j * 270: j * 270 + 991]
                energy = float(np.mean(part ** 2))
                high = float(np.mean(np.diff(part) ** 2)) / energy if energy > 0 else 0.0
                cls = 0 if energy < 1e-4 else (2 if high > 1.0 else 1)
                out[b, j, cls] = np.log(0.97)
        return [out]


class FakeEmbedding:
    """Which mel bands carry the voice: their spread over time, above or below the average."""

    def run(self, outputs, feeds):
        spread = feeds["x"][0].std(axis=0)
        return [(spread - spread.mean())[None]]


def voice(seconds, high, seed):
    rng = np.random.default_rng(seed)
    n = int(seconds * R)
    x = rng.standard_normal(n + 16)
    x = np.diff(x)[:n] if high else np.convolve(x, np.ones(16) / 16, mode="valid")[:n]
    syllables = 0.6 + 0.4 * np.sin(2 * np.pi * 4 * np.arange(n) / R)
    return (0.2 * x * syllables).astype(np.float32)


def test_filter_bank_frames_and_bands():
    t = np.arange(R) / R
    feats = speakers.fbank((0.3 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32))
    assert feats.shape == (100, 80) and feats.dtype == np.float32
    low = speakers.fbank((0.3 * np.sin(2 * np.pi * 200 * t)).astype(np.float32))
    assert int(np.argmax(feats[50])) > int(np.argmax(low[50]))  # a higher tone lands in a higher band
    assert speakers.fbank(np.zeros(100, dtype=np.float32)).shape == (0, 80)


def test_speech_regions_with_hysteresis():
    p = np.zeros(1000, dtype=np.float32)
    p[100:300] = 0.9
    p[300:310] = 0.4   # between the thresholds: still speech
    p[310:320] = 0.9
    p[600:605] = 0.9   # under 0.25 s: dropped
    regions = speakers.speech_regions(p)
    assert len(regions) == 1
    start, end = regions[0]
    assert start == pytest.approx(speakers.frame_start(100)) and end == pytest.approx(speakers.frame_start(320))


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


@pytest.mark.parametrize("people", [1, 2, 3, 5])
def test_clustering_finds_the_number_of_people(people):
    rng = np.random.default_rng(people)
    centres = unit(rng.standard_normal((people, 64)))
    labels = rng.integers(0, people, 400)
    x = unit(centres[labels] + 0.25 * rng.standard_normal((400, 64)) / 8)
    found = speakers.cluster(x, np.full(400, 2.0))
    assert len(set(found.tolist())) == people
    for k in range(people):  # every person's embeddings ended up together
        assert len(set(found[labels == k].tolist())) == 1


def test_a_tiny_cluster_is_folded_into_the_others_and_short_voices_only_join():
    rng = np.random.default_rng(0)
    centres = unit(rng.standard_normal((3, 64)))
    labels = np.array([0] * 300 + [1] * 300 + [2] * 2)
    x = unit(centres[labels] + 0.02 * rng.standard_normal((602, 64)))
    seconds = np.full(602, 2.0)
    seconds[:10] = 0.3  # too short to take part in the clustering, still labelled
    found = speakers.cluster(x, seconds)
    assert len(set(found.tolist())) == 2
    assert len(set(found[:300].tolist())) == 1


def test_agglomerate_respects_the_threshold():
    d = np.array([[0, 0.1, 0.9, 0.95], [0.1, 0, 0.92, 0.9], [0.9, 0.92, 0, 0.2], [0.95, 0.9, 0.2, 0]], dtype=np.float32)
    assert speakers.agglomerate(d, 0.5).tolist() == [0, 0, 1, 1]
    assert len(set(speakers.agglomerate(d, 0.05).tolist())) == 4
    assert len(set(speakers.agglomerate(d, 1.0).tolist())) == 1
    assert speakers.agglomerate(d, 0.5, "complete").tolist() == [0, 0, 1, 1]


def test_turns_from_windows():
    frames = 589
    local = np.zeros((3, frames, 3), dtype=np.uint8)
    local[0, :300, 0] = 1     # window 0: one voice, then another
    local[0, 300:, 1] = 1
    local[1, :, 0] = 1        # window 1 (starts 5 s later): the second voice throughout
    local[2, :, 2] = 1
    found = Scan(length=20 * R, speech=np.ones(1200, dtype=np.float32), offsets=[0, 5 * R, 10 * R], local=local,
                 keys=[(0, 0), (0, 1), (1, 0), (2, 2)])
    segments = speakers.reconstruct(found, np.array([0, 1, 1, 1]))
    assert {s.speaker for s in segments} == {0, 1}
    first = [s for s in segments if s.speaker == 0]
    assert len(first) == 1 and first[0].start < 0.1 and 4.5 < first[0].end < 5.5
    assert max(s.end for s in segments if s.speaker == 1) > 19.0


def test_a_scan_of_two_voices_finds_two_speakers_and_their_turns():
    silence = np.zeros(2 * R, dtype=np.float32)
    track = Track(np.concatenate((voice(8, False, 1), silence, voice(8, True, 2), silence, voice(8, False, 3))))
    progress = []
    found = speakers.scan(track, Models(FakeSegmentation(), FakeEmbedding()), step=2.0, progress=progress.append)
    assert progress[-1] == 1.0 and progress == sorted(progress)
    assert found.speech.shape[0] == pytest.approx(track.length / speakers.FRAME_STEP, abs=6)
    regions = speakers.speech_regions(found.speech)
    assert len(regions) == 3
    segments = speakers.diarize(found)
    assert len({s.speaker for s in segments}) == 2
    who = {round(s.start): s.speaker for s in segments}
    first = next(s.speaker for s in segments if s.start < 1)
    later = next(s.speaker for s in segments if 19 < s.start < 21)
    middle = next(s.speaker for s in segments if 9 < s.start < 11)
    assert first == later != middle, who


def test_a_scan_for_speech_only_needs_no_embedding_model():
    track = Track(np.concatenate((np.zeros(3 * R, np.float32), voice(4, False, 4))))
    found = speakers.scan(track, Models(FakeSegmentation()), speakers=False)
    assert found.local is None and found.embeddings is None
    (start, end), = speakers.speech_regions(found.speech)
    assert 2.7 < start < 3.3 and end > 6.5


def test_a_scan_can_be_cancelled():
    track = Track(voice(60, False, 5))
    with pytest.raises(speakers.Cancelled):
        speakers.scan(track, Models(FakeSegmentation(), FakeEmbedding()), cancel=lambda: True)


def test_the_real_models_are_never_loaded_in_tests():
    with pytest.raises(AssertionError):
        Models.load("seg.onnx", "emb.onnx")
