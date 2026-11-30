"""The Meetings section of the one window (library_window.py): every meeting Lyssna recorded on
this computer, and the transcript of the one chosen, the way Notion's and Granola's meeting
notes show it. The window's top bar (its switch and its one search field) and its footer lie
above and below it.

    Today                 |  Product sync                                  (serif, click to rename)
      Product sync        |  28 Nov 2026, 15:30 · 34 min · 4 speakers
      15:30 · 34 min      |  ( ⧉ Copy transcript )  ⇪ Export…                      …
      Design review       |  ---------------------------------------------------------------
      11:00 · 52 min      |  ● Maya  0:04
    Yesterday             |  | Shall we start with the onboarding numbers?
      Hiring debrief      |  ● Me  0:11
      16:30 · 28 min      |  | Yes. The new flow is live for half the sign-ups.

Left, the meetings grouped by day, newest first, each with its time and length (or what is
happening to it: recording, being written, failed), filtered by the window's search over
titles, speakers and transcripts. As in Notes, a row is only a row (no buttons on it): its
right-click menu renames, copies, exports or deletes it, and with the list focused Delete (or Backspace) asks
to delete the chosen meeting and Return renames it in place. Right, the chosen meeting: its
title (click to rename in place), when it was and how long, the copy and export
actions with Delete in the "…" menu, and the transcript. Each turn is a small line with the
speaker's coloured dot, name and time, the text under it beside a thin rule in the speaker's
colour. A name is a link: clicking it opens a field in its place that renames the speaker
everywhere in the meeting (empty goes back to "Speaker 2").

The transcript is one rich-text document in a read-only text browser rather than a widget per
turn: the text selects and copies like any text, across turns, and Qt lays out and paints only
what is in view, so a two hour meeting (about 1,500 turns) opens in a fraction of a second and
scrolls smoothly. The dots and rules are painted over the document for the blocks in view. The
list is a scroll area of one painted widget per row, rebuilt wholesale when the store changes
(there are tens of meetings, not thousands), as the dictations' list is. With no meetings at
all there is no list: the empty state takes the whole section, where every section has it.

The store can change while the window is open (a meeting starts, its transcript lands), so the
window polls `store.stamp()` twice a second and redraws only when something changed, keeping
the list's scroll, the chosen meeting and the transcript's scroll. A rename being typed is never
swept away by such a change. Every string and measurement is layout/meetings.py's, and what
all three sections share (day headers, the row tint, hairlines, the empty state, the row menu)
is library_parts.py's. Titles, names and transcripts are shown here and never logged."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import shiboken6
from PySide6.QtCore import QPoint, QPointF, QRectF, QStandardPaths, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QKeySequence,
    QPainter,
    QPen,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFrameFormat,
)
from PySide6.QtWidgets import QAbstractButton, QFileDialog, QFrame, QMenu, QScrollArea, QTextBrowser, QTextEdit, QWidget

from .. import host
from ..meeting import store as store_mod
from ..meeting.store import DONE, FAILED, PROCESSING, RECORDING, Meeting, MeetingStore, clock, length
from . import theme
from .history_window import FieldBox, LineField, RowIcon, copy_to_clipboard, later, time_label
from .icons import draw_icon, icon_rect
from .layout import library as LB
from .layout import meetings as L
from .library_parts import (
    DayHeader,
    EmptyBlock,
    Item,
    RuledCanvas,
    Section,
    forget_mouse_buttons,
    paint_tint,
    pop_up,
    qt_menu,
    scroll_bar_style,
)
from .widgets import PillButton, ProgressBar, button_focus, rounded
from .window import Hairline, Label, css, ink_left, place, selection_style

log = logging.getLogger("lyssna.ui.meetings")

def ask_save_path(parent: QWidget, suggested: str) -> tuple[str, str]:
    """The system's save dialog: (the path chosen or "", the file type chosen). Tests patch it."""
    path, chosen = QFileDialog.getSaveFileName(parent, L.EXPORT_TITLE, suggested, ";;".join(L.EXPORT_FILTERS))
    return path, chosen


def _documents() -> Path:
    found = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return Path(found) if found else Path.home()


def speaker_qcolor(key: str, alpha: float = 1.0) -> QColor:
    """The speaker's colour for the dot and the line beside their words: the warm palette in the
    colour themes, classic's own in classic."""
    return theme.rgba(L.speaker_color(key, theme.is_dark(), warm=theme.has_accent()), alpha)


def _elided(text: str, font, width: float) -> str:
    return theme.elide(text, font, max(1.0, width)) if theme.text_width(text, font) > width else text


# -- the list ---------------------------------------------------------------------------------


class ListNote(Item):
    """A calm dim line where the list would be (a search with no hits), as Notes says it."""

    kind = "empty"

    def __init__(self, parent: QWidget, text: str):
        super().__init__(parent)
        self.text = text
        self.font_ = theme.ui_font(L.ROW_SUB_SIZE + 1)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def layout_for(self, width: float, available: float = 0.0) -> float:
        h = 2 * L.HEADER_ABOVE + math.ceil(QFontMetricsF(self.font_).height())
        self.resize(round(width), round(h))
        return h

    def texts(self) -> list[str]:
        return [self.text]

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, L.ROW_PAD_X, L.HEADER_ABOVE + QFontMetricsF(self.font_).ascent(), self.text, self.font_)
        p.end()


def _button_names(buttons) -> str:
    names = [name for flag, name in ((Qt.MouseButton.RightButton, "the right button"),
                                     (Qt.MouseButton.MiddleButton, "the middle button")) if buttons & flag]
    return " and ".join(names) or "another button"


def deletable(meeting: Meeting | None) -> bool:
    """Can this meeting be deleted now? Not while it is recorded or its transcript is written,
    as the meeting's own "…" menu is not offered then."""
    return meeting is not None and meeting.status in (DONE, FAILED)


