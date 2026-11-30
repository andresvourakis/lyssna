"""The Meetings window's wording and layout without any drawing: its measurements, every string
it shows, the speakers' colours, and the small helpers that turn a meeting into the words of
its row and its header. Kept free of Qt so the numbers and the wording can be read and tested
on their own (and reused by a Mac twin, should one come)."""

from __future__ import annotations

import re
from datetime import datetime

from .history import day_label  # noqa: F401  the same "Today", "Yesterday", "Mon 16 Nov" as the History window

# -- measurements (8 pt grid) -------------------------------------------------------------------

# Window
W, H = 1000.0, 700.0          # default content size
MIN_W, MIN_H = 760.0, 480.0
TOP = 28.0                    # above the headline in both panes

# The list pane, on the left
LIST_W = 264.0
PANE_X = 20.0                 # the pane's text column starts here (headline, search, rows)
MARK_H = 24.0
TITLE_SIZE = 20.0             # "Meetings", serif
MARK_GAP = 9.0
HEAD_TO_FIELD = 20.0
FIELD_H = 32.0
FIELD_TO_LIST = 12.0
SIDEBAR_ALPHA = 0.025         # the pane is tinted with content at this alpha, as Notion's sidebar is
ROW_X = 10.0                  # a row's tint starts this far in from the pane's edge...
ROW_PAD_X = 10.0              # ...and its text this far inside the tint (on PANE_X)
ROW_PAD_Y = 9.0
ROW_GAP = 2.0
ROW_RADIUS = 8.0
ROW_TITLE_SIZE = 13.0
ROW_SUB_SIZE = 12.0
ROW_LINE_GAP = 3.0            # title to the line under it
SELECTED_ALPHA = 0.11         # the chosen row's tint (content at this alpha)
HOVER_ALPHA = 0.035           # a row under the cursor
SNIPPET_ALPHA = 0.40          # the meeting's first words after its time, quieter than the time (0.60)
SNIPPET_GAP = 6.0             # the time and length to the first words
SNIPPET_MIN = 24.0            # less room than this and the first words are left out
SNIPPET_TURNS = 4             # the first words come from at most this many turns
SNIPPET_MAX = 160             # characters kept: far more than a row shows
ROW_FIELD_H = 24.0            # the rename field over a row's title
ROW_FIELD_PAD = 6.0           # its box reaches this far left of the title's text
HEADER_SIZE = 13.0            # the day headers: a size above the dim line under a title (12)
HEADER_ABOVE = 20.0
HEADER_ABOVE_FIRST = 6.0
HEADER_BELOW = 6.0
LIST_BOTTOM = 16.0

# The meeting, on the right
PANE_PAD = 44.0               # left and right of the meeting's column
READING_MAX = 540.0           # the transcript's lines stop growing here: about 80 characters of 14 pt
INDENT = 18.0                 # the names and the transcript's text start this far into the column
COLUMN_MAX = INDENT + READING_MAX  # the column stops growing here, on the left; the rest stays empty
MEETING_TITLE_SIZE = 22.0     # serif
TITLE_EDIT_PAD = 6.0          # the rename field's box reaches this far left of the title's text
META_SIZE = 12.0
TITLE_TO_META = 6.0
META_TO_ACTIONS = 16.0
ACTION_H = 28.0
ACTION_GAP = 8.0              # between the main action and the quiet ones
ACTION_SIZE = 13.0
ACTION_ICON = 12.0            # the symbol in front of an action's title
ACTION_ICON_GAP = 6.0         # the symbol to the title
ACTION_PILL_PAD = 14.0        # the main action's pill, in from each side
ACTION_QUIET_PAD = 8.0        # a quiet action's hover tint, in from each side
ACTIONS_TO_RULE = 20.0
MORE_BTN = 28.0
MORE_ICON = 14.0

# The transcript
TRANSCRIPT_TOP = 24.0         # above the first turn
TRANSCRIPT_BOTTOM = 48.0
NAME_SIZE = 13.0              # the speaker's name, semibold
TIME_SIZE = 12.0              # the time beside it, dim
NAME_TO_TIME = 8.0            # the gap between the name and its time
BODY_SIZE = 14.0
BODY_LINE_H = 21.0            # 14 pt at 1.5: transcripts are read at length
RULE_X = 3.5                  # the thin rule on the text's left, and the dot over it, centred here:
                              # the dot's left edge on the column's edge, under the title and buttons
