"""Making a meeting's transcript with the models replaced by fakes: two tracks and one mixed
recording, the echo of the others dropped from the microphone, pieces no longer than the
limit, progress and cancel, the errors, and Parakeet used under dictation's lock per piece."""

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from lyssna.dictation.models import PARAKEET_V2
from lyssna.dictation.transcribers import parakeet
from lyssna.meeting import process
from lyssna.meeting.process import Cancelled, ParakeetRecognizer, ProcessError
from lyssna.meeting.speakers import Models
from lyssna.meeting.wavfile import WavWriter

R = 16000


class Segmentation:
    """Speech wherever the audio is loud, one local speaker."""

    def run(self, outputs, feeds):
        x = feeds["x"][:, 0, :]
        out = np.full((x.shape[0], 589, 7), np.log(0.005), dtype=np.float32)
        for b in range(x.shape[0]):
            for j in range(589):
                out[b, j, 1 if np.mean(x[b, j * 270: j * 270 + 991] ** 2) > 1e-4 else 0] = np.log(0.97)
        return [out]


class Embedding:
    def run(self, outputs, feeds):
        return [np.ones((1, 8), dtype=np.float32)]


def models():
    return Models(Segmentation(), Embedding())


class Recognizer:
    """Says "word" for every 0.5 s of loud audio, numbered, with a full stop at the end."""

    def __init__(self):
        self.pieces: list[float] = []

    def __call__(self, samples):
        self.pieces.append(len(samples) / R)
        tokens, times = [], []
        for k in range(0, len(samples) - R // 4, R // 2):
            if np.mean(samples[k:k + R // 4] ** 2) > 1e-4:
                tokens.append(f" w{len(self.pieces)}x{k // (R // 2)}")
                times.append(k / R)
        if tokens:
            tokens[-1] += "."
        return tokens, times


def speech(seconds, seed=0, level=0.1):
    rng = np.random.default_rng(seed)
    n = int(seconds * R)
    env = np.zeros(n)
    t = 0
    while t < n:
        d = min(int(rng.uniform(0.1, 0.3) * R), n - t)
        env[t:t + d] = np.hanning(d) * rng.uniform(0.5, 1.0)
        t += d + int(rng.uniform(0.02, 0.2) * R)
    return (rng.standard_normal(n) * env * level).astype(np.float32)


def silence(seconds):
    return np.zeros(int(seconds * R), dtype=np.float32)


def write(path, samples):
    w = WavWriter(path)
    w.write(samples)
    w.close()
    return path


def test_two_tracks_give_me_and_the_others_in_time_order(tmp_path):
    # The others talk 0-6 s and 14-20 s; I talk 8-12 s (with headphones: no echo).
    write(tmp_path / "others.wav", np.concatenate((speech(6, 1), silence(8), speech(6, 2))))
    write(tmp_path / "me.wav", np.concatenate((silence(8), speech(4, 3), silence(8))))
    progress = []
    outcome = process.run(me=tmp_path / "me.wav", others=tmp_path / "others.wav", recognizer=Recognizer(),
                          models=models(), progress=progress.append)
    assert [t["speaker"] for t in outcome.turns] == ["s1", "me", "s1"]
    assert outcome.speakers == {"s1": "Speaker 1", "me": "Me"}
    assert outcome.turns[1]["start"] >= 7.5 and outcome.turns[2]["start"] >= 13.5
    assert all(t["text"] and t["text"][0].isupper() for t in outcome.turns)
    assert progress == sorted(progress) and progress[-1] == 1.0
    assert outcome.dropped_echo == 0.0


def test_the_others_echo_on_the_microphone_is_dropped(tmp_path):
    others = np.concatenate((speech(10, 1), silence(10)))
    echo = np.concatenate((np.zeros(int(0.1 * R), np.float32), others[: -int(0.1 * R)])) * 0.3
    mine = np.concatenate((silence(12), speech(6, 3), silence(2)))
    write(tmp_path / "others.wav", others)
    write(tmp_path / "me.wav", echo + mine)
    outcome = process.run(me=tmp_path / "me.wav", others=tmp_path / "others.wav", recognizer=Recognizer(),
                          models=models())
    me_turns = [t for t in outcome.turns if t["speaker"] == "me"]
    assert me_turns and all(t["start"] >= 11.5 for t in me_turns)  # nothing of "me" while only the echo played
    assert outcome.dropped_echo > 5.0


def test_a_mixed_recording_has_no_me(tmp_path):
    write(tmp_path / "mixed.wav", np.concatenate((speech(5, 1), silence(3), speech(5, 2))))
    turns = process.process(tmp_path, recognizer=Recognizer(), models=models())
    assert turns and {t["speaker"] for t in turns} == {"s1"}


def test_long_speech_is_cut_into_pieces_no_longer_than_the_limit(tmp_path):
    write(tmp_path / "mixed.wav", speech(65, 7))
    recognizer = Recognizer()
    process.run(mixed=tmp_path / "mixed.wav", recognizer=recognizer, models=models())
    assert len(recognizer.pieces) >= 4
    assert max(recognizer.pieces) <= process.MAX_PIECE + 2 * process.PAD + 0.01
    assert sum(recognizer.pieces) == pytest.approx(65, abs=1.5)


def test_pieces_join_close_speech_and_split_long_speech():
    speech_prob = np.ones(10000, dtype=np.float32)
    speech_prob[int(25.0 * R / 270)] = 0.0  # the quietest moment in the second half of the first 20 s
    out = process.pieces([(1.0, 2.0), (2.5, 3.0), (10.0, 40.0)], speech_prob, 45.0)
    assert out[0] == pytest.approx((0.8, 3.2))  # joined, with context around it
    assert len(out) == 3
    assert out[1][1] == pytest.approx(25.0, abs=0.05) and out[2][0] == pytest.approx(25.0, abs=0.05)


def test_cancel_stops_it(tmp_path):
    write(tmp_path / "mixed.wav", speech(30, 1))
    with pytest.raises(Cancelled):
        process.run(mixed=tmp_path / "mixed.wav", recognizer=Recognizer(), models=models(), cancel=lambda: True)


def test_missing_or_unreadable_recordings_are_errors(tmp_path):
    with pytest.raises(ProcessError, match="missing"):
        process.run(me=tmp_path / "me.wav", others=tmp_path / "others.wav", recognizer=Recognizer(), models=models())
    (tmp_path / "mixed.wav").write_bytes(b"garbage")
    with pytest.raises(ProcessError, match="could not be read"):
        process.process(tmp_path, recognizer=Recognizer(), models=models())


def test_a_recognizer_failure_is_an_error_with_a_plain_message(tmp_path):
    write(tmp_path / "mixed.wav", speech(5, 1))

    def broken(samples):
        raise RuntimeError("onnx went wrong")

    with pytest.raises(ProcessError) as info:
        process.run(mixed=tmp_path / "mixed.wav", recognizer=broken, models=models())
    assert str(info.value) == process.FAILED


def test_models_that_are_not_downloaded_are_errors(tmp_path):
    write(tmp_path / "mixed.wav", speech(5, 1))
    with pytest.raises(ProcessError, match="speech model"):
        process.run(mixed=tmp_path / "mixed.wav", recognizer=ParakeetRecognizer(PARAKEET_V2), models=models())
    with pytest.raises(ProcessError, match="speaker models"):
        process.run(mixed=tmp_path / "mixed.wav", recognizer=Recognizer())


def test_parakeet_runs_each_piece_under_dictations_lock(monkeypatch):
    held = []

    class Timed:
        def recognize(self, samples, sample_rate):
            held.append(parakeet._run_lock.locked())
            return SimpleNamespace(tokens=[" Hi", "."], timestamps=[0.1, 0.3])

    monkeypatch.setattr(parakeet, "_get_model", lambda model: SimpleNamespace(with_timestamps=lambda: Timed()))
    recognizer = ParakeetRecognizer(PARAKEET_V2)
    assert recognizer(np.zeros(R, dtype=np.float32)) == ([" Hi", "."], [0.1, 0.3])
    recognizer(np.zeros(R, dtype=np.float32))
    assert held == [True, True]
    assert not parakeet._run_lock.locked()  # let go between pieces, so a dictation can run


def test_a_dictation_can_run_between_pieces(tmp_path, monkeypatch):
    """While a meeting is processed, the lock is free between pieces."""
    free_between = []

    def recognizer(samples):
        got = parakeet._run_lock.acquire(blocking=False)
        free_between.append(got)
        if got:
            parakeet._run_lock.release()
        return [" ok."], [0.0]

    write(tmp_path / "mixed.wav", np.concatenate((speech(3, 1), silence(3), speech(3, 2))))
    process.run(mixed=tmp_path / "mixed.wav", recognizer=recognizer, models=models())
    assert free_between and all(free_between)
    assert threading.active_count() >= 1
