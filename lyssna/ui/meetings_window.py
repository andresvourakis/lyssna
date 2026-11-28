"""The Meetings window: every meeting Lyssna recorded on this computer, and the transcript of
the one chosen, the way Notion's and Granola's meeting notes show it.

    Meetings              |  Product sync                                  (serif, click to rename)
    [ Search          ]   |  28 Nov 2026, 15:30 · 34 min · 4 speakers
    Today                 |  ( Copy transcript ) ( Copy for AI ) ( Export… )  …
      Product sync        |  ---------------------------------------------------------------
      15:30 · 34 min      |  ● Maya  0:04
    Yesterday             |  | Shall we start with the onboarding numbers?
      Design review       |  ● Me  0:11
      11:00 · 52 min      |  | Yes. The new flow is live for half the sign-ups.

Left, the meetings grouped by day, newest first, each with its time and length (or what is
happening to it: recording, being written, failed), and a search over titles, speakers and
transcripts. Right, the chosen meeting: its title (click to rename in place), when it was and
how long, the copy, copy-for-AI and export actions with Delete in the "…" menu, and the
transcript. Each turn is a small line with the speaker's coloured dot, name and time, the text
under it beside a thin rule in the speaker's colour. A name is a link: clicking it opens a field
in its place that renames the speaker everywhere in the meeting (empty goes back to "Speaker 2").

The transcript is one rich-text document in a read-only text browser rather than a widget per
turn: the text selects and copies like any text, across turns, and Qt lays out and paints only
what is in view, so a two hour meeting (about 1,500 turns) opens in a fraction of a second and
scrolls smoothly. The dots and rules are painted over the document for the blocks in view. The
list is a scroll area of one painted widget per row, rebuilt wholesale when the store changes
(there are tens of meetings, not thousands), as the History window's list is.

The store can change while the window is open (a meeting starts, its transcript lands), so the
window polls `store.stamp()` twice a second and redraws only when something changed, keeping
the list's scroll, the chosen meeting and the transcript's scroll. A rename being typed is never
swept away by such a change. Every string and measurement is layout/meetings.py's. Titles,
names and transcripts are shown here and never logged."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QRectF, QStandardPaths, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QKeySequence,
    QPainter,
    QPen,
    QShortcut,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFrameFormat,
)
from PySide6.QtWidgets import QFileDialog, QFrame, QMenu, QScrollArea, QTextBrowser, QTextEdit, QWidget

from .. import host
from ..meeting import store as store_mod
from ..meeting.store import DONE, FAILED, PROCESSING, RECORDING, Meeting, MeetingStore, clock, length
from . import theme
from .history_window import FieldBox, HistoryWindow, Item, LineField, RowIcon, copy_to_clipboard, later, menu_style, time_label
from .layout import mark as mark_layout
from .layout import meetings as L
from .layout.window import CENTRED
from .mark import draw_mark
from .widgets import PillButton, ProgressBar, rounded
from .window import Hairline, Header, Label, LyssnaWindow, css, selection_style

log = logging.getLogger("lyssna.ui.meetings")

def ask_save_path(parent: QWidget, suggested: str) -> tuple[str, str]:
    """The system's save dialog: (the path chosen or "", the file type chosen). Tests patch it."""
    path, chosen = QFileDialog.getSaveFileName(parent, L.EXPORT_TITLE, suggested, ";;".join(L.EXPORT_FILTERS))
    return path, chosen


def _documents() -> Path:
    found = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return Path(found) if found else Path.home()


def speaker_qcolor(key: str, alpha: float = 1.0) -> QColor:
    return theme.rgba(L.speaker_color(key, theme.is_dark()), alpha)


def _elided(text: str, font, width: float) -> str:
    return theme.elide(text, font, max(1.0, width)) if theme.text_width(text, font) > width else text


# -- the list ---------------------------------------------------------------------------------


class DayLabel(Item):
    kind = "header"

    def __init__(self, parent: QWidget, text: str, first: bool):
        super().__init__(parent)
        self.text = text
        self.top = L.HEADER_ABOVE_FIRST if first else L.HEADER_ABOVE
        self.font_ = theme.ui_font(L.HEADER_SIZE, "semibold")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def layout_for(self, width: float, available: float = 0.0) -> float:
        h = self.top + math.ceil(QFontMetricsF(self.font_).height()) + L.HEADER_BELOW
        self.resize(round(width), round(h))
        return h

    def texts(self) -> list[str]:
        return [self.text]

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, L.ROW_PAD_X, self.top + QFontMetricsF(self.font_).ascent(), self.text, self.font_)
        p.end()