RULE_W = 1.5
RULE_ALPHA = 0.30             # the rule is the speaker's colour at this alpha
DOT_R = 3.5
NAME_TO_BODY = 4.0
TURN_GAP = 22.0               # between turns
SAME_SPEAKER_GAP = 10.0       # a speaker going on: no new name, a smaller gap
HIT_ALPHA = 0.32              # a search hit's soft highlight (the find colour at this alpha)
HIT_RGB = (0xF2, 0xC1, 0x4E)
HITS_KEPT = 2000              # highlight at most this many hits
SPEAKER_FIELD_MIN = 140.0     # the rename field: at least this wide...
SPEAKER_FIELD_MAX = 280.0     # ...growing with the name to this
SPEAKER_FIELD_ROOM = 24.0     # room to type past the name
SPEAKER_FIELD_PAD = 6.0       # the box reaches this far left of the name (clear of the dot)
SPEAKER_FIELD_H = 26.0
FIELD_RADIUS = 10.0           # as the History window's fields

# The calm states in the meeting's place (no meetings, being written, failed)
STATE_W = 420.0
STATE_MARK_H = 28.0
STATE_MARK_ALPHA = 0.25
STATE_MARK_GAP = 14.0
STATE_TITLE_SIZE = 14.0
STATE_LINE_SIZE = 13.0
STATE_LINE_GAP = 6.0
STATE_BAR_W = 200.0
STATE_BAR_GAP = 14.0
STATE_BUTTON_GAP = 20.0       # the lines to the Start Meeting button

# Behaviour
POLL = 0.5                    # seconds between checks for changes while the window is open
COPIED_FOR = 1.4              # seconds a copy button says "Copied"
NOT_SAVED_FOR = 2.4           # seconds the export button says it could not save

# -- the speakers' colours ----------------------------------------------------------------------
#
# Soft, earthy colours that sit on the cream and on the ink without shouting. "Me" is always the
# quiet graphite; the others take the palette in order of their number, so "Speaker 2" keeps
# its colour in every meeting and after a rename. Each is (light mode, dark mode), 0-255 RGB.
# The colour themes (the warm oat and forest base) take WARM_PALETTE instead: a muted family
# kept clear of every theme accent, each at least 3:1 on its surface, told apart by lightness as
# well as hue so they stay apart for red-green colour blindness. Classic keeps PALETTE.

ME_COLOR = ((0x6F, 0x6A, 0x62), (0xB9, 0xB3, 0xA9))
PALETTE = (
    ((0xC0, 0x6A, 0x4B), (0xE3, 0x93, 0x74)),   # terracotta
    ((0x4F, 0x86, 0x6A), (0x84, 0xC0, 0x9E)),   # sage
    ((0x56, 0x77, 0xB0), (0x8E, 0xAC, 0xE0)),   # slate blue
    ((0x98, 0x64, 0x9C), (0xC9, 0x9C, 0xCD)),   # plum
    ((0xA8, 0x83, 0x2E), (0xD9, 0xB5, 0x62)),   # ochre
    ((0x3B, 0x8A, 0x8C), (0x75, 0xC2, 0xC2)),   # teal
)
WARM_PALETTE = (
    ((0x0F, 0x6B, 0x72), (0x4D, 0x8E, 0x98)),   # deep teal
    ((0xAD, 0x4E, 0x40), (0xCB, 0x5A, 0x54)),   # clay red
    ((0x9B, 0x70, 0x2C), (0xC4, 0xA6, 0x51)),   # ochre
    ((0x5B, 0x2F, 0x60), (0xCD, 0x8B, 0xBA)),   # plum
    ((0x4D, 0x62, 0x89), (0xA0, 0xBA, 0xE2)),   # slate
    ((0x42, 0x55, 0x21), (0x94, 0xB1, 0x76)),   # moss
)


def speaker_color(key: str, dark: bool = False, warm: bool = False) -> tuple[int, int, int]:
    """The speaker's colour: "me" the graphite, "s1" the first of the palette, "s2" the second,
    wrapping round; any other key a colour picked from its letters, the same every time. `warm`:
    the colour themes' palette (WARM_PALETTE), else classic's."""
    palette = WARM_PALETTE if warm else PALETTE
    if key == "me":
        pair = ME_COLOR
    elif key.startswith("s") and key[1:].isdigit():
        pair = palette[(max(1, int(key[1:])) - 1) % len(palette)]
    else:
        pair = palette[sum(map(ord, key)) % len(palette)]
    return pair[1 if dark else 0]


# -- wording ------------------------------------------------------------------------------------

