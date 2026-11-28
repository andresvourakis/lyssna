"""The meeting indicator's numbers, words and placement, and the consent reminder's words, with no
drawing (lyssna/ui/meeting_indicator.py draws them). Coordinates are the Mac's, y growing upward,
as in layout/toast.py, whose capsule the indicator matches.

The indicator is a capsule beside the pill: a red dot and the running time with a stop button
while recording; "Writing the transcript…" and the percentage while the transcript is made;
"Transcript ready" (or what went wrong) with Open for a few seconds after. It never covers the
pill or a toast: it sits beside the pill, past the longest form the pill takes on that edge,
so it stays put while the pill opens and closes, and a toast shown meanwhile is placed beside
the pill and the indicator together (toast_anchor)."""

from __future__ import annotations

from .history import FIELD_RADIUS
from .toast import ACTION_GAP, ACTION_H, ACTION_PAD, ACTION_RIGHT, BOTTOM, PAD_L, TOAST_GAP, TOAST_H

H = TOAST_H            # the capsule is as tall as a toast, with the same radius and shadow
RADIUS = H / 2
DOT = 10.0             # the red dot
DOT_GAP = 8.0          # the dot to the time
STOP = 28.0            # the stop button's disc, as tall as the toast's action pill
STOP_SQUARE = 9.0      # the square drawn inside it
STOP_RIGHT = ACTION_RIGHT
TEXT_GAP = ACTION_GAP  # the text to the stop button or the action
PERCENT_GAP = 6.0      # "Writing the transcript…" to its percentage
GAP = TOAST_GAP        # from the pill, past its longest form
EDGE_GAP = 10.0        # from the screen edge the pill is docked on
PILL_REACH = 101.0     # half of the longest form the pill takes along an edge (layout/pill.py DOCK_H / 2)
PULSE_SECS = 1.6       # one breath of the red dot
PULSE_LOW = 0.45       # the dot's lowest opacity
PULSE_STEP = 0.05      # seconds between steps of the breath (20 a second)
READY_SECS = 6.0       # "Transcript ready" stays this long
FAILED_SECS = 10.0     # a failure stays this long
TICK = 0.25            # seconds between checks of where the pill is while shown

ACTION_PILL_H = ACTION_H
ACTION_PILL_PAD = ACTION_PAD

# Words on the indicator.
WRITING = "Writing the transcript…"
READY = "Transcript ready"
OPEN = "Open"
STOP_TIP = "Stop the meeting"

# The consent reminder, shown the first time ever a meeting starts. Drafts for the owner to approve.
CONSENT_WINDOW_TITLE = "Start Meeting"
CONSENT_TITLE = "Tell the others you are recording"
CONSENT_BODY = ("Before you start, let everyone in the meeting know that Lyssna is recording it. "
                "In some places it is against the law to record people without their consent.")
CONSENT_MESSAGE_CAPTION = "A message you can paste in the call's chat"
CONSENT_COPY = "Copy"
CONSENT_COPIED = "Copied"
CONSENT_START = "Start Recording"
CONSENT_CANCEL = "Cancel"
CONSENT_COPIED_SECS = 2.0

# The consent window's measurements. Every text's first glyph and the message box's outer edge
# sit on CONSENT_MARGIN; the box and Start Recording end CONSENT_MARGIN from the right.
CONSENT_W = 420.0
CONSENT_MARGIN = 28.0
CONSENT_TOP = 26.0
CONSENT_TITLE_SIZE = 20.0
CONSENT_TITLE_TO_BODY = 10.0
CONSENT_BODY_SIZE = 13.0
CONSENT_BODY_LINE_H = 19.0
CONSENT_BODY_TO_CAPTION = 18.0   # the body to the caption and message box, one group
CONSENT_CAPTION_SIZE = 12.0
CONSENT_CAPTION_TO_BOX = 6.0
CONSENT_BOX_RADIUS = FIELD_RADIUS  # the message box is rounded as the app's fields are
CONSENT_BOX_PAD_X = 12.0         # the message's ink and the Copy button in from the box's sides
CONSENT_BOX_PAD_Y = 10.0
CONSENT_BOX_GAP = 12.0           # the message to the Copy button
CONSENT_MESSAGE_LINE_H = 18.0
CONSENT_COPY_SIZE = 12.0
CONSENT_BOX_TO_BUTTONS = 28.0    # clearly more than between the groups above
CONSENT_BUTTON_GAP = 10.0
CONSENT_BOTTOM = 22.0