class ListNote(Item):
    """A calm dim line where the list would be (a search with no hits)."""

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


class MeetingRow(Item):
    """A meeting in the list: its title on one line (cut with an ellipsis), the time and length
    under it, dim. The chosen one is tinted; the one under the cursor faintly."""

    kind = "meeting"

    def __init__(self, parent: QWidget, owner: MeetingsWindow, meeting: Meeting, selected: bool):
        super().__init__(parent)
        self.owner = owner
        self.meeting = meeting
        self.meeting_id = meeting.id
        self.selected = selected
        self.hovered = False
        self.title_font = theme.ui_font(L.ROW_TITLE_SIZE, "medium")
        self.sub_font = theme.ui_font(L.ROW_SUB_SIZE)
        self.title = meeting.title
        self.sub = L.row_line(time_label(meeting.when()), meeting.status, length(meeting.seconds))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{self.title}, {self.sub}")

    def layout_for(self, width: float, available: float = 0.0) -> float:
        th = math.ceil(QFontMetricsF(self.title_font).height())
        sh = math.ceil(QFontMetricsF(self.sub_font).height())
        h = 2 * L.ROW_PAD_Y + th + L.ROW_LINE_GAP + sh
        self.resize(round(width), round(h))
        return h

    def texts(self) -> list[str]:
        return [self.title, self.sub]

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

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton:
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            ev.accept()
            self.owner.select(self.meeting_id, focus_list=True)
            return
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self.selected or self.hovered:
            alpha = L.SELECTED_ALPHA if self.selected else L.HOVER_ALPHA
            p.fillPath(rounded(QRectF(self.rect()), L.ROW_RADIUS), theme.content(alpha))
        room = self.width() - 2 * L.ROW_PAD_X
        tfm, sfm = QFontMetricsF(self.title_font), QFontMetricsF(self.sub_font)
        y = L.ROW_PAD_Y
        title = _elided(self.title, self.title_font, room)
        p.setPen(theme.content())
        theme.draw_text_at(p, L.ROW_PAD_X, y + tfm.ascent(), title, self.title_font, room, title != self.title)
        y += math.ceil(tfm.height()) + L.ROW_LINE_GAP
        sub = _elided(self.sub, self.sub_font, room)
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, L.ROW_PAD_X, y + sfm.ascent(), sub, self.sub_font, room, sub != self.sub)
        p.end()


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
        theme.draw_text_at(p, pad, (self.height() - fm.height()) / 2 + fm.ascent(), shown, self.font_, room, shown != self.text)
        p.end()


