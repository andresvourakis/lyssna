"""Echo rejection on synthetic signals: speech-like noise bursts for the others, the same played
back into the microphone a little later and quieter (no headphones), the person's own voice
alone and over the others, and the headphones case where nothing must be dropped."""

import numpy as np

from lyssna.meeting import echo

R = 16000


def speech(seconds, seed, level=0.1):
    """Noise in syllable-like bursts (0.1 to 0.3 s, short gaps): loudness that rises and falls
    the way speech does."""
    rng = np.random.default_rng(seed)
    n = int(seconds * R)
    env = np.zeros(n)
    t = 0
    while t < n:
        d = min(int(rng.uniform(0.1, 0.3) * R), n - t)
        env[t:t + d] = np.hanning(d) * rng.uniform(0.5, 1.0)
        t += d + int(rng.uniform(0.02, 0.25) * R)
    return (rng.standard_normal(n) * env * level).astype(np.float32)


def played_back(x, delay=0.12, gain=0.3):
    d = int(delay * R)
    return np.concatenate((np.zeros(d, np.float32), x[:-d])) * gain


def noise(n, seed=9):
    return (np.random.default_rng(seed).standard_normal(n) * 1e-3).astype(np.float32)


def share(mask, start, end):
    return float(mask[int(start / echo.HOP):int(end / echo.HOP)].mean())


def meeting():
    """Others talk 0 to 20 s and 30 to 50 s. The person talks alone 22 to 28 s, and over the
    others 35 to 40 s."""
    others = np.concatenate((speech(20, 1), np.zeros(10 * R, np.float32), speech(20, 2)))
    me = np.zeros_like(others)
    me[22 * R:28 * R] = speech(6, 3)
    me[35 * R:40 * R] = speech(5, 4)
    return me, others


def test_without_headphones_the_others_echo_is_dropped_and_the_person_is_kept():
    me, others = meeting()
    mic = me + played_back(others) + noise(len(others))
    mask = echo.echo_mask(echo.envelope(mic), echo.envelope(others))
    assert share(mask, 1, 19) > 0.9       # only the others, through the speakers
    assert share(mask, 42, 49) > 0.9
    assert share(mask, 22, 28) == 0.0     # the person alone
    assert share(mask, 35, 40) < 0.25     # the person over the others: mostly kept


def test_the_delay_is_found():
    _, others = meeting()
    mic = played_back(others, delay=0.2) + noise(len(others))
    o = echo.envelope(others)
    assert abs(echo.estimate_lag(echo.envelope(mic), o, echo.talking(o)) - 10) <= 1  # 0.2 s in 20 ms hops


def test_with_headphones_nothing_is_dropped():
    me, others = meeting()
    mask = echo.echo_mask(echo.envelope(me + noise(len(me))), echo.envelope(others))
    assert not mask.any()


def test_when_the_others_are_silent_nothing_is_dropped():
    me = speech(10, 5)
    mask = echo.echo_mask(echo.envelope(me), echo.envelope(np.zeros_like(me)))
    assert not mask.any()


def test_a_loud_echo_still_counts_as_echo():
    """Speakers turned up: the echo is as loud as the person's own voice would be."""
    me, others = meeting()
    mic = me + played_back(others, gain=1.0) + noise(len(others))
    mask = echo.echo_mask(echo.envelope(mic), echo.envelope(others))
    assert share(mask, 1, 19) > 0.9 and share(mask, 22, 28) == 0.0


def test_speech_regions_lose_the_echo_spans():
    regions = [(0.0, 10.0), (12.0, 14.0)]
    assert echo.remove(regions, [(2.0, 5.0), (13.9, 20.0)]) == [(0.0, 2.0), (5.0, 10.0), (12.0, 13.9)]
    assert echo.remove([(0.0, 1.0)], [(0.1, 0.9)]) == []  # leftovers too short to be words
    mask = np.zeros(100, dtype=bool)
    mask[10:40] = True
    mask[60:65] = True  # 0.1 s: too short to cut out
    assert echo.spans(mask) == [(0.2, 0.8)]


def test_faint_pickup_of_the_others_is_dropped_when_the_persons_level_is_known():
    """Headphones that leak, or people in the same room: the others reach the microphone 25 dB
    under the person's voice, too faint for the envelopes to follow each other."""
    me, others = meeting()
    faint = played_back(others, delay=0.01, gain=10 ** (-25 / 20)) + noise(len(others), 3) * 3
    mic = me + faint
    m_db = echo.envelope(mic)
    spoken = np.zeros(len(m_db), dtype=bool)
    spoken[: int(50 / echo.HOP)] = m_db[: int(50 / echo.HOP)] > -45  # what speech detection would find
    mask = echo.echo_mask(m_db, echo.envelope(others), speech=spoken)
    assert share(mask, 1, 19) > 0.9
    assert share(mask, 22, 28) == 0.0
    assert share(mask, 35, 40) < 0.25
    assert not echo.echo_mask(m_db, echo.envelope(others), speech=np.zeros_like(spoken))[int(22 / echo.HOP):int(28 / echo.HOP)].any()
