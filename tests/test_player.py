"""Reader.seek_to maps a whole-reading fraction onto (sentence, offset)."""

from lyssna import player as player_module
from lyssna.player import Reader, Session


class FakePlayer:
    def __init__(self, duration=10.0):
        self._t = 0.0
        self._d = duration

    def currentTime(self):
        return self._t

    def setCurrentTime_(self, t):
        self._t = t

    def duration(self):
        return self._d

    def stop(self):
        pass


def make(chunks, index, durations):
    r = Reader(lambda: None)
    s = Session(chunks=chunks, provider=None)
    s.index = index
    s.durations = durations
    s.player = FakePlayer(durations.get(index, 10.0))
    r._session = s
    return r, s


def test_seek_within_current_sentence():
    r, s = make(["a" * 100, "b" * 100, "c" * 100], 0, {0: 10.0})
    r.seek_to(0.1)  # 30s total by estimate → 3s, inside sentence 0
    assert abs(s.player.currentTime() - 3.0) < 0.01
    assert s.skip == 0


def test_seek_into_later_sentence_sets_skip_and_offset():
    r, s = make(["a" * 100, "b" * 100, "c" * 100], 0, {0: 10.0})
    r.seek_to(0.5)  # 15s → sentence 1, 5s in
    assert s.skip == 1
    assert abs(s.start_offset - 5.0) < 0.01


def test_seek_backwards_keeps_pause_state():
    r, s = make(["a" * 100, "b" * 100, "c" * 100], 2, {0: 10.0, 1: 10.0, 2: 10.0})
    s.paused = True
    r.seek_to(0.0)
    assert s.skip == -2 and s.paused is True
    assert s.start_offset == 0.0


def test_seek_clamps_at_end_of_current_sentence():
    r, s = make(["a" * 100], 0, {0: 10.0})
    r.seek_to(1.0)
    assert s.player.currentTime() <= 10.0


class FakeClock:
    """Stands in for time.monotonic/time.sleep so gap tests run instantly; `on_sleep` can act mid-gap."""

    def __init__(self, on_sleep=None):
        self.now = 0.0
        self.slept = 0.0
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.now

    def sleep(self, dt):
        self.now += dt
        self.slept += dt
        if self.on_sleep:
            self.on_sleep()


class EndedPlayer(FakePlayer):
    """A player whose sentence has already played to its end."""

    def play(self):
        pass

    def isPlaying(self):
        return False


def gap_session(monkeypatch, on_sleep=None):
    clock = FakeClock(on_sleep)
    monkeypatch.setattr(player_module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(player_module.time, "sleep", clock.sleep)
    r = Reader(lambda: None, speed=2.0)
    s = Session(chunks=["a" * 40, "b" * 40], pauses=[0.6, 0.0], provider=None)
    r._session = s
    return r, s, clock


def test_gap_after_a_sentence_is_scaled_by_speed(monkeypatch):
    r, s, clock = gap_session(monkeypatch)
    r._wait_gap(s, 0.6)
    assert abs(clock.slept - 0.3) < 0.03


def test_gap_ends_early_on_stop(monkeypatch):
    r, s, clock = gap_session(monkeypatch, on_sleep=lambda: s.stop.set())
    r._wait_gap(s, 0.6)
    assert clock.slept < 0.05


def test_gap_ends_early_on_skip(monkeypatch):
    r, s, clock = gap_session(monkeypatch, on_sleep=lambda: setattr(s, "skip", 1))
    r._wait_gap(s, 0.6)
    assert clock.slept < 0.05


def test_play_loop_waits_the_gap_between_sentences_only(monkeypatch):
    r, s, clock = gap_session(monkeypatch)
    s.audio = {0: object(), 1: object()}
    played = []
    monkeypatch.setattr(r, "_make_player", lambda audio: played.append(audio) or EndedPlayer(1.0))
    r._play_loop(s)
    assert played == [s.audio[0], s.audio[1]]
    assert abs(clock.slept - 0.3) < 0.03  # 0.6 s after the first sentence at 2x, nothing after the last


def test_play_loop_skip_during_gap_moves_on_once(monkeypatch):
    r, s, clock = gap_session(monkeypatch, on_sleep=lambda: setattr(s, "skip", 1))
    s.chunks.append("c" * 40)
    s.pauses = [0.6, 0.6, 0.0]
    s.audio = {0: "a", 1: "b", 2: "c"}
    played = []
    monkeypatch.setattr(r, "_make_player", lambda audio: played.append(audio) or EndedPlayer(1.0))
    r._play_loop(s)
    assert played == ["a", "b", "c"]  # each skip lands on the sentence after the one just played
    assert clock.slept < 0.1
