"""The Dictations and Dictionary sections of the one window (library_window.py), the twins of
the two tabs of legacy/ui/history_window.py: what you dictated, and the dictionary Lyssna uses
to spell names. The Mac file is the specification for the rows; the window around them (the
top bar with its switch and search, the footer) is the library window's.

    Dictations: a centred feed: one quiet line of totals, then the list grouped by day; each
                row copies, shows the original transcript, takes a fix ("Fix a Word…", which
                teaches the dictionary) or goes; a dictation that failed shows "Couldn't
                transcribe" with Retry and More always visible, and a Retry that works turns
                it into a normal row (not pasted). The window's search filters it.
    Dictionary: in the same column, the field to add a word, then the words most used first,
                where each came from. The window's search filters the words.

Both read stores that can change while the window is open (a dictation lands, the edit
watcher learns a word, `lyssna vocab` runs), so the window polls them twice a second and they
redraw only when something changed. A fix being typed is never swept away by such a change:
the list is rebuilt once the fix is saved or cancelled.

A list is a scroll area of one widget per row, at most ROW_CAP of them (Show Older adds the
next ROW_CAP), as on the Mac. Why not a list view with a delegate: rows hold live controls (the
hover icons, the fix field with Save and Cancel, Show Older), which a delegate can only fake,
and the cap already bounds the count. What keeps hundreds of rows smooth is that a row is not
a stack of QLabels: it paints its own text from a QTextLayout made once per width (rich-text
labels would lay out an HTML document per label on every resize), and only the two hover
icons are child widgets. Qt paints only the rows in view.

Wording that names the computer or its dictation key follows host.DEVICE and the configured
key (menu.key_name), so a PC reads "on this PC". The rows' measurements and strings are
layout/history.py's, shared with the Mac window; what the window adds is layout/library.py's.
Dictated text is shown here and never logged."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import datetime

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPen,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextLayout,
)
from PySide6.QtWidgets import QFrame, QLineEdit, QMenu, QScrollArea, QTextEdit, QWidget

from .. import config, host, support
from ..dictation import history as history_mod
from ..dictation import vocabulary as vocabulary_mod
from ..dictation.learn import find_corrections
from ..menu import key_name
from . import theme
from .icons import draw_icon, icon_rect
from .layout import library as LB
from .layout.history import (
    BUTTON_GAP,
    COPIED_FOR,
    EDIT_TO_BUTTONS,
    EMPTY_DICTIONARY,
    FIELD_H,
    FIELD_PAD,
    FIELD_RADIUS,
    FIELD_SIZE,
    FOCUS_ALPHA,
    HEARD_GAP,
    HEARD_SIZE,
    ICON_BTN,
    ICON_GAP,
    ICON_SIZE,
    ICON_SIZE_SMALL,
    ICONS_TO_TEXT,
    LABEL_INSET,
    LIST_BOTTOM,
    LIST_TOP,
    NOTE_GAP,
    NOTE_SIZE,
    NOTE_TOP,
    PILL_ABOVE,
    RETRY,
    RETRYING,
    ROW_CAP,
    ROW_GAP,
    ROW_PAD_X,
    ROW_PAD_Y,
    SEARCH_ICON,
    SMALL_PILL_H,
    SOURCE_BADGE,
    SOURCE_SIZE,
    SOURCE_TO_ICON,
    TERM_SIZE,
    TEXT_LINE_H,
    TEXT_LINES,
    TEXT_SIZE,
    TIME_SIZE,
    TIME_W,
    column,
    day_label,
    failed_text,
    figure,
    learned_text,
    retention_text,
)
from .library_parts import (  # noqa: F401  Item and menu_style are also read from here
    DayHeader,
    Item,
    Note,
    RuledCanvas,
    Section,
    menu_style,
    paint_tint,
    pop_up,
    qt_menu,
    scroll_bar_style,
)
from .mainthread import on_main
from .widgets import IconButton, PillButton, rounded
from .window import Label, css, selection_style

log = logging.getLogger("lyssna.ui.history")

SEARCH_ICON_BOX = 16.0  # the magnifier's box in the search field (the Mac's image view)
ADD_MIN_W = 64.0        # the Add pill is never narrower than this

# -- small pure helpers and the seams tests patch -------------------------------------------------


def copy_to_clipboard(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


def later(delay: float, fn: Callable[[], None], context: QWidget) -> None:
    """Call fn on the GUI thread after `delay` seconds, unless `context` is gone by then."""
    QTimer.singleShot(round(delay * 1000), context, fn)


def time_label(when: datetime) -> str:
    """The time of day in the user's own 12 or 24 hour style, from the system's own formatter
    (host.appearance.short_time): on a Mac, Qt's system locale misses the region's 24-hour clock."""
    return host.appearance.short_time(when)


# -- painted text ---------------------------------------------------------------------------------


class _Text:
    """One paragraph laid out for a width and painted by its row: the twin of the Mac's
    NSTextField labels, without a widget each. The layout is kept until the width changes.
    With `line_h` every line has that fixed height and the glyphs sit at its bottom, as the
    Mac's fixed paragraph line height puts them."""

    def __init__(self, text: str, font, color: Callable, line_h: float | None = None, center: bool = False):
        self.value = text
        self._text = text.replace("\r\n", "\n").replace("\n", " ")  # one paragraph, as the rows always showed it
        self.font = font
        self.color = color
        self.line_h = line_h
        self.center = center
        self._width: float | None = None
        self._lines: list[str] = []
        self._baselines: list[float] = []  # each line's baseline from the paragraph's top
        self._steps: list[float] = []  # each line's bottom from the paragraph's top
        self._clamped: dict[int, list[str]] = {}

    def _lay(self, width: float) -> list[str]:
        """The paragraph's lines on lines `width` wide (theme.break_lines: AppKit's on the Mac),
        with their baselines: each line `line_h` tall (else the font's line height) with its
        glyphs at the bottom, where the Mac's fixed paragraph line height puts them: the
        baseline the descent, rounded up to whole points, above the line's foot (TextKit's rule;
        16 in a 19 point line at 14 pt, where Qt's own line metrics would give 15.5)."""
        if self._width == width:
            return self._lines
        lines = theme.break_lines(self._text, self.font, max(1.0, width)) if self._text else []
        y, steps, baselines = 0.0, [], []
        for text in lines:
            ascent, descent, height = self._metrics(text)
            step = self.line_h or height
            baselines.append(y + step - math.ceil(round(descent, 3)) if self.line_h else y + ascent)
            y += step
            steps.append(y)
        self._width, self._lines, self._steps, self._baselines, self._clamped = width, lines, steps, baselines, {}
        return lines

    def _metrics(self, text: str) -> tuple[float, float, float]:
        """A line's ascent, descent and height as Qt's text layout gives them (a fallback font
        for an emoji can make a line taller)."""
        layout = QTextLayout(text or " ", self.font)
        layout.beginLayout()
        line = layout.createLine()
        layout.endLayout()
        return line.ascent(), line.descent(), line.height()

    def lines(self, width: float) -> int:
        return len(self._lay(width))

    def height(self, width: float, max_lines: int = 0) -> float:
        self._lay(width)
        if not self._steps:
            return 0.0
        n = min(len(self._steps), max_lines) if max_lines else len(self._steps)
        return self._steps[n - 1]

    def natural_width(self) -> float:
        return theme.text_width(self._text, self.font)

    def first_baseline(self, width: float) -> float:
        self._lay(width)
        if not self._baselines:
            return QFontMetricsF(self.font).ascent()
        return self._baselines[0]

    def paint(self, p: QPainter, x: float, y: float, width: float, max_lines: int = 0) -> None:
        """Draw at (x, y), wrapped to `width`. With `max_lines`, the last line shown ends in an
        ellipsis when more text follows, cut where the Mac's truncatesLastVisibleLine cuts it."""
        lines = full = self._lay(width)
        if max_lines and len(lines) > max_lines:
            if max_lines not in self._clamped:
                self._clamped[max_lines] = theme.break_lines(self._text, self.font, max(1.0, width), max_lines)
            lines = self._clamped[max_lines]
        p.setPen(self.color())
        for i, (text, baseline) in enumerate(zip(lines, self._baselines, strict=False)):
            cut = text != full[i]
            shown = min(theme.text_width(text, self.font), width)
            left = x + (width - shown) / 2 if self.center else x
            theme.draw_text_at(p, left, y + baseline, text, self.font, width, cut)


