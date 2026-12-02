"""The consent reminder, shown before the first meeting ever records: a short title, two plain
sentences, the ready message for the call's chat in a quiet box with a Copy button, then Start
Recording or Cancel. Pressing Start is the confirmation; the controller remembers it was seen
(controller.MEETING_CONSENT_MARKER), and later meetings only say it in a toast.

    Tell the others you are recording               (serif title)
    Before you start, let everyone in the meeting know that Lyssna is recording it. In some
    places it is against the law to record people without their consent.
    A message you can paste in the call's chat      (small, dim)
    ( I'm recording this meeting with Lyssna to take          [] Copy )
    ( notes. Is that OK with everyone?                                )
                                              [Cancel] [Start Recording]

Every text's first glyph and the box's outer edge share one left edge (labels are placed by
their ink, window.ink_left); the box and Start Recording end on one right edge. The words and
measurements are in layout/meeting_consent.py. A normal titled window: it takes the keyboard
(Return starts, Escape cancels) and closing it is Cancel."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..controller import MEETING_CHAT_MESSAGE
from . import theme
from .layout.meeting_consent import (
    CONSENT_BODY,
    CONSENT_BODY_LINE_H,
    CONSENT_BODY_SIZE,
    CONSENT_BODY_TO_CAPTION,
    CONSENT_BOTTOM,
    CONSENT_BOX_GAP,
    CONSENT_BOX_PAD_X,
    CONSENT_BOX_PAD_Y,
    CONSENT_BOX_RADIUS,
    CONSENT_BOX_TO_BUTTONS,
    CONSENT_BUTTON_GAP,
    CONSENT_CANCEL,
    CONSENT_CAPTION_SIZE,
    CONSENT_CAPTION_TO_BOX,
    CONSENT_COPIED,
    CONSENT_COPIED_SECS,
    CONSENT_COPY,
    CONSENT_COPY_SIZE,
    CONSENT_MARGIN,
    CONSENT_MESSAGE_CAPTION,
    CONSENT_MESSAGE_LINE_H,
    CONSENT_START,
    CONSENT_TITLE,
    CONSENT_TITLE_SIZE,
    CONSENT_TITLE_TO_BODY,
    CONSENT_TOP,
    CONSENT_W,
    CONSENT_WINDOW_TITLE,
)
from .layout.window import UPPER
from .widgets import PillButton, rounded
from .window import Label, LyssnaWindow, TextButton, ink_left, place

log = logging.getLogger("lyssna.ui.meeting_consent")


def copy_to_clipboard(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


class MessageBox(QWidget):
    """The chat message in a quiet rounded box (the fields' fill and radius, with a hairline):
    the message on the left, a Copy text button at the right. A click anywhere in the box
    copies too, and lights the button as if the cursor were on it."""

    def __init__(self, parent: QWidget, on_copy: Callable[[], None]):
        super().__init__(parent)
        self.on_copy = on_copy
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.message = Label(MEETING_CHAT_MESSAGE, self, size=CONSENT_BODY_SIZE, wrap=True,
                             line_height=CONSENT_MESSAGE_LINE_H)
        self.message.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.copy_button = TextButton(CONSENT_COPY, self, size=CONSENT_COPY_SIZE, symbol="doc.on.doc", clicked=on_copy)
        self.copy_button.setAccessibleName(CONSENT_COPY)

    def fit(self, width: float) -> float:
        """Lay out for `width`; returns the height. The message keeps room for the button's
        longer label ("Copied"), so it wraps the same way in both states."""
        widest = max(self.button_width(CONSENT_COPY, "doc.on.doc"), self.button_width(CONSENT_COPIED, "checkmark"))
        room = width - 2 * CONSENT_BOX_PAD_X - CONSENT_BOX_GAP - widest
        left = ink_left(self.message.font(), MEETING_CHAT_MESSAGE)
        _, mh = self.message.fit(room + left)  # the frame starts `left` before the ink
        h = max(float(mh), float(self.copy_button.height())) + 2 * CONSENT_BOX_PAD_Y
        place(self.message, CONSENT_BOX_PAD_X - left, (h - mh) / 2)  # its ink PAD_X in from the edge
        self.resize(round(width), round(h))
        self.place_button()
        return h

    def button_width(self, title: str, symbol: str) -> int:
        b = self.copy_button
        text, sym = b.text(), b.symbol
        b.setText(title)
        b.symbol = symbol
        w = b.sizeHint().width()
        b.setText(text)
        b.symbol = sym
        return w

    def set_button(self, title: str, symbol: str) -> None:
        self.copy_button.setText(title)
        self.copy_button.symbol = symbol
        self.copy_button.resize(self.copy_button.sizeHint())
        self.place_button()

    def place_button(self) -> None:
        b = self.copy_button
        b.move(round(self.width() - CONSENT_BOX_PAD_X - b.width()), round((self.height() - b.height()) / 2))
        b.update()

    def enterEvent(self, ev) -> None:
        self.copy_button.hovered = True
        self.copy_button.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.copy_button.hovered = False
        self.copy_button.update()
        super().leaveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            self.on_copy()
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # A pill is drawn half a point inside its frame, so the box ends that much short of its own
        # right side too, on Start Recording's edge; its left side stays on the text's ink.
        r = QRectF(self.rect()).adjusted(0.0, 0.0, -0.5, 0.0)
        p.fillPath(rounded(r, CONSENT_BOX_RADIUS), theme.fill_soft())
        p.setPen(QPen(theme.hairline(), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(rounded(r.adjusted(0.5, 0.5, -0.5, -0.5), CONSENT_BOX_RADIUS - 0.5))
        p.end()


class ConsentWindow(LyssnaWindow):
    """present(start) shows the window; Start Recording calls start() once and closes it, Cancel
    and closing just close it. `copy` puts text on the clipboard (tests replace it)."""

    def __init__(self):
        super().__init__(CONSENT_WINDOW_TITLE)
        self.copy: Callable[[str], None] = copy_to_clipboard
        self._on_start: Callable[[], object] | None = None
        self._build()

    def _put(self, label: Label, y: float, width: float) -> float:
        """A label with its first glyph's ink on the margin; returns its height."""
        left = ink_left(label.font(), label.value())
        _, h = label.fit(width + left) if label.wordWrap() else label.fit()
        place(label, CONSENT_MARGIN - left, y)
        return h

    def _build(self) -> None:
        inner = CONSENT_W - 2 * CONSENT_MARGIN
        y = CONSENT_TOP
        self.title = Label(CONSENT_TITLE, self, font=theme.serif_font(CONSENT_TITLE_SIZE), wrap=True)
        y += self._put(self.title, y, inner) + CONSENT_TITLE_TO_BODY
        self.body = Label(CONSENT_BODY, self, size=CONSENT_BODY_SIZE, color=theme.content_dim, wrap=True,
                          line_height=CONSENT_BODY_LINE_H)
        y += self._put(self.body, y, inner) + CONSENT_BODY_TO_CAPTION
        self.caption = Label(CONSENT_MESSAGE_CAPTION, self, size=CONSENT_CAPTION_SIZE, color=theme.content_dim)
        y += self._put(self.caption, y, inner) + CONSENT_CAPTION_TO_BOX
        self.message_box = MessageBox(self, self.copy_message)
        self.copy_button = self.message_box.copy_button
        h = self.message_box.fit(inner)
        place(self.message_box, CONSENT_MARGIN, y)
        y += h + CONSENT_BOX_TO_BUTTONS
        self.start_button = PillButton(CONSENT_START, self, primary=True, clicked=self.start, focusable=True)
        self.cancel_button = PillButton(CONSENT_CANCEL, self, clicked=self.cancel, focusable=True)
        right = CONSENT_W - CONSENT_MARGIN
        place(self.start_button, right - self.start_button.width(), y)
        place(self.cancel_button, right - self.start_button.width() - CONSENT_BUTTON_GAP - self.cancel_button.width(), y)
        y += self.start_button.height() + CONSENT_BOTTOM
        self.setFixedSize(round(CONSENT_W), round(y))

    # -- showing ---------------------------------------------------------------------------------

    def present(self, on_start: Callable[[], object]) -> None:
        """Show the reminder; `on_start` runs if the user presses Start Recording."""
        self._on_start = on_start
        self.message_box.set_button(CONSENT_COPY, "doc.on.doc")
        self.show_centered(UPPER)
        self.focus_nothing()  # Start Recording stays unringed; Return still starts (keyPressEvent)

    # -- actions ---------------------------------------------------------------------------------

    def copy_message(self) -> None:
        try:
            self.copy(MEETING_CHAT_MESSAGE)
        except Exception:
            log.exception("copying the chat message failed")
            return
        self.message_box.set_button(CONSENT_COPIED, "checkmark")
        QTimer.singleShot(round(CONSENT_COPIED_SECS * 1000), self,
                          lambda: self.message_box.set_button(CONSENT_COPY, "doc.on.doc"))

    def start(self) -> None:
        on_start, self._on_start = self._on_start, None
        self.hide()
        if on_start is not None:
            on_start()

    def cancel(self) -> None:
        self._on_start = None
        self.hide()

    def closeEvent(self, ev) -> None:
        self._on_start = None
        super().closeEvent(ev)

    def keyPressEvent(self, ev) -> None:
        """Return starts, as the default button; Escape cancels (the window's own close)."""
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.start()
            ev.accept()
            return
        super().keyPressEvent(ev)


# -- previews (python -m lyssna.ui.preview) -------------------------------------------------


def _preview() -> QWidget:
    w = ConsentWindow()
    w.setWindowFlag(Qt.WindowType.Window, False)
    return w


PREVIEWS = {
    "meeting-consent": _preview,
}
