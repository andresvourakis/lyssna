"""Echo rejection for the microphone track: without headphones the microphone also hears the
others through the speakers, and that must not end up in the transcript as "Me".

The rule works on loudness envelopes (decibels every HOP seconds) of the two tracks:

1. The echo arrives a fixed delay after the computer plays it (the sound card, the air). That
   delay is estimated once for the meeting, as the lag (0 to MAX_LAG) at which the two
   envelopes correlate best while the others talk.
2. A stretch of WINDOW seconds in which the others talk is an echo candidate when the
   microphone's envelope follows theirs closely (correlation of at least CORRELATION at that
   lag): its loudness rises and falls with theirs.
3. Over the candidates, the echo's level relative to the others' is estimated (the median
   difference in decibels: speaker volume, distance, microphone gain).
4. A candidate is echo unless the microphone is clearly louder than the echo would be (by
   MARGIN decibels) for at least OWN_SHARE of it: that is the person talking over the others.
5. Quiet pickup: the person's own speaking level is measured where they speak and the others
   do not. A stretch in which the others talk and the microphone stays more than QUIET_DB
   under that level nearly throughout is not the person either, whether or not it follows the
   others' envelope: faint echo, sound leaking from headphones, people in the same room.

Where the others are silent nothing is ever dropped. With headphones and a quiet room the
microphone neither follows the others nor picks them up faintly, and nothing is dropped.

Tested on synthetic signals and on AMI headset recordings with a simulated echo; not yet on a
real laptop in a real call, which is the case that matters."""

from __future__ import annotations

import numpy as np

HOP = 0.02            # seconds per envelope value
MAX_LAG = 0.5         # seconds the echo may arrive after the computer played the sound
WINDOW = 1.0          # seconds judged at a time (half overlapping)
CORRELATION = 0.6     # how closely the microphone must follow the others to be a candidate
MARGIN = 6.0          # decibels above the expected echo that count as the person's own voice
OWN_SHARE = 0.3       # share of a window that must be the person's own voice to keep it
QUIET_DB = 12.0       # decibels under the person's own speaking level that are not the person
QUIET_SHARE = 0.85    # share of a stretch that must be that quiet to drop it
ACTIVE_DB = 15.0      # decibels above the others' quiet level that count as them talking
FLOOR_DB = -100.0


def envelope(samples: np.ndarray, rate: int = 16000, hop: float = HOP) -> np.ndarray:
    """Loudness in decibels (full scale) for every `hop` seconds of `samples`."""
    n = int(rate * hop)
    count = len(samples) // n
    if count == 0:
        return np.zeros(0, dtype=np.float32)
    blocks = np.asarray(samples[: count * n], dtype=np.float64).reshape(count, n)
    power = np.mean(blocks * blocks, axis=1)
    return (10 * np.log10(np.maximum(power, 10 ** (FLOOR_DB / 10)))).astype(np.float32)


def talking(db: np.ndarray, above: float = ACTIVE_DB) -> np.ndarray:
    """Where a track is clearly louder than its own quiet level (its 10th percentile)."""
    if not len(db):
        return np.zeros(0, dtype=bool)
    return db > np.percentile(db, 10) + above


def _delayed(x: np.ndarray, lag: int, fill) -> np.ndarray:
    """x shifted later by `lag` values (x[t - lag] at t)."""
    if lag <= 0:
        return x
    return np.concatenate((np.full(lag, fill, dtype=x.dtype), x[:-lag]))[: len(x)]


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 0 else 0.0


def estimate_lag(me: np.ndarray, others: np.ndarray, active: np.ndarray, *, hop: float = HOP,
                 max_lag: float = MAX_LAG) -> int:
    """The delay (in hops) at which the microphone follows the others best while they talk."""
    best, best_c = 0, -1.0
    for lag in range(int(max_lag / hop) + 1):
        o = _delayed(others, lag, FLOOR_DB)
        m = _delayed(active, lag, False)
        if m.sum() < 10:
            continue
        c = _corr(me[m], o[m])
        if c > best_c:
            best, best_c = lag, c
    return best


def echo_mask(me: np.ndarray, others: np.ndarray, *, hop: float = HOP, lag: int | None = None,
              speech: np.ndarray | None = None) -> np.ndarray:
    """True for every hop of the microphone envelope `me` that is only the echo of `others`
    (both in decibels, same length and hop). `speech` (True where the microphone track has
    speech, same hops) lets the person's own level be measured for the quiet pickup rule."""
    n = min(len(me), len(others))
    me, others = np.asarray(me[:n], dtype=np.float32), np.asarray(others[:n], dtype=np.float32)
    echo = np.zeros(n, dtype=bool)
    active = talking(others)
    if n == 0 or active.sum() < 10:
        return echo
    if lag is None:
        lag = estimate_lag(me, others, active, hop=hop)
    win = max(4, int(WINDOW / hop))
    shifted = {k: _delayed(others, k, FLOOR_DB) for k in (lag - 1, lag, lag + 1) if k >= 0}
    act = _delayed(active, lag, False)
    own_level = None
    if speech is not None:
        alone = np.asarray(speech[:n], dtype=bool) & ~act & ~active
        if alone.sum() * hop >= 1.0:
            own_level = float(np.median(me[alone]))
    candidates = []
    for start in range(0, max(1, n - win + 1), win // 2):
        sl = slice(start, start + win)
        if act[sl].sum() < win // 2:
            continue
        if own_level is not None and np.mean(me[sl] < own_level - QUIET_DB) >= QUIET_SHARE:
            echo[sl] |= True
        elif max(_corr(me[sl], o[sl]) for o in shifted.values()) >= CORRELATION:
            candidates.append(sl)
    if not candidates:
        return echo
    o = shifted[lag]
    pick = np.zeros(n, dtype=bool)
    for sl in candidates:
        pick[sl] = True
    pick &= act
    gain = float(np.median(me[pick] - o[pick]))
    own = me > o + gain + MARGIN
    for sl in candidates:
        a = act[sl]
        if own[sl][a].mean() < OWN_SHARE:
            echo[sl] |= True
    return echo


def spans(mask: np.ndarray, hop: float = HOP, min_seconds: float = 0.4) -> list[tuple[float, float]]:
    """(start, end) seconds of the True runs of at least `min_seconds`."""
    padded = np.concatenate(([False], np.asarray(mask, dtype=bool), [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return [(a * hop, b * hop) for a, b in zip(edges[::2], edges[1::2], strict=True) if (b - a) * hop >= min_seconds]


def remove(regions: list[tuple[float, float]], cut: list[tuple[float, float]],
           min_seconds: float = 0.3) -> list[tuple[float, float]]:
    """`regions` with the `cut` spans taken out; leftovers shorter than `min_seconds` go too."""
    out = []
    for start, end in regions:
        pieces = [(start, end)]
        for c0, c1 in cut:
            if c1 <= start or c0 >= end:
                continue
            nxt = []
            for p0, p1 in pieces:
                if c1 <= p0 or c0 >= p1:
                    nxt.append((p0, p1))
                    continue
                if c0 > p0:
                    nxt.append((p0, c0))
                if c1 < p1:
                    nxt.append((c1, p1))
            pieces = nxt
        out += [p for p in pieces if p[1] - p[0] >= min_seconds]
    return out