def _wrap(width: float) -> float:
    """The width text wraps to inside a label `width` wide: the Mac's label cell keeps its text
    LABEL_INSET in from each side, so lines break where they break on the Mac."""
    return max(1.0, width - 2 * LABEL_INSET)


# -- controls -------------------------------------------------------------------------------------


class FieldBox(QWidget):
    """The filled, rounded backing of a text field, with a hairline while the field has focus,
    and optionally the magnifier at its left (the search field)."""

    def __init__(self, parent: QWidget, icon: str = ""):
        super().__init__(parent)
        self.icon = icon
        self.focused = False
        self.resize(200, round(FIELD_H))

    def set_focused(self, on: bool) -> None:
        if self.focused != on:
            self.focused = on
            self.update()

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect())
        p.fillPath(rounded(r, FIELD_RADIUS), theme.fill_soft())
        if self.focused:
            p.setPen(QPen(theme.field_focus(FOCUS_ALPHA), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(rounded(r.adjusted(0.5, 0.5, -0.5, -0.5), FIELD_RADIUS - 0.5))
        if self.icon:
            draw_icon(p, self.icon, icon_rect(FIELD_PAD + SEARCH_ICON_BOX / 2, r.height() / 2, SEARCH_ICON), theme.content_dim(),
                      "regular")
        p.end()


class LineField(QLineEdit):
    """A borderless one-line field that lights up its box's focus hairline while it has focus.
    The system's frame and focus ring would take the blue accent; the box draws both."""

    def __init__(self, placeholder: str, box: FieldBox):
        super().__init__(box)
        self.box = box
        self.setFrame(False)
        self.setFont(theme.ui_font(FIELD_SIZE))
        self.setPlaceholderText(placeholder)
        self.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        self.restyle()

    def restyle(self) -> None:
        # The hint in the dim colour, as the Mac's placeholder string is; in the style sheet, because
        # a style sheet that sets `color` replaces the palette's placeholder with it at half alpha.
        self.setStyleSheet(
            f"QLineEdit {{ background: transparent; border: none; padding: 0; color: {css(theme.content())};"
            f" placeholder-text-color: {css(theme.content_dim())}; }}" + selection_style("QLineEdit"))

    def focusInEvent(self, ev) -> None:
        self.box.set_focused(True)
        super().focusInEvent(ev)

    def focusOutEvent(self, ev) -> None:
        self.box.set_focused(False)
        super().focusOutEvent(ev)


class AppKitSpacing(QSyntaxHighlighter):
    """Gives every character of an editor's text the advance AppKit gives it (theme.letter_spacings),
    so the fix field's letters sit where the Mac's field editor puts them rather than up to a
    pixel off by a line's end. A highlighter's formats are the layout's own, so the document, its
    undo history and the text read back are untouched. Nothing changes where there is no AppKit
    to follow (Windows)."""

    def __init__(self, document, font: QFont):
        self.font = QFont(font)
        super().__init__(document)

    def highlightBlock(self, text: str) -> None:
        spacings = theme.letter_spacings(text, self.font)
        if spacings is None:
            return
        for i, gap in enumerate(spacings):
            fmt = QTextCharFormat()
            fmt.setFontKerning(False)  # AppKit's kerning is in its advances already
            fmt.setFontLetterSpacingType(QFont.SpacingType.AbsoluteSpacing)
            fmt.setFontLetterSpacing(gap)
            self.setFormat(i, 1, fmt)


class FixField(QTextEdit):
    """The multi-line field a fix is typed in. Return saves and Escape cancels (the Mac's
    insertNewline: and cancelOperation:); it grows with its text."""

    def __init__(self, box: FieldBox, on_save: Callable[[], None], on_cancel: Callable[[], None],
                 on_change: Callable[[], None]):
        super().__init__(box)
        self.box = box
        self.on_save, self.on_cancel = on_save, on_cancel
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAcceptRichText(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setFont(theme.ui_font(TEXT_SIZE))
        self.document().setDocumentMargin(0)
        self.spacing = AppKitSpacing(self.document(), self.font())
        self.viewport().setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        self.restyle()
        self.textChanged.connect(on_change)

    def restyle(self) -> None:
        self.setStyleSheet(
            f"QTextEdit {{ background: transparent; border: none; color: {css(theme.content())}; }}"
            + selection_style("QTextEdit"))

    def text(self) -> str:
        return self.toPlainText()

    def wanted_height(self, width: float) -> float:
        """Its lines at `width`, each the font's height rounded up to whole pixels: the Mac's field
        cell is 17 a line for 14 px text where Qt's document would be 16.5, a pixel short over two."""
        doc = self.document().clone()
        AppKitSpacing(doc, self.font()).rehighlight()  # the same letters as the field itself, so the same lines
        doc.setTextWidth(width)
        doc.documentLayout().documentSize()  # lays the document out
        lines, block = 0, doc.begin()
        while block.isValid():
            lines += max(1, block.layout().lineCount())
            block = block.next()
        return max(1, lines) * math.ceil(QFontMetricsF(self.font()).height())

    def keyPressEvent(self, ev) -> None:
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            ev.accept()
            self.on_save()
            return
        if ev.key() == Qt.Key.Key_Escape:
            ev.accept()
            self.on_cancel()
            return
        super().keyPressEvent(ev)

    def focusInEvent(self, ev) -> None:
        self.box.set_focused(True)
        super().focusInEvent(ev)

    def focusOutEvent(self, ev) -> None:
        self.box.set_focused(False)
        super().focusOutEvent(ev)


class RowIcon(IconButton):
    """A symbol in a 28 pt circle: dim at rest, full colour on a soft disc under the cursor
    (the Mac's HistoryIconButton). The hover shows at once, as on the Mac."""

    def __init__(self, icon: str, size: float, tip: str, clicked: Callable[[], None], parent: QWidget):
        super().__init__(icon, parent, diameter=ICON_BTN, icon_size=size, icon_color=theme.content_dim, weight="regular",
                         glow=theme.fill_soft, tooltip=tip, clicked=clicked)
        self.setAccessibleName(tip)

    def set_hover(self, on: bool, animate: bool = False) -> None:
        super().set_hover(on, animate=False)
        self.icon_color = theme.content if self.hovering() else theme.content_dim
        self.update()


def _pill(title: str, parent: QWidget, clicked: Callable[[], None], primary: bool = False,
          height: float | None = None) -> PillButton:
    b = PillButton(title, parent, primary=primary, clicked=clicked, focusable=True)
    if height is not None:
        b.setFixedSize(b.width(), round(height))
    return b


# -- list items: each is one widget that lays itself out for a width ------------------------------
#
# An item spans the content column plus ROW_PAD_X on both sides (the hover tint reaches into
# the margin), and its content starts ROW_PAD_X in, on the column's edge.


class Row(Item):
    """A list row: the shared tint and its action icons while the cursor is over it, a hairline
    to the next row otherwise, and a click anywhere outside a button calls `on_click`."""

    ruled = True
    rule_inset = ROW_PAD_X

    def __init__(self, parent: QWidget, on_click: Callable[[], None] | None = None):
        super().__init__(parent)
        self.on_click = on_click
        self.hover_views: list[QWidget] = []
        self.hovered = False

    def enterEvent(self, ev) -> None:
        self.set_hover(True)
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.set_hover(False)
        super().leaveEvent(ev)

    def set_hover(self, on: bool) -> None:
        changed = self.hovered != on
        self.hovered = on
        for view in self.hover_views:
            view.setVisible(on)
        self.update()
        if changed:
            self.rules_changed()

    def mousePressEvent(self, ev) -> None:
        if self.on_click is not None and ev.button() == Qt.MouseButton.LeftButton:
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self.on_click is not None and ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            ev.accept()
            self.on_click()
            return
        super().mouseReleaseEvent(ev)

    def paint_hover(self, p: QPainter) -> None:
        paint_tint(p, QRectF(self.rect()), False, self.hovered)


class StatsStrip(Item):
    """The dictations' totals as one quiet line at the top of the feed: "1,204 words this week ·
    18,930 words in total · 412 dictations", the numbers in the text colour, the rest dim."""

    kind = "stats"

    def __init__(self, parent: QWidget, values: tuple[int, int, int]):
        super().__init__(parent)
        self.number_font = theme.digits_font(LB.STATS_SIZE, "semibold")
        self.caption_font = theme.ui_font(LB.STATS_SIZE)
        self.values: list[str] = []
        self.set_values(values)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_values(self, values: tuple[int, int, int]) -> None:
        self.values = [figure(v) for v in values]
        self.setAccessibleName(", ".join(self.texts()))
        self.update()

    def layout_for(self, width: float, available: float = 0.0) -> float:
        h = LB.DAY_ABOVE_FIRST + math.ceil(QFontMetricsF(self.caption_font).height())
        self.resize(round(width), round(h))
        return h

    def texts(self) -> list[str]:
        return [f"{v} {c}" for v, c in zip(self.values, LB.STATS_CAPTIONS, strict=True)]

    def paintEvent(self, ev) -> None:
        p = self.painter()
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        baseline = LB.DAY_ABOVE_FIRST + QFontMetricsF(self.caption_font).ascent()
        x = float(ROW_PAD_X)
        for i, (value, caption) in enumerate(zip(self.values, LB.STATS_CAPTIONS, strict=True)):
            if i:
                p.setPen(theme.content_dim())
                theme.draw_text_at(p, x, baseline, LB.STATS_SEP, self.caption_font)
                x += theme.text_width(LB.STATS_SEP, self.caption_font)
            p.setPen(theme.content())
            theme.draw_text_at(p, x, baseline, value, self.number_font)
            x += theme.text_width(value + " ", self.number_font)
            p.setPen(theme.content_dim())
            theme.draw_text_at(p, x, baseline, caption, self.caption_font)
            x += theme.text_width(caption, self.caption_font)
        p.end()


class PillItem(Item):
    """A pill centred on its own line (Show Older)."""

    kind = "pill"

    def __init__(self, parent: QWidget, title: str, clicked: Callable[[], None]):
        super().__init__(parent)
        self.button = _pill(title, self, clicked)

    def layout_for(self, width: float, available: float = 0.0) -> float:
        top = PILL_ABOVE - ROW_GAP
        self.button.move(round((width - self.button.width()) / 2), round(top))
        height = top + self.button.height()
        self.resize(round(width), round(height))
        return height

    def texts(self) -> list[str]:
        return [self.button.text()]


class DictationRow(Row):
    kind = "dictation"

    def __init__(self, parent: QWidget, owner: DictationsSection, entry: history_mod.Entry):
        self.editing = owner._editing == entry.id
        super().__init__(parent, None if self.editing else (lambda: owner._toggle_expanded(entry.id)))
        self.owner = owner
        self.entry = entry
        self.entry_id = entry.id
        self.expanded = entry.id in owner._expanded
        self.show_original = entry.id in owner._originals and bool(entry.raw)
        self.learned = owner._learned.get(entry.id, "")

        self.time = _Text(time_label(entry.when()), theme.digits_font(TIME_SIZE), theme.content_dim)
        self.text = _Text(entry.text, theme.ui_font(TEXT_SIZE), theme.content, TEXT_LINE_H)
        self.original = _Text(entry.raw, theme.ui_font(NOTE_SIZE, italic=True), theme.content_dim)
        self.learned_label = _Text(self.learned, theme.ui_font(NOTE_SIZE), theme.content_dim)

        self.copy = RowIcon("doc.on.doc", ICON_SIZE, "Copy", lambda: owner.copy_entry(entry.id, self.copy), self)
        self.more = RowIcon("ellipsis", ICON_SIZE, "More", lambda: owner.more_menu(entry.id, self.more), self)
        for b in (self.copy, self.more):
            b.hide()
        self.hover_views = [self.copy, self.more]

        self.edit_box = self.edit_field = self.save = self.cancel = None
        if self.editing:
            self.hover_views = []
            self.edit_box = FieldBox(self)
            self.edit_field = FixField(self.edit_box, owner.save_fix, owner.cancel_fix, owner._fix_changed)
            self.edit_field.setPlainText(owner._edit_text if owner._edit_text is not None else entry.text)
            self.save = _pill("Save", self, owner.save_fix, primary=True, height=SMALL_PILL_H)
            self.cancel = _pill("Cancel", self, owner.cancel_fix, height=SMALL_PILL_H)

        self.text_x = ROW_PAD_X + TIME_W
        self.text_w = 0.0
        self.text_h = 0.0
        self.original_y = self.learned_y = 0.0

    def contextMenuEvent(self, ev) -> None:
        ev.accept()
        self.owner.more_menu(self.entry_id, at=ev.globalPos())

    def layout_for(self, width: float, available: float = 0.0) -> float:
        text_x = self.text_x
        icons_w = 2 * ICON_BTN + ICON_GAP
        self.text_w = _wrap(max(120.0, width - text_x - ROW_PAD_X - icons_w - ICONS_TO_TEXT))
        top = ROW_PAD_Y

        y = top
        if self.editing:
            # The filled box bleeds FIELD_PAD to the left, so the text inside stays on the text
            # column, and starts half its extra height above the line the text was on.
            pad = (FIELD_H - TEXT_LINE_H) / 2
            box_x = text_x - FIELD_PAD
            box_w = width - ROW_PAD_X - box_x
            inner = box_w - 2 * FIELD_PAD
            h = max(TEXT_LINE_H, self.edit_field.wanted_height(inner))
            box_h = h + 2 * pad
            self.edit_box.setGeometry(round(box_x), round(y - pad), round(box_w), round(box_h))
            self.edit_field.setGeometry(round(FIELD_PAD), round(pad), round(inner), round(h))
            y += h + pad + EDIT_TO_BUTTONS
            self.save.move(round(text_x), round(y))
            self.cancel.move(round(text_x + self.save.width() + BUTTON_GAP), round(y))
            y += SMALL_PILL_H
        else:
            full = self.text.height(self.text_w)
            self.text_h = full if self.expanded else min(full, TEXT_LINES * TEXT_LINE_H)
            y += self.text_h
        if self.show_original:
            self.original_y = y + NOTE_TOP
            y += NOTE_TOP + self.original.height(self.text_w)
        if self.learned:
            self.learned_y = y + NOTE_TOP
            y += NOTE_TOP + self.learned_label.height(100_000)
        y += ROW_PAD_Y

        icon_y = top + TEXT_LINE_H / 2 - ICON_BTN / 2
        more_x = width - ROW_PAD_X + (ICON_BTN - ICON_SIZE) / 2 - ICON_BTN
        self.more.move(round(more_x), round(icon_y))
        self.copy.move(round(more_x - ICON_GAP - ICON_BTN), round(icon_y))
        self.resize(round(width), round(y))
        return y

    def texts(self) -> list[str]:
        out = [self.time.value]
        if self.editing:
            out.append(self.edit_field.text())
        else:
            out.append(self.text.value)
        if self.show_original:
            out.append(self.original.value)
        if self.learned:
            out.append(self.learned)
        return out

    def paintEvent(self, ev) -> None:
        p = self.painter()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.paint_hover(p)
        # The time shares the text's first baseline, as the Mac's two labels with one fixed line height do.
        baseline = ROW_PAD_Y + (self.text.first_baseline(self.text_w) if not self.editing else
                                TEXT_LINE_H - QFontMetricsF(self.text.font).descent())
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, ROW_PAD_X, baseline, self.time.value, self.time.font)
        if not self.editing:
            self.text.paint(p, self.text_x, ROW_PAD_Y, self.text_w, 0 if self.expanded else TEXT_LINES)
        if self.show_original:
            self.original.paint(p, self.text_x, self.original_y, self.text_w)
        if self.learned:
            self.learned_label.paint(p, self.text_x, self.learned_y, 100_000)
        p.end()


class FailedRow(Row):
    """A dictation whose transcription failed: the time, a dim line saying so, and a Retry pill
    and the More button, both always shown (a hover-only Retry would be easy to miss). While a
    retry runs the pill reads Retrying… and does nothing."""

    kind = "dictation"

    def __init__(self, parent: QWidget, owner: DictationsSection, entry: history_mod.Entry):
        super().__init__(parent)
        self.owner = owner
        self.entry = entry
        self.entry_id = entry.id
        self.retrying = entry.id in owner._retrying
        self.edit_field = None  # never fixed, but read wherever a dictation row is

        self.time = _Text(time_label(entry.when()), theme.digits_font(TIME_SIZE), theme.content_dim)
        self.text = _Text(failed_text(entry.audio_seconds), theme.ui_font(TEXT_SIZE), theme.content_dim, TEXT_LINE_H)
        self.retry = _pill(RETRYING if self.retrying else RETRY, self, lambda: owner.retry_entry(entry.id),
                           height=SMALL_PILL_H)
        self.retry.setEnabled(not self.retrying)
        self.more = RowIcon("ellipsis", ICON_SIZE, "More", lambda: owner.more_menu(entry.id, self.more), self)

        self.text_x = ROW_PAD_X + TIME_W
        self.text_w = 0.0

    def contextMenuEvent(self, ev) -> None:
        ev.accept()
        self.owner.more_menu(self.entry_id, at=ev.globalPos())

    def layout_for(self, width: float, available: float = 0.0) -> float:
        top = ROW_PAD_Y
        icon_y = top + TEXT_LINE_H / 2 - ICON_BTN / 2
        more_x = width - ROW_PAD_X + (ICON_BTN - ICON_SIZE) / 2 - ICON_BTN
        self.more.move(round(more_x), round(icon_y))
        pill_x = more_x - ICON_GAP - self.retry.width()
        self.retry.move(round(pill_x), round(top + TEXT_LINE_H / 2 - self.retry.height() / 2))
        self.text_w = _wrap(max(80.0, pill_x - ICONS_TO_TEXT - self.text_x))
        height = top + TEXT_LINE_H + ROW_PAD_Y
        self.resize(round(width), round(height))
        return height

    def texts(self) -> list[str]:
        return [self.time.value, self.text.value, self.retry.text()]

    def paintEvent(self, ev) -> None:
        p = self.painter()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.paint_hover(p)
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, ROW_PAD_X, ROW_PAD_Y + self.text.first_baseline(self.text_w), self.time.value, self.time.font)
        self.text.paint(p, self.text_x, ROW_PAD_Y, self.text_w, 1)
        p.end()


class TermRow(Row):
    kind = "term"

    def __init__(self, parent: QWidget, owner: DictionarySection, entry: vocabulary_mod.Entry):
        super().__init__(parent)
        self.entry = entry
        self.term = entry.term
        self.label = _Text(entry.term, theme.ui_font(TERM_SIZE, "medium"), theme.content)
        heard = sorted(entry.heard_as, key=lambda k: (-entry.heard_as[k], k))
        self.heard_text = f"heard as: {', '.join(heard)}" if heard else ""
        self.heard = _Text(self.heard_text, theme.ui_font(HEARD_SIZE), theme.content_dim)
        self.badge_text = SOURCE_BADGE.get(entry.source, "Added")
        self.source = _Text(self.badge_text, theme.ui_font(SOURCE_SIZE), theme.content_dim)
        self.delete = RowIcon("xmark", ICON_SIZE_SMALL, "Delete", lambda: owner.remove_term(entry.term), self)
        self.delete.hide()
        self.hover_views = [self.delete]
        self.text_w = 0.0
        self.label_w = 0.0
        self.source_x = self.source_y = 0.0

    def layout_for(self, width: float, available: float = 0.0) -> float:
        sw = self.source.natural_width()
        sh = self.source.height(100_000)
        icon_x = width - ROW_PAD_X + (ICON_BTN - ICON_SIZE) / 2 - ICON_BTN
        self.source_x = icon_x - SOURCE_TO_ICON - sw
        self.text_w = max(80.0, self.source_x - LABEL_INSET - ICONS_TO_TEXT - ROW_PAD_X)
        y = ROW_PAD_Y
        h = self.label.height(100_000)
        self.label_w = min(self.text_w, self.label.natural_width() + 1)
        first_line = h
        y += h
        if self.heard_text:
            y += HEARD_GAP + self.heard.height(_wrap(self.text_w))
        y += ROW_PAD_Y
        mid = ROW_PAD_Y + first_line / 2
        self.source_y = mid - sh / 2
        self.delete.move(round(icon_x), round(mid - ICON_BTN / 2))
        self.resize(round(width), round(y))
        return y

    def texts(self) -> list[str]:
        return [self.term, *([self.heard_text] if self.heard_text else []), self.badge_text]

    def paintEvent(self, ev) -> None:
        p = self.painter()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.paint_hover(p)
        p.save()
        p.setClipRect(QRectF(ROW_PAD_X, 0, self.label_w, self.height()))  # a long term is cut, as the Mac's label clips
        self.label.paint(p, ROW_PAD_X, ROW_PAD_Y, 100_000)
        p.restore()
        if self.heard_text:
            self.heard.paint(p, ROW_PAD_X, ROW_PAD_Y + self.label.height(100_000) + HEARD_GAP, _wrap(self.text_w))
        self.source.paint(p, self.source_x, self.source_y, 100_000)
        p.end()


# -- the sections -------------------------------------------------------------------------------


class FeedSection(Section):
    """A section that is one centred column of rows in a scroll area (Dictations, Dictionary).
    The scroll area spans the section's full width, so the bar lies over the right margin
    instead of pushing the column left; the column stops growing past layout/history's WIDE."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.items: list[Item] = []
        self._menu: QMenu | None = None

    def _make_scroll(self) -> None:
        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setWidgetResizable(False)
        self.scroll.viewport().setAutoFillBackground(False)
        self.doc = RuledCanvas(ROW_GAP)
        self.scroll.setWidget(self.doc)
        self.doc.setAutoFillBackground(False)  # setWidget turned it on; the window's surface shows through

    def restyle(self) -> None:
        if self.built:
            self.scroll.verticalScrollBar().setStyleSheet(scroll_bar_style())

    def _replace_items(self, items: list[Item]) -> None:
        for item in self.items:
            item.hide()
            item.deleteLater()  # never at once: the click that asked for this may still be running in it
        self.items = items
        for item in self.items:
            item.show()

    def _layout_list(self) -> None:
        width = float(self.scroll.width())
        visible = float(self.scroll.height())
        x0, inner = column(width)
        row_w = inner + 2 * ROW_PAD_X
        leads = self.items and self.items[0].kind in ("header", "empty", "stats")
        y = 0.0 if leads else LIST_TOP
        for item in self.items:
            if isinstance(item, Note):  # in the middle of the section, as every section's empty state
                item.mid = self.height() / 2 - self.scroll.y() - y
            h = item.layout_for(row_w, visible if item.kind == "empty" else 0.0)
            item.move(round(x0 - ROW_PAD_X), round(y))
            item.paint_dy = y - round(y)
            y += h + (ROW_GAP if item.ruled else 0.0)
        if not (self.items and self.items[-1].kind == "empty"):
            y += LIST_BOTTOM
        self.doc.resize(round(width), round(max(y, visible)))
        self.doc.items = self.items
        self.doc.refresh()

    def _sync_hover(self) -> None:
        """Light the row under a still cursor (new rows hear no enter event until it moves)."""
        if not self.isVisible():
            return
        pos = self.doc.mapFromGlobal(QCursor.pos())
        for item in self.items:
            if isinstance(item, Row):
                item.set_hover(item.geometry().contains(pos))


class DictationsSection(FeedSection):
    """`store`, `vocabulary` and `now` are the shared history, the shared dictionary and the
    clock unless a test sets them; the window sets `ctl` (the retry and the dictation key)."""

    name = "dictations"

    def __init__(self, parent: QWidget | None = None, *, store: history_mod.HistoryStore | None = None,
                 vocabulary: vocabulary_mod.Vocabulary | None = None, now: Callable[[], datetime] | None = None):
        super().__init__(parent)
        self.ctl = None
        self.store = store
        self.vocabulary = vocabulary
        self.now: Callable[[], datetime] = now or (lambda: datetime.now().astimezone())
        self._stamps = None
        self._dirty = False          # something changed while a fix was being typed
        self._cap = ROW_CAP
        self._expanded: set[str] = set()
        self._originals: set[str] = set()
        self._learned: dict[str, str] = {}
        self._editing: str | None = None
        self._edit_text: str | None = None
        self._retrying: set[str] = set()   # failed entries whose retry is running; kept across a close
        self.stats: tuple[int, int, int] = (0, 0, 0)  # words this week, words in total, dictations
        self.support_shown = False   # the footer's heart link: once the totals are worth a look
        self.has_entries = False     # Clear History… has something to clear

    def _store(self) -> history_mod.HistoryStore:
        return self.store or history_mod.shared()

    def _vocab(self) -> vocabulary_mod.Vocabulary:
        return self.vocabulary or vocabulary_mod.shared()

    def _key_name(self) -> str:
        """The dictation key as the menus write it ("fn" on the Mac by default)."""
        cfg = getattr(self.ctl, "cfg", None) or {}
        hotkey = (cfg.get("dictation") or {}).get("hotkey") or config.DEFAULTS["dictation"]["hotkey"]
        return key_name(str(hotkey))

    def _build(self) -> None:
        self._make_scroll()
        self.restyle()

    def restyle(self) -> None:
        super().restyle()
        for item in self.items:
            if isinstance(item, DictationRow) and item.edit_field is not None:
                item.edit_field.restyle()

    def closing(self) -> None:
        """Closing the window forgets what was open in the list (the Mac's windowWillClose_)."""
        self._editing = self._edit_text = None
        self._learned.clear()
        self._originals.clear()
        self._expanded.clear()
        self._cap = ROW_CAP

    def footer_text(self) -> str:
        return retention_text(self._store().days(), host.DEVICE)

    # -- state ---------------------------------------------------------------------------

    def _current_stamps(self):
        store = self._store()
        return store.stamp(), store.days()

    def _refresh(self, force: bool = False) -> None:
        """Redraw when the store or the retention setting changed (or always, with force). A fix
        being typed is not swept away by a change elsewhere: the list is rebuilt once it is
        saved or cancelled."""
        if not self.built:
            return
        stamps = self._current_stamps()
        if not force and stamps == self._stamps:
            return
        self._update_stats()
        if force or self._editing is None:
            self._rebuild_list()
        else:
            self._dirty = True
            self._layout()  # the new totals, around the fix in progress
        self._stamps = self._current_stamps()  # reading may have trimmed old entries
        self.on_change()

    def _update_stats(self) -> None:
        stats = self._store().stats()
        self.stats = (stats["words_this_week"], stats["words_total"], stats["dictations"])
        self.support_shown = support.in_history(stats["words_total"])
        strip = self._strip()
        if strip is not None:
            strip.set_values(self.stats)

    def _strip(self) -> StatsStrip | None:
        return next((i for i in self.items if isinstance(i, StatsStrip)), None)

    def _rebuild_list(self) -> None:
        if self._editing is not None:
            row = self._row(self._editing)
            if row is not None and row.edit_field is not None:
                self._edit_text = row.edit_field.text()
        self._replace_items(self._items())
        self._dirty = False
        self._layout()
        if self._editing is not None:
            row = self._row(self._editing)
            if row is not None and row.edit_field is not None:
                field = row.edit_field
                field.setFocus(Qt.FocusReason.OtherFocusReason)
                cursor = field.textCursor()
                cursor.movePosition(cursor.MoveOperation.End)
                field.setTextCursor(cursor)
        self._sync_hover()

    def _items(self) -> list[Item]:
        store = self._store()
        searching = bool(self.query.strip())
        entries = store.search(self.query)
        self.has_entries = bool(store.entries())
        items: list[Item] = []
        if not searching and self.stats[1] > 0:  # the totals, unless a search is narrowing the list
            items.append(StatsStrip(self.doc, self.stats))
        if not entries:
            if searching and self.has_entries:
                items.append(Note(self.doc, LB.NO_MATCH[self.name]))
            else:
                items.append(Note(self.doc, LB.EMPTY_DICTATIONS_TITLE, LB.empty_dictations_line(self._key_name())))
            return items
        today = self.now().date()
        last_day = None
        for entry in entries[: self._cap]:
            day = entry.when().date()
            if day != last_day:
                items.append(DayHeader(self.doc, day_label(day, today), first=not items, inset=ROW_PAD_X,
                                           gap=ROW_GAP if items and items[-1].ruled else 0.0))
                last_day = day
            items.append(FailedRow(self.doc, self, entry) if entry.failed else DictationRow(self.doc, self, entry))
        if len(entries) > self._cap:
            items.append(PillItem(self.doc, "Show Older", self.show_older))
        return items

    def _row(self, entry_id: str) -> DictationRow | FailedRow | None:
        return next((i for i in self.items if isinstance(i, (DictationRow, FailedRow)) and i.entry_id == entry_id), None)

    # -- layout --------------------------------------------------------------------------

    def _layout(self) -> None:
        if not self.built:
            return
        self.scroll.setGeometry(0, 0, self.width(), self.height())
        self._layout_list()

    # -- search ----------------------------------------------------------------------------

    def set_query(self, text: str) -> None:
        if text == self.query:
            return
        self.query = text
        self._cap = ROW_CAP
        if self.built:
            self._rebuild_list()

    def _fix_changed(self) -> None:
        if self._editing is not None:
            self._layout_list()  # the fix field grows with its text

    def show_older(self) -> None:
        self._cap += ROW_CAP
        self._rebuild_list()

    # -- actions: a dictation ------------------------------------------------------------------

    def _toggle_expanded(self, entry_id: str) -> None:
        if entry_id in self._expanded:
            self._expanded.discard(entry_id)
        else:
            self._expanded.add(entry_id)
        self._rebuild_list()

    def copy_entry(self, entry_id: str, button: RowIcon) -> None:
        entry = self._store().get(entry_id)
        if entry is None:
            return
        copy_to_clipboard(entry.text)
        button.set_icon("checkmark")
        later(COPIED_FOR, lambda: button.set_icon("doc.on.doc"), button)

    def more_menu(self, entry_id: str, button: QWidget | None = None, at: QPoint | None = None) -> None:
        """The row's menu: under its "…" button, or where it was right-clicked."""
        entry = self._store().get(entry_id)
        if entry is None:
            return
        if at is None:
            at = button.mapToGlobal(QPoint(0, button.height() + 4)) if button is not None else QCursor.pos()
        self._menu = pop_up(self, self._more_rows(entry), entry.id, at)

    def _more_rows(self, entry: history_mod.Entry) -> list:
        """The row's menu: (title, symbol, what picking it does with the entry's id, enabled) rows,
        None between groups, Delete last on its own, as the meetings' menu."""
        if entry.failed:
            return [(RETRY, "arrow.clockwise", self.retry_entry, entry.id not in self._retrying), None,
                    ("Delete", "trash", self.delete_entry, True)]
        shown = entry.id in self._originals
        return [("Hide Original" if shown else "Show Original", "eye.slash" if shown else "eye", self.toggle_original,
                 bool(entry.raw)),
                ("Fix a Word…", "pencil", self.fix_word, True), None,
                ("Delete", "trash", self.delete_entry, True)]

    def _more_menu(self, entry: history_mod.Entry) -> QMenu:
        return qt_menu(self, self._more_rows(entry), entry.id)

    def toggle_original(self, entry_id: str) -> None:
        if entry_id in self._originals:
            self._originals.discard(entry_id)
        else:
            self._originals.add(entry_id)
        self._rebuild_list()

    def fix_word(self, entry_id: str) -> None:
        self._editing = entry_id
        self._edit_text = None
        self._learned.pop(entry_id, None)
        self._rebuild_list()
        row = self._row(entry_id)
        if row is not None and row.edit_field is not None:
            row.edit_field.selectAll()  # as the Mac's field takes the keyboard: the whole text, ready to fix

    def retry_entry(self, entry_id: str) -> None:
        """Run a failed dictation again, without pasting: the row fills in place when it works.
        From the row's pill or the More menu."""
        if self.ctl is None or entry_id in self._retrying:
            return
        self._retrying.add(entry_id)
        self._rebuild_list()
        started = self.ctl.retry_dictation(entry_id, paste=False,
                                           on_done=lambda ok: on_main(self._retry_done, entry_id, ok))
        if not started:
            self._retry_done(entry_id, False)

    def _retry_done(self, entry_id: str, ok: bool) -> None:
        """A retry finished. Worked: the store changed and the row redraws as a dictation.
        Failed: the row stays (the toast said why) and its pill reads Retry again."""
        self._retrying.discard(entry_id)
        self._refresh(force=True)

    def delete_entry(self, entry_id: str) -> None:
        if self._editing == entry_id:
            self._editing = self._edit_text = None
        self._store().delete(entry_id)
        self._refresh(force=True)

    def save_fix(self) -> None:
        entry_id = self._editing
        row = self._row(entry_id) if entry_id else None
        if row is None or row.edit_field is None:
            return
        new_text = row.edit_field.text().strip()
        old_text = row.entry.text
        self._editing = self._edit_text = None
        learned: list[str] = []
        if new_text and new_text != old_text:
            vocab = self._vocab()
            for observed, corrected in find_corrections(old_text, new_text):
                term = vocab.learn(observed, corrected)
                if term and term not in learned:
                    learned.append(term)
            self._store().update_text(entry_id, new_text)
        if learned:
            self._learned[entry_id] = learned_text(learned)
        else:
            self._learned.pop(entry_id, None)
        log.info("history: a dictation was fixed by hand (%d terms learned)", len(learned))
        self._refresh(force=True)

    def cancel_fix(self) -> None:
        self._editing = self._edit_text = None
        self._refresh(force=True)

    def clear_history(self) -> None:
        def clear() -> None:
            self._store().clear()
            self._editing = self._edit_text = None
            self._refresh(force=True)

        self._confirm("Delete all saved dictations?", "Word totals are kept.", "Delete", clear)


class DictionarySection(FeedSection):
    """The words Lyssna should know, in the same column as the dictations, with the field that
    adds one at the top. The window's search filters the words (a word, or how it was heard)."""

    name = "dictionary"

    def __init__(self, parent: QWidget | None = None, *, vocabulary: vocabulary_mod.Vocabulary | None = None):
        super().__init__(parent)
        self.vocabulary = vocabulary
        self._stamp = None
        self._add_note = ""

    def _vocab(self) -> vocabulary_mod.Vocabulary:
        return self.vocabulary or vocabulary_mod.shared()

    def _build(self) -> None:
        self.add_box = FieldBox(self)
        self.add_field = LineField("Add a word or name", self.add_box)
        self.add_field.returnPressed.connect(self.add_term)
        self.add_button = _pill("Add", self, self.add_term, primary=True, height=FIELD_H)
        self.add_note_label = Label("", self, size=NOTE_SIZE, color=theme.content_dim)
        self._make_scroll()
        self.restyle()

    def restyle(self) -> None:
        super().restyle()
        if self.built:
            self.add_field.restyle()

    def footer_text(self) -> str:
        return LB.kept_text(self.name, host.DEVICE)

    def closing(self) -> None:
        self._add_note = ""

    def _vocab_stamp(self):
        try:
            st = self._vocab().path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _refresh(self, force: bool = False) -> None:
        if not self.built:
            return
        stamp = self._vocab_stamp()
        if not force and stamp == self._stamp:
            return
        self._rebuild_list()
        self._stamp = self._vocab_stamp()
        self.on_change()

    def _rebuild_list(self) -> None:
        self._replace_items(self._items())
        self._layout()
        self._sync_hover()

    def _items(self) -> list[Item]:
        entries = self._vocab().entries()
        q = " ".join(self.query.split()).lower()
        shown = [e for e in entries if not q or q in e.term.lower() or any(q in h.lower() for h in e.heard_as)]
        if shown:
            return [TermRow(self.doc, self, e) for e in shown]
        if q and entries:
            return [Note(self.doc, LB.NO_MATCH[self.name])]
        return [Note(self.doc, LB.EMPTY_DICTIONARY_TITLE, EMPTY_DICTIONARY)]

    def set_query(self, text: str) -> None:
        if text == self.query:
            return
        self.query = text
        if self.built:
            self._rebuild_list()

    def _layout(self) -> None:
        if not self.built:
            return
        x0, inner = column(float(self.width()))
        y = LB.ADD_TOP
        bw = max(self.add_button.sizeHint().width(), ADD_MIN_W)
        self.add_button.setFixedSize(round(bw), round(FIELD_H))
        self.add_button.move(round(x0 + inner - bw), round(y))
        box_w = inner - bw - BUTTON_GAP
        self.add_box.setGeometry(round(x0), round(y), round(box_w), round(FIELD_H))
        h = self.add_field.sizeHint().height()
        self.add_field.setGeometry(round(FIELD_PAD - LABEL_INSET), round((FIELD_H - h) / 2),
                                   round(box_w - 2 * FIELD_PAD + LABEL_INSET), h)
        y += FIELD_H
        self.add_note_label.set_text(self._add_note)
        self.add_note_label.setVisible(bool(self._add_note))
        if self._add_note:
            _, nh = self.add_note_label.fit()
            self.add_note_label.move(round(x0 + FIELD_PAD - LABEL_INSET), round(y + NOTE_GAP))  # its text on the field's
            y += NOTE_GAP + nh
        y += LB.ADD_TO_LIST
        self.scroll.setGeometry(0, round(y), self.width(), round(max(0.0, self.height() - y)))
        self._layout_list()

    def add_term(self) -> None:
        text = self.add_field.text().strip()
        if not text:
            return
        term = self._vocab().add(text)
        if term is None:
            self._add_note = "That is too long for the dictionary."
        else:
            self._add_note = ""
            self.add_field.setText("")
        self._refresh(force=True)

    def remove_term(self, term: str) -> None:
        self._vocab().remove(term)
        self._refresh(force=True)