class StateView(QWidget):
    """A calm message in the meeting's place, under a faint mark: no meetings yet, a meeting
    being recorded or written (with its progress), a meeting that could not be transcribed."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.title = ""
        self.line = ""
        self.title_font = theme.ui_font(L.STATE_TITLE_SIZE, "medium")
        self.line_font = theme.ui_font(L.STATE_LINE_SIZE)
        self.bar = ProgressBar(self)
        self.bar.resize(round(L.STATE_BAR_W), 4)
        self.bar.hide()
        self.lines: list[str] = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_state(self, title: str, line: str, fraction: float | None = None) -> None:
        self.title, self.line = title, line
        self.bar.setVisible(fraction is not None)
        if fraction is not None:
            self.bar.set_fraction(fraction, animate=self.isVisible())
        self._lay()
        self.update()

    def texts(self) -> list[str]:
        return [t for t in (self.title, self.line) if t]

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._lay()

    def _block(self) -> tuple[float, list[str]]:
        width = min(L.STATE_W, self.width() - 2 * L.PANE_PAD)
        lines = theme.break_lines(self.line, self.line_font, max(1.0, width)) if self.line else []
        h = L.STATE_MARK_H + L.STATE_MARK_GAP + math.ceil(QFontMetricsF(self.title_font).height())
        if lines:
            h += L.STATE_LINE_GAP + len(lines) * math.ceil(QFontMetricsF(self.line_font).height())
        if self.bar.isVisibleTo(self):
            h += L.STATE_BAR_GAP + self.bar.height()
        return h, lines

    def _top(self, block: float) -> float:
        return max(L.TOP, round((self.height() - block) * 0.42))  # a little above the middle

    def _lay(self) -> None:
        block, lines = self._block()
        self.lines = lines
        if self.bar.isVisibleTo(self):
            self.bar.move(round((self.width() - self.bar.width()) / 2), round(self._top(block) + block - self.bar.height()))

    def paintEvent(self, ev) -> None:
        if not self.title:
            return
        block, lines = self._block()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        y = self._top(block)
        mw = round(L.STATE_MARK_H * mark_layout.MARK_W / mark_layout.MARK_H)
        draw_mark(p, QRectF(round((self.width() - mw) / 2), y, mw, L.STATE_MARK_H), theme.content(L.STATE_MARK_ALPHA))
        y += L.STATE_MARK_H + L.STATE_MARK_GAP
        tfm = QFontMetricsF(self.title_font)
        p.setPen(theme.content())
        theme.draw_text_at(p, (self.width() - theme.text_width(self.title, self.title_font)) / 2, y + tfm.ascent(), self.title,
                           self.title_font)
        y += math.ceil(tfm.height())
        if lines:
            y += L.STATE_LINE_GAP
            lfm = QFontMetricsF(self.line_font)
            p.setPen(theme.content_dim())
            for text in lines:
                theme.draw_text_at(p, (self.width() - theme.text_width(text, self.line_font)) / 2, y + lfm.ascent(), text,
                                   self.line_font)
                y += math.ceil(lfm.height())
        p.end()


# -- the transcript ----------------------------------------------------------------------------


class Transcript(QTextBrowser):
    """The meeting's turns as one read-only rich-text document: a head block per turn (the name,
    a link, and the time) and a body block (the text), both INDENT in from the column. The dot
    before each name and the rule beside each text are painted over the document, for the
    blocks in view only. `kinds` holds each block's (kind, speaker key) by block number."""

    def __init__(self, owner: MeetingsWindow, parent: QWidget):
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

    def head_rect(self, block_number: int) -> QRectF:
        """The first line of head block `block_number`, in viewport coordinates."""
        block = self.document().findBlockByNumber(block_number)
        if not block.isValid() or not block.layout().lineCount():
            return QRectF()
        cursor = QTextCursor(block)
        r = self.cursorRect(cursor)  # in the viewport, where the line's first glyph is drawn
        return QRectF(r.x(), r.y(), block.layout().lineAt(0).naturalTextWidth(), r.height())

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


