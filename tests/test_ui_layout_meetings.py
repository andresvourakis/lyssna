"""The Meetings window's wording and numbers (lyssna/ui/layout/meetings.py), without Qt."""

import itertools
from datetime import datetime, timedelta, timezone

import pytest

from lyssna.ui.layout import meetings as L
from lyssna.ui.layout.tokens import ACCENTS, BASES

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


def test_classic_keeps_its_speaker_colours_and_the_colour_themes_take_the_warm_ones():
    assert L.PALETTE == (
        ((0xC0, 0x6A, 0x4B), (0xE3, 0x93, 0x74)),
        ((0x4F, 0x86, 0x6A), (0x84, 0xC0, 0x9E)),
        ((0x56, 0x77, 0xB0), (0x8E, 0xAC, 0xE0)),
        ((0x98, 0x64, 0x9C), (0xC9, 0x9C, 0xCD)),
        ((0xA8, 0x83, 0x2E), (0xD9, 0xB5, 0x62)),
        ((0x3B, 0x8A, 0x8C), (0x75, 0xC2, 0xC2)),
    )
    for dark in (False, True):
        assert L.speaker_color("s2", dark) == L.PALETTE[1][dark]
        assert L.speaker_color("s2", dark, warm=True) == L.WARM_PALETTE[1][dark]
        assert L.speaker_color("me", dark, warm=True) == L.ME_COLOR[dark]  # "Me" stays the neutral grey
        assert L.speaker_color("s7", dark, warm=True) == L.WARM_PALETTE[0][dark]
    assert len(L.WARM_PALETTE) == len(L.PALETTE)


def _linear(rgb):
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in rgb)]


def _contrast(a, b):
    la, lb = (0.2126 * r + 0.7152 * g + 0.0722 * b_ for r, g, b_ in (_linear(a), _linear(b)))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# Vienot, Brettel and Mollon (1999): what a protanope and a deuteranope see, on linear RGB.
_SEEN_BY = {
    "normal": None,
    "protan": ((0.11238, 0.88762, 0.0), (0.11238, 0.88762, 0.0), (0.00401, -0.00401, 1.0)),
    "deutan": ((0.29275, 0.70725, 0.0), (0.29275, 0.70725, 0.0), (-0.02234, 0.02234, 1.0)),
}


def _lab(rgb, seen="normal"):
    r, g, b = _linear(rgb)
    if _SEEN_BY[seen]:
        r, g, b = (min(1.0, max(0.0, m[0] * r + m[1] * g + m[2] * b)) for m in _SEEN_BY[seen])
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = [t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116 for t in (x, y, z)]
    return 116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])


def _delta(a, b, seen="normal"):
    return sum((p - q) ** 2 for p, q in zip(_lab(a, seen), _lab(b, seen), strict=True)) ** 0.5


@pytest.mark.parametrize("dark", [False, True])
def test_the_warm_speaker_colours_read_on_their_surface_and_stay_apart(dark):
    surface = BASES["warm"]["dark" if dark else "light"][0]
    colours = [L.ME_COLOR[dark]] + [pair[dark] for pair in L.WARM_PALETTE]
    for c in colours:
        assert _contrast(c, surface) >= 3.0, c  # the dot and the name's colour read on the window
    for a, b in itertools.combinations(colours, 2):
        assert _delta(a, b) >= 20, (a, b)  # clearly apart
        for seen in ("protan", "deutan"):
            assert _delta(a, b, seen) >= 10, (seen, a, b)  # still apart without red and green
    accents = {rgb for pair in ACCENTS.values() for rgb in pair}
    for c in colours[1:]:
        assert all(_delta(c, a) >= 15 for a in accents), c  # never mistaken for a theme's accent


def test_column_stays_on_the_left_past_its_maximum():
    assert L.column(500) == (L.PANE_PAD, 500 - 2 * L.PANE_PAD)
    assert L.column(1200) == (L.PANE_PAD, L.COLUMN_MAX)


def test_wording_has_no_em_dashes_or_exclamations():
    texts = [v for k, v in vars(L).items() if k.isupper() and isinstance(v, str)]
    assert texts and not [t for t in texts if "—" in t or "!" in t]
