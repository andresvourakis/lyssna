"""Which other apps are using the microphone, on Windows: not built yet. The Mac twin is
lyssna/mac/calls.py, which reads Core Audio's process objects. On Windows that could be the
microphone's entries under the privacy settings' "currently in use" list, a later step; until
then this module says plainly that it has none, so Lyssna never offers to record a call here."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

AVAILABLE = False


@dataclass(frozen=True)
class Caller:
    """The same shape as the Mac's Caller."""

    bundle_id: str
    pid: int
    name: str = ""
    app_bundle_id: str = ""


def current(backend=None) -> list[Caller]:
    """Always []: nothing is watched yet."""
    return []


class Watcher:
    """The same shape as the Mac's Watcher. It never starts a thread and never reports."""

    def __init__(self, on_change: Callable[[list[Caller]], None], interval: float = 2.0, *,
                 every_poll: bool = False, backend=None):
        self.on_change = on_change
        self.interval = interval
        self.every_poll = every_poll

    def start(self) -> None:
        """Nothing to watch."""

    def stop(self) -> None:
        """Nothing was started, so there is nothing to stop."""
