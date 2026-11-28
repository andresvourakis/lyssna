"""16-bit mono WAV files for meeting tracks: written as the audio arrives, read back in pieces.

The writer never holds the meeting in memory. It appends samples as they come and rewrites the
two size fields of the header every few seconds and on close, so a crash leaves a file every
player can open, missing at most the last few seconds' worth of size in the header; repair()
then sets the sizes from the file's real length. The file is owner-only from the start.

The reader reads any range of samples without loading the rest, so a three-hour track costs a
few megabytes at a time. It reads PCM 16-bit WAV at 16 kHz with any number of channels (mixed
down to mono), which covers Lyssna's own tracks and the usual exports."""

from __future__ import annotations

import os
import struct
import threading
import time
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
HEADER_BYTES = 44
FIX_EVERY = 5.0  # seconds between header rewrites while writing


def _header(data_bytes: int, rate: int = SAMPLE_RATE) -> bytes:
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + data_bytes, b"WAVE", b"fmt ", 16, 1, 1, rate,
                       rate * 2, 2, 16, b"data", data_bytes)


class WavWriter:
    """Appends float samples (-1..1, 16 kHz mono) to a new 16-bit WAV. Thread-safe."""

    def __init__(self, path: Path, now=time.monotonic, fix_every: float = FIX_EVERY):
        self.path = Path(path)
        self._now = now
        self._fix_every = fix_every
        self._lock = threading.Lock()
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.chmod(self.path, 0o600)
        self._file = os.fdopen(fd, "wb")
        self._file.write(_header(0))
        self._frames = 0
        self._fixed_at = self._now()

    @property
    def frames(self) -> int:
        return self._frames

    @property
    def closed(self) -> bool:
        return self._file is None

    def write(self, samples: np.ndarray) -> None:
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return
        pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        with self._lock:
            if self._file is None:
                return
            self._file.write(pcm)
            self._frames += samples.size
            if self._now() - self._fixed_at >= self._fix_every:
                self._fix()

    def _fix(self) -> None:
        f = self._file
        f.flush()
        f.seek(0)
        f.write(_header(self._frames * 2))
        f.seek(0, os.SEEK_END)
        f.flush()
        self._fixed_at = self._now()

    def flush(self) -> None:
        """Rewrite the header and push everything to disk now."""
        with self._lock:
            if self._file is not None:
                self._fix()
                os.fsync(self._file.fileno())

    def close(self) -> None:
        with self._lock:
            if self._file is None:
                return
            try:
                self._fix()
                os.fsync(self._file.fileno())
            finally:
                self._file.close()
                self._file = None


def repair(path: Path) -> int:
    """Set the header sizes of one of our own track files from its real length (after a crash).
    Returns the number of samples; 0 for a file too short to hold a header."""
    path = Path(path)
    size = path.stat().st_size
    if size < HEADER_BYTES:
        return 0
    frames = (size - HEADER_BYTES) // 2
    with open(path, "r+b") as f:
        f.write(_header(frames * 2))
        f.truncate(HEADER_BYTES + frames * 2)  # an odd last byte from a cut-off write
    return frames


class WavReader:
    """Reads samples of a PCM 16-bit WAV at 16 kHz as float32 mono, any range at a time."""

    def __init__(self, path: Path):
        self.path = Path(path)
        with open(self.path, "rb") as f:
            riff = f.read(12)
            if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
                raise ValueError("not a WAV file")
            fmt = None
            while True:
                head = f.read(8)
                if len(head) < 8:
                    raise ValueError("no audio in the WAV file")
                kind, size = struct.unpack("<4sI", head)
                if kind == b"fmt ":
                    fmt = struct.unpack("<HHIIHH", f.read(16))
                    f.seek(size - 16 + (size & 1), os.SEEK_CUR)
                elif kind == b"data":
                    if fmt is None:
                        raise ValueError("no format before the audio")
                    self._offset = f.tell()
                    available = self.path.stat().st_size - self._offset
                    self._data_bytes = min(size, available) if size else available
                    break
                else:
                    f.seek(size + (size & 1), os.SEEK_CUR)
        audio_format, channels, rate, _, _, bits = fmt
        if audio_format not in (1, 0xFFFE) or bits != 16:
            raise ValueError("not 16-bit PCM")
        if rate != SAMPLE_RATE:
            raise ValueError("not 16 kHz")
        self.channels = channels
        self.rate = rate
        self.length = self._data_bytes // (2 * channels)

    @property
    def seconds(self) -> float:
        return self.length / self.rate

    def read(self, start: int, count: int) -> np.ndarray:
        """`count` samples from `start`, zero-padded past either end of the file."""
        out = np.zeros(max(0, count), dtype=np.float32)
        lo, hi = max(0, start), min(self.length, start + count)
        if hi <= lo:
            return out
        width = 2 * self.channels
        with open(self.path, "rb") as f:
            f.seek(self._offset + lo * width)
            raw = f.read((hi - lo) * width)
        pcm = np.frombuffer(raw[: len(raw) // width * width], dtype="<i2")
        if self.channels > 1:
            samples = pcm.reshape(-1, self.channels).astype(np.float32).mean(axis=1)
        else:
            samples = pcm.astype(np.float32)
        out[lo - start: lo - start + samples.size] = samples / 32767.0
        return out