class MeetingRow(Item):
    """A meeting in the list: its title on one line (cut with an ellipsis), the time and length
    under it, dim. The chosen one is tinted; the one under the cursor faintly. A right-click
    (and a Control-click on the Mac, which Qt sends as one) opens the meeting's menu. While it
    is renamed, a field lies over its title, in the same place and font. Every way to delete
    from the list goes through owner.delete_from_list(meeting_id), so another gesture (a swipe,
    as in Notes) needs only to call it."""

    kind = "meeting"
    ruled = True
    rule_inset = L.ROW_PAD_X

    def __init__(self, parent: QWidget, owner: MeetingsSection, meeting: Meeting, selected: bool):
        super().__init__(parent)
        self.owner = owner
        self.meeting = meeting
        self.meeting_id = meeting.id
        self.selected = selected
        self.hovered = False
        self.editing = owner._renaming == meeting.id
        self.title_font = theme.ui_font(L.ROW_TITLE_SIZE, "medium")
        self.sub_font = theme.ui_font(L.ROW_SUB_SIZE)
        self.title = meeting.title
        self.sub = L.row_line(time_label(meeting.when()), meeting.status, length(meeting.seconds))
        # After the time and length, quieter, the meeting's first words (as Notes shows a note's).
        self.snippet = L.snippet([t["text"] for t in meeting.turns[:L.SNIPPET_TURNS]]) if meeting.status == DONE else ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(", ".join(t for t in (self.title, self.sub, self.snippet) if t))
        self.edit_box = self.edit_field = None
        if self.editing:
            self.edit_box = SolidFieldBox(self)
            self.edit_field = InlineField(self.edit_box, owner.save_row_title, owner.cancel_row_title, font=self.title_font)
            self.edit_field.setText(meeting.title)
            self.edit_field.setCursor(Qt.CursorShape.IBeamCursor)

    def title_baseline(self) -> float:
        return L.ROW_PAD_Y + QFontMetricsF(self.title_font).ascent()

    def layout_for(self, width: float, available: float = 0.0) -> float:
        th = math.ceil(QFontMetricsF(self.title_font).height())
        sh = math.ceil(QFontMetricsF(self.sub_font).height())
        h = 2 * L.ROW_PAD_Y + th + L.ROW_LINE_GAP + sh
        self.resize(round(width), round(h))
        if self.edit_box is not None:
            self._place_field(width, th)
        return h

    def _place_field(self, width: float, th: float) -> None:
        """The box over the title's line, its text on the title's own x and baseline."""
        pad, fh = L.ROW_FIELD_PAD, L.ROW_FIELD_H
        box_x = L.ROW_PAD_X - pad
        box_y = round(L.ROW_PAD_Y + th / 2 - fh / 2)
        self.edit_box.setGeometry(round(box_x), box_y, round(width - 2 * box_x), round(fh))
        h = self.edit_field.sizeHint().height()
        fm = QFontMetricsF(self.edit_field.font())
        # QLineEdit draws its text 2 pt in and its line centred in its height.
        field_y = self.title_baseline() - box_y - ((h - fm.height()) / 2 + fm.ascent())
        self.edit_field.setGeometry(round(pad - 2), round(field_y), round(width - 2 * box_x - pad - 2), h)

    def texts(self) -> list[str]:
        title = self.edit_field.text() if self.edit_field is not None else self.title
        return [title, self.sub, *([self.snippet] if self.snippet else [])]

    def enterEvent(self, ev) -> None:
        self.set_hover(True)
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.set_hover(False)
        super().leaveEvent(ev)

    def set_hover(self, on: bool) -> None:
        if self.hovered != on:
            self.hovered = on
            self.update()
            self.rules_changed()

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton:
            ev.accept()
            held = ev.buttons() & ~Qt.MouseButton.LeftButton
            if held != Qt.MouseButton.NoButton or not self.rect().contains(ev.position().toPoint()):
                # Qt believes another button is down (its release was lost), so this press came
                # here and its release will not choose: choose on the press instead.
                self.owner.stale_press(self, ev.globalPosition().toPoint(), held)
                return
            self.owner._clicks.pressed(self)
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        inside = self.rect().contains(ev.position().toPoint())
        if ev.button() == Qt.MouseButton.LeftButton:
            self.owner._clicks.released(self, inside)
        if ev.button() == Qt.MouseButton.LeftButton and inside:
            ev.accept()
            self.owner.select(self.meeting_id, focus_list=True)
            return
        super().mouseReleaseEvent(ev)

    def contextMenuEvent(self, ev) -> None:
        ev.accept()
        self.owner.row_menu(self.meeting_id, ev.globalPos())

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        paint_tint(p, QRectF(self.rect()), self.selected, self.hovered)
        room = self.width() - 2 * L.ROW_PAD_X
        tfm, sfm = QFontMetricsF(self.title_font), QFontMetricsF(self.sub_font)
        y = L.ROW_PAD_Y
        if not self.editing:
            title = _elided(self.title, self.title_font, room)
            p.setPen(theme.content())
            theme.draw_text_at(p, L.ROW_PAD_X, self.title_baseline(), title, self.title_font, room, title != self.title)
        y += math.ceil(tfm.height()) + L.ROW_LINE_GAP
        sub = _elided(self.sub, self.sub_font, room)
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, L.ROW_PAD_X, y + sfm.ascent(), sub, self.sub_font, room, sub != self.sub)
        x = L.ROW_PAD_X + theme.text_width(sub, self.sub_font) + L.SNIPPET_GAP
        rest = L.ROW_PAD_X + room - x
        if self.snippet and sub == self.sub and rest >= L.SNIPPET_MIN:
            snippet = _elided(self.snippet, self.sub_font, rest)
            p.setPen(theme.content(L.SNIPPET_ALPHA))
            theme.draw_text_at(p, x, y + sfm.ascent(), snippet, self.sub_font, rest, snippet != self.snippet)
        p.end()


class ClickLog:
    """A short INFO trail of clicks on the list's rows, to find why a click did not choose a
    meeting on someone's Mac: the press, the release (on the same row widget or not, inside it
    or not, how long after), how long choosing took, and the list rebuilt meanwhile. Meeting
    ids only (a date and a random tail), never a title."""

    def __init__(self):
        self.press: tuple[str, int, float, int] | None = None  # (meeting id, row widget id, time, rebuilds then)
        self.rebuilds = 0

    def pressed(self, row: MeetingRow) -> None:
        self.press = (row.meeting_id, id(row), time.perf_counter(), self.rebuilds)
        log.info("meetings: press on row %s", row.meeting_id)

    def released(self, row: MeetingRow, inside: bool) -> None:
        if self.press is None:
            log.info("meetings: release on row %s with no press (inside %s)", row.meeting_id, inside)
            return
        meeting_id, widget, t0, rebuilds = self.press
        self.press = None
        log.info("meetings: release on row %s after %.0f ms (pressed %s, same row widget %s, inside %s, "
                 "list rebuilt %d times meanwhile)", row.meeting_id, (time.perf_counter() - t0) * 1000, meeting_id,
                 widget == id(row), inside, self.rebuilds - rebuilds)

    def rebuilt(self, rows: int) -> None:
        self.rebuilds += 1
        if self.press is not None:
            log.info("meetings: list rebuilt (%d rows) while a row was pressed", rows)


# -- small controls ----------------------------------------------------------------------------


class InlineField(LineField):
    """A one-line field for renaming in place: Return saves, Escape cancels (and never closes the
    window), and clicking elsewhere saves, as renaming in Finder does."""

    def __init__(self, box: FieldBox, on_save: Callable[[], None], on_cancel: Callable[[], None], font=None):
        super().__init__("", box)
        if font is not None:
            self.setFont(font)
        self.on_save, self.on_cancel = on_save, on_cancel

    def keyPressEvent(self, ev) -> None:
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            ev.accept()
            self.on_save()
            return
        if ev.key() == Qt.Key.Key_Escape:
            ev.accept()
            self.on_cancel()
            return
        if ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            ev.accept()  # not a move in the list while a name is being typed
            return
        super().keyPressEvent(ev)

    def focusOutEvent(self, ev) -> None:
        super().focusOutEvent(ev)
        if self.isVisible() and ev.reason() != Qt.FocusReason.PopupFocusReason:
            self.on_save()