class MeetingsWindow(LyssnaWindow):
    """`store` is the meetings store (store_mod.shared() in the app). `on_open_folder(id)`,
    when given, adds "Show in folder" to the "…" menu. `progress(id)`, when given, says how far
    the transcript of a meeting being written is (0..1, or None when unknown); it is read on
    every poll. `now` is the clock for "Today" and "Yesterday" (for tests and previews)."""

    _confirm = HistoryWindow._confirm  # the system's own sheet on the Mac, a Qt dialog elsewhere

    def __init__(self, store: MeetingStore | None = None, on_open_folder: Callable[[str], None] | None = None, *,
                 progress: Callable[[str], float | None] | None = None, now: Callable[[], datetime] | None = None):
        super().__init__(L.WINDOW_TITLE)
        self.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint, True)  # resizable and zoomable, as History is
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.store = store
        self.on_open_folder = on_open_folder
        self.progress = progress
        self.now: Callable[[], datetime] = now or (lambda: datetime.now().astimezone())
        self.built = False
        self._timer = QTimer(self)
        self._timer.setInterval(round(L.POLL * 1000))
        self._timer.timeout.connect(self.tick)
        self._stamp = None
        self._query = ""
        self._selected: str | None = None
        self._meeting: Meeting | None = None
        self._shown_sig: tuple = ()
        self._dirty = False                  # the meeting changed while a name was being typed
        self._editing_title = False
        self._editing_speaker: tuple[str, int] | None = None  # (speaker key, head block number)
        self._list: list[Meeting] = []
        self._any = False                    # are there meetings at all (whatever the search)
        self._menu: QMenu | None = None
        self.items: list[Item] = []

    def _store(self) -> MeetingStore:
        return self.store or store_mod.shared()

    # -- showing ---------------------------------------------------------------------------

    def show(self) -> None:
        """Bring the window up (building it the first time), fresh from the store."""
        self.prepare()
        if not self.isVisible():
            self.place_on_screen(CENTRED)
        self.setVisible(True)
        self.raise_()
        self.activateWindow()
        host.window.activate_app()
        self._timer.start()

    def prepare(self) -> None:
        """Build the window if needed and fill it from the store, without putting it on screen."""
        if not self.built:
            self._build()
        self._refresh(force=True)

    def show_meeting(self, meeting_id: str) -> None:
        """Open the window on one meeting (the indicator's Open): the search is cleared if it
        would hide it."""
        self.prepare()
        if self._query and all(m.id != meeting_id for m in self._list):
            self.search_field.setText("")
        self.select(meeting_id)
        self.show()

    def closeEvent(self, ev) -> None:
        self._timer.stop()
        self._end_edits(save=True)
        super().closeEvent(ev)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._layout()

    def tick(self) -> None:
        self._refresh()
        self._update_progress()

    # -- building --------------------------------------------------------------------------

    def _build(self) -> None:
        self.built = True
        self.setMinimumSize(round(L.MIN_W), round(L.MIN_H))
        self.resize(round(L.W), round(L.H))

        # The list pane.
        self.heading = Header(L.HEADLINE, self, mark_h=L.MARK_H, title_size=L.TITLE_SIZE, mark_gap=L.MARK_GAP)
        self.search_box = FieldBox(self, icon="magnifyingglass")
        self.search_field = LineField(L.SEARCH, self.search_box)
        self.search_field.textChanged.connect(self._search_changed)
        self.list_scroll = QScrollArea(self)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list_scroll.setWidgetResizable(False)
        self.list_scroll.viewport().setAutoFillBackground(False)
        self.doc = QWidget()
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
        self.copy_button = self._pill(L.COPY, self.copy_transcript)
        self.ai_button = self._pill(L.COPY_AI, self.copy_for_ai)
        self.export_button = self._pill(L.EXPORT, self.export)
        self.more_button = RowIcon("ellipsis", L.MORE_ICON, L.MORE, lambda: self.more_menu(self.more_button), self)
        self.rule = Hairline(self)
        self.transcript = Transcript(self, self)
        self.state = StateView(self)
        self.speaker_box = SolidFieldBox(self.transcript.viewport())
        self.speaker_field = InlineField(self.speaker_box, self.save_speaker, self.cancel_speaker,
                                         font=theme.ui_font(L.NAME_SIZE, "semibold"))
        self.speaker_box.hide()
        self.transcript.verticalScrollBar().valueChanged.connect(lambda _v: self._place_speaker_field())

        find = QShortcut(QKeySequence.StandardKey.Find, self)
        find.activated.connect(self.focus_search)
        self.restyle()

    def _pill(self, title: str, clicked: Callable[[], None]) -> PillButton:
        b = PillButton(title, self, clicked=clicked, focusable=True)
        b.setFixedSize(b.width(), round(L.ACTION_H))
        return b

    def restyle(self) -> None:
        if not self.built:
            return
        for field in (self.search_field, self.title_field, self.speaker_field):
            field.restyle()
        self.list_scroll.verticalScrollBar().setStyleSheet(
            f"QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 2px 2px 0; }}"
            f" QScrollBar::handle:vertical {{ background: {css(theme.content(0.22))}; border-radius: 3px; min-height: 24px; }}"
            f" QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}"
            f" QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}")
        self.transcript.restyle()
        if self._meeting is not None and self._meeting.status == DONE and self._meeting.turns:
            self.transcript.fill(self._meeting)  # the document holds its colours
            self._highlight()

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), theme.surface())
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
        self._stamp = stamp
        self._rebuild_list()
        self._show_selected(force=force)

    def _rebuild_list(self) -> None:
        store = self._store()
        self._list = store.search(self._query)
        self._any = bool(self._list) or bool(self._query.strip() and store.meetings())
        ids = [m.id for m in self._list]
        if self._selected not in ids:
            self._selected = ids[0] if ids else None
        bar = self.list_scroll.verticalScrollBar()
        keep = bar.value()
        for item in self.items:
            item.hide()
            item.deleteLater()  # never at once: the click that asked for this may still be running in it
        self.items = self._list_items()
        for item in self.items:
            item.show()
        self._layout()
        bar.setValue(keep)
        self._sync_hover()

    def _list_items(self) -> list[Item]:
        if not self._list:
            return [ListNote(self.doc, L.EMPTY_SEARCH)] if self._any else []
        today = self.now().date()
        items: list[Item] = []
        last_day = None
        for meeting in self._list:
            day = meeting.when().date()
            if day != last_day:
                items.append(DayLabel(self.doc, L.day_label(day, today), first=last_day is None))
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
        for view in (self.copy_button, self.ai_button, self.export_button):
            view.setVisible(done and bool(m.turns))
        self.more_button.setVisible(has and m.status in (DONE, FAILED))
        self.transcript.setVisible(done and bool(m.turns))
        self.state.setVisible(not (done and m.turns) and (has or not self._any))
        if not has:
            self.transcript.clear_meeting()
            if not self._any:
                self.state.set_state(L.EMPTY_TITLE, L.EMPTY_LINE)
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
        q = " ".join(self._query.split())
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
        lw = L.LIST_W

        y = L.TOP
        hh = self.heading.fit(lw - 2 * L.PANE_X)
        self.heading.move(round(L.PANE_X), round(y))
        y += hh + L.HEAD_TO_FIELD
        self.search_box.setVisible(self._any)
        self.search_box.setGeometry(round(L.PANE_X - 2), round(y), round(lw - 2 * L.PANE_X + 4), round(L.FIELD_H))
        fh = self.search_field.sizeHint().height()
        text_x = 12.0 + 16.0 + 6.0  # the field's padding, the magnifier's box, the gap
        self.search_field.setGeometry(round(text_x), round((L.FIELD_H - fh) / 2), round(self.search_box.width() - text_x - 10), fh)
        y += L.FIELD_H + L.FIELD_TO_LIST
        self.list_scroll.setGeometry(0, round(y), round(lw), round(max(0.0, h - y)))
        self.divider.setGeometry(round(lw), 0, 1, round(h))
        self._layout_list()

        # The meeting pane.
        px, pw = lw + 1, w - lw - 1
        cx, cw = L.column(pw)
        cx += px
        y = L.TOP
        th = self.title_view.line_height() + 4
        # The "…" at the column's right end, on the title's line, as Notion puts a page's menu.
        more_x = cx + cw - L.MORE_BTN + (L.MORE_BTN - L.MORE_ICON) / 2
        self.more_button.move(round(more_x), round(y - 2 + (th - L.MORE_BTN) / 2))
        title_w = (more_x - L.ACTION_GAP if self.more_button.isVisibleTo(self) else cx + cw) - cx
        self.title_view.setGeometry(round(cx - L.TITLE_EDIT_PAD), round(y - 2), round(title_w + L.TITLE_EDIT_PAD), th)
        self.title_box.setGeometry(self.title_view.geometry())
        ffh = self.title_field.sizeHint().height()
        self.title_field.setGeometry(round(L.TITLE_EDIT_PAD - 2), round((th - ffh) / 2), round(cw - 2), ffh)
        y += th - 2 + L.TITLE_TO_META
        _, mh = self.meta.fit()
        self.meta.move(round(cx - 2), round(y))
        y += mh + L.META_TO_ACTIONS
        x = cx
        for b in (self.copy_button, self.ai_button, self.export_button):
            b.move(round(x), round(y))
            x += b.width() + L.ACTION_GAP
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

    # -- choosing ----------------------------------------------------------------------------

    def select(self, meeting_id: str, focus_list: bool = False) -> None:
        """Show the meeting `meeting_id` (when it is in the list)."""
        if all(m.id != meeting_id for m in self._list):
            return
        if focus_list:
            self.setFocus(Qt.FocusReason.MouseFocusReason)  # the arrows move in the list from here
        if meeting_id == self._selected and self._meeting is not None and self._meeting.id == meeting_id:
            return
        self._end_edits(save=True)
        self._selected = meeting_id
        for row in self.rows():
            if row.selected != (row.meeting_id == meeting_id):
                row.selected = row.meeting_id == meeting_id
                row.update()
        row = next((r for r in self.rows() if r.meeting_id == meeting_id), None)
        if row is not None:
            self.list_scroll.ensureWidgetVisible(row, 0, round(L.HEADER_ABOVE + 16))
        self._show_selected(force=True)

    def move_selection(self, step: int) -> None:
        ids = [m.id for m in self._list]
        if not ids:
            return
        at = ids.index(self._selected) if self._selected in ids else -1
        self.select(ids[max(0, min(len(ids) - 1, at + step))])

    def focus_search(self) -> None:
        if not self._any:
            return
        self.search_field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_field.selectAll()

    def _search_changed(self, text: str) -> None:
        self._query = text
        self._rebuild_list()
        self.list_scroll.verticalScrollBar().setValue(0)
        self._show_selected(force=True)

    def keyPressEvent(self, ev) -> None:
        editing = self._editing_title or self._editing_speaker is not None
        if ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and not editing:
            ev.accept()
            self.move_selection(-1 if ev.key() == Qt.Key.Key_Up else 1)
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
        rect = self.transcript.head_rect(self._editing_speaker[1])
        fh = L.SPEAKER_FIELD_H
        pad = 8.0
        self.speaker_box.setGeometry(round(rect.x() - pad), round(rect.center().y() - fh / 2), round(L.SPEAKER_FIELD_W), round(fh))
        h = self.speaker_field.sizeHint().height()
        self.speaker_field.setGeometry(round(pad - 2), round((fh - h) / 2), round(L.SPEAKER_FIELD_W - pad - 6), h)

    def save_speaker(self) -> None:
        if self._editing_speaker is None:
            return
        key, _block = self._editing_speaker
        self._editing_speaker = None
        self.speaker_box.hide()
        if self._meeting is not None:
            self._store().rename_speaker(self._meeting.id, key, self.speaker_field.text())
        self.transcript.setFocus(Qt.FocusReason.OtherFocusReason)
        self._refresh(force=True)

    def cancel_speaker(self) -> None:
        if self._editing_speaker is None:
            return
        self._editing_speaker = None
        self.speaker_box.hide()
        self.transcript.setFocus(Qt.FocusReason.OtherFocusReason)
        if self._dirty:
            self._show_selected(force=True)

    def _end_edits(self, save: bool) -> None:
        if self._editing_title:
            self.save_title() if save else self.cancel_title()
        if self._editing_speaker is not None:
            self.save_speaker() if save else self.cancel_speaker()

    # -- actions -----------------------------------------------------------------------------

    def _flash(self, button: PillButton, text: str, back: str, seconds: float = L.COPIED_FOR) -> None:
        button.retitle(text)
        later(seconds, lambda: button.retitle(back), button)

    def copy_transcript(self) -> None:
        m = self._meeting
        if m is None or m.status != DONE or not m.turns:
            return
        copy_to_clipboard(self._store().export_text(m.id))
        self._flash(self.copy_button, L.COPIED, L.COPY)

    def copy_for_ai(self) -> None:
        m = self._meeting
        if m is None or m.status != DONE or not m.turns:
            return
        copy_to_clipboard(self._store().for_ai(m.id))
        self._flash(self.ai_button, L.COPIED, L.COPY_AI)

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

    def _more_rows(self) -> list[tuple[str, Callable[[], None]]]:
        rows = []
        if self.on_open_folder is not None:
            rows.append((L.OPEN_FOLDER, self.open_folder))
        rows.append((L.DELETE, self.delete_meeting))
        return rows

    def more_menu(self, button: QWidget) -> None:
        if self._meeting is None:
            return
        corner = button.mapToGlobal(QPoint(0, button.height() + 4))
        rows = self._more_rows()
        if getattr(host.window, "NATIVE_MENUS", False):
            native = [(title, False, True) for title, _action in rows]
            if host.window.pop_up_menu(native, corner.x(), corner.y(), lambda i: rows[i][1]()):
                return
        self._menu = self._more_menu()
        self._menu.popup(corner)

    def _more_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setToolTipsVisible(False)
        menu.setStyleSheet(menu_style())
        for title, action in self._more_rows():
            menu.addAction(title).triggered.connect(lambda _checked=False, fn=action: fn())
        return menu

    def open_folder(self) -> None:
        if self._meeting is not None and self.on_open_folder is not None:
            self.on_open_folder(self._meeting.id)

    def delete_meeting(self) -> None:
        m = self._meeting
        if m is None:
            return

        def delete() -> None:
            ids = [x.id for x in self._list]
            at = ids.index(m.id) if m.id in ids else 0
            self._end_edits(save=False)
            if self._store().delete(m.id):
                rest = [i for i in ids if i != m.id]
                self._selected = rest[min(at, len(rest) - 1)] if rest else None  # the next one down
            self._refresh(force=True)

        self._confirm(L.DELETE_ASK, L.DELETE_INFO, L.DELETE_OK, delete)