def elapsed(seconds: float) -> str:
    """The running time: "12:34", or "1:02:05" past the hour."""
    s = max(0, int(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def percent(fraction: float) -> str:
    return f"{int(max(0.0, min(1.0, fraction)) * 100)}%"


def content(state: str, seconds: float = 0.0, progress: float = 0.0, message: str = "",
            meeting_id: str = "") -> tuple[str, str, str, str] | None:
    """What the indicator shows for a meeting status: (kind, text, detail, action), or None when
    it hides. kind is "recording" (the dot, the time as text, the stop button), "processing" (the
    text and the percentage as detail), "done" or "failed" (the text, and Open as the action
    when there is a meeting to open)."""
    if state == "recording":
        return "recording", elapsed(seconds), "", ""
    if state == "processing":
        return "processing", WRITING, percent(progress), ""
    if state == "done":
        return "done", message or READY, "", OPEN if meeting_id else ""
    if state == "failed":
        return "failed", message or "The transcript could not be made.", "", OPEN if meeting_id else ""
    return None


def width(kind: str, text_w: float, detail_w: float = 0.0, action_w: float = 0.0) -> float:
    """The capsule's width for its text (text_w wide), the percentage (detail_w) and the action's
    label (action_w), each measured in its own font."""
    if kind == "recording":
        return PAD_L + DOT + DOT_GAP + text_w + TEXT_GAP + STOP + STOP_RIGHT
    w = PAD_L + text_w
    if detail_w > 0:
        w += PERCENT_GAP + detail_w
    if action_w > 0:
        return w + TEXT_GAP + action_w + 2 * ACTION_PAD + ACTION_RIGHT
    return w + PAD_L


def hide_after(kind: str) -> float | None:
    """Seconds the indicator stays for a finished meeting; None while it records or works."""
    return {"done": READY_SECS, "failed": FAILED_SECS}.get(kind)


Rect = tuple[float, float, float, float]


def _overlaps(a: Rect, b: Rect) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def origin(vf: Rect, w: float, anchor: tuple[Rect, str] | None = None, avoid: Rect | None = None) -> tuple[float, float]:
    """Where an indicator `w` wide goes in the visible frame vf. `anchor` is the pill's frame and
    the edge it is on (MiniPlayer.toast_anchor), None with no pill on an edge; `avoid` is a pill
    that is on screen but on no edge (the reading card). The indicator keeps PILL_REACH + GAP
    from the pill's centre along the edge, so the pill can open into any of its forms without
    reaching it:
      bottom edge:  to the right of the pill (to its left when the screen ends first), level
                    with where a toast with no pill goes;
      left, right:  along the edge above the pill (below it when the screen ends first),
                    EDGE_GAP in from that edge;
      no pill:      at the bottom centre, where a toast would go (the toast then goes above it),
                    lifted above `avoid` when it would cover it.
    Always kept inside vf."""
    vx, vy, vw, vh = vf

    def clamp(x: float, y: float) -> tuple[float, float]:
        return round(min(max(x, vx), vx + vw - w)), round(min(max(y, vy), vy + vh - H))

    if anchor is None:
        x, y = vx + (vw - w) / 2, vy + BOTTOM
        if avoid is not None and _overlaps((x, y, w, H), avoid):
            _, ay, _, ah = avoid
            y = ay + ah + GAP
            if y + H > vy + vh:
                y = ay - GAP - H
        return clamp(x, y)
    (px, py, pw, ph), edge = anchor
    if edge == "bottom":
        cx = px + pw / 2
        x = cx + PILL_REACH + GAP
        if x + w > vx + vw:
            x = cx - PILL_REACH - GAP - w
        return clamp(x, vy + BOTTOM)
    cy = py + ph / 2
    y = cy + PILL_REACH + GAP
    if y + H > vy + vh:
        y = cy - PILL_REACH - GAP - H
    x = vx + EDGE_GAP if edge == "left" else vx + vw - EDGE_GAP - w
    return clamp(x, y)


def toast_anchor(indicator: Rect, anchor: tuple[Rect, str] | None) -> tuple[Rect, str]:
    """What a toast sits beside while the indicator is up (layout/toast.py toast_origin): the
    pill and the indicator as one frame, on the pill's edge; the indicator alone, as a bottom
    pill, when there is no pill on an edge. Either way the toast covers neither."""
    if anchor is None:
        return indicator, "bottom"
    (px, py, pw, ph), edge = anchor
    ix, iy, iw, ih = indicator
    x0, y0 = min(px, ix), min(py, iy)
    x1, y1 = max(px + pw, ix + iw), max(py + ph, iy + ih)
    return (x0, y0, x1 - x0, y1 - y0), edge
