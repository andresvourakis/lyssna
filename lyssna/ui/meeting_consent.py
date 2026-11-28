"""The consent reminder, shown before the first meeting ever records: a short title, two plain
sentences, a button that copies a ready message for the call's chat, then Start Recording or
Cancel. Pressing Start is the confirmation; the controller remembers it was seen
(controller.MEETING_CONSENT_MARKER), and later meetings only say it in a toast.

    Tell the others you are recording               (serif title)
    Before you start, let everyone in the meeting know that Lyssna is recording it. In some
    places it is against the law to record people without their consent.
    [Copy a message for the chat]
                                              [Cancel] [Start Recording]

The words and measurements are in layout/meeting_indicator.py. A normal titled window: it takes
the keyboard (Return starts, Escape cancels) and closing it is Cancel."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

from ..controller import MEETING_CHAT_MESSAGE
from . import theme
from .layout.meeting_indicator import (
    CONSENT_BODY,
    CONSENT_BODY_LINE_H,
    CONSENT_BODY_SIZE,
    CONSENT_BODY_TO_COPY,
    CONSENT_BOTTOM,
    CONSENT_BUTTON_GAP,
    CONSENT_CANCEL,
    CONSENT_COPIED,
    CONSENT_COPIED_SECS,
    CONSENT_COPY,
    CONSENT_COPY_TO_BUTTONS,
    CONSENT_MARGIN,
    CONSENT_START,
    CONSENT_TITLE,
    CONSENT_TITLE_SIZE,
    CONSENT_TITLE_TO_BODY,
    CONSENT_TOP,
    CONSENT_W,
    CONSENT_WINDOW_TITLE,
)
from .layout.window import UPPER
from .widgets import PillButton
from .window import Label, LyssnaWindow, place

log = logging.getLogger("lyssna.ui.meeting_consent")


def copy_to_clipboard(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


class ConsentWindow(LyssnaWindow):
    """present(start) shows the window; Start Recording calls start() once and closes it, Cancel
    and closing just close it. `copy` puts text on the clipboard (tests replace it)."""

    def __init__(self):
        super().__init__(CONSENT_WINDOW_TITLE)
        self.copy: Callable[[str], None] = copy_to_clipboard
        self._on_start: Callable[[], object] | None = None
        self._build()

    def _build(self) -> None:
        inner = CONSENT_W - 2 * CONSENT_MARGIN
        y = CONSENT_TOP
        self.title = Label(CONSENT_TITLE, self, font=theme.serif_font(CONSENT_TITLE_SIZE), wrap=True)
        _, h = self.title.fit(inner)
        place(self.title, CONSENT_MARGIN, y)
        y += h + CONSENT_TITLE_TO_BODY
        self.body = Label(CONSENT_BODY, self, size=CONSENT_BODY_SIZE, color=theme.content_dim, wrap=True,
                          line_height=CONSENT_BODY_LINE_H)
        _, h = self.body.fit(inner)
        place(self.body, CONSENT_MARGIN, y)
        y += h + CONSENT_BODY_TO_COPY
        self.copy_button = PillButton(CONSENT_COPY, self, clicked=self.copy_message, focusable=True)
        place(self.copy_button, CONSENT_MARGIN, y)
        y += self.copy_button.height() + CONSENT_COPY_TO_BUTTONS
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
        self.copy_button.retitle(CONSENT_COPY)
        self.show_centered(UPPER)
        self.start_button.setFocus(Qt.FocusReason.OtherFocusReason)

    # -- actions ---------------------------------------------------------------------------------

    def copy_message(self) -> None:
        try:
            self.copy(MEETING_CHAT_MESSAGE)
        except Exception:
            log.exception("copying the chat message failed")
            return
        self.copy_button.retitle(CONSENT_COPIED)  # keeps the button's width
        QTimer.singleShot(round(CONSENT_COPIED_SECS * 1000), self, lambda: self.copy_button.retitle(CONSENT_COPY))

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