# -- previews (python -m lyssna.ui.preview) -------------------------------------------------
#
# A real store in a fresh temporary folder (never the user's), with a fixed clock, so the
# shots are the same every time.

_PREVIEW_NOW = datetime(2026, 11, 28, 17, 10)  # a Saturday, local time

# A 35 minute product meeting: Maya (product), Jonas (engineering), a third person not yet
# named, and me. (speaker, start in seconds, text)
_PRODUCT_SYNC = (
    ("s1", 4, "Okay, I think everyone's here. Let's start with the onboarding numbers, because that's the thing "
              "we said we'd decide on today."),
    ("me", 12, "Sounds good."),
    ("s1", 15, "So the new flow has been live for half of the sign-ups since Monday. Completion went from 61 to 74 "
               "percent, which is more than we expected. The drop-off on the permissions step is basically gone."),
    ("s2", 38, "That matches what I see in the logs. The microphone prompt is where people used to bail, and now "
               "they get the short explanation first."),
    ("me", 51, "Do we know if the people who finish the new flow actually stick around? Completing onboarding is "
               "nice, but I care more about week one."),
    ("s1", 63, "Too early for week one. We'll have the first cohort on Thursday."),
    ("s3", 70, "From the support side, tickets about setup are down too. Not dramatically, maybe a third, but the "
               "angry ones are gone."),
    ("me", 84, "That's a good sign."),
    ("s2", 88, "One thing though. The new flow is slower to load on older Windows laptops. We measured almost two "
               "seconds before the first screen shows."),
    ("s1", 101, "Is that the illustrations?"),
    ("s2", 104, "Mostly. They're big PNGs. I can swap them for vector files this week, it's maybe half a day."),
    ("me", 112, "Let's do that before we roll it out to everyone."),
    ("s1", 117, "Agreed. So the decision is: we ship the new onboarding to everyone next Tuesday, once Jonas has "
                "fixed the load time. Anyone against?"),
    ("s3", 128, "No, fine by me."),
    ("me", 130, "Yes, let's ship it."),
    ("s1", 140, "Great. Next thing is pricing. I put the proposal in the doc last night. The short version is a "
                "free tier with the local models, and one paid plan for the cloud voices and sync."),
    ("s2", 158, "How many plans did we end up with? I saw three in the first draft."),
    ("s1", 163, "Two. Free and Plus. Three was confusing in every test we ran."),
    ("me", 168, "What's the price on Plus?"),
    ("s1", 171, "Eight dollars a month, or seventy a year. That's a bit under what the others charge, on purpose."),
    ("s3", 182, "Customers will ask about a team plan. I get that question every week."),
    ("s1", 188, "I know. I'd like to keep teams out of the first version and see who asks. If it's more than a "
                "handful of companies, we do it in the spring."),
    ("me", 201, "I'm fine with that. Let's write down who asks, so we're not guessing in March."),
    ("s3", 208, "I can add a tag in the support tool for it."),
    ("s2", 215, "On the engineering side, sync is the risky part. It's built, but it hasn't seen real traffic. I'd "
                "want two weeks with a small group before we charge anyone for it."),
    ("s1", 233, "That works with the timeline. Pricing goes live in January anyway."),
    ("me", 240, "So for pricing: two plans, free and Plus at eight dollars, and teams waits until we know who "
                "wants it."),
    ("s1", 251, "Yes."),
    ("s2", 254, "And sync gets a beta group first."),
    ("s1", 262, "Right. Last thing, the accessibility review. We got the report back from the agency on Friday."),
    ("s3", 270, "Anything bad in it?"),
    ("s1", 273, "Nothing terrible. Contrast on a few of the grey labels, and the settings window can't be used with "
                "the keyboard alone. They gave us a list of eleven things."),
    ("s2", 287, "The keyboard one is on me. I think most of it is focus order, which is quick to fix."),
    ("me", 296, "Can we get all eleven done before the onboarding release? I'd rather not ship new screens that "
                "already fail the review."),
    ("s2", 306, "Most of them, yes. Maybe not the screen reader labels in the player, that one needs more care."),
    ("s1", 315, "Then let's split it. Everything except the player goes in with Tuesday's release, and the player "
                "comes the week after."),
    ("s3", 1880, "Before we go, should I tell the beta users about the new onboarding, or wait until it's out?"),
    ("me", 1888, "Wait until it's out, then send one short note. No need to make a big announcement."),
    ("s1", 1896, "Agreed. Okay, I'll write up the decisions and the action points and post them in the channel. "
                 "Thanks, everyone."),
    ("s2", 1905, "Thanks."),
)