WINDOW_TITLE = "Lyssna Meetings"
HEADLINE = "Meetings"
SEARCH = "Search"
COPY = "Copy transcript"
COPY_AI = "Copy for AI"
EXPORT = "Export…"
COPIED = "Copied"
NOT_SAVED = "Could not save"
MORE = "More"
# The meeting's menu (right-click on a row, and the "…" button), in Title Case as menus are;
# Delete has no ellipsis, as in Notes, though it still asks first.
MENU_RENAME = "Rename"
MENU_COPY = "Copy Transcript"
MENU_COPY_AI = COPY_AI
MENU_EXPORT = EXPORT
OPEN_FOLDER = "Show in Folder"
DELETE = "Delete"
DELETE_ASK = "Delete this meeting?"
DELETE_INFO = "The transcript is removed from this computer."
DELETE_OK = "Delete"
RENAME_TIP = "Click to rename"
SPEAKER_TIP = "Click to rename this speaker"

RECORDING = "Recording…"
WRITING = "Writing the transcript…"
FAILED = "Could not be transcribed"

EMPTY_TITLE = "No meetings yet"
EMPTY_LINE = "Record a call and get the transcript with who said what."
EMPTY_MENU_LINE = "To record one, choose Start Meeting in the Lyssna menu."  # when there is no button
EMPTY_LIST = "Your meetings appear here"
START = "Start Meeting"
EMPTY_SEARCH = "No meetings match."
RECORDING_LINE = "The transcript is written when the meeting stops."
WRITING_LINE = "This takes a few minutes. You can close this window."
FAILED_LINE = "The transcript could not be made."
NOBODY_LINE = "Nobody was heard in this meeting."
NOBODY_SNIPPET = "Nobody was heard"

EXPORT_TITLE = "Export the transcript"
EXPORT_FILTERS = ("Markdown (*.md)", "Plain text (*.txt)")
FALLBACK_NAME = "Meeting"
FILE_NAME_MAX = 80


def row_line(time: str, status: str, length: str) -> str:
    """The dim line under a meeting's title in the list: "15:30 · 34 min", or what is happening
    to it instead of the length."""
    return f"{time} · {status_word(status) or length}"


def status_word(status: str) -> str:
    """What a meeting that is not done shows instead of its length ("" for a done one)."""
    return {"recording": RECORDING, "processing": WRITING, "failed": FAILED}.get(status, "")


def snippet(texts: list[str]) -> str:
    """The first words of a meeting for its row in the list, on one line ("Nobody was heard"
    for a meeting with none)."""
    words = " ".join(" ".join(texts).split())
    return words[:SNIPPET_MAX] if words else NOBODY_SNIPPET


def speakers_text(n: int) -> str:
    return f"{n} speaker{'s' if n != 1 else ''}"


def meta_line(when: datetime, time: str, status: str, length: str, speakers: int) -> str:
    """The dim line under the meeting's title: "28 Nov 2026, 15:30 · 34 min · 4 speakers"."""
    day = f"{when.day} {when:%b %Y}, {time}"
    word = status_word(status)
    if word:
        return f"{day} · {word}"
    parts = [day, length]
    if speakers:
        parts.append(speakers_text(speakers))
    return " · ".join(parts)


def writing_line(fraction: float | None) -> str:
    """The progress line of a meeting being written: "Writing the transcript… 40%"."""
    if fraction is None:
        return WRITING
    return f"{WRITING} {round(max(0.0, min(1.0, fraction)) * 100)}%"


_UNSAFE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')


def file_name(title: str, suffix: str = ".md") -> str:
    """A file name for the exported transcript, from the meeting's title: only characters every
    system takes, no leading dots, at most FILE_NAME_MAX long, "Meeting" when nothing is left."""
    name = " ".join(_UNSAFE.sub(" ", title).split()).strip(" .")
    name = name[:FILE_NAME_MAX].rstrip(" .") or FALLBACK_NAME
    return name + suffix


def export_kind(path: str, chosen_filter: str = "") -> tuple[str, str]:
    """("markdown" or "text", the path to write). The extension decides; a name without one gets
    the extension of the filter that was chosen (Markdown unless it was plain text)."""
    lower = path.lower()
    if lower.endswith((".md", ".markdown")):
        return "markdown", path
    base = path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in base.lstrip("."):
        return "text", path
    if chosen_filter.startswith("Plain"):
        return "text", path + ".txt"
    return "markdown", path + ".md"


def column(width: float) -> tuple[float, float]:
    """The meeting's column in a pane this wide: (left edge, width). PANE_PAD on each side, and
    past COLUMN_MAX the column keeps that width on the left, so the lines stay readable and the
    header and the transcript share one left edge; the rest of the pane stays empty."""
    return PANE_PAD, max(1.0, min(width - 2 * PANE_PAD, COLUMN_MAX))
