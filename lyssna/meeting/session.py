"""The meeting state machine: record, then make the transcript.

    idle | done | failed -> recording (start) -> processing (stop, or by itself) -> done | failed
    recording -> idle (cancel: the meeting and its audio are deleted)
    processing -> failed (cancel: the audio is kept so it can be processed again)

start(), stop() and cancel() only change the state and return; opening the inputs, closing
them and making the transcript run in order on one worker thread, so the app's main thread
never waits for them. A recording stops by itself after long silence, at its length limit, or
when the microphone goes away; a lost computer sound only says so and the recording goes on.
While recording, the status is sent at TICK intervals with the time and the level.

One meeting at a time: start() is refused while one records or is being processed.

shutdown() (the app quits) closes the tracks safely and leaves the meeting "processing" in the
store; resume_unfinished() at the next launch processes those again. Observers get a fresh
MeetingStatus on every change, on whatever thread produced it (the same convention as the
dictation session): UI observers hop to the main thread themselves.

Never logged: titles, speaker names, transcript text, audio."""

from __future__ import annotations

import dataclasses
import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .. import config
from . import process as process_mod
from . import store as store_mod
from .capture import ME, OTHERS, CaptureError
from .speakers import Cancelled
from .wavfile import WavReader, repair

log = logging.getLogger("lyssna.meeting.session")

TICK = 0.1           # seconds between status updates while recording
SAVE_EVERY = 10.0    # seconds between saves of the running length, for a crash


def _amount(value: float, unit: str) -> str:
    """`value` `unit`s in words: "1 hour", "3 hours", "1.5 hours"."""
    number = round(float(value), 2)
    return f"{number:g} {unit}" if number == 1 else f"{number:g} {unit}s"


def silent_message(minutes: float) -> str:
    """Why a recording stopped by itself after `minutes` with nobody talking ([meeting] silence_minutes)."""
    return f"Stopped after {_amount(minutes, 'minute')} of silence."


def limit_message(hours: float) -> str:
    """Why a recording stopped by itself at its length limit of `hours` ([meeting] max_hours)."""
    return f"Stopped at the limit of {_amount(hours, 'hour')}."


SILENT = silent_message(config.DEFAULTS["meeting"]["silence_minutes"])  # with the default settings
LIMIT = limit_message(config.DEFAULTS["meeting"]["max_hours"])
MIC_LOST = "The microphone stopped, so the meeting was stopped."
SOUND_LOST = "Lyssna can't hear the computer's sound. The microphone is still recording."
NOBODY = "Nobody was heard in this meeting."
CANCELLED = "The transcript was stopped. The recording is kept."
FAILED = "The transcript could not be made."
NO_AUDIO = "The meeting's recording is missing."
START_FAILED = "The meeting could not start."

_BUSY = ("recording", "processing")


@dataclass
class MeetingStatus:
    """What the indicator shows. Observers get a fresh copy on every change."""

    state: str = "idle"     # idle | recording | processing | done | failed
    seconds: float = 0.0    # length so far (recording) or of the meeting being processed
    level: float = 0.0      # 0..1, the louder of the two tracks (recording only)
    progress: float = 0.0   # 0..1 while processing
    meeting_id: str = ""    # the meeting recording, processing, or just done or failed
    message: str = ""       # a short line for the screen, or ""
    session: int = 0        # bumps on every start, so the UI can tell meetings apart

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _timer(delay: float, fn: Callable[[], None]) -> threading.Timer:
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
    return t


def _silence_said(capture) -> str:
    """SILENT with the capture's own silence time (its silence_seconds), SILENT itself when it
    does not say."""
    seconds = getattr(capture, "silence_seconds", None)
    if not isinstance(seconds, (int, float)) or not 0 < seconds < float("inf"):
        return SILENT
    return silent_message(seconds / 60.0)