class ActionButton(QAbstractButton):
    """One of the meeting's actions: a symbol and a title, on one of two looks from the app's
    buttons. "pill" is the main action, a secondary pill (PillButton's fill and hairline) whose
    outer edge is the frame's; "quiet" a borderless dim button (TextButton's colours) with a soft
    tint under the cursor. `widths_for` are other titles it may show (Copied), so it is as wide
    as the widest and never pushes its neighbours when the title flips; the content sits at the
    left, after the padding, so the symbol never moves either."""

    def __init__(self, title: str, symbol: str, parent: QWidget, *, look: str = "quiet",
                 clicked: Callable[[], None] | None = None, widths_for: tuple[str, ...] = ()):
        super().__init__(parent)
        self.look = look
        self.symbol = symbol
        self.rest = (title, symbol)
        self.hovered = False
        self.setText(title)
        self.setFont(theme.ui_font(L.ACTION_SIZE))
        self.setAccessibleName(title)
        self.setFocusPolicy(button_focus())
        self.setCursor(Qt.CursorShape.PointingHandCursor if look == "quiet" else Qt.CursorShape.ArrowCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        if clicked is not None:
            self.clicked.connect(lambda _checked=False: clicked())
        pad = self.pad()
        widest = max(theme.text_width(t, self.font()) for t in (title, *widths_for))
        self.setFixedSize(math.ceil(pad + L.ACTION_ICON + L.ACTION_ICON_GAP + widest + pad), round(L.ACTION_H))

    def pad(self) -> float:
        return L.ACTION_QUIET_PAD if self.look == "quiet" else L.ACTION_PILL_PAD

    def show_state(self, title: str, symbol: str) -> None:
        self.setText(title)
        self.symbol = symbol
        self.update()

    def retitle(self, text: str) -> None:
        """A passing title (Copied, Could not save) with a check for a copy; back to its own with its symbol."""
        if text == self.rest[0]:
            self.show_state(*self.rest)
        else:
            self.show_state(text, "checkmark" if text == L.COPIED else self.rest[1])

    def enterEvent(self, ev) -> None:
        self.hovered = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.hovered = False
        self.update()
        super().leaveEvent(ev)

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect())
        shape = rounded(r.adjusted(0.5, 0.5, -0.5, -0.5), (r.height() - 1) / 2)
        if self.look == "pill":
            p.fillPath(shape, theme.fill_soft())
            p.setPen(QPen(theme.hairline(), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(shape)
            if self.isDown():
                p.fillPath(shape, theme.content(0.08))
            color = theme.content()
        else:
            if self.hovered or self.isDown():
                p.fillPath(shape, theme.content(0.08 if self.isDown() else 0.05))
            color = theme.content() if self.hovered else theme.content_dim()
        if self.hasFocus():
            ring = r.adjusted(1, 1, -1, -1)
            p.setPen(QPen(theme.content(0.45), 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(rounded(ring, ring.height() / 2))
        x = self.pad()
        draw_icon(p, self.symbol, icon_rect(x + L.ACTION_ICON / 2, r.height() / 2, L.ACTION_ICON), color, "regular")
        x += L.ACTION_ICON + L.ACTION_ICON_GAP
        p.setPen(color)
        theme.draw_text(p, QRectF(x, 0, r.width() - x, r.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                        self.text(), self.font())
        p.end()


class TimeTag(QWidget):
    """The turn's time beside the speaker's rename field (the field covers the one in the text):
    dim, in the time's font, on the name's baseline."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.text = ""
        self.baseline = 0.0
        self.font_ = theme.digits_font(L.TIME_SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_text(self, text: str, baseline: float) -> None:
        self.text, self.baseline = text, baseline
        self.update()

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, 0.0, self.baseline, self.text, self.font_)
        p.end()


class SolidFieldBox(FieldBox):
    """A field box on the window's surface, so it hides what it is laid over (a name)."""

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillPath(rounded(QRectF(self.rect()), L.FIELD_RADIUS), theme.surface())
        p.end()
        super().paintEvent(ev)


class TitleView(QWidget):
    """The meeting's title in the serif, on one line (cut with an ellipsis); a soft tint under
    the cursor says it can be clicked, and a click starts the rename."""

    def __init__(self, parent: QWidget, on_click: Callable[[], None]):
        super().__init__(parent)
        self.text = ""
        self.font_ = theme.serif_font(L.MEETING_TITLE_SIZE)
        self.baseline: float | None = None  # set by the window to the rename field's own
        self.on_click = on_click
        self.hovered = False
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setToolTip(L.RENAME_TIP)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_text(self, text: str) -> None:
        self.text = text
        self.setAccessibleName(text)
        self.update()

    def line_height(self) -> int:
        return math.ceil(QFontMetricsF(self.font_).height())

    def bearing(self) -> float:
        """How far right of its origin the title's first glyph's ink starts."""
        return QFontMetricsF(self.font_).tightBoundingRect(self.text[0]).left() if self.text else 0.0

    def enterEvent(self, ev) -> None:
        self.hovered = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.hovered = False
        self.update()
        super().leaveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            ev.accept()
            self.on_click()
            return
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = L.TITLE_EDIT_PAD
        room = self.width() - 2 * pad
        shown = _elided(self.text, self.font_, room)
        if self.hovered:
            w = min(theme.text_width(shown, self.font_) + 2 * pad, self.width())
            p.fillPath(rounded(QRectF(0, 0, w, self.height()), 6.0), theme.fill_soft())
        fm = QFontMetricsF(self.font_)
        p.setPen(theme.content())
        # The first glyph's ink on the column's edge, pad in, as the date line's and the main action's.
        baseline = self.baseline if self.baseline is not None else (self.height() - fm.height()) / 2 + fm.ascent()
        theme.draw_text_at(p, pad - self.bearing(), baseline, shown, self.font_, room, shown != self.text)
        p.end()


class StateView(QWidget):
    """The shared empty state (library_parts.EmptyBlock) in the meeting's place: no meetings yet
    (then across the whole section, as every section shows it), a meeting being recorded or
    written (with its progress), a meeting that could not be transcribed."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.block = EmptyBlock()
        self.bar = ProgressBar(self)
        self.bar.resize(round(L.STATE_BAR_W), 4)
        self.bar.hide()
        self.reserve = 0.0  # room kept under the lines for a button the window lays there
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    @property
    def title(self) -> str:
        return self.block.title

    @property
    def lines(self) -> list[str]:
        return self.block.lines(self.width())

    def set_state(self, title: str, line: str, fraction: float | None = None, reserve: float = 0.0) -> None:
        self.block.set(title, line)
        self.reserve = reserve
        self.bar.setVisible(fraction is not None)
        if fraction is not None:
            self.bar.set_fraction(fraction, animate=self.isVisible())
        self._lay()
        self.update()

    def texts(self) -> list[str]:
        return self.block.texts()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._lay()

    def _block(self) -> tuple[float, list[str]]:
        h = self.block.height(self.width())
        if self.bar.isVisibleTo(self):
            h += L.STATE_BAR_GAP + self.bar.height()
        return h + self.reserve, self.lines

    def reserved_top(self) -> float:
        """Where the reserved room starts, in the view."""
        block, _ = self._block()
        return self._top(block) + block - self.reserve

    def _top(self, block: float = 0.0) -> float:
        """The message in the middle of the pane's room, the bar and the button hanging under it,
        so the mark and the title sit where every section's empty state puts them."""
        return max(L.TOP, round((self.height() - self.block.height(self.width())) / 2))

    def _lay(self) -> None:
        block, _lines = self._block()
        if self.bar.isVisibleTo(self):
            self.bar.move(round((self.width() - self.bar.width()) / 2),
                          round(self._top(block) + block - self.reserve - self.bar.height()))

    def paintEvent(self, ev) -> None:
        if not self.block.title:
            return
        block, _lines = self._block()
        p = QPainter(self)
        self.block.paint(p, self.width(), self._top(block))
        p.end()


# -- the transcript ----------------------------------------------------------------------------


class Transcript(QTextBrowser):
    """The meeting's turns as one read-only rich-text document: a head block per turn (the name,
    a link, and the time) and a body block (the text), both INDENT in from the column. The dot
    before each name and the rule beside each text are painted over the document, for the
    blocks in view only. `kinds` holds each block's (kind, speaker key) by block number."""

    def __init__(self, owner: MeetingsSection, parent: QWidget):
        super().__init__(parent)
        self.owner = owner
        self.kinds: list[tuple[str, str]] = []
        self.heads: dict[str, int] = {}  # a speaker's first head block, for placing the rename field
        self.meeting_id = ""
        self.left = 0.0
        self.col_w = 400.0
        self.press_pos = QPoint()
        self._doc: QTextDocument | None = None
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
                                     | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        self.viewport().setAutoFillBackground(False)
        self.anchorClicked.connect(self._anchor)
        self.restyle()

    def restyle(self) -> None:
        self.setStyleSheet(
            f"QTextBrowser {{ background: transparent; border: none; color: {css(theme.content())}; }}"
            + selection_style("QTextBrowser")
            + f" QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 2px 2px 0; }}"
            f" QScrollBar::handle:vertical {{ background: {css(theme.content(0.25))}; border-radius: 3px; min-height: 24px; }}"
            f" QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}"
            f" QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}")

    # -- the document --------------------------------------------------------------------------

    def fill(self, meeting: Meeting) -> None:
        """Show `meeting`'s turns, keeping the scroll when it is the same meeting."""
        bar = self.verticalScrollBar()
        keep = bar.value() if meeting.id == self.meeting_id else 0
        doc, kinds, heads = build_document(meeting, self.left, self.col_w)
        self.kinds, self.heads, self.meeting_id = kinds, heads, meeting.id
        self._use(doc)
        width = self.viewport().width()
        _set_margins(doc, self.left, width - self.left - self.col_w)
        doc.setTextWidth(width)  # as the view wraps it, so nothing moves once it is shown
        doc.documentLayout().documentSize()  # laid out now, so the scroll range is the whole meeting
        bar.setValue(keep)

    def clear_meeting(self) -> None:
        self.meeting_id = ""
        self.kinds, self.heads = [], {}
        self._use(QTextDocument())

    def _use(self, doc: QTextDocument) -> None:
        """Show `doc`, owned by this view; the document it replaces goes."""
        old, self._doc = self._doc, doc
        doc.setParent(self)
        self.setDocument(doc)
        if old is not None:
            old.deleteLater()

    def set_column(self, left: float, width: float) -> None:
        """Lay the text out in a column `width` wide, `left` in from the view's edge."""
        if (left, width) == (self.left, self.col_w):
            return
        self.left, self.col_w = left, width
        _set_margins(self.document(), left, self.viewport().width() - left - width)
        self.document().setTextWidth(self.viewport().width())

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        _set_margins(self.document(), self.left, self.viewport().width() - self.left - self.col_w)

    # -- painting ------------------------------------------------------------------------------

    def paintEvent(self, ev) -> None:
        super().paintEvent(ev)
        if not self.kinds:
            return
        doc = self.document()
        dy = self.verticalScrollBar().value()
        top, bottom = dy, dy + self.viewport().height()
        at = doc.documentLayout().hitTest(QPointF(self.left + L.INDENT + 1, top), Qt.HitTestAccuracy.FuzzyHit)
        block = doc.findBlock(max(0, at))
        if block.previous().isValid():
            block = block.previous()
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.translate(0, -dy)
        x = self.left + L.RULE_X
        while block.isValid():
            layout = block.layout()
            rect = layout.boundingRect().translated(layout.position())
            if rect.top() > bottom:
                break
            n = block.blockNumber()
            if n < len(self.kinds) and rect.bottom() >= top:
                kind, key = self.kinds[n]
                if kind == "head" and layout.lineCount():
                    line = layout.lineAt(0)
                    # On the name's x-height, where the eye reads the line's middle.
                    fm = QFontMetricsF(theme.ui_font(L.NAME_SIZE, "semibold"))
                    cy = layout.position().y() + line.y() + line.ascent() - fm.xHeight() / 2
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(speaker_qcolor(key))
                    p.drawEllipse(QPointF(x, cy), L.DOT_R, L.DOT_R)
                elif kind == "body":
                    p.setPen(QPen(speaker_qcolor(key, L.RULE_ALPHA), L.RULE_W, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    p.drawLine(QPointF(x, rect.top() + 3), QPointF(x, rect.bottom() - 3))
            block = block.next()
        p.end()

    # -- names ---------------------------------------------------------------------------------

    def mousePressEvent(self, ev) -> None:
        self.press_pos = ev.position().toPoint()
        super().mousePressEvent(ev)

    def _anchor(self, url) -> None:
        href = url.toString()
        if not href.startswith("speaker:"):
            return
        block = self.cursorForPosition(self.press_pos).block()
        self.owner.edit_speaker(href.removeprefix("speaker:"), block.blockNumber())

    def head_line(self, block_number: int) -> tuple[float, float, float, float, str] | None:
        """Head block `block_number`'s first line in viewport coordinates: (the name's x, the
        line's top, its baseline, the name and time's width, the time)."""
        block = self.document().findBlockByNumber(block_number)
        if not block.isValid() or not block.layout().lineCount():
            return None
        line = block.layout().lineAt(0)
        r = self.cursorRect(QTextCursor(block))  # in the viewport, where the line's first glyph is drawn
        top = block.layout().position().y() + line.y() - self.verticalScrollBar().value()
        time = block.text().rpartition(" ")[2]  # a name may have spaces, the time has none
        return float(r.x()), top, top + line.ascent(), line.naturalTextWidth(), time

    def keyPressEvent(self, ev) -> None:
        if ev.matches(QKeySequence.StandardKey.Copy) and not self.textCursor().hasSelection():
            ev.accept()
            self.owner.copy_transcript()
            return
        if ev.key() == Qt.Key.Key_Escape:
            ev.ignore()  # the window closes
            return
        super().keyPressEvent(ev)


def _set_margins(doc: QTextDocument, left: float, right: float) -> None:
    root = doc.rootFrame()
    fmt = root.frameFormat()
    if (fmt.leftMargin(), fmt.rightMargin()) == (left, max(0.0, right)):
        return
    fmt.setLeftMargin(left)
    fmt.setRightMargin(max(0.0, right))
    root.setFrameFormat(fmt)


def build_document(meeting: Meeting, left: float = 0.0, width: float = 600.0) -> tuple[QTextDocument, list, dict]:
    """The transcript of `meeting` as a document, its blocks' kinds, and each speaker's first
    head block. A speaker who goes on after their own turn gets no new name, a smaller gap."""
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    body_font = theme.ui_font(L.BODY_SIZE)
    doc.setDefaultFont(body_font)
    root = doc.rootFrame()
    fmt: QTextFrameFormat = root.frameFormat()
    fmt.setTopMargin(L.TRANSCRIPT_TOP)
    fmt.setBottomMargin(L.TRANSCRIPT_BOTTOM)
    fmt.setLeftMargin(left)
    root.setFrameFormat(fmt)
    doc.setTextWidth(left + width)

    name_fmt = QTextCharFormat()
    name_fmt.setFont(theme.ui_font(L.NAME_SIZE, "semibold"))
    name_fmt.setForeground(QBrush(theme.content()))
    name_fmt.setAnchor(True)
    name_fmt.setFontUnderline(False)
    gap_fmt = QTextCharFormat()
    gap_fmt.setFont(theme.digits_font(L.TIME_SIZE))
    time_fmt = QTextCharFormat(gap_fmt)
    time_fmt.setForeground(QBrush(theme.content_dim()))
    body_fmt = QTextCharFormat()
    body_fmt.setFont(body_font)
    body_fmt.setForeground(QBrush(theme.content()))

    def block_format(top: float, line_h: float | None = None) -> QTextBlockFormat:
        b = QTextBlockFormat()
        b.setLeftMargin(L.INDENT)
        b.setTopMargin(top)
        if line_h:
            b.setLineHeight(line_h, QTextBlockFormat.LineHeightTypes.MinimumHeight.value)
        return b

    head_first, head_next = block_format(0.0), block_format(L.TURN_GAP)
    body_new, body_more = block_format(L.NAME_TO_BODY, L.BODY_LINE_H), block_format(L.SAME_SPEAKER_GAP, L.BODY_LINE_H)
    # The gap between the name and its time: a space in the time's font, widened to NAME_TO_TIME.
    space = QFontMetricsF(gap_fmt.font()).horizontalAdvance(" ")
    gap_fmt.setFontLetterSpacingType(QFont.SpacingType.AbsoluteSpacing)
    gap_fmt.setFontLetterSpacing(max(0.0, L.NAME_TO_TIME - space))

    kinds: list[tuple[str, str]] = []
    heads: dict[str, int] = {}
    cursor = QTextCursor(doc)
    previous = None
    for i, turn in enumerate(meeting.turns):
        key = turn["speaker"]
        if key != previous:
            if i == 0:
                cursor.setBlockFormat(head_first)
            else:
                cursor.insertBlock(head_next)
            heads.setdefault(key, len(kinds))
            kinds.append(("head", key))
            name_fmt.setAnchorHref(f"speaker:{key}")
            name_fmt.setToolTip(L.SPEAKER_TIP)
            cursor.insertText(meeting.name(key), name_fmt)
            cursor.insertText(" ", gap_fmt)
            cursor.insertText(clock(turn["start"]), time_fmt)
            cursor.insertBlock(body_new, body_fmt)
        else:
            cursor.insertBlock(body_more, body_fmt)
        kinds.append(("body", key))
        cursor.insertText(" ".join(turn["text"].split()), body_fmt)
        previous = key
    return doc, kinds, heads


def _signature(meeting: Meeting | None) -> tuple:
    """What, when it changes, means the meeting's pane must be drawn again."""
    if meeting is None:
        return ()
    return (meeting.id, meeting.title, meeting.status, round(meeting.seconds), meeting.error,
            tuple(sorted(meeting.speakers.items())), len(meeting.turns), meeting.turns[-1]["end"] if meeting.turns else 0)


# -- the window --------------------------------------------------------------------------------


class MeetingsSection(Section):
    """`store` is the meetings store (store_mod.shared() in the app). `on_open_folder(id)`,
    when given, adds "Show in folder" to the "…" menu. `progress(id)`, when given, says how far
    the transcript of a meeting being written is (0..1, or None when unknown); it is read on
    every poll. `now` is the clock for "Today" and "Yesterday" (for tests and previews).
    `on_start`, when given, puts a Start Meeting button under the empty section's message."""

    name = "meetings"

    def __init__(self, parent: QWidget | None = None, store: MeetingStore | None = None,
                 on_open_folder: Callable[[str], None] | None = None, *,
                 progress: Callable[[str], float | None] | None = None, now: Callable[[], datetime] | None = None,
                 on_start: Callable[[], object] | None = None):
        super().__init__(parent)
        self.on_start = on_start
        self.store = store
        self.on_open_folder = on_open_folder
        self.progress = progress
        self.now: Callable[[], datetime] = now or (lambda: datetime.now().astimezone())
        self._stamp = None
        self._selected: str | None = None
        self._meeting: Meeting | None = None
        self._shown_sig: tuple = ()
        self._dirty = False                  # the meeting changed while a name was being typed
        self._editing_title = False
        self._editing_speaker: tuple[str, int] | None = None  # (speaker key, head block number)
        self._renaming: str | None = None    # the meeting whose row in the list is being renamed
        self._list: list[Meeting] = []
        self._any = False                    # are there meetings at all (whatever the search)
        self._menu: QMenu | None = None
        self.items: list[Item] = []
        self._clicks = ClickLog()

    def _store(self) -> MeetingStore:
        return self.store or store_mod.shared()

    # -- the window's calls ---------------------------------------------------------------

    def reveal(self, meeting_id: str) -> bool:
        """Show one meeting (the toast's Open): the search is cleared if it would hide it.
        Returns whether the search was cleared, so the window's field follows."""
        cleared = False
        if self.query and all(m.id != meeting_id for m in self._list):
            self.set_query("")
            cleared = True
        self.select(meeting_id)
        return cleared

    def active_meeting(self) -> str | None:
        """The meeting being recorded or written, newest first, if there is one in the list."""
        return next((m.id for m in self._store().meetings() if m.status in (RECORDING, PROCESSING)), None)

    def closing(self) -> None:
        self._end_edits(save=True)

    def leaving(self) -> None:
        self._end_edits(save=True)  # a name being typed is kept, as clicking elsewhere keeps it

    def footer_text(self) -> str:
        return LB.kept_text(self.name, host.DEVICE)

    def tick(self) -> None:
        self._refresh()
        self._update_progress()

    # -- building --------------------------------------------------------------------------

    def _build(self) -> None:
        # The list pane.
        self.list_scroll = QScrollArea(self)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list_scroll.setWidgetResizable(False)
        self.list_scroll.viewport().setAutoFillBackground(False)
        self.doc = RuledCanvas(L.ROW_GAP)
        self.list_scroll.setWidget(self.doc)
        self.doc.setAutoFillBackground(False)
        self.divider = Hairline(self)

        # The meeting pane.
        self.title_view = TitleView(self, self.edit_title)
        self.title_box = FieldBox(self)
        self.title_field = InlineField(self.title_box, self.save_title, self.cancel_title,
                                       font=theme.serif_font(L.MEETING_TITLE_SIZE))
        self.title_box.hide()
        self.meta = Label("", self, size=L.META_SIZE, color=theme.content_dim)
        # The main action in a pill, Export quiet beside it, so the row reads in order of use.
        self.copy_button = ActionButton(L.COPY, "doc.on.doc", self, look="pill", clicked=self.copy_transcript,
                                        widths_for=(L.COPIED,))
        self.export_button = ActionButton(L.EXPORT, "square.and.arrow.up", self, clicked=self.export,
                                          widths_for=(L.NOT_SAVED,))
        self.more_button = RowIcon("ellipsis", L.MORE_ICON, L.MORE, lambda: self.more_menu(self.more_button), self)
        self.rule = Hairline(self)
        self.transcript = Transcript(self, self)
        self.state = StateView(self)
        self.speaker_box = SolidFieldBox(self.transcript.viewport())
        self.speaker_field = InlineField(self.speaker_box, self.save_speaker, self.cancel_speaker,
                                         font=theme.ui_font(L.NAME_SIZE, "semibold"))
        self.speaker_field.textChanged.connect(lambda _t: self._place_speaker_field())
        self.speaker_time = TimeTag(self.transcript.viewport())
        self.speaker_time.hide()
        self.speaker_box.hide()
        self.start_button = PillButton(L.START, self, primary=True, clicked=self._start_meeting, focusable=True)
        self.start_button.hide()
        self.transcript.verticalScrollBar().valueChanged.connect(lambda _v: self._place_speaker_field())
        self.restyle()

    def restyle(self) -> None:
        if not self.built:
            return
        for field in (self.title_field, self.speaker_field):
            field.restyle()
        for row in self.rows():
            if row.edit_field is not None:
                row.edit_field.restyle()
        self.list_scroll.verticalScrollBar().setStyleSheet(scroll_bar_style())
        self.transcript.restyle()
        if self._meeting is not None and self._meeting.status == DONE and self._meeting.turns:
            self.transcript.fill(self._meeting)  # the document holds its colours
            self._highlight()

    def paintEvent(self, ev) -> None:
        if not (self.built and self._any):
            return  # no list: the window's surface, and the empty state across it
        p = QPainter(self)
        p.fillRect(QRectF(0, 0, L.LIST_W, self.height()), theme.content(L.SIDEBAR_ALPHA))
        p.end()

    # -- state -----------------------------------------------------------------------------

    def _refresh(self, force: bool = False) -> None:
        """Redraw when the store changed (or always, with force), keeping the list's scroll, the
        chosen meeting and the transcript's scroll."""
        if not self.built:
            return
        stamp = self._store().stamp()
        if not force and stamp == self._stamp:
            return
        if not force and self._renaming is not None:
            return  # drawn once the name is saved or cancelled, so the field is not swept away
        self._stamp = stamp
        self._rebuild_list()
        self._show_selected(force=force)

    def _rebuild_list(self) -> None:
        store = self._store()
        self._list = store.search(self.query)
        self._any = bool(self._list) or bool(self.query.strip() and store.meetings())
        ids = [m.id for m in self._list]
        if self._selected not in ids:
            self._selected = ids[0] if ids else None
        if self._renaming not in ids:
            self._renaming = None
        bar = self.list_scroll.verticalScrollBar()
        keep = bar.value()
        for item in self.items:
            item.hide()
            item.deleteLater()  # never at once: the click that asked for this may still be running in it
        self.items = self._list_items()
        self._clicks.rebuilt(len(self._list))
        for item in self.items:
            item.show()
        self._layout()
        bar.setValue(keep)
        self._sync_hover()
        if self.isVisible():
            forget_mouse_buttons(self)  # a lost release never outlives the list (only when no button is down)

    def _list_items(self) -> list[Item]:
        if not self._list:  # with no meetings at all there is no list, only the empty state
            return [ListNote(self.doc, LB.NO_MATCH[self.name])] if self._any else []
        today = self.now().date()
        items: list[Item] = []
        last_day = None
        for meeting in self._list:
            day = meeting.when().date()
            if day != last_day:
                items.append(DayHeader(self.doc, L.day_label(day, today), first=last_day is None, inset=L.ROW_PAD_X,
                                       gap=L.ROW_GAP))
                last_day = day
            items.append(MeetingRow(self.doc, self, meeting, meeting.id == self._selected))
        return items

    def _sync_hover(self) -> None:
        if not self.isVisible():
            return
        pos = self.doc.mapFromGlobal(QCursor.pos())
        for item in self.items:
            if isinstance(item, MeetingRow):
                item.set_hover(item.geometry().contains(pos))

    def rows(self) -> list[MeetingRow]:
        return [i for i in self.items if isinstance(i, MeetingRow)]

    def _row_at(self, at: QPoint) -> MeetingRow | None:
        """The row under the global point `at`, if any."""
        pos = self.doc.mapFromGlobal(at)
        return next((r for r in self.rows() if r.geometry().contains(pos)), None)

    def stale_press(self, row: MeetingRow, at: QPoint, held) -> None:
        """A left press on the list that Qt routed as if another button were still down: the
        release of an earlier press was lost (a native menu's loop took it), so Qt gave this
        press to the row pressed before, or will drop its release, and no click would choose.
        Says why in the log, tells the window no button is held, and chooses the row under the
        pointer now."""
        target = self._row_at(at)
        if held != Qt.MouseButton.NoButton:
            why = f"Qt still counted {_button_names(held)} as held"
        else:
            why = f"Qt sent it to row {row.meeting_id}, which the pointer is not on"
        reset = forget_mouse_buttons(self, force=True)
        log.info("meetings: a click on the list would have been ignored (%s); %s, %s", why,
                 "the window's mouse buttons were reset" if reset else "nothing to reset here",
                 f"chose the row under the pointer, {target.meeting_id}" if target is not None else "no row under the pointer")
        if target is not None:
            self.select(target.meeting_id, focus_list=True)

    def selected_id(self) -> str | None:
        return self._selected

    def _show_selected(self, force: bool = False) -> None:
        """Draw the chosen meeting's pane, when it changed."""
        meeting = self._store().get(self._selected) if self._selected else None
        sig = _signature(meeting)
        if not force and sig == self._shown_sig:
            return
        if self._editing_speaker is not None and meeting is not None and self._meeting is not None \
                and meeting.id == self._meeting.id:
            self._dirty = True  # drawn again once the name is saved or cancelled
            return
        if self._meeting is None or meeting is None or meeting.id != self._meeting.id:
            self._end_edits(save=True)
        self._meeting = meeting
        self._shown_sig = sig
        self._dirty = False
        self._fill_pane()

    def _fill_pane(self) -> None:
        m = self._meeting
        has = m is not None
        done = has and m.status == DONE
        for view in (self.title_view, self.meta, self.rule):
            view.setVisible(has)
        for view in (self.copy_button, self.export_button):
            view.setVisible(done and bool(m.turns))
        self.more_button.setVisible(has and m.status in (DONE, FAILED))
        self.transcript.setVisible(done and bool(m.turns))
        self.state.setVisible(not (done and m.turns) and (has or not self._any))
        starts = not has and not self._any and self.on_start is not None
        self.start_button.setVisible(starts)
        if not has:
            self.transcript.clear_meeting()
            if not self._any:
                self.state.set_state(L.EMPTY_TITLE, L.EMPTY_LINE if starts else L.EMPTY_MENU_LINE,
                                     reserve=L.STATE_BUTTON_GAP + self.start_button.height() if starts else 0.0)
            self._layout()
            return
        self.title_view.set_text(m.title)
        if not self._editing_title:
            self.title_field.setText(m.title)
        self.meta.set_text(L.meta_line(m.when(), time_label(m.when()), m.status, length(m.seconds),
                                       len(m.speakers) if m.turns else 0))
        if done and m.turns:
            self.transcript.fill(m)
            self._highlight()
        else:
            self.transcript.clear_meeting()
            if m.status == RECORDING:
                self.state.set_state(L.RECORDING, L.RECORDING_LINE)
            elif m.status == PROCESSING:
                fraction = self._progress(m.id)
                self.state.set_state(L.writing_line(fraction), L.WRITING_LINE, fraction if fraction is not None else 0.0)
            elif m.status == FAILED:
                self.state.set_state(L.FAILED, m.error or L.FAILED_LINE)
            else:
                self.state.set_state(L.NOBODY_LINE, "")
        self._layout()

    def _progress(self, meeting_id: str) -> float | None:
        if self.progress is None:
            return None
        try:
            fraction = self.progress(meeting_id)
        except Exception:
            log.exception("could not read a meeting's progress")
            return None
        return None if fraction is None else max(0.0, min(1.0, float(fraction)))

    def _update_progress(self) -> None:
        m = self._meeting
        if m is None or m.status != PROCESSING or self.state.isHidden():
            return
        fraction = self._progress(m.id)
        self.state.set_state(L.writing_line(fraction), L.WRITING_LINE, fraction if fraction is not None else 0.0)

    def _highlight(self) -> None:
        """Mark where the search is found in the transcript, softly, and show the first place."""
        q = " ".join(self.query.split())
        if not q or self._meeting is None:
            self.transcript.setExtraSelections([])
            return
        doc = self.transcript.document()
        fmt = QTextCharFormat()
        fmt.setBackground(theme.rgba(L.HIT_RGB, L.HIT_ALPHA))
        found = []
        cursor = doc.find(q, 0)
        while not cursor.isNull() and len(found) < L.HITS_KEPT:
            sel = QTextEdit.ExtraSelection()
            sel.cursor, sel.format = cursor, fmt
            found.append(sel)
            cursor = doc.find(q, cursor)
        self.transcript.setExtraSelections(found)
        if found:
            rect = self.transcript.document().documentLayout().blockBoundingRect(found[0].cursor.block())
            bar = self.transcript.verticalScrollBar()
            if not (bar.value() <= rect.top() <= bar.value() + self.transcript.viewport().height() - rect.height()):
                bar.setValue(round(max(0.0, rect.top() - L.TRANSCRIPT_TOP - 40)))

    # -- layout ----------------------------------------------------------------------------

    def _layout(self) -> None:
        if not self.built:
            return
        w, h = float(self.width()), float(self.height())
        # The list, from the top of the section to its foot. With no meetings at all there is no
        # list: the pane, and the empty state in it, take the whole section.
        lw = L.LIST_W if self._any else 0.0
        for view in (self.list_scroll, self.divider):
            view.setVisible(self._any)
        self.list_scroll.setGeometry(0, 0, round(L.LIST_W), round(h))
        self.divider.setGeometry(round(L.LIST_W), 0, 1, round(h))
        self._layout_list()
        self.update()  # the list's tint comes and goes with it

        # The meeting pane.
        px, pw = (lw + 1, w - lw - 1) if self._any else (0.0, w)
        cx, cw = L.column(pw)
        cx += px
        y = L.TOP
        th = self.title_view.line_height() + 4
        # The "…" at the window's right edge, as Notes puts its toolbar's: its symbol PANE_PAD in
        # from the edge, mirroring the header's PANE_PAD on the pane's left, at every width; on
        # the title's line. The title stops (and is cut) before it.
        more_x = w - L.PANE_PAD - (L.MORE_BTN + L.MORE_ICON) / 2
        self.more_button.move(round(more_x), round(y - 2 + (th - L.MORE_BTN) / 2))
        title_w = (round(more_x) - L.ACTION_GAP if self.more_button.isVisibleTo(self) else w - L.PANE_PAD) - cx
        self.title_view.setGeometry(round(cx - L.TITLE_EDIT_PAD), round(y - 2), round(title_w + L.TITLE_EDIT_PAD), th)
        self.title_box.setGeometry(self.title_view.geometry())
        ffh = self.title_field.sizeHint().height()
        # The field's text where the title's was: the same first glyph, on whole points (a field
        # sits on whole points), and the line edit's own 2 pt text margin taken back.
        fy = round((th - ffh) / 2)
        self.title_field.setGeometry(round(L.TITLE_EDIT_PAD - 2 - self.title_view.bearing()), fy, round(title_w - 2), ffh)
        # The title's baseline where the field puts its text (QLineEdit: a 1 pt margin, then the
        # line centred on whole points), so nothing moves when the rename opens.
        fm = QFontMetrics(self.title_field.font())
        self.title_view.baseline = fy + 1 + (ffh - 2 - fm.height() + 1) // 2 + QFontMetricsF(self.title_field.font()).ascent()
        y += th - 2 + L.TITLE_TO_META
        _, mh = self.meta.fit()
        place(self.meta, cx - ink_left(self.meta.font(), self.meta.value()), y)  # its ink on the column's edge
        y += mh + L.META_TO_ACTIONS
        x = cx  # the main action's outline on the column's edge
        for b in (self.copy_button, self.export_button):
            b.move(round(x), round(y))
            x += b.width() + (L.ACTION_GAP if b.look != "quiet" else 0.0)
        if self.copy_button.isHidden():
            y = self.meta.y() + mh + L.ACTIONS_TO_RULE  # no actions: the rule comes up under the line
        else:
            y += L.ACTION_H + L.ACTIONS_TO_RULE
        if self._meeting is None:
            y = 0.0
        self.rule.setGeometry(round(px), round(y), round(pw), 1)
        body_y = y + 1 if self._meeting is not None else 0.0
        self.transcript.setGeometry(round(px), round(body_y), round(pw), round(max(0.0, h - body_y)))
        self.transcript.set_column(cx - px, cw)
        self.state.setGeometry(round(px), round(body_y), round(pw), round(max(0.0, h - body_y)))
        if not self.start_button.isHidden():
            self.state._lay()
            self.start_button.move(round(px + (pw - self.start_button.width()) / 2),
                                   round(body_y + self.state.reserved_top() + L.STATE_BUTTON_GAP))
        self._place_speaker_field()

    def _layout_list(self) -> None:
        width = float(self.list_scroll.width())
        visible = float(self.list_scroll.height())
        row_w = width - 2 * L.ROW_X
        y = 0.0
        for item in self.items:
            ih = item.layout_for(row_w, visible)
            item.move(round(L.ROW_X), round(y))
            y += ih + (L.ROW_GAP if item.kind == "meeting" else 0.0)
        y += L.LIST_BOTTOM
        self.doc.resize(round(width), round(max(y, visible)))
        self._update_rules()

    def _update_rules(self) -> None:
        """A hairline between two rows of a day, from the text's left edge to the row's right
        inset, as Notes divides its notes; none beside the chosen row or the one under the
        cursor, whose fill marks them already (library_parts.RuledCanvas, as every list)."""
        if not self.built:
            return
        self.doc.items = self.items
        self.doc.refresh()

    # -- choosing ----------------------------------------------------------------------------

    def select(self, meeting_id: str, focus_list: bool = False) -> None:
        """Show the meeting `meeting_id` (when it is in the list)."""
        if all(m.id != meeting_id for m in self._list):
            return
        if focus_list:
            self.setFocus(Qt.FocusReason.MouseFocusReason)  # the arrows move in the list from here
        if meeting_id == self._selected and self._meeting is not None and self._meeting.id == meeting_id:
            return
        t0 = time.perf_counter()
        self._end_edits(save=True)
        self._selected = meeting_id
        for row in self.rows():
            if row.selected != (row.meeting_id == meeting_id):
                row.selected = row.meeting_id == meeting_id
                row.update()
        self._update_rules()
        row = next((r for r in self.rows() if r.meeting_id == meeting_id), None)
        if row is not None:
            self.list_scroll.ensureWidgetVisible(row, 0, round(LB.DAY_ABOVE + 16))
        self._show_selected(force=True)
        log.info("meetings: chose %s in %.1f ms", meeting_id, (time.perf_counter() - t0) * 1000)

    def move_selection(self, step: int) -> None:
        ids = [m.id for m in self._list]
        if not ids:
            return
        at = ids.index(self._selected) if self._selected in ids else -1
        self.select(ids[max(0, min(len(ids) - 1, at + step))])

    def set_query(self, text: str) -> None:
        """The window's search, over titles, speakers and transcripts."""
        if text == self.query:
            return
        self.query = text
        if not self.built:
            return
        self._rebuild_list()
        self.list_scroll.verticalScrollBar().setValue(0)
        self._show_selected(force=True)

    def list_focused(self) -> bool:
        """Do keys go to the list? The section itself holds the focus when a row was clicked (or
        nothing in the window does); a text field, the transcript or a button never counts."""
        return self.window().focusWidget() in (None, self, self.window())

    def keyPressEvent(self, ev) -> None:
        editing = self._editing_title or self._editing_speaker is not None or self._renaming is not None
        if ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and not editing:
            ev.accept()
            self.move_selection(-1 if ev.key() == Qt.Key.Key_Up else 1)
            return
        if not editing and self.list_focused() and self._selected is not None:
            mods = ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            # Delete, Backspace, and Command-Backspace on the Mac (Qt's ControlModifier there).
            if ev.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and mods in (
                    Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier):
                ev.accept()
                self.delete_from_list(self._selected)
                return
            if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and mods == Qt.KeyboardModifier.NoModifier:
                ev.accept()
                self.rename_in_list(self._selected)
                return
        if ev.matches(QKeySequence.StandardKey.Copy) and not editing:
            ev.accept()
            self.copy_transcript()
            return
        super().keyPressEvent(ev)

    # -- renaming ----------------------------------------------------------------------------

    def edit_title(self) -> None:
        if self._meeting is None:
            return
        self._end_edits(save=True)
        self._editing_title = True
        self.title_field.setText(self._meeting.title)
        self.title_view.hide()
        self.title_box.show()
        self.title_box.raise_()
        self.title_field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.title_field.selectAll()

    def save_title(self) -> None:
        if not self._editing_title:
            return
        self._editing_title = False
        text = self.title_field.text()
        if self._meeting is not None and " ".join(text.split()):
            self._store().rename(self._meeting.id, text)
        self._close_title()
        self._refresh(force=True)

    def cancel_title(self) -> None:
        if not self._editing_title:
            return
        self._editing_title = False
        self._close_title()

    def _close_title(self) -> None:
        self.title_box.hide()
        self.title_view.setVisible(self._meeting is not None)
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def edit_speaker(self, key: str, block_number: int | None = None) -> None:
        """Open the field over a speaker's name (the clicked one, else the speaker's first)."""
        m = self._meeting
        if m is None or (key not in m.speakers and all(t["speaker"] != key for t in m.turns)):
            return
        self._end_edits(save=True)
        if block_number is None or block_number >= len(self.transcript.kinds) \
                or self.transcript.kinds[block_number] != ("head", key):
            block_number = self.transcript.heads.get(key, 0)
        self._editing_speaker = (key, block_number)
        self.speaker_field.setText(m.name(key))
        self._place_speaker_field()
        self.speaker_box.show()
        self.speaker_field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.speaker_field.selectAll()

    def _place_speaker_field(self) -> None:
        if self._editing_speaker is None:
            return
        head = self.transcript.head_line(self._editing_speaker[1])
        if head is None:
            return
        x, top, baseline, head_w, time = head
        pad = L.SPEAKER_FIELD_PAD
        font = self.speaker_field.font()
        typed = theme.text_width(self.speaker_field.text(), font)
        # As wide as the name and room to type, never narrower than the name and its time it covers.
        w = min(L.SPEAKER_FIELD_MAX, max(L.SPEAKER_FIELD_MIN, pad + typed + L.SPEAKER_FIELD_ROOM, pad + head_w + pad))
        fh = L.SPEAKER_FIELD_H
        fm = QFontMetricsF(font)
        box_y = round(baseline - fm.ascent() - (fh - fm.height()) / 2)  # the text's line centred in the box
        self.speaker_box.setGeometry(round(x - pad), box_y, round(w), round(fh))
        h = self.speaker_field.sizeHint().height()
        # The field's text on the name's own x and baseline: QLineEdit draws its text 2 pt in and
        # its line centred in its height.
        field_y = baseline - box_y - ((h - fm.height()) / 2 + fm.ascent())
        self.speaker_field.setGeometry(round(x - 2) - round(x - pad), round(field_y), round(w - pad - 6), h)
        # The time stays beside the field, on the name's baseline.
        self.speaker_time.set_text(time, baseline - top)
        tw = math.ceil(theme.text_width(time, self.speaker_time.font_)) + 2
        self.speaker_time.setGeometry(round(x - pad + w + L.NAME_TO_TIME), round(top), tw, round(fh + 8))
        self.speaker_time.setVisible(bool(time))

    def save_speaker(self) -> None:
        if self._editing_speaker is None:
            return
        key, _block = self._editing_speaker
        self._editing_speaker = None
        self.speaker_box.hide()
        self.speaker_time.hide()
        if self._meeting is not None:
            self._store().rename_speaker(self._meeting.id, key, self.speaker_field.text())
        self.transcript.setFocus(Qt.FocusReason.OtherFocusReason)
        self._refresh(force=True)

    def cancel_speaker(self) -> None:
        if self._editing_speaker is None:
            return
        self._editing_speaker = None
        self.speaker_box.hide()
        self.speaker_time.hide()
        self.transcript.setFocus(Qt.FocusReason.OtherFocusReason)
        if self._dirty:
            self._show_selected(force=True)

    def rename_in_list(self, meeting_id: str) -> None:
        """Open a field over the meeting's title in the list (Return, or Rename in its menu)."""
        if all(m.id != meeting_id for m in self._list):
            return
        self.select(meeting_id)
        self._end_edits(save=True)
        self._renaming = meeting_id
        self._rebuild_list()
        row = self._row(meeting_id)
        if row is not None and row.edit_field is not None:
            row.edit_box.set_focused(True)
            row.edit_field.setFocus(Qt.FocusReason.OtherFocusReason)
            row.edit_field.selectAll()

    def _row(self, meeting_id: str | None) -> MeetingRow | None:
        return next((r for r in self.rows() if r.meeting_id == meeting_id), None)

    def save_row_title(self) -> None:
        if self._renaming is None:
            return
        meeting_id, self._renaming = self._renaming, None
        row = self._row(meeting_id)
        text = row.edit_field.text() if row is not None and row.edit_field is not None else ""
        if " ".join(text.split()):
            self._store().rename(meeting_id, text)
        self.setFocus(Qt.FocusReason.OtherFocusReason)  # back on the list
        self._refresh(force=True)

    def cancel_row_title(self) -> None:
        if self._renaming is None:
            return
        self._renaming = None
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._refresh(force=True)

    def _end_edits(self, save: bool) -> None:
        if self._renaming is not None:
            self.save_row_title() if save else self.cancel_row_title()
        if self._editing_title:
            self.save_title() if save else self.cancel_title()
        if self._editing_speaker is not None:
            self.save_speaker() if save else self.cancel_speaker()

    # -- actions -----------------------------------------------------------------------------

    def _start_meeting(self) -> None:
        if self.on_start is not None:
            self.on_start()

    def _flash(self, button: ActionButton, text: str, back: str, seconds: float = L.COPIED_FOR) -> None:
        button.retitle(text)
        later(seconds, lambda: button.retitle(back), button)

    def copy_transcript(self) -> None:
        m = self._meeting
        if m is None or m.status != DONE or not m.turns:
            return
        copy_to_clipboard(self._store().export_text(m.id))
        self._flash(self.copy_button, L.COPIED, L.COPY)

    def export(self) -> None:
        """Save the transcript where the user says: Markdown for a .md name, plain text otherwise."""
        m = self._meeting
        if m is None or m.status != DONE or not m.turns:
            return
        path, chosen = ask_save_path(self, str(_documents() / L.file_name(m.title)))
        if not path:
            return
        kind, path = L.export_kind(path, chosen)
        store = self._store()
        text = store.export_markdown(m.id) if kind == "markdown" else store.export_text(m.id)
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as e:
            log.warning("a transcript could not be exported (%s)", type(e).__name__)
            self._flash(self.export_button, L.NOT_SAVED, L.EXPORT, L.NOT_SAVED_FOR)
            return
        log.info("meetings: a transcript was exported (%s)", kind)

    def _menu_rows(self, meeting: Meeting, rename: Callable[[str], None]) -> list:
        """The meeting's menu, one menu for the list's right-click and the "…" button: (title,
        symbol, what picking it does with the meeting's id, enabled) rows in groups, None
        between groups, as Notes' note menu. `rename` renames where the menu was opened (the
        row, or the title in the header). What cannot be done to the meeting now (copy a
        transcript not written yet, delete a meeting being recorded or written) is disabled."""
        has_text = meeting.status == DONE and bool(meeting.turns)
        rows: list = [(L.MENU_RENAME, "pencil", rename, True), None,
                      (L.MENU_COPY, "doc.on.doc", self._copy_from_list, has_text),
                      (L.MENU_EXPORT, "square.and.arrow.up", self._export_from_list, has_text)]
        if self.on_open_folder is not None:
            rows += [None, (L.OPEN_FOLDER, "folder", self.on_open_folder, deletable(meeting))]
        rows += [None, (L.DELETE, "trash", self.delete_from_list, deletable(meeting))]
        return rows

    def _more_rows(self) -> list:
        return self._menu_rows(self._meeting, lambda _id: self.edit_title()) if self._meeting is not None else []

    def _row_menu_rows(self, meeting: Meeting) -> list:
        return self._menu_rows(meeting, self.rename_in_list)

    def more_menu(self, button: QWidget) -> None:
        if self._meeting is None:
            return
        corner = button.mapToGlobal(QPoint(0, button.height() + 4))
        self._pop_up(self._more_rows(), self._meeting.id, corner)

    def row_menu(self, meeting_id: str, at: QPoint) -> None:
        """Choose the meeting and open its menu with its corner at the global point `at`."""
        meeting = self._store().get(meeting_id)
        if meeting is None or all(m.id != meeting_id for m in self._list):
            return
        self.select(meeting_id, focus_list=True)
        self._pop_up(self._row_menu_rows(meeting), meeting_id, at)

    def _pop_up(self, rows: list, meeting_id: str, at: QPoint) -> None:
        """The system's own menu where there is one (with each row's symbol), else ours."""
        self._menu = pop_up(self, rows, meeting_id, at)

    def _more_menu(self) -> QMenu:
        return qt_menu(self, self._more_rows(), self._meeting.id if self._meeting is not None else "")

    def _row_menu(self, meeting: Meeting) -> QMenu:
        return qt_menu(self, self._row_menu_rows(meeting), meeting.id)

    def _copy_from_list(self, meeting_id: str) -> None:
        self.select(meeting_id)
        self.copy_transcript()

    def _export_from_list(self, meeting_id: str) -> None:
        self.select(meeting_id)
        self.export()

    def delete_from_list(self, meeting_id: str) -> None:
        """Choose the meeting, so the sheet's "this meeting" is the one shown, and ask to delete it."""
        if all(m.id != meeting_id for m in self._list):
            return
        self.select(meeting_id, focus_list=True)
        self.delete_meeting()

    def open_folder(self) -> None:
        if self._meeting is not None and self.on_open_folder is not None:
            self.on_open_folder(self._meeting.id)

    def delete_meeting(self) -> None:
        """Ask, then delete the meeting shown. Nothing is held while the question is open (no
        flag, no grab), so an answer that never comes (Cancel) leaves nothing behind; and the
        answer is safe whenever it comes: late (the list rebuilt, another meeting chosen
        meanwhile), twice, or after the window closed."""
        m = self._meeting
        if not deletable(m):
            return
        answered = []

        def delete() -> None:
            if answered:
                log.info("meetings: a second answer to the delete question was ignored")
                return
            answered.append(True)
            if not shiboken6.isValid(self):  # the window is gone: the meeting is still deleted, as asked
                self._store().delete(m.id)
                return
            ids = [x.id for x in self._list]
            at = ids.index(m.id) if m.id in ids else 0
            shown = self._selected == m.id
            if shown:
                self._end_edits(save=False)
            if self._store().delete(m.id) and shown:
                rest = [i for i in ids if i != m.id]
                self._selected = rest[min(at, len(rest) - 1)] if rest else None  # the next one down
            self._refresh(force=True)

        self._confirm(L.DELETE_ASK, L.DELETE_INFO, L.DELETE_OK, delete)
