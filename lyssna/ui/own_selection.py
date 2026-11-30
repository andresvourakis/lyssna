"""Text selected in Lyssna's own windows (a meeting's transcript, the fix field of a dictation, a
search or rename field), read straight from the Qt widget, on the Mac and on Windows alike.

The play button and the Read Selection hotkey read other apps through Accessibility (UI
Automation on Windows), then a copy, then the clipboard (lyssna/mac/capture.py,
lyssna/win/capture.py). Those never read Lyssna itself: an Accessibility or UI Automation call
about our own process is answered on our own GUI thread, and made from a worker thread (where the
selection checks run) it crashed the Mac app and could deadlock on Windows. A copy sent to our
own window is no better: in the transcript, Cmd+C with nothing selected copies the whole meeting.
So a selection in our own windows is asked of Qt instead, on the GUI thread.

What counts as ours: one of Lyssna's windows is the active one (QApplication.activeWindow). The
floating panels (the pill, the player, the play button, the toasts) never take focus, so they
are never that window, and clicks on them never start a selection check anyway (app.py's
_is_over_our_ui). The selection is the focused widget's own: a text view's cursor or a line
edit's selected text. Only what shows is read: block and line breaks become new lines, the
object and zero-width characters Qt keeps in a document are dropped, and a password field's
text is never read. Nothing is logged but lengths."""

from __future__ import annotations

import logging
import re
import threading

from PySide6.QtCore import QRect
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QTextEdit, QWidget

from ..selection import AXSelection, Bounds
from . import coords, mainthread

log = logging.getLogger("lyssna.ui.own_selection")

PROBE_TIMEOUT = 0.5  # seconds a worker thread waits for the GUI thread to answer
_INVISIBLE = re.compile("[￼​-‏⁠﻿­]")  # objects, zero-width marks, soft hyphens


def visible_text(raw: str) -> str:
    """Qt's selected text as it reads on screen: paragraph and line separators as new lines,
    no-break spaces as spaces, and what is never drawn as a character left out."""
    text = raw.replace(" ", "\n").replace(" ", "\n").replace(" ", " ")
    text = _INVISIBLE.sub("", text)
    return text if text.strip() else ""


def _global_bounds(widget: QWidget, rect: QRect) -> Bounds | None:
    """`rect` (in `widget`'s coordinates) on screen, cut to what of the widget shows, as the
    capture modules give a selection's rectangle (physical pixels on Windows, Qt's points on a Mac)."""
    shown = rect.intersected(widget.rect())
    if shown.isEmpty():
        return None
    top_left = widget.mapToGlobal(shown.topLeft())
    return coords.logical_rect_to_physical((float(top_left.x()), float(top_left.y()),
                                            float(shown.width()), float(shown.height())))


def _text_view(view: QTextEdit | QPlainTextEdit) -> AXSelection:
    cursor = view.textCursor()
    start, end = cursor.selectionStart(), cursor.selectionEnd()
    rng = ("qt", id(view), start, end)
    if not cursor.hasSelection():
        return AXSelection(True, "", rng)
    text = visible_text(cursor.selectedText())
    bounds = None
    if text:
        first, last = QTextCursor(cursor), QTextCursor(cursor)
        first.setPosition(start)
        last.setPosition(end)
        a, b = view.cursorRect(first), view.cursorRect(last)  # in the viewport
        if a.top() == b.top():  # one line: from where it starts to where it ends
            rect = QRect(a.left(), a.top(), max(1, b.right() - a.left()), max(a.height(), b.height()))
        else:  # several lines: the width of the view, from the first line's top to the last's bottom
            rect = QRect(0, a.top(), view.viewport().width(), b.bottom() - a.top())
        bounds = _global_bounds(view.viewport(), rect)
    return AXSelection(True, text, rng, bounds)


def _line_edit(field: QLineEdit) -> AXSelection:
    rng = ("qt", id(field), field.selectionStart(), field.selectionLength())
    if field.echoMode() != QLineEdit.EchoMode.Normal or not field.hasSelectedText():
        return AXSelection(True, "", rng)  # a password's text is never read
    text = visible_text(field.selectedText())
    return AXSelection(True, text, rng, _global_bounds(field, field.rect()) if text else None)


def read(window: QWidget | None = None) -> AXSelection | None:
    """On the GUI thread: the selection in Lyssna's active window, or None when none of our
    windows is active (then the selection is another app's). `window` is the active window, for
    the tests; by default QApplication.activeWindow(). A window of ours with no text focused
    says "nothing selected" (supported, empty), never None, so nothing else is asked."""
    window = window if window is not None else QApplication.activeWindow()
    if window is None:
        return None
    widget = window.focusWidget()
    if isinstance(widget, QTextEdit | QPlainTextEdit):
        return _text_view(widget)
    if isinstance(widget, QLineEdit):
        return _line_edit(widget)
    return AXSelection(True, "", ("qt", id(widget) if widget is not None else None))


def probe(timeout: float = PROBE_TIMEOUT) -> AXSelection | None:
    """read() from any thread: a worker hops to the GUI thread and waits at most `timeout`
    seconds. None when no window of ours is active, or the GUI thread did not answer in time
    (then the capture module is asked, and it never reads our own process)."""
    if mainthread.is_main_thread():
        return _safe_read()
    box: dict = {}
    done = threading.Event()

    def run() -> None:
        try:
            box["value"] = _safe_read()
        finally:
            done.set()

    mainthread.on_main(run)
    if not done.wait(timeout):
        log.debug("own selection: the GUI thread did not answer in %.1f s", timeout)
        return None
    return box.get("value")


def _safe_read() -> AXSelection | None:
    try:
        return read()
    except Exception:
        log.debug("own selection read failed", exc_info=True)
        return None


def selected_text() -> str | None:
    """What the hotkey and the play button read in our own window: the selected text ("" when
    nothing is selected there), or None when the selection is another app's."""
    selection = probe()
    if selection is None:
        return None
    log.debug("own selection: %d chars", len(selection.text))
    return selection.text