def _limit_said(capture) -> str:
    """LIMIT with the capture's own length limit (its max_seconds), LIMIT itself when it does not say."""
    seconds = getattr(capture, "max_seconds", None)
    if not isinstance(seconds, (int, float)) or not 0 < seconds < float("inf"):
        return LIMIT
    return limit_message(seconds / 3600.0)


def _default_processor(folder: Path, progress: Callable[[float], None], cancel: Callable[[], bool]) -> list[dict]:
    return process_mod.process(folder, progress=progress, cancel=cancel)


class MeetingSession:
    """`capture_factory(folder, on_lost=, on_silence=, on_limit=)` makes a MeetingCapture
    (start, stop, seconds, level); `processor(folder, progress, cancel)` returns the turns;
    `keep_audio()` says whether the tracks stay after the transcript is made; `timer(delay, fn)`
    runs fn once after delay (threading.Timer by default)."""

    def __init__(self, store: store_mod.MeetingStore, capture_factory: Callable[..., object],
                 processor: Callable[[Path, Callable[[float], None], Callable[[], bool]], list[dict]] = _default_processor,
                 *, keep_audio: Callable[[], bool] = lambda: False,
                 timer: Callable[[float, Callable[[], None]], object] | None = None, tick: float = TICK):
        self.store = store
        self.capture_factory = capture_factory
        self.processor = processor
        self.keep_audio = keep_audio
        self.timer = timer or _timer
        self.tick = tick
        self._status = MeetingStatus()
        self._observers: list[Callable[[MeetingStatus], None]] = []
        self._lock = threading.RLock()
        self._epoch = 0
        self._capture = None                 # the open capture, with
        self._recording_id = ""              # the meeting it records into
        self._cancel = threading.Event()     # stop the transcript being made
        self._quitting = threading.Event()   # the app is quitting: leave it for next launch
        self._saved_at = 0.0
        self._waiting: list[str] = []         # unfinished meetings waiting for the one in hand
        self._jobs: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._worker, daemon=True, name="lyssna-meeting")
        self.thread.start()

    # -- observation ---------------------------------------------------------------------

    def subscribe(self, fn: Callable[[MeetingStatus], None]) -> None:
        self._observers.append(fn)

    @property
    def status(self) -> MeetingStatus:
        with self._lock:
            return dataclasses.replace(self._status)

    @property
    def state(self) -> str:
        return self._status.state

    def _emit(self) -> None:
        snapshot = self.status
        for fn in list(self._observers):
            try:
                fn(snapshot)
            except Exception:
                log.exception("observer failed")

    def _apply(self, **changes) -> int:
        """Change the status (the caller holds the lock); a new state bumps the epoch and clears
        what belonged to the old one."""
        if "state" in changes:
            self._epoch += 1
            changes = {"level": 0.0, "progress": 0.0, "message": "", **changes}
        for k, v in changes.items():
            setattr(self._status, k, v)
        return self._epoch

    def _set_if(self, epoch: int | None, **changes) -> int | None:
        with self._lock:
            if epoch is not None and epoch != self._epoch:
                return None
            new = self._apply(**changes)
        self._emit()
        return new

    # -- actions -------------------------------------------------------------------------

    def start(self, title: str = "") -> bool:
        """Begin recording a new meeting. False while one records or is being processed."""
        with self._lock:
            if self._status.state in _BUSY or self._quitting.is_set():
                return False
            epoch = self._apply(state="recording", session=self._status.session + 1, seconds=0.0, meeting_id="")
        self._emit()
        self._jobs.put(lambda: self._begin(epoch, title))
        return True

    def stop(self, message: str = "") -> bool:
        """Finish recording and make the transcript. False when not recording."""
        with self._lock:
            if self._status.state != "recording":
                return False
            self._cancel.clear()
            epoch = self._apply(state="processing", message=message)
        self._emit()
        self._jobs.put(lambda: self._stopped(epoch))
        return True

    def cancel(self) -> bool:
        """While recording: drop the meeting and its audio. While processing: stop making the
        transcript and keep the audio. False when neither."""
        with self._lock:
            state = self._status.state
            if state == "recording":
                epoch = self._apply(state="idle", seconds=0.0)
            elif state == "processing":
                self._cancel.set()
                return True
            else:
                return False
        self._emit()
        self._jobs.put(lambda: self._discard(epoch))
        return True

    def resume_unfinished(self) -> int:
        """Queue every meeting left recording or processing by the last run (it quit or crashed)
        to be processed now. Returns how many."""
        with self._lock:
            active = self._status.meeting_id if self._status.state in _BUSY else ""
        meetings = [m for m in self.store.unfinished() if m.id != active]
        for meeting in meetings:
            self._jobs.put(lambda m=meeting.id: self._resume(m))
        if meetings:
            log.info("meetings: %d unfinished from the last run", len(meetings))
        return len(meetings)

    def shutdown(self, timeout: float = 10.0) -> None:
        """The app quits: close the tracks (the audio is kept and the meeting is left
        "processing", picked up at the next launch), stop a transcript being made the same
        way, and end the worker."""
        self._quitting.set()
        self._cancel.set()
        capture, meeting_id = self._take_capture()  # also ends the status ticks
        if capture is not None:
            try:
                seconds = capture.stop()
                self.store.update(meeting_id, seconds=seconds, status=store_mod.PROCESSING)
            except Exception:
                log.exception("closing the meeting at quit failed")
        self._jobs.put(None)
        if self.thread is not threading.current_thread():
            self.thread.join(timeout)

    def close(self) -> None:
        """End the worker thread once it has run what is queued (tests)."""
        self._jobs.put(None)

    # -- worker side ------------------------------------------------------------------------

    def _worker(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            try:
                job()
            except Exception:
                log.exception("meeting step failed")

    def _begin(self, epoch: int, title: str) -> None:
        if epoch != self._epoch:
            return
        meeting = None
        try:
            meeting = self.store.create(title)
            folder = self.store.folder(meeting.id)
            # The messages say the capture's own limits, the ones the config set.
            capture = self.capture_factory(folder, on_lost=self._lost,
                                           on_silence=lambda: self.stop(_silence_said(capture)),
                                           on_limit=lambda: self.stop(_limit_said(capture)))
            capture.start()
        except Exception as e:
            log.warning("meeting did not start: %s", type(e).__name__)
            if meeting is not None:
                self.store.delete(meeting.id)
            message = str(e) if isinstance(e, CaptureError) and str(e) else START_FAILED
            self._set_if(epoch, state="failed", message=message)
            self._next_waiting()
            return
        with self._lock:
            self._capture, self._recording_id = capture, meeting.id
            self._saved_at = 0.0
            if epoch == self._epoch:
                self._status.meeting_id = meeting.id
                still = True
            else:
                still = False  # stopped or cancelled while the inputs opened: the queued step follows
        if still:
            self._emit()
            self._arm(epoch)
        log.info("meeting started")

    def _arm(self, epoch: int) -> None:
        self.timer(self.tick, lambda: self._tick(epoch))

    def _tick(self, epoch: int) -> None:
        with self._lock:
            capture, meeting_id = self._capture, self._recording_id
            if epoch != self._epoch or self._status.state != "recording" or capture is None:
                return
            seconds = capture.seconds()
            self._status.seconds = seconds
            self._status.level = capture.level()
            save = seconds - self._saved_at >= SAVE_EVERY
            if save:
                self._saved_at = seconds
        self._emit()
        if save:
            self.store.update(meeting_id, seconds=seconds)
        self._arm(epoch)

    def _lost(self, track: str) -> None:
        if track == ME:
            self.stop(MIC_LOST)
        elif track == OTHERS:
            with self._lock:
                if self._status.state != "recording":
                    return
                self._status.message = SOUND_LOST
            self._emit()

    def _take_capture(self):
        """The open capture and its meeting id (None, "" when nothing is open); hands them over."""
        with self._lock:
            taken = self._capture, self._recording_id
            self._capture, self._recording_id = None, ""
        return taken

    def _stopped(self, epoch: int) -> None:
        capture, meeting_id = self._take_capture()
        if capture is None:  # stopped before anything opened, or the start failed and said so
            self._set_if(epoch, state="idle", seconds=0.0)
            self._next_waiting()
            return
        seconds = capture.stop()
        self.store.update(meeting_id, seconds=seconds, status=store_mod.PROCESSING)
        log.info("meeting stopped after %.0f s", seconds)
        self._set_if(epoch, seconds=seconds, meeting_id=meeting_id)
        self._process(meeting_id, epoch)

    def _discard(self, epoch: int) -> None:
        capture, meeting_id = self._take_capture()
        if capture is not None:
            capture.stop()
        if meeting_id:
            self.store.delete(meeting_id)
        with self._lock:
            if epoch == self._epoch:
                self._status.meeting_id = ""
        log.info("meeting cancelled")
        self._next_waiting()

    def _resume(self, meeting_id: str) -> None:
        if self._quitting.is_set():
            return
        with self._lock:
            if self._status.state in _BUSY:
                if meeting_id != self._status.meeting_id and meeting_id not in self._waiting:
                    self._waiting.append(meeting_id)  # after the meeting in hand
                return
        meeting = self.store.get(meeting_id)
        if meeting is None or meeting.status not in (store_mod.RECORDING, store_mod.PROCESSING):
            return
        audio = self.store.audio(meeting_id)
        seconds = 0.0
        for path in audio:
            try:
                repair(path)
                seconds = max(seconds, WavReader(path).seconds)
            except (OSError, ValueError):
                pass
        with self._lock:
            self._cancel.clear()
            epoch = self._apply(state="processing", meeting_id=meeting_id, seconds=seconds)
        self._emit()
        if not audio:
            self.store.fail(meeting_id, NO_AUDIO)
            self._set_if(epoch, state="failed", message=NO_AUDIO)
            return
        if self.store.update(meeting_id, status=store_mod.PROCESSING, seconds=seconds or None) is None:
            self._set_if(epoch, state="idle")
            return
        self._process(meeting_id, epoch)

    def _next_waiting(self) -> None:
        """Queue the next unfinished meeting that waited for the one just ended."""
        with self._lock:
            waiting = self._waiting.pop(0) if self._waiting and self._status.state not in _BUSY else None
        if waiting is not None:
            self._jobs.put(lambda: self._resume(waiting))

    def _process(self, meeting_id: str, epoch: int) -> None:
        try:
            self._transcribe(meeting_id, epoch)
        finally:
            self._next_waiting()

    def _transcribe(self, meeting_id: str, epoch: int) -> None:
        if self._quitting.is_set():
            return
        folder = self.store.folder(meeting_id)

        def progress(fraction: float) -> None:
            with self._lock:
                if epoch != self._epoch:
                    return
                self._status.progress = fraction
            self._emit()

        def stopped() -> bool:
            return self._cancel.is_set()

        try:
            turns = self.processor(folder, progress, stopped)
        except Cancelled:
            if self._quitting.is_set():
                log.info("meeting transcript left for the next launch")
                return
            self.store.fail(meeting_id, CANCELLED)
            self._set_if(epoch, state="failed", message=CANCELLED)
            return
        except Exception as e:
            log.warning("meeting transcript failed: %s", type(e).__name__)
            message = str(e) if isinstance(e, process_mod.ProcessError) and str(e) else FAILED
            self.store.fail(meeting_id, message)
            self._set_if(epoch, state="failed", message=message)
            return
        meeting = self.store.finish(meeting_id, turns)
        if meeting is None:  # deleted while it was processed
            self._set_if(epoch, state="idle", meeting_id="")
            return
        if not self.keep_audio():
            self.store.delete_audio(meeting_id)
        self._set_if(epoch, state="done", progress=1.0, message="" if turns else NOBODY)
