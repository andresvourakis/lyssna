"""The meetings, kept on this computer for the Meetings window.

One folder per meeting, `STATE_DIR/meetings/<id>/`, owner-only, holding `meeting.json` (written
atomically, owner-only) and, while they are kept, the recording's tracks (`me.wav`,
`others.wav`, or `mixed.wav`). meeting.json holds the title, when it started, how long it is,
its status (recording, processing, done, failed), the speakers' names by key ("me", "s1",
"s2"...), the turns ({speaker, start, end, text}) and, for a failed meeting, a short message.

A meeting whose file cannot be read is kept as a failed meeting with its audio, so nothing is
lost and it can be deleted. A meeting left "recording" or "processing" (the app quit or
crashed) is listed by unfinished() so the app can pick it up again.

Nothing here logs transcript text, titles or speaker names: the log gets counts."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import config

log = logging.getLogger("lyssna.meeting.store")

RECORDING, PROCESSING, DONE, FAILED = "recording", "processing", "done", "failed"
STATUSES = (RECORDING, PROCESSING, DONE, FAILED)
FILE = "meeting.json"
AUDIO = ("me.wav", "others.wav", "mixed.wav")
ME = "me"
BROKEN = "The meeting's details could not be read."
AI_REQUEST = ("Below is the transcript of a meeting. Please write a short summary of it, then list the "
              "decisions that were made, then list the action points, with who will do each one if the "
              "transcript says so.")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # ids become folder names: nothing that can leave the folder


def default_dir() -> Path:
    return config.STATE_DIR / "meetings"


def _now() -> datetime:
    return datetime.now().astimezone()


def _parse(at: str) -> datetime | None:
    try:
        return datetime.fromisoformat(at).astimezone()
    except (TypeError, ValueError):
        return None


def default_title(when: datetime) -> str:
    """"Meeting, 28 Nov 15:30"."""
    return f"Meeting, {when.day} {when:%b %H:%M}"


def default_name(key: str) -> str:
    """"Me" for the microphone, "Speaker 2" for "s2"."""
    if key == ME:
        return "Me"
    if key.startswith("s") and key[1:].isdigit():
        return f"Speaker {int(key[1:])}"
    return key


def clock(seconds: float) -> str:
    """A time in the meeting: "4:05", or "1:02:05" past the hour."""
    s = max(0, int(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def length(seconds: float) -> str:
    """How long a meeting is: "45 s", "34 min", "1 h 5 min"."""
    s = max(0, round(seconds))
    if s < 60:
        return f"{s} s"
    m = round(s / 60)
    h, m = divmod(m, 60)
    if not h:
        return f"{m} min"
    return f"{h} h {m} min" if m else f"{h} h"


def default_speakers(turns: list[dict]) -> dict[str, str]:
    """Names for every speaker in `turns`, "Me" first, the others in order of first appearance."""
    keys = []
    for t in turns:
        if t.get("speaker") not in keys:
            keys.append(t.get("speaker"))
    keys.sort(key=lambda k: k != ME)
    return {k: default_name(k) for k in keys if isinstance(k, str) and k}


def _clean_turns(raw) -> list[dict]:
    turns = []
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict):
            continue
        try:
            turns.append({"speaker": str(t["speaker"]), "start": float(t["start"]), "end": float(t["end"]),
                          "text": str(t.get("text") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    return turns


@dataclass
class Meeting:
    id: str
    title: str
    started_at: str        # local time with its UTC offset, ISO 8601, to the second
    seconds: float = 0.0
    status: str = RECORDING
    speakers: dict[str, str] = field(default_factory=dict)
    turns: list[dict] = field(default_factory=list)
    error: str = ""

    def to_json(self) -> dict:
        return {"id": self.id, "title": self.title, "started_at": self.started_at, "seconds": round(self.seconds, 2),
                "status": self.status, "speakers": dict(self.speakers), "turns": [dict(t) for t in self.turns],
                "error": self.error}

    @classmethod
    def from_json(cls, data: dict) -> Meeting | None:
        try:
            meeting = cls(
                id=str(data["id"]),
                title=str(data.get("title") or ""),
                started_at=str(data["started_at"]),
                seconds=max(0.0, float(data.get("seconds") or 0.0)),
                status=data.get("status") if data.get("status") in STATUSES else FAILED,
                speakers={str(k): str(v) for k, v in (data.get("speakers") or {}).items()}
                if isinstance(data.get("speakers"), dict) else {},
                turns=_clean_turns(data.get("turns")),
                error=str(data.get("error") or ""),
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
        if not _ID.match(meeting.id) or _parse(meeting.started_at) is None:
            return None
        meeting.title = meeting.title or default_title(meeting.when())
        return meeting

    def when(self) -> datetime:
        return _parse(self.started_at) or _now()

    def name(self, key: str) -> str:
        return self.speakers.get(key) or default_name(key)

    def copy(self) -> Meeting:
        return Meeting.from_json(self.to_json()) or self

    @property
    def text(self) -> str:
        return " ".join(t["text"] for t in self.turns)


class MeetingStore:
    """Thread-safe. `directory` and `now` are for tests."""

    def __init__(self, directory: Path | None = None, now: Callable[[], datetime] | None = None):
        self._dir = directory
        self._now = now or _now
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[tuple[int, int], Meeting]] = {}

    @property
    def directory(self) -> Path:
        return self._dir or default_dir()

    def folder(self, meeting_id: str) -> Path | None:
        """The meeting's folder (it may not exist), or None for an id that is not one of ours."""
        return self.directory / meeting_id if _ID.match(meeting_id or "") else None

    def audio(self, meeting_id: str) -> list[Path]:
        """The meeting's track files that are still there."""
        folder = self.folder(meeting_id)
        return [folder / name for name in AUDIO if folder is not None and (folder / name).is_file()]

    # -- storage ---------------------------------------------------------------------------

    def _folders(self) -> list[Path]:
        try:
            return [p for p in self.directory.iterdir() if p.is_dir() and _ID.match(p.name)]
        except OSError:
            return []

    def stamp(self) -> tuple[int, int, int]:
        """Changes whenever a meeting is added, changed or deleted, so a window can poll it."""
        count = newest = size = 0
        for folder in self._folders():
            try:
                st = (folder / FILE).stat()
            except OSError:
                continue
            count += 1
            newest = max(newest, st.st_mtime_ns)
            size += st.st_size
        return count, newest, size

    def _mkdir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.chmod(0o700)  # mkdir's mode does not fix a folder that already exists

    def _write(self, meeting: Meeting) -> None:
        folder = self.folder(meeting.id)
        self._mkdir(self.directory)
        self._mkdir(folder)
        path = folder / FILE
        tmp = folder / (FILE + ".tmp")
        text = json.dumps({"version": 1, **meeting.to_json()}, indent=1, ensure_ascii=False)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        st = path.stat()
        self._cache[meeting.id] = ((st.st_mtime_ns, st.st_size), meeting.copy())

    def _read(self, folder: Path) -> Meeting | None:
        path = folder / FILE
        try:
            st = path.stat()
        except FileNotFoundError:
            return self._broken(folder) if any((folder / a).is_file() for a in AUDIO) else None
        except OSError:
            return None
        key = (st.st_mtime_ns, st.st_size)
        cached = self._cache.get(folder.name)
        if cached is not None and cached[0] == key:
            return cached[1].copy()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            meeting = Meeting.from_json(data) if isinstance(data, dict) else None
            if meeting is None or meeting.id != folder.name:
                raise ValueError("not a meeting")
        except (OSError, ValueError) as e:
            log.warning("a meeting's file could not be read (%s); keeping it aside", type(e).__name__)
            try:
                os.replace(path, folder / (FILE + ".broken"))
            except OSError:
                pass
            return self._broken(folder)
        self._cache[folder.name] = (key, meeting.copy())
        return meeting

    def _broken(self, folder: Path) -> Meeting:
        """A meeting whose file is gone or unreadable becomes a failed one (its audio stays)."""
        try:
            when = datetime.fromtimestamp(folder.stat().st_mtime).astimezone()
        except OSError:
            when = self._now()
        meeting = Meeting(folder.name, default_title(when), when.isoformat(timespec="seconds"), status=FAILED,
                          error=BROKEN)
        try:
            self._write(meeting)
        except OSError:
            pass
        return meeting

    def _change(self, meeting_id: str, fn: Callable[[Meeting], bool | None]) -> Meeting | None:
        """Read a meeting, let `fn` change it (False: no change), write it. The new meeting, or None."""
        with self._lock:
            folder = self.folder(meeting_id)
            meeting = self._read(folder) if folder is not None and folder.is_dir() else None
            if meeting is None:
                return None
            if fn(meeting) is False:
                return meeting
            self._write(meeting)
            return meeting.copy()

    # -- writing ---------------------------------------------------------------------------

    def create(self, title: str = "") -> Meeting:
        """A new meeting, status "recording", with its folder ready for the tracks."""
        now = self._now()
        meeting = Meeting(f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}", title.strip() or default_title(now),
                          now.isoformat(timespec="seconds"))
        with self._lock:
            self._write(meeting)
        log.info("meetings: started one")
        return meeting.copy()

    def update(self, meeting_id: str, *, seconds: float | None = None, status: str | None = None,
               error: str | None = None) -> Meeting | None:
        def change(m: Meeting):
            if seconds is not None:
                m.seconds = max(0.0, float(seconds))
            if status is not None and status in STATUSES:
                m.status = status
            if error is not None:
                m.error = error
        return self._change(meeting_id, change)

    def finish(self, meeting_id: str, turns: list[dict], speakers: dict[str, str] | None = None) -> Meeting | None:
        """The transcript is made: keep the turns, name the speakers, status "done"."""
        clean = _clean_turns(turns)

        def change(m: Meeting):
            names = default_speakers(clean)
            names.update({k: v for k, v in (speakers or {}).items() if k in names})
            names.update({k: v for k, v in m.speakers.items() if k in names})  # names given while it ran
            m.turns, m.speakers, m.status, m.error = clean, names, DONE, ""
        meeting = self._change(meeting_id, change)
        if meeting is not None:
            log.info("meetings: a transcript was saved (%d turns, %d speakers)", len(clean), len(meeting.speakers))
        return meeting

    def fail(self, meeting_id: str, message: str) -> Meeting | None:
        def change(m: Meeting):
            m.status, m.error = FAILED, message
        return self._change(meeting_id, change)

    def rename(self, meeting_id: str, title: str) -> bool:
        title = " ".join(title.split())
        if not title:
            return False

        def change(m: Meeting):
            if m.title == title:
                return False
            m.title = title
        return self._change(meeting_id, change) is not None

    def rename_speaker(self, meeting_id: str, key: str, name: str) -> bool:
        """Name a speaker everywhere in the meeting; an empty name goes back to the default."""
        name = " ".join(name.split())

        def change(m: Meeting):
            if key not in m.speakers and not any(t["speaker"] == key for t in m.turns):
                return False
            m.speakers[key] = name or default_name(key)
        meeting = self._change(meeting_id, change)
        return meeting is not None and meeting.speakers.get(key) == (name or default_name(key))

    def delete_audio(self, meeting_id: str) -> int:
        """Delete the meeting's track files (once the transcript is made). Returns how many went."""
        n = 0
        with self._lock:
            for path in self.audio(meeting_id):
                try:
                    path.unlink()
                    n += 1
                except OSError as e:
                    log.warning("a meeting track could not be deleted (%s)", type(e).__name__)
        return n

    def delete(self, meeting_id: str) -> bool:
        """Delete the meeting with its audio."""
        folder = self.folder(meeting_id)
        if folder is None or not folder.is_dir():
            return False
        with self._lock:
            try:
                shutil.rmtree(folder)
            except OSError as e:
                log.warning("a meeting could not be deleted (%s)", type(e).__name__)
                return False
            self._cache.pop(meeting_id, None)
        log.info("meetings: deleted one")
        return True

    # -- reading ---------------------------------------------------------------------------

    def meetings(self) -> list[Meeting]:
        """Every meeting, newest first."""
        with self._lock:
            found = [m for m in (self._read(f) for f in self._folders()) if m is not None]
            gone = set(self._cache) - {m.id for m in found}
            for meeting_id in gone:
                self._cache.pop(meeting_id, None)
        found.sort(key=lambda m: m.when(), reverse=True)
        return found

    def get(self, meeting_id: str) -> Meeting | None:
        folder = self.folder(meeting_id)
        if folder is None or not folder.is_dir():
            return None
        with self._lock:
            return self._read(folder)

    def search(self, query: str) -> list[Meeting]:
        """Meetings whose title, speaker names or transcript contain `query`, ignoring case. An
        empty query gives them all."""
        q = " ".join(query.split()).casefold()
        found = self.meetings()
        if not q:
            return found
        return [m for m in found if q in m.title.casefold() or any(q in n.casefold() for n in m.speakers.values())
                or any(q in t["text"].casefold() for t in m.turns)]

    def unfinished(self) -> list[Meeting]:
        """Meetings left recording or processing (the app quit or crashed meanwhile), oldest first."""
        return [m for m in reversed(self.meetings()) if m.status in (RECORDING, PROCESSING)]

    # -- export ------------------------------------------------------------------------------

    def export_text(self, meeting_id: str) -> str:
        """Plain text: the title, the date and length, then each turn as "Name (m:ss)" and its text."""
        meeting = self.get(meeting_id)
        return to_text(meeting) if meeting is not None else ""

    def export_markdown(self, meeting_id: str) -> str:
        meeting = self.get(meeting_id)
        return to_markdown(meeting) if meeting is not None else ""

    def for_ai(self, meeting_id: str) -> str:
        """A short request for a summary, decisions and action points, then the transcript."""
        meeting = self.get(meeting_id)
        return f"{AI_REQUEST}\n\n{to_text(meeting)}" if meeting is not None else ""


def _heading(meeting: Meeting) -> str:
    when = meeting.when()
    return f"{when.day} {when:%B %Y, %H:%M}, {length(meeting.seconds)}"


def to_text(meeting: Meeting) -> str:
    lines = [meeting.title, _heading(meeting), ""]
    for t in meeting.turns:
        lines += [f"{meeting.name(t['speaker'])} ({clock(t['start'])})", t["text"], ""]
    return "\n".join(lines).rstrip() + "\n"


def _md(text: str) -> str:
    """Text that Markdown shows as written."""
    return re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", text)


def to_markdown(meeting: Meeting) -> str:
    lines = [f"# {_md(meeting.title)}", "", _heading(meeting), ""]
    for t in meeting.turns:
        lines += [f"**{_md(meeting.name(t['speaker']))}** ({clock(t['start'])})", "", _md(t["text"]), ""]
    return "\n".join(lines).rstrip() + "\n"


_shared: MeetingStore | None = None
_shared_lock = threading.Lock()


def shared() -> MeetingStore:
    """The one store the app uses (tests get a fresh one each)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = MeetingStore()
        return _shared
