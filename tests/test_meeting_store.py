"""The meetings store on a temp folder: one owner-only folder and meeting.json per meeting,
listing, search, renaming meetings and speakers, delete, a broken file, unfinished meetings for
crash recovery, the stamp a window polls, and the text, Markdown and "for AI" exports."""

import json
import os
import stat
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from lyssna.meeting import capture, process, session, store
from lyssna.meeting.store import DONE, FAILED, PROCESSING, RECORDING, MeetingStore

POSIX_MODES = os.name == "posix"
TURNS = [
    {"speaker": "s1", "start": 2.0, "end": 9.5, "text": "Shall we start with the budget?"},
    {"speaker": "me", "start": 10.0, "end": 12.0, "text": "Yes, I have the numbers."},
    {"speaker": "s2", "start": 65.0, "end": 70.0, "text": "Send them to me after."},
    {"speaker": "s1", "start": 3725.0, "end": 3730.0, "text": "Thanks, everyone."},
]


class Clock:
    def __init__(self):
        # 15:30 in this machine's own zone, as the app's clock gives it: the exports show the local time
        self.t = datetime(2026, 11, 28, 15, 30).astimezone()

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def meetings(tmp_path, clock):
    return MeetingStore(tmp_path / "meetings", now=clock)


def test_a_new_meeting_has_an_owner_only_folder_and_a_default_title(meetings, tmp_path):
    m = meetings.create()
    assert m.title == "Meeting, 28 Nov 15:30" and m.status == RECORDING
    folder = tmp_path / "meetings" / m.id
    if POSIX_MODES:
        assert stat.S_IMODE(os.stat(tmp_path / "meetings").st_mode) == 0o700
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(folder / "meeting.json").st_mode) == 0o600
    data = json.loads((folder / "meeting.json").read_text())
    assert {"id", "title", "started_at", "seconds", "status", "speakers", "turns", "error"} <= set(data)
    assert meetings.create("  Weekly sync ").title == "Weekly sync"


def test_the_default_folder_is_under_the_state_dir(isolated_paths):
    assert store.default_dir() == isolated_paths / "state" / "meetings"
    assert store.shared() is store.shared()


def test_finish_keeps_the_turns_and_names_the_speakers(meetings):
    m = meetings.create()
    meetings.update(m.id, seconds=3730.0, status=PROCESSING)
    done = meetings.finish(m.id, TURNS)
    assert done.status == DONE and done.error == ""
    assert done.speakers == {"me": "Me", "s1": "Speaker 1", "s2": "Speaker 2"}
    assert list(done.speakers) == ["me", "s1", "s2"]
    assert meetings.get(m.id).turns == TURNS


def test_meetings_are_listed_newest_first_and_found_by_search(meetings, clock):
    first = meetings.create("Budget review")
    meetings.finish(first.id, TURNS)
    clock.t += timedelta(days=1)
    second = meetings.create()
    assert [m.id for m in meetings.meetings()] == [second.id, first.id]
    assert [m.id for m in meetings.search("NUMBERS")] == [first.id]  # the transcript
    assert [m.id for m in meetings.search("budget")] == [first.id]   # the title (and the text)
    assert len(meetings.search("  ")) == 2
    meetings.rename_speaker(first.id, "s2", "Priya")
    assert [m.id for m in meetings.search("priya")] == [first.id]    # a speaker's name
    assert meetings.search("nothing like this") == []


def test_rename_a_meeting(meetings):
    m = meetings.create()
    assert meetings.rename(m.id, "  Design   review ")
    assert meetings.get(m.id).title == "Design review"
    assert not meetings.rename(m.id, "   ")
    assert not meetings.rename("no-such-meeting", "x")


def test_rename_a_speaker_everywhere_and_back_to_the_default(meetings):
    m = meetings.create()
    meetings.finish(m.id, TURNS)
    assert meetings.rename_speaker(m.id, "s1", "Ana")
    text = meetings.export_text(m.id)
    assert text.count("Ana (") == 2 and "Speaker 1" not in text
    assert meetings.rename_speaker(m.id, "s1", "")
    assert meetings.get(m.id).speakers["s1"] == "Speaker 1"
    assert not meetings.rename_speaker(m.id, "s9", "Nobody")


def test_names_given_while_processing_survive_the_finish(meetings):
    m = meetings.create()
    meetings.finish(m.id, TURNS)
    meetings.rename_speaker(m.id, "me", "Andrea")
    again = meetings.finish(m.id, TURNS)  # processed again
    assert again.speakers["me"] == "Andrea"


def test_delete_removes_the_folder_with_its_audio(meetings):
    m = meetings.create()
    folder = meetings.folder(m.id)
    (folder / "me.wav").write_bytes(b"RIFF")
    assert meetings.audio(m.id) == [folder / "me.wav"]
    assert meetings.delete(m.id)
    assert not folder.exists() and meetings.get(m.id) is None
    assert not meetings.delete(m.id)


