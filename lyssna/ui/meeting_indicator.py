"""The meeting indicator: a small capsule beside the pill while a meeting records and while its
transcript is made, in the toast's look (the brand surface, the same height, radius and shadow).

    recording    (●) 12:34  [■]       the red dot breathes (still with reduced motion); the
                                      square stops the meeting
    processing   Writing the transcript…  40%
    done         Transcript ready  [Open]          for a few seconds, then it hides
    failed       what went wrong   [Open]          the same, a little longer

It is a FloatingPanel, so it never takes focus and shows on every desktop, and it is not
dragged: it keeps its own spot beside the pill (layout/meeting_indicator.py origin), checked
every TICK while shown, so it follows the pill when the pill moves to another edge. The dot and
the stop square are drawn here. Feed it MeetingStatus snapshots on the GUI thread (update);
`on_stop()` and `on_open(meeting_id)` are the app's, and `anchor_fn()` returns (screen, the
pill's toast_anchor, the pill's frame when it is on no edge), all Mac-style rects.

Every colour comes from theme and is read at paint time."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter
from PySide6.QtWidgets import QWidget

from . import coords, theme
from .layout.meeting_indicator import (
    DOT,
    DOT_GAP,
    PERCENT_GAP,
    PULSE_LOW,
    PULSE_SECS,
    PULSE_STEP,
    RADIUS,
    STOP,
    STOP_RIGHT,
    STOP_SQUARE,
    STOP_TIP,
    TICK,
    H,
    hide_after,
    origin,
    toast_anchor,
    width,
)
from .layout.meeting_indicator import content as shown_for
from .layout.toast import ACTION_H, ACTION_PAD, ACTION_RIGHT, FADE_IN, FADE_OUT, PAD_L
from .panel import FloatingPanel
from .toast import TEXT_SIZE, _ActionPill
from .widgets import HoverView, rounded

log = logging.getLogger("lyssna.ui.meeting_indicator")


def red() -> QColor:
    return theme.system_color("red")


def measure(text: str, font: QFont) -> float:
    """The width a frame is sized to, with the toast's slack. The time's digits font is not one of
    the measured text styles (theme.TEXT_STYLES), so it is measured by Qt."""
    try:
        w = theme.text_width(text, font)
    except ValueError:
        w = QFontMetricsF(font).horizontalAdvance(text)
    return math.ceil(w) + 4


def steady_width(text: str, font: QFont) -> float:
    """The width of a running time at its widest for its length ("0:00" for "1:23"), so the
    capsule does not twitch as the digits change."""
    return measure("".join("0" if ch.isdigit() else ch for ch in text), font)


class _Dot(QWidget):
    """The red recording dot; `level` is its opacity, moved by the pulse."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.level = 1.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.resize(round(DOT), round(DOT))

    def set_level(self, level: float) -> None:
        self.level = max(0.0, min(1.0, float(level)))
        self.update()

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = red()
        c.setAlphaF(c.alphaF() * self.level)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawEllipse(QRectF(0, 0, DOT, DOT))
        p.end()


class _Line(QWidget):
    """One line of text in one font and colour, vertically centred, never taking the mouse."""

    def __init__(self, parent: QWidget, font: QFont, color: Callable[[], QColor] = theme.content):
        super().__init__(parent)
        self.text = ""
        self.font_ = font
        self.color = color
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_text(self, text: str) -> None:
        if text != self.text:
            self.text = text
            self.update()

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setPen(self.color())
        theme.draw_text(p, QRectF(self.rect()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.text,
                        self.font_)
        p.end()


class _StopButton(HoverView):
    """A soft disc with a rounded square in it: stops the meeting. Glows on hover."""

    def __init__(self, parent: QWidget, clicked: Callable[[], None]):
        super().__init__(parent, fill=theme.fill_soft, radius=None)
        self.clicked = clicked
        self.pressed = False
        self.resize(round(STOP), round(STOP))
        self.setToolTip(STOP_TIP)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_pressed(self, on: bool) -> None:
        self.pressed = bool(on)
        self.update()

    def paint_content(self, p: QPainter) -> None:
        if self.pressed:
            p.fillPath(self.shape_path(), theme.content(0.08))
        s = STOP_SQUARE
        r = QRectF((self.width() - s) / 2, (self.height() - s) / 2, s, s)
        p.fillPath(rounded(r, 2.0), theme.content())

    def perform_click(self) -> None:
        self.clicked()

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton:
            self.set_pressed(True)
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton and self.pressed:
            self.set_pressed(False)
            if self.rect().contains(ev.position().toPoint()):
                self.perform_click()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)


