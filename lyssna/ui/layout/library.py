"""The one window for dictations, meetings and the dictionary, without any drawing: its sizes,
the top bar and the footer every section shares, the pieces every list draws the same way (day
headers, the row tint, the empty state), and every string the window adds to the sections' own
(layout/history.py and layout/meetings.py, which keep theirs).

What makes it one window is what does not change when the section does: the top bar (the
mark, the switch, one search field), the footer (where things are kept, the heart link, the
section's one bulk action), the window's size and place, and the way a list draws a day, a
row under the cursor, a chosen row, the line between two rows and the message when there is
nothing to show."""

from __future__ import annotations

# -- the window ---------------------------------------------------------------------------------

W, H = 1000.0, 700.0          # default content size: the Meetings window's
MIN_W, MIN_H = 760.0, 520.0   # the Meetings section's list and pane both fit; the top bar fits with room
WINDOW_TITLE = "Lyssna"

SECTIONS = ("dictations", "meetings", "dictionary")
SECTION_TITLES = ("Dictations", "Meetings", "Dictionary")
DEFAULT_SECTION = "dictations"

# -- the top bar --------------------------------------------------------------------------------

EDGE = 20.0                   # the top bar's and the footer's contents this far in from the window's sides
BAR_H = 56.0                  # the top bar, above its hairline
MARK_H = 22.0
MARK_TO_SWITCH = 16.0
SEARCH_W = 240.0              # the search field, at the right
SEARCH_MIN_W = 160.0          # never narrower than this (the minimum window leaves it far more)
SWITCH_TO_SEARCH = 24.0       # at least this between the switch and the search field
FIELD_H = 32.0                # the search field, as tall as the switch
SEARCH_ICON_BOX = 16.0        # the magnifier's box in the field
SWITCH_HOVER_ALPHA = 0.06     # a section's title in the switch under the cursor: content at this alpha

SEARCH_HINTS = {"dictations": "Search dictations", "meetings": "Search meetings", "dictionary": "Search words"}

# -- the footer ---------------------------------------------------------------------------------

FOOTER_H = 44.0
FOOTER_SIZE = 12.0
FOOTER_GAP = 24.0             # at least this between the footer's three parts, or the support sentence goes


def kept_text(section: str, device: str = "Mac", days: int = 30) -> str:
    """The footer's left sentence: where the section's things are kept. Dictations say for how
    long (layout/history.py's retention_text); meetings and words stay until they are deleted."""
    if section == "meetings":
        return f"Kept on this {device} until you delete them"
    if section == "dictionary":
        return f"Kept on this {device}"
    from .history import retention_text

    return retention_text(days, device)


# -- the lists: what every section draws the same way --------------------------------------------

DAY_SIZE = 13.0               # the day headers, semibold and dim, on the rows' text edge
DAY_ABOVE_FIRST = 16.0        # the first one under the top of its list
DAY_ABOVE = 20.0              # the others, from the row above (its gap included)
DAY_BELOW = 6.0
TINT_RADIUS = 8.0             # a row's tint under the cursor or when chosen
HOVER_ALPHA = 0.035           # a row under the cursor (content at this alpha)
SELECTED_ALPHA = 0.11         # the chosen row

# The empty state: a faint mark, a title and a dim line under it, centred in the section.
EMPTY_W = 400.0               # the line wraps to at most this (balanced: no lone last word)
EMPTY_PAD = 44.0              # and keeps this far from the section's sides
EMPTY_MARK_H = 28.0
EMPTY_MARK_ALPHA = 0.25
EMPTY_MARK_GAP = 14.0
EMPTY_TITLE_SIZE = 14.0
EMPTY_LINE_SIZE = 13.0
EMPTY_LINE_GAP = 6.0
EMPTY_STEP = 4.0              # balanced lines: widen by this until the line count holds

EMPTY_DICTATIONS_TITLE = "No dictations yet"
EMPTY_DICTIONARY_TITLE = "No words yet"
NO_MATCH = {"dictations": "No dictations match", "meetings": "No meetings match", "dictionary": "No words match"}


def empty_dictations_line(key: str = "fn") -> str:
    """The line under "No dictations yet", naming the key that dictates."""
    return f"Hold {key} and speak. Your dictations will appear here."


# -- the dictations' totals: one quiet line at the top of the feed --------------------------------

STATS_SIZE = 12.0
STATS_CAPTIONS = ("words this week", "words in total", "dictations")
STATS_SEP = "  ·  "

# -- the dictionary's add row at the top of its column --------------------------------------------

ADD_TOP = 16.0                # under the top bar's hairline
ADD_TO_LIST = 8.0             # the add row (and its note) to the first word


def section_index(name: str) -> int:
    return SECTIONS.index(name) if name in SECTIONS else 0


def resolve_section(name: object) -> str:
    """A remembered section's name, or the default for anything unknown."""
    return name if isinstance(name, str) and name in SECTIONS else DEFAULT_SECTION
