"""The Meetings window's wording and numbers (lyssna/ui/layout/meetings.py), without Qt."""

from datetime import datetime, timedelta, timezone

from lyssna.ui.layout import meetings as L

WHEN = datetime(2026, 11, 28, 15, 30, tzinfo=timezone(timedelta(hours=1)))


def test_row_line_says_the_length_or_what_is_happening():
    assert L.row_line("15:30", "done", "34 min") == "15:30 · 34 min"
    assert L.row_line("15:30", "recording", "2 min") == "15:30 · Recording…"
    assert L.row_line("15:30", "processing", "34 min") == "15:30 · Writing the transcript…"
    assert L.row_line("15:30", "failed", "34 min") == "15:30 · Could not be transcribed"


def test_meta_line():
    assert L.meta_line(WHEN, "15:30", "done", "34 min", 4) == "28 Nov 2026, 15:30 · 34 min · 4 speakers"
    assert L.meta_line(WHEN, "15:30", "done", "1 h 5 min", 1) == "28 Nov 2026, 15:30 · 1 h 5 min · 1 speaker"
    assert L.meta_line(WHEN, "15:30", "done", "45 s", 0) == "28 Nov 2026, 15:30 · 45 s"
    assert L.meta_line(WHEN, "3:30 PM", "processing", "34 min", 0) == "28 Nov 2026, 3:30 PM · Writing the transcript…"


def test_writing_line():
    assert L.writing_line(None) == "Writing the transcript…"
    assert L.writing_line(0.4) == "Writing the transcript… 40%"
    assert L.writing_line(1.7) == "Writing the transcript… 100%"


def test_file_name_is_safe_everywhere():
    assert L.file_name("Product sync") == "Product sync.md"
    assert L.file_name("Q4: plan / budget?", ".txt") == "Q4 plan budget.txt"
    assert L.file_name("..hidden") == "hidden.md"
    assert L.file_name('<>:"/\\|?*') == "Meeting.md"
    assert L.file_name("a\nb\tc") == "a b c.md"
    assert len(L.file_name("x" * 300)) == L.FILE_NAME_MAX + 3


def test_export_kind_follows_the_extension_then_the_filter():
    assert L.export_kind("/tmp/a.md") == ("markdown", "/tmp/a.md")
    assert L.export_kind("/tmp/a.MARKDOWN") == ("markdown", "/tmp/a.MARKDOWN")
    assert L.export_kind("/tmp/a.txt", L.EXPORT_FILTERS[0]) == ("text", "/tmp/a.txt")
    assert L.export_kind("/tmp/notes", L.EXPORT_FILTERS[1]) == ("text", "/tmp/notes.txt")
    assert L.export_kind("/tmp/notes", L.EXPORT_FILTERS[0]) == ("markdown", "/tmp/notes.md")
    assert L.export_kind("/tmp/v1.2/notes") == ("markdown", "/tmp/v1.2/notes.md")  # a dot in a folder is no extension


def test_speaker_colours_are_stable():
    assert L.speaker_color("me") == L.ME_COLOR[0]
    assert L.speaker_color("me", dark=True) == L.ME_COLOR[1]
    assert L.speaker_color("s1") == L.PALETTE[0][0]
    assert L.speaker_color("s2") != L.speaker_color("s1")
    assert L.speaker_color("s7") == L.speaker_color("s1")  # the palette wraps round
    assert L.speaker_color("odd") == L.speaker_color("odd")
    assert L.ME_COLOR not in L.PALETTE


def test_column_centres_past_its_maximum():
    assert L.column(500) == (L.PANE_PAD, 500 - 2 * L.PANE_PAD)
    left, width = L.column(1200)
    assert width == L.COLUMN_MAX and left == round((1200 - L.COLUMN_MAX) / 2)


def test_wording_has_no_em_dashes_or_exclamations():
    texts = [v for k, v in vars(L).items() if k.isupper() and isinstance(v, str)]
    assert texts and not [t for t in texts if "—" in t or "!" in t]