class MeetingIndicator(FloatingPanel):
    width = 120.0
    height = H
    corner_radius = RADIUS
    adaptive = True

    def __init__(self) -> None:
        self.on_stop: Callable[[], None] = lambda: None
        self.on_open: Callable[[str], None] = lambda meeting_id: None
        self.anchor_fn: Callable[[], tuple] = lambda: (None, None, None)
        self.kind: str | None = None   # what it shows now: recording | processing | done | failed, None hidden
        self.meeting_id = ""
        self._key: tuple | None = None        # (kind, meeting id, session) on screen
        self._dismissed: tuple | None = None  # the finished meeting whose time on screen is over
        self._mac_frame: tuple | None = None
        self._screen = None
        self._shown: tuple | None = None  # what is laid out now, so a status tick that changes nothing costs nothing
        super().__init__()
        self.set_alpha(0.0)
        # The breath is stepped by a slow timer, not a display-rate animation: it runs for as
        # long as a meeting records (hours), and an opacity change needs few pictures.
        self._pulse = QTimer(self.panel)
        self._pulse.setInterval(round(PULSE_STEP * 1000))
        self._pulse.timeout.connect(lambda: self._breathe((time.monotonic() - self._pulse_from) / PULSE_SECS % 1.0))
        self._pulse_from = 0.0
        self._follow = QTimer(self.panel)
        self._follow.setInterval(round(TICK * 1000))
        self._follow.timeout.connect(self.place)
        self._expire = QTimer(self.panel)
        self._expire.setSingleShot(True)
        self._expire.timeout.connect(self._time_up)

    def build(self, content: QWidget) -> None:
        self.text_font = theme.ui_font(TEXT_SIZE, "medium")
        self.time_font = theme.digits_font(TEXT_SIZE, "medium")
        self.detail_font = theme.digits_font(TEXT_SIZE)
        self.dot = _Dot(content)
        self.text = _Line(content, self.text_font)
        self.detail = _Line(content, self.detail_font, theme.content_dim)
        self.stop = _StopButton(content, self._stop)
        self.action = _ActionPill(content, self._act)
        for view in (self.dot, self.detail, self.stop, self.action):
            view.hide()

    # -- showing --------------------------------------------------------------------------------

    def update(self, status) -> None:
        """Show what a MeetingStatus (lyssna.meeting.session) asks for, or hide."""
        shown = shown_for(status.state, status.seconds, status.progress, status.message, status.meeting_id)
        if shown is None:
            self.dismiss()
            return
        kind, text, detail, action = shown
        key = (kind, status.meeting_id, status.session)
        if key == self._dismissed:
            return  # its few seconds are over; the next state brings it back
        self.meeting_id = status.meeting_id
        if shown != self._shown or not self.visible():
            self._shown = shown
            self.lay_out(kind, text, detail, action)
        w = self._width
        appearing = not self.visible() or self.kind is None
        self.kind = kind
        if key != self._key:
            self._key = key
            seconds = hide_after(kind)
            if seconds is None:
                self._expire.stop()
            else:
                self._expire.start(round(seconds * 1000))
        self._set_pulse(kind == "recording")
        self.place(w)
        if appearing:
            self.set_alpha(0.0)
            self.order_front()
            self.fade_to(1.0, FADE_IN)
            self._follow.start()

    def lay_out(self, kind: str, text: str, detail: str = "", action: str = "") -> float:
        """Size and place the contents for this state; returns the capsule's width."""
        recording = kind == "recording"
        font = self.time_font if recording else self.text_font
        self.text.font_ = font
        text_w = steady_width(text, font) if recording else measure(text, font)
        detail_w = measure(detail, self.detail_font) if detail else 0.0
        action_w = math.ceil(theme.text_width(action, self.action.font_)) if action else 0.0
        w = round(width(kind, text_w, detail_w, action_w))
        x = PAD_L
        self.dot.setVisible(recording)
        if recording:
            self.dot.move(round(x), round((H - DOT) / 2))
            x += DOT + DOT_GAP
        self.text.set_text(text)
        self.text.setGeometry(round(x), 0, round(text_w), round(H))
        x += text_w
        self.detail.setVisible(bool(detail))
        if detail:
            self.detail.set_text(detail)
            self.detail.setGeometry(round(x + PERCENT_GAP), 0, round(detail_w), round(H))
        self.stop.setVisible(recording)
        if recording:
            self.stop.move(round(w - STOP_RIGHT - STOP), round((H - STOP) / 2))
        self.action.setVisible(bool(action))
        if action:
            pill_w = action_w + 2 * ACTION_PAD
            self.action.set_title(action)
            self.action.setGeometry(round(w - ACTION_RIGHT - pill_w), round((H - ACTION_H) / 2), round(pill_w),
                                    round(ACTION_H))
        self._width = float(w)
        return float(w)

    def place(self, w: float | None = None) -> None:
        """Put the capsule beside the pill where it is now (a no-op when nothing moved)."""
        w = float(w if w is not None else getattr(self, "_width", self.width))
        try:
            screen, anchor, avoid = self.anchor_fn()
        except Exception:
            log.exception("could not read where the pill is")
            screen, anchor, avoid = None, None, None
        if screen is None:
            screen = self._screen if self.visible() and self._screen is not None else coords.screen_under_mouse()
        self._screen = screen
        vf = coords.visible_frame_mac(screen)
        x, y = origin(vf, w, anchor, avoid)
        frame = (float(x), float(y), w, H)
        if frame != self._mac_frame or not self.visible():
            self._mac_frame = frame
            self.set_frame(coords.qt_rect_from_mac(frame))

    def toast_anchor(self, anchor: tuple | None) -> tuple | None:
        """What a toast should sit beside: the pill and this capsule together while it shows."""
        if not self.visible() or self.kind is None:
            return anchor
        return toast_anchor(self.frame_mac(), anchor)

    def dismiss(self) -> None:
        """Fade out and hide."""
        self.kind = None
        self._key = None
        self._shown = None
        self._expire.stop()
        self._follow.stop()
        self._set_pulse(False)
        if not self.visible():
            return

        def gone() -> None:
            if self.kind is None:
                self.hide()
        self.fade_to(0.0, FADE_OUT, gone)

    def _time_up(self) -> None:
        self._dismissed = self._key
        self.dismiss()

    # -- the dot --------------------------------------------------------------------------------

    def _set_pulse(self, on: bool) -> None:
        if on and not theme.reduce_motion():
            if not self._pulse.isActive():
                self._pulse_from = time.monotonic()
                self._pulse.start()
            return
        self._pulse.stop()
        self.dot.set_level(1.0)

    def _breathe(self, v) -> None:
        """One breath per PULSE_SECS (v is where in it, 0..1): full, down to PULSE_LOW and back,
        on a cosine."""
        self.dot.set_level(PULSE_LOW + (1.0 - PULSE_LOW) * (0.5 + 0.5 * math.cos(2 * math.pi * float(v))))

    # -- actions --------------------------------------------------------------------------------

    def _stop(self) -> None:
        try:
            self.on_stop()
        except Exception:
            log.exception("stopping the meeting failed")

    def _act(self) -> None:
        meeting_id = self.meeting_id
        self._time_up()
        try:
            self.on_open(meeting_id)
        except Exception:
            log.exception("opening the meeting failed")


# -- previews (python -m lyssna.ui.preview) -------------------------------------------------


def _preview(state: str, **status) -> QWidget:
    from ..meeting.session import MeetingStatus

    ind = MeetingIndicator()
    st = MeetingStatus(state=state, session=1, **status)
    kind, text, detail, action = shown_for(st.state, st.seconds, st.progress, st.message, st.meeting_id)
    w = ind.lay_out(kind, text, detail, action)
    ind.kind = kind
    ind.set_frame((0, 0, w, H))
    ind.set_alpha(1.0)
    return ind.panel


PREVIEWS = {
    "meeting-indicator.recording": lambda: _preview("recording", seconds=754.0),
    "meeting-indicator.recording-long": lambda: _preview("recording", seconds=3725.0),
    "meeting-indicator.processing": lambda: _preview("processing", seconds=2040.0, progress=0.4),
    "meeting-indicator.ready": lambda: _preview("done", meeting_id="m1", progress=1.0),
    "meeting-indicator.failed": lambda: _preview("failed", meeting_id="m1", message="The transcript could not be made."),
}