_OTHER_MEETINGS = (  # (days ago, hour, minute, title, minutes, status)
    (0, 11, 0, "Design review: settings window", 52, DONE),
    (1, 16, 30, "Hiring debrief", 28, DONE),
    (1, 9, 15, "Weekly planning", 41, DONE),
    (3, 14, 0, "Customer call with Nordbank, the support team and their new operations lead", 47, DONE),
    (4, 10, 5, "", 12, FAILED),
)


def _turns(script) -> list[dict]:
    turns = []
    for i, (speaker, start, text) in enumerate(script):
        nxt = script[i + 1][1] if i + 1 < len(script) else start + 6
        turns.append({"speaker": speaker, "start": float(start), "end": float(max(start + 1, nxt - 1)), "text": text})
    return turns


def _preview_store(*, meetings: bool = True, writing: bool = False) -> tuple[MeetingStore, Callable[[], datetime]]:
    import tempfile
    from datetime import timedelta

    folder = Path(tempfile.mkdtemp(prefix="lyssna-meetings-preview-"))
    clock_ = {"t": _PREVIEW_NOW.astimezone()}
    store = MeetingStore(directory=folder, now=lambda: clock_["t"])
    if meetings:
        short = _turns(_PRODUCT_SYNC[:8])
        for days_ago, hour, minute, title, minutes, status in reversed(_OTHER_MEETINGS):
            clock_["t"] = (_PREVIEW_NOW - timedelta(days=days_ago)).replace(hour=hour, minute=minute).astimezone()
            m = store.create(title)
            store.update(m.id, seconds=minutes * 60)
            if status == FAILED:
                store.fail(m.id, "The meeting's recording is missing.")
            else:
                store.finish(m.id, short, {"s1": "Maya", "s2": "Jonas"})
        clock_["t"] = _PREVIEW_NOW.replace(hour=15, minute=30).astimezone()
        m = store.create("Product sync")
        store.update(m.id, seconds=35 * 60 + 12)
        store.finish(m.id, _turns(_PRODUCT_SYNC), {"s1": "Maya", "s2": "Jonas"})
        if writing:
            clock_["t"] = _PREVIEW_NOW.replace(hour=16, minute=20).astimezone()
            w = store.create("Roadmap check-in")
            store.update(w.id, seconds=38 * 60, status=PROCESSING)
    clock_["t"] = _PREVIEW_NOW.astimezone()
    return store, lambda: clock_["t"]