def test_delete_audio_keeps_the_transcript(meetings):
    m = meetings.create()
    folder = meetings.folder(m.id)
    for name in ("me.wav", "others.wav"):
        (folder / name).write_bytes(b"RIFF")
    meetings.finish(m.id, TURNS)
    assert meetings.delete_audio(m.id) == 2
    assert meetings.audio(m.id) == [] and meetings.get(m.id).turns == TURNS


def test_ids_that_could_leave_the_folder_are_refused(meetings):
    assert meetings.folder("../x") is None and meetings.get("../../etc") is None
    assert not meetings.delete("..")


def test_a_broken_file_becomes_a_failed_meeting_and_the_audio_stays(meetings):
    m = meetings.create()
    folder = meetings.folder(m.id)
    (folder / "me.wav").write_bytes(b"RIFF")
    (folder / "meeting.json").write_text("{not json")
    got = meetings.get(m.id)
    assert got.status == FAILED and got.error == store.BROKEN
    assert (folder / "meeting.json.broken").is_file() and (folder / "me.wav").is_file()
    assert [x.id for x in meetings.meetings()] == [m.id]


def test_a_folder_with_no_file_and_no_audio_is_ignored(meetings):
    (meetings.directory / "20260101-000000-abcdef").mkdir(parents=True)
    assert meetings.meetings() == []


def test_unfinished_lists_meetings_left_recording_or_processing_oldest_first(meetings, clock):
    a = meetings.create()
    clock.t += timedelta(minutes=5)
    b = meetings.create()
    meetings.update(b.id, status=PROCESSING)
    clock.t += timedelta(minutes=5)
    c = meetings.create()
    meetings.finish(c.id, TURNS)
    clock.t += timedelta(minutes=5)
    d = meetings.create()
    meetings.fail(d.id, "The transcript could not be made.")
    assert [m.id for m in meetings.unfinished()] == [a.id, b.id]


def test_the_stamp_changes_on_every_write(meetings):
    meetings.create()
    s0 = meetings.stamp()
    m = meetings.create()
    s1 = meetings.stamp()
    meetings.rename(m.id, "A much longer title than before")
    s2 = meetings.stamp()
    meetings.delete(m.id)
    s3 = meetings.stamp()
    assert s0 != s1 != s2 != s3  # each change shows; after the delete it is as before the create


def test_the_store_rereads_a_file_changed_by_another_process(meetings):
    m = meetings.create()
    meetings.get(m.id)
    path = meetings.folder(m.id) / "meeting.json"
    data = json.loads(path.read_text())
    data["title"] = "Changed elsewhere, longer"
    path.write_text(json.dumps(data))
    assert meetings.get(m.id).title == "Changed elsewhere, longer"


def test_plain_text_export_has_names_and_times(meetings):
    m = meetings.create("Budget")
    meetings.update(m.id, seconds=3730)
    meetings.finish(m.id, TURNS)
    text = meetings.export_text(m.id)
    assert text.startswith("Budget\n28 November 2026, 15:30, 1 h 2 min\n\n")
    assert "Speaker 1 (0:02)\nShall we start with the budget?\n\nMe (0:10)\nYes, I have the numbers.\n" in text
    assert "Speaker 2 (1:05)" in text and "Speaker 1 (1:02:05)" in text


def test_markdown_export_bolds_the_names_and_escapes_markup(meetings):
    m = meetings.create("Q4 *plan*")
    meetings.finish(m.id, [{"speaker": "me", "start": 0, "end": 1, "text": "Use the [draft] #2."}])
    md = meetings.export_markdown(m.id)
    assert md.startswith("# Q4 \\*plan\\*\n")
    assert "**Me** (0:00)\n\nUse the \\[draft\\] \\#2.\n" in md


def test_for_ai_is_a_plain_request_then_the_transcript(meetings):
    m = meetings.create()
    meetings.finish(m.id, TURNS)
    text = meetings.for_ai(m.id)
    request, transcript = text.split("\n\n", 1)
    assert "summary" in request and "decisions" in request and "action points" in request
    assert transcript == meetings.export_text(m.id)
    assert meetings.for_ai("missing") == ""


def test_lengths_and_clock_times():
    assert store.clock(0) == "0:00" and store.clock(65.9) == "1:05" and store.clock(3725) == "1:02:05"
    assert store.length(45) == "45 s" and store.length(2052) == "34 min"
    assert store.length(3600) == "1 h" and store.length(3930) == "1 h 6 min"
    assert store.default_name("s12") == "Speaker 12" and store.default_name("me") == "Me"


def test_no_user_facing_text_uses_an_em_dash_or_an_exclamation_mark():
    texts = [store.BROKEN, store.AI_REQUEST, process.NO_SPEECH_MODEL, process.NO_SPEAKER_MODELS, process.UNREADABLE,
             process.NOTHING, process.FAILED, session.SILENT, session.LIMIT, session.MIC_LOST, session.SOUND_LOST,
             session.NOBODY, session.CANCELLED, session.FAILED, session.NO_AUDIO, session.START_FAILED,
             store.default_title(datetime(2026, 1, 2, 9, 5))]
    for text in texts:
        assert "\u2014" not in text and "\u2013" not in text and "!" not in text, text
    for module in (capture, process, session, store):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "\u2014" not in source, module.__name__
