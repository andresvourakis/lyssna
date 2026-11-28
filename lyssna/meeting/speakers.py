"""Who spoke when, on this computer: speech detection and speaker separation for a track.

Two small models on the onnxruntime the app already ships (CPU only, 4 threads):

- pyannote's segmentation 3.0 looks at 10 s windows and says, for each 17 ms frame, whether
  nobody, one or two of up to three local speakers talk. Its "nobody" share gives the speech
  detection for every track.
- CAM++ turns one local speaker's speech in one window into a voice embedding.

The windows' local speakers are then matched across the meeting by clustering the embeddings
(average linkage on cosine distance, stopped at THRESHOLD, so the number of people need not be
known), and each frame is given the clusters that were most active there, as many as the
windows say are talking. This is the pipeline pyannote and sherpa-onnx use, in numpy over
onnxruntime, so there is no second copy of onnxruntime in the app.

The settings were measured on six AMI meetings (four people each, four sites): average linkage
found four speakers in all six anywhere from 0.4 to 0.6, where sherpa-onnx's complete linkage
needed a different threshold for nearly every meeting. Meetings of two or eight people were
not measured.

Audio is read from the track a window at a time, so memory stays flat however long the meeting
is. Nothing here logs audio; the log gets counts and durations."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger("lyssna.meeting.speakers")

SAMPLE_RATE = 16000
WINDOW = 10 * SAMPLE_RATE  # the segmentation model's window
FRAME_STEP = 270           # samples between the model's output frames
FRAME_FIELD = 991          # samples each output frame looks at
THREADS = 4
STEP = 1.0                 # seconds between windows when separating speakers
SPEECH_STEP = 5.0          # seconds between windows when only finding speech
BATCH = 8                  # windows per segmentation call
THRESHOLD = 0.58           # average cosine distance past which two groups of voices are different people
LINKAGE = "average"
MIN_EMBED = 0.5            # seconds of one voice in a window for its embedding to be clustered
MIN_ASSIGN = 0.2           # seconds below which a window's voice gets no embedding at all
MAX_CLUSTERED = 2500       # embeddings clustered directly; the rest join the nearest cluster
MIN_SPEAKER = 0.015        # a cluster with a smaller share of the clustered embeddings is folded in
MIN_ON, MIN_OFF = 0.3, 0.5  # seconds: shortest speaker turn kept, shortest pause between two turns
SPEECH_ON, SPEECH_OFF = 0.5, 0.35  # speech probability to start and to end speech

# The model's 7 classes (powerset of 3 speakers, at most 2 at once) as which speakers talk.
_POWERSET = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0], [1, 0, 1], [0, 1, 1]], dtype=np.uint8)


class Cancelled(Exception):
    """The caller asked to stop."""


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    speaker: int  # 0..N-1, in no particular order


def frame_start(g: int | np.ndarray) -> float | np.ndarray:
    """Seconds where output frame `g` (counted from the track start) begins."""
    return (g * FRAME_STEP + (FRAME_FIELD - FRAME_STEP) / 2) / SAMPLE_RATE


# -- the models -------------------------------------------------------------------------------


def _make_session(path, threads: int = THREADS):
    """One onnxruntime session on the CPU. Tests replace this, so no model loads there."""
    import onnxruntime as rt

    options = rt.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    return rt.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


class Models:
    """The segmentation session and (for speaker separation) the embedding session. Anything
    with onnxruntime's run(outputs, feeds) works, which is how tests pass fakes."""

    def __init__(self, segmentation, embedding=None):
        self.segmentation = segmentation
        self.embedding = embedding

    @classmethod
    def load(cls, segmentation_path, embedding_path=None, threads: int = THREADS) -> Models:
        seg = _make_session(segmentation_path, threads)
        emb = _make_session(embedding_path, threads) if embedding_path is not None else None
        return cls(seg, emb)

    def segment(self, windows: np.ndarray) -> np.ndarray:
        """(B, WINDOW) samples -> (B, frames, 7) log-probabilities of the 7 classes."""
        return np.asarray(self.segmentation.run(None, {"x": windows[:, None, :]})[0], dtype=np.float32)

    def embed(self, fbanks: np.ndarray) -> np.ndarray:
        """(T, 80) normalized filter bank frames -> a unit-length voice embedding."""
        out = np.asarray(self.embedding.run(None, {"x": fbanks[None]})[0], dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(out))
        return out / norm if norm > 0 else out


# -- the embedding model's input ------------------------------------------------------------