def _preview_window(*, meetings: bool = True, writing: bool = False, width: float = L.W,
                    height: float = L.H) -> MeetingsWindow:
    store, now = _preview_store(meetings=meetings, writing=writing)
    w = MeetingsWindow(store, on_open_folder=lambda _id: None, progress=lambda _id: 0.4, now=now)
    w.prepare()
    w.resize(round(width), round(height))
    w._layout()
    return w


def _preview_hover() -> QWidget:
    w = _preview_window()
    w.rows()[2].set_hover(True)
    w.title_view.hovered = True
    return w


def _preview_search() -> QWidget:
    w = _preview_window()
    w.search_field.setText("pricing")
    w.search_box.set_focused(True)
    return w


def _preview_rename_speaker() -> QWidget:
    w = _preview_window()
    w.edit_speaker("s3")
    w.speaker_field.setText("Lena")
    w.speaker_box.set_focused(True)
    return w


def _preview_rename_title() -> QWidget:
    w = _preview_window()
    w.edit_title()
    w.title_box.set_focused(True)
    return w


def _preview_failed() -> QWidget:
    w = _preview_window()
    w.select(w.rows()[-1].meeting_id)
    return w


def _preview_scrolled() -> QWidget:
    from PySide6.QtWidgets import QApplication

    w = _preview_window()
    QApplication.processEvents()  # the scroll range follows the view's final height
    bar = w.transcript.verticalScrollBar()
    bar.setValue(bar.maximum())
    return w


PREVIEWS = {
    "meetings.transcript": _preview_window,
    "meetings.end": _preview_scrolled,
    "meetings.hover": _preview_hover,
    "meetings.empty": lambda: _preview_window(meetings=False),
    "meetings.writing": lambda: _preview_window(writing=True),
    "meetings.search": _preview_search,
    "meetings.rename-speaker": _preview_rename_speaker,
    "meetings.rename-title": _preview_rename_title,
    "meetings.failed": _preview_failed,
    "meetings.narrow": lambda: _preview_window(width=L.MIN_W, height=L.MIN_H),
    "meetings.wide": lambda: _preview_window(width=1360.0, height=820.0),
}
