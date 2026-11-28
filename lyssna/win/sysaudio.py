"""The computer's sound on Windows: not built yet. The Mac twin is lyssna/mac/sysaudio.py, which
records what the other apps play through a Core Audio process tap. On Windows that will be
WASAPI loopback capture, a later step; until then this module says plainly that it has none, so
the meeting recorder records the microphone alone here."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from ..dictation.recorder import RecorderError

AVAILABLE = False


def status() -> str:
    """Always "unavailable": there is nothing to allow yet."""
    return "unavailable"


def request(callback: Callable[[bool], None]) -> None:
    """Nothing to ask: the callback gets False at once."""
    callback(False)


class EngineInput:
    """The same shape as the Mac's EngineInput. open() always fails with a short reason."""

    def __init__(self, backend=None):
        self._backend = backend

    def open(self, on_chunk: Callable[[np.ndarray, float], None], on_lost: Callable[[], None]) -> float:
        raise RecorderError("Recording the computer's sound is not available on Windows yet")

    def close(self) -> None:
        """Nothing was opened, so there is nothing to close."""