def _mel_banks(bins: int = 80, fft: int = 512, rate: int = SAMPLE_RATE, low: float = 20.0,
               high: float = -400.0) -> np.ndarray:
    """Kaldi's triangular mel filters, (bins, fft // 2 + 1); a negative `high` counts down from
    half the rate."""
    def mel(f):
        return 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)

    lo, hi = mel(low), mel(high if high > 0 else rate / 2 + high)
    delta = (hi - lo) / (bins + 1)
    freqs = mel(np.arange(fft // 2) * rate / fft)
    banks = np.zeros((bins, fft // 2 + 1), dtype=np.float32)
    for b in range(bins):
        left, center, right = lo + b * delta, lo + (b + 1) * delta, lo + (b + 2) * delta
        up = (freqs - left) / (center - left)
        down = (right - freqs) / (right - center)
        banks[b, : fft // 2] = np.clip(np.minimum(up, down), 0.0, None)
    return banks


_BANKS = _mel_banks()
_POVEY = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** 0.85


def fbank(samples: np.ndarray) -> np.ndarray:
    """80 log mel filter bank energies every 10 ms over 25 ms frames, as Kaldi computes them with
    sherpa-onnx's settings for this model (no dither, DC removed, pre-emphasis 0.97, Povey
    window, 20 to 7600 Hz, frames centred on every 10 ms with the edges mirrored). The same
    embeddings as sherpa-onnx's to four decimals. (frames, 80) float32."""
    samples = np.asarray(samples, dtype=np.float32).reshape(-1)
    count = (samples.size + 80) // 160
    if count == 0 or samples.size < 200:
        return np.zeros((0, 80), dtype=np.float32)
    padded = np.concatenate((samples[:120][::-1], samples, samples[::-1][:400]))
    frames = np.lib.stride_tricks.sliding_window_view(padded, 400)[::160][:count].astype(np.float64)
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1].copy()
    frames[:, 0] *= 1 - 0.97
    power = np.abs(np.fft.rfft(frames * _POVEY, n=512)) ** 2
    energies = power @ _BANKS.T
    return np.log(np.maximum(energies, np.finfo(np.float32).eps)).astype(np.float32)


# -- one pass over a track -----------------------------------------------------------------------


@dataclass
class Scan:
    """What one pass over a track found."""

    length: int                       # samples in the track
    speech: np.ndarray                # speech probability per output frame of the track
    offsets: list[int] = field(default_factory=list)   # first sample of each window
    local: np.ndarray | None = None   # (windows, frames, 3) which local speaker talks (0/1)
    keys: list[tuple[int, int]] = field(default_factory=list)   # (window, local speaker) per embedding
    embeddings: np.ndarray | None = None   # (len(keys), dim)
    seconds: np.ndarray | None = None      # seconds of speech behind each embedding

    @property
    def frames(self) -> int:
        return len(self.speech)


def _windows(length: int, step: int) -> list[int]:
    if length <= WINDOW:
        return [0]
    return [i * step for i in range(math.ceil((length - WINDOW) / step) + 1)]


def scan(track, models: Models, *, speakers: bool = True, step: float | None = None,
         progress: Callable[[float], None] | None = None, cancel: Callable[[], bool] | None = None) -> Scan:
    """Run the segmentation model over `track` (anything with `length` and `read(start, n)`),
    and with `speakers` also the embedding model over each window's voices."""
    step_samples = int((step if step is not None else (STEP if speakers else SPEECH_STEP)) * SAMPLE_RATE)
    offsets = _windows(track.length, step_samples)
    speech_sum: np.ndarray | None = None
    cover: np.ndarray | None = None
    local: np.ndarray | None = None
    keys: list[tuple[int, int]] = []
    vectors: list[np.ndarray] = []
    seconds: list[float] = []
    for first in range(0, len(offsets), BATCH):
        if cancel is not None and cancel():
            raise Cancelled
        batch = offsets[first: first + BATCH]
        audio = np.stack([track.read(o, WINDOW) for o in batch])
        logp = models.segment(audio)
        frames = logp.shape[1]
        if speech_sum is None:
            total = round(offsets[-1] / FRAME_STEP) + frames
            speech_sum, cover = np.zeros(total, dtype=np.float32), np.zeros(total, dtype=np.float32)
            if speakers:
                local = np.zeros((len(offsets), frames, 3), dtype=np.uint8)
        active = _POWERSET[np.argmax(logp, axis=-1)]
        speech = 1.0 - np.exp(logp[..., 0])
        for b, offset in enumerate(batch):
            g = round(offset / FRAME_STEP)
            speech_sum[g: g + frames] += speech[b]
            cover[g: g + frames] += 1
            if not speakers:
                continue
            w = first + b
            local[w] = active[b]
            feats = None
            for s in range(3):
                mask = active[b, :, s].astype(bool)
                if not mask.any():
                    continue
                clean = mask & (active[b].sum(axis=1) == 1)
                if clean.sum() * FRAME_STEP / SAMPLE_RATE >= MIN_EMBED:
                    mask = clean
                if feats is None:
                    feats = fbank(audio[b])
                pick = mask[_fbank_to_frame(len(feats), frames)]
                if pick.sum() * 0.01 < MIN_ASSIGN:
                    continue
                x = feats[pick]
                vectors.append(models.embed(x - x.mean(axis=0, keepdims=True)))
                keys.append((w, s))
                seconds.append(float(pick.sum()) * 0.01)
        if progress is not None:
            progress(min(1.0, (first + len(batch)) / len(offsets)))
    speech_prob = speech_sum / np.maximum(cover, 1)
    # Frames past the track's end were zero padding.
    speech_prob = speech_prob[: max(1, math.ceil(track.length / FRAME_STEP))]
    result = Scan(track.length, speech_prob, offsets, local, keys)
    if speakers:
        result.embeddings = np.stack(vectors) if vectors else np.zeros((0, 0), dtype=np.float32)
        result.seconds = np.asarray(seconds, dtype=np.float32)
    log.info("scanned %.0f s of audio: %d windows, %d voice embeddings", track.length / SAMPLE_RATE, len(offsets),
             len(keys))
    return result


def _fbank_to_frame(count: int, frames: int) -> np.ndarray:
    """For each 10 ms filter bank frame of a window, the segmentation frame at its centre."""
    centre = np.arange(count) * 160 + 80
    return np.clip(np.round((centre - FRAME_FIELD / 2) / FRAME_STEP).astype(np.int64), 0, frames - 1)


# -- speech regions ---------------------------------------------------------------------------


def runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """[start, end) index pairs of the True runs in a boolean array."""
    padded = np.concatenate(([False], np.asarray(mask, dtype=bool), [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return list(zip(edges[::2].tolist(), edges[1::2].tolist(), strict=True))


def _tidy(spans: list[tuple[float, float]], min_on: float, min_off: float) -> list[tuple[float, float]]:
    """Join spans closer than `min_off`, then drop those shorter than `min_on`."""
    joined: list[list[float]] = []
    for start, end in spans:
        if joined and start - joined[-1][1] < min_off:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])
    return [(s, e) for s, e in joined if e - s >= min_on]


def speech_regions(speech: np.ndarray, *, on: float = SPEECH_ON, off: float = SPEECH_OFF,
                   min_on: float = 0.25, min_off: float = 0.3) -> list[tuple[float, float]]:
    """Seconds (start, end) where the speech probability rises past `on` until it falls under `off`."""
    speech = np.asarray(speech, dtype=np.float32)
    # Hysteresis: each frame takes the state of the last frame that was above `on` or below `off`.
    events = np.where(speech > on, 1, np.where(speech < off, -1, 0))
    last = np.maximum.accumulate(np.where(events != 0, np.arange(len(speech)), -1))
    state = (last >= 0) & (events[np.maximum(last, 0)] == 1)
    spans = [(float(frame_start(a)), float(frame_start(b))) for a, b in runs(state)]
    return _tidy(spans, min_on, min_off)


# -- clustering -----------------------------------------------------------------------------------


def agglomerate(distances: np.ndarray, threshold: float, method: str = LINKAGE) -> np.ndarray:
    """Agglomerative clustering ("complete" or "average" linkage), merging only below
    `threshold`. Nearest neighbour chain, so it takes O(n^2) time and one n x n matrix.
    Returns a label per row."""
    d = np.array(distances, dtype=np.float32)
    n = len(d)
    np.fill_diagonal(d, np.inf)
    size = np.ones(n, dtype=np.float32)
    active = np.ones(n, dtype=bool)
    labels = np.arange(n)
    chain: list[int] = []
    while True:
        if not chain:
            left = np.flatnonzero(active)
            if len(left) < 2:
                break
            chain = [int(left[0])]
        a = chain[-1]
        row = np.where(active, d[a], np.inf)
        row[a] = np.inf
        b = int(np.argmin(row))
        if len(chain) > 1 and row[chain[-2]] <= row[b]:
            b = chain[-2]
        if not row[b] < threshold:
            # Nothing is near enough to `a`, and merging others never brings them closer.
            active[a] = False
            chain.pop()
            continue
        if len(chain) > 1 and b == chain[-2]:
            chain.pop()
            chain.pop()
            if method == "average":
                d[a] = (size[a] * d[a] + size[b] * d[b]) / (size[a] + size[b])
            else:
                d[a] = np.maximum(d[a], d[b])
            size[a] += size[b]
            d[:, a] = d[a]
            d[a, a] = np.inf
            active[b] = False
            labels[labels == b] = a
        else:
            chain.append(b)
    _, labels = np.unique(labels, return_inverse=True)
    return labels


def cluster(embeddings: np.ndarray, seconds: np.ndarray, *, threshold: float = THRESHOLD,
            max_clustered: int = MAX_CLUSTERED, min_speaker: float = MIN_SPEAKER, method: str = LINKAGE) -> np.ndarray:
    """A speaker number for every embedding. The ones with MIN_EMBED seconds or more are
    clustered (an even sample of at most `max_clustered`); clusters with less than `min_speaker`
    of them are folded into the others; then every embedding joins its nearest cluster."""
    n = len(embeddings)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    x = embeddings / np.maximum(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-9)
    chosen = np.flatnonzero(seconds >= MIN_EMBED)
    if chosen.size == 0:
        chosen = np.arange(n)
    if chosen.size > max_clustered:
        chosen = chosen[np.linspace(0, chosen.size - 1, max_clustered).round().astype(np.int64)]
    sample = x[chosen]
    labels = agglomerate(np.clip(1.0 - sample @ sample.T, 0.0, 2.0), threshold, method)
    counts = np.bincount(labels)
    keep = np.flatnonzero(counts >= max(2, min_speaker * len(chosen)))
    if keep.size == 0:
        keep = np.array([int(np.argmax(counts))])
    centroids = np.stack([sample[labels == k].mean(axis=0) for k in keep])
    for _ in range(2):  # assign everything, then once more against centroids of all members
        centroids /= np.maximum(np.linalg.norm(centroids, axis=1, keepdims=True), 1e-9)
        assigned = np.argmax(x @ centroids.T, axis=1)
        used = np.unique(assigned)
        centroids = np.stack([x[assigned == k].mean(axis=0) for k in used])
    centroids /= np.maximum(np.linalg.norm(centroids, axis=1, keepdims=True), 1e-9)
    return np.argmax(x @ centroids.T, axis=1)


# -- frames to turns -------------------------------------------------------------------------------


def reconstruct(found: Scan, labels: np.ndarray, *, min_on: float = MIN_ON, min_off: float = MIN_OFF) -> list[Segment]:
    """Speaker turns from the windows' local speakers and their cluster labels: each frame gets
    the most active clusters there, as many as the windows count speakers on average."""
    if found.local is None or not len(labels):
        return []
    k = int(labels.max()) + 1
    frames = found.local.shape[1]
    total = round(found.offsets[-1] / FRAME_STEP) + frames
    score = np.zeros((total, k), dtype=np.float32)
    count = np.zeros(total, dtype=np.float32)
    cover = np.zeros(total, dtype=np.float32)
    label_of = {key: int(lab) for key, lab in zip(found.keys, labels, strict=True)}
    for w, offset in enumerate(found.offsets):
        g = round(offset / FRAME_STEP)
        act = found.local[w]
        count[g: g + frames] += act.sum(axis=1)
        cover[g: g + frames] += 1
        chunk = np.zeros((frames, k), dtype=np.float32)
        for s in range(3):
            lab = label_of.get((w, s))
            if lab is not None:
                chunk[:, lab] = np.maximum(chunk[:, lab], act[:, s])
        score[g: g + frames] += chunk
    usable = min(total, max(1, math.ceil(found.length / FRAME_STEP)))
    score = score[:usable] / np.maximum(cover[:usable, None], 1)
    talking = np.minimum(np.rint(count[:usable] / np.maximum(cover[:usable], 1)), k).astype(np.int64)
    rank = np.argsort(np.argsort(-score, axis=1, kind="stable"), axis=1)
    binary = (rank < talking[:, None]) & (score > 0)
    segments = []
    for spk in range(k):
        spans = [(float(frame_start(a)), float(frame_start(b))) for a, b in runs(binary[:, spk])]
        segments += [Segment(s, e, spk) for s, e in _tidy(spans, min_on, min_off)]
    segments.sort(key=lambda s: (s.start, s.end))
    return segments


def diarize(found: Scan, *, threshold: float = THRESHOLD) -> list[Segment]:
    """Speaker turns for a track scanned with speakers=True."""
    if found.embeddings is None or not len(found.keys):
        return []
    labels = cluster(found.embeddings, found.seconds, threshold=threshold)
    segments = reconstruct(found, labels)
    log.info("found %d speakers in %d turns", len({s.speaker for s in segments}), len(segments))
    return segments
