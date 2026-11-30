"""The pieces the one window's three sections (library_window.py) draw with the same code, so
Dictations, Meetings and Dictionary read as one window: the list item and its day header, the
tint of a row under the cursor or chosen, the hairline between two rows, the empty state, the
row menus (the system's own where there is one, with each row's symbol), the confirmation, the
scroll bar, and the base every section is built on. Every measurement is layout/library.py's."""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QFontMetricsF, QPainter
from PySide6.QtWidgets import QMenu, QMessageBox, QWidget

from .. import host
from . import theme
from .layout import library as LB
from .layout import mark as mark_layout
from .mark import draw_mark
from .widgets import rounded
from .window import css

# -- list items -----------------------------------------------------------------------------------


class Item(QWidget):
    """One widget of a list that lays itself out for a width. A row (`ruled`) gets a hairline
    between it and the next row, `rule_inset` in from both its sides, unless one of the two is
    under the cursor or chosen: their tint marks them already."""

    kind = ""
    ruled = False
    rule_inset = 0.0
    selected = False
    hovered = False
    # How far below its whole-pixel place the Mac's view of this item sits (a row above it may
    # be a half point tall): what the item paints itself is moved down by it.
    paint_dy = 0.0

    def painter(self) -> QPainter:
        """A painter on the item, moved to the Mac's fractional place (paint_dy)."""
        p = QPainter(self)
        p.translate(0.0, self.paint_dy)
        return p

    def layout_for(self, width: float, available: float = 0.0) -> float:
        """Size the item for `width`; returns its height. `available` is the list's visible height."""
        raise NotImplementedError

    def texts(self) -> list[str]:
        """The text it shows now, top to bottom (for tests and accessibility checks)."""
        return []

    def rules_changed(self) -> None:
        """Its hover or choice changed: the hairlines beside it come or go."""
        canvas = self.parentWidget()
        if isinstance(canvas, RuledCanvas):
            canvas.refresh()


def paint_tint(p: QPainter, rect: QRectF, selected: bool, hovered: bool) -> None:
    """A row's tint: stronger when chosen, faint under the cursor, nothing otherwise."""
    if selected or hovered:
        p.fillPath(rounded(rect, LB.TINT_RADIUS), theme.content(LB.SELECTED_ALPHA if selected else LB.HOVER_ALPHA))


class DayHeader(Item):
    """"Today", "Yesterday", "Wed 25 Nov": dim and semibold, its text on the rows' text edge
    (`inset` in from the item's left). `gap` is the space the list already leaves after a row,
    so every header sits DAY_ABOVE under the row before it, whatever the list's gap."""

    kind = "header"

    def __init__(self, parent: QWidget, text: str, first: bool, inset: float, gap: float = 0.0):
        super().__init__(parent)
        self.text = text
        self.inset = inset
        self.top = LB.DAY_ABOVE_FIRST if first else LB.DAY_ABOVE - gap
        self.font_ = theme.ui_font(LB.DAY_SIZE, "semibold")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def layout_for(self, width: float, available: float = 0.0) -> float:
        h = self.top + math.ceil(QFontMetricsF(self.font_).height()) + LB.DAY_BELOW
        self.resize(round(width), round(h))
        return h

    def texts(self) -> list[str]:
        return [self.text]

    def paintEvent(self, ev) -> None:
        p = self.painter()
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setPen(theme.content_dim())
        theme.draw_text_at(p, self.inset, self.top + QFontMetricsF(self.font_).ascent(), self.text, self.font_)
        p.end()


class RuledCanvas(QWidget):
    """A list's canvas, under its items: it draws the hairline between two rows in a row, in
    the gap between them, as Notes divides its notes. `items` are the list's items in order."""

    def __init__(self, gap: float):
        super().__init__()
        self.gap = gap
        self.items: list[Item] = []
        self.rules: list[QRectF] = []

    def refresh(self) -> None:
        rules = []
        for a, b in zip(self.items, self.items[1:], strict=False):
            if not (a.ruled and b.ruled) or a.selected or b.selected or a.hovered or b.hovered:
                continue
            g = a.geometry()
            y = g.y() + g.height() + max(0, math.ceil(self.gap) - 1) // 2
            rules.append(QRectF(g.x() + a.rule_inset, y, g.width() - 2 * a.rule_inset, 1))
        if rules != self.rules:
            self.rules = rules
            self.update()

    def paintEvent(self, ev) -> None:
        if not self.rules:
            return
        p = QPainter(self)
        for rule in self.rules:
            p.fillRect(rule, theme.hairline())
        p.end()


# -- the empty state ----------------------------------------------------------------------------


class EmptyBlock:
    """The calm message where a section has nothing to show: a faint mark, a title, and a dim
    line under it in balanced lines, all centred. Drawn by every section with this one class."""

    def __init__(self, title: str = "", line: str = ""):
        self.title_font = theme.ui_font(LB.EMPTY_TITLE_SIZE, "medium")
        self.line_font = theme.ui_font(LB.EMPTY_LINE_SIZE)
        self.title, self.line = title, line
        self._laid: tuple[float, list[str]] | None = None

    def set(self, title: str, line: str) -> None:
        if (title, line) != (self.title, self.line):
            self.title, self.line, self._laid = title, line, None

    def texts(self) -> list[str]:
        return [t for t in (self.title, self.line) if t]

    def lines(self, width: float) -> list[str]:
        """The line's lines in a section `width` wide: as wide as the text needs to split evenly,
        never a lone last word."""
        if not self.line:
            return []
        limit = max(1.0, min(LB.EMPTY_W, width - 2 * LB.EMPTY_PAD))
        if self._laid is not None and self._laid[0] == limit:
            return self._laid[1]
        lines = theme.break_lines(self.line, self.line_font, limit)
        if len(lines) > 1:
            w = min(limit, theme.text_width(self.line, self.line_font) / len(lines))
            while w < limit and len(theme.break_lines(self.line, self.line_font, w)) > len(lines):
                w = min(limit, w + LB.EMPTY_STEP)
            lines = theme.break_lines(self.line, self.line_font, w)
        self._laid = (limit, lines)
        return lines

    def height(self, width: float) -> float:
        h = LB.EMPTY_MARK_H + LB.EMPTY_MARK_GAP + math.ceil(QFontMetricsF(self.title_font).height())
        lines = self.lines(width)
        if lines:
            h += LB.EMPTY_LINE_GAP + len(lines) * math.ceil(QFontMetricsF(self.line_font).height())
        return h

    def paint(self, p: QPainter, width: float, top: float) -> float:
        """Draw it `top` down, centred in `width`; returns where it ends."""
        if not self.title:
            return top
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        y = top
        mw = round(LB.EMPTY_MARK_H * mark_layout.MARK_W / mark_layout.MARK_H)
        draw_mark(p, QRectF(round((width - mw) / 2), y, mw, LB.EMPTY_MARK_H), theme.content(LB.EMPTY_MARK_ALPHA))
        y += LB.EMPTY_MARK_H + LB.EMPTY_MARK_GAP
        tfm = QFontMetricsF(self.title_font)
        p.setPen(theme.content())
        theme.draw_text_at(p, (width - theme.text_width(self.title, self.title_font)) / 2, y + tfm.ascent(), self.title,
                           self.title_font)
        y += math.ceil(tfm.height())
        lines = self.lines(width)
        if lines:
            y += LB.EMPTY_LINE_GAP
            lfm = QFontMetricsF(self.line_font)
            p.setPen(theme.content_dim())
            for text in lines:
                theme.draw_text_at(p, (width - theme.text_width(text, self.line_font)) / 2, y + lfm.ascent(), text,
                                   self.line_font)
                y += math.ceil(lfm.height())
        return y


class Note(Item):
    """The empty state as a list's only item. Its middle is `mid` down the item (the section
    sets it so the message sits in the middle of the section, as in every other section), else
    the middle of the visible list."""

    kind = "empty"
    MIN_TOP = 24.0

    def __init__(self, parent: QWidget, title: str, line: str = ""):
        super().__init__(parent)
        self.block = EmptyBlock(title, line)
        self.mid: float | None = None
        self.top = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def layout_for(self, width: float, available: float = 0.0) -> float:
        bh = self.block.height(width)
        mid = self.mid if self.mid is not None else available / 2
        self.top = max(self.MIN_TOP, round(mid - bh / 2))
        height = max(available, self.top + bh + self.MIN_TOP)
        self.resize(round(width), round(height))
        return height

    def texts(self) -> list[str]:
        return self.block.texts()

    def paintEvent(self, ev) -> None:
        p = self.painter()
        self.block.paint(p, self.width(), self.top)
        p.end()


# -- menus, the confirmation, the scroll bar ------------------------------------------------------


def menu_style() -> str:
    """A menu drawn by Qt in the brand colours: the system's menu highlight would take the blue
    accent, and its separator is near black in the dark."""
    return (f"QMenu {{ background: {css(theme.surface())}; color: {css(theme.content())};"
            f" border: 1px solid {css(theme.hairline())}; border-radius: 6px; padding: 4px; }}"
            f" QMenu::item {{ padding: 4px 20px 4px 12px; border-radius: 4px; }}"
            f" QMenu::item:selected {{ background: {css(theme.content(0.10))}; color: {css(theme.content())}; }}"
            f" QMenu::item:disabled {{ color: {css(theme.content(0.30))}; }}"
            f" QMenu::separator {{ height: 1px; background: {css(theme.hairline())}; margin: 4px 8px; }}")


def qt_menu(parent: QWidget, rows: list, arg) -> QMenu:
    """A menu drawn by Qt (Windows): `rows` are (title, symbol, what picking it does with `arg`,
    enabled), None between groups. Text only: the app's own icon set has no pencil, folder or
    trash, and a menu with icons on some rows only reads wrong."""
    menu = QMenu(parent)
    menu.setToolTipsVisible(False)
    menu.setStyleSheet(menu_style())
    for row in rows:
        if row is None:
            menu.addSeparator()
            continue
        title, _symbol, action, enabled = row
        item = menu.addAction(title)
        item.setEnabled(enabled)
        item.triggered.connect(lambda _checked=False, fn=action: fn(arg))
    return menu


def forget_mouse_buttons(widget: QWidget, force: bool = False) -> bool:
    """Tell the system's view of `widget`'s window that no mouse button is held (on the Mac,
    host.window.forget_mouse_buttons; nothing elsewhere). Unless `force`, only when none is."""
    forget = getattr(host.window, "forget_mouse_buttons", None)
    return bool(forget(widget, force=force)) if forget is not None else False


def pop_up(parent: QWidget, rows: list, arg, at: QPoint) -> QMenu | None:
    """Open a row menu with its corner at the global point `at`: the system's own (with each
    row's symbol) where there is one, else ours, which is returned so the caller keeps it.
    The system's menu swallows the release of the right-click that opened it, so the window is
    told afterwards that no button is held, as Qt does after its own (else every later click in
    the window went to the row right-clicked, or was lost)."""
    if getattr(host.window, "NATIVE_MENUS", False):
        native = [None if r is None else (r[0], False, r[3], r[1]) for r in rows]
        chosen: list[int] = []
        if host.window.pop_up_menu(native, at.x(), at.y(), chosen.append):
            forget_mouse_buttons(parent, force=True)  # first: the choice may open a dialog
            if chosen:
                rows[chosen[0]][2](arg)
            return None
    menu = qt_menu(parent, rows, arg)
    menu.popup(at)
    return menu


def confirm(view: QWidget, message: str, info: str, ok: str, then: Callable[[], None]) -> None:
    """Ask over the window (the system's own sheet on the Mac, host.window.confirm_sheet) and
    call `then` if the user agrees."""
    if host.window.confirm_sheet(view.window(), message, info, ok, then):
        return
    box = QMessageBox(view)
    box.setWindowTitle("Lyssna")
    box.setIcon(QMessageBox.Icon.NoIcon)
    box.setText(message)
    box.setInformativeText(info)
    yes = box.addButton(ok, QMessageBox.ButtonRole.DestructiveRole)
    no = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(no)
    box.setWindowModality(Qt.WindowModality.WindowModal)

    def done(_result: int) -> None:
        if box.clickedButton() is yes:
            then()
        box.deleteLater()

    box.finished.connect(done)
    box.open()


def scroll_bar_style() -> str:
    """A thin bar over the right margin: the list is laid out for the full width, so nothing
    shifts when the bar comes and goes (the Mac's overlay scroller)."""
    return (f"QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 2px 2px 0; }}"
            f" QScrollBar::handle:vertical {{ background: {css(theme.content(0.25))}; border-radius: 3px; min-height: 24px; }}"
            f" QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}"
            f" QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}")


# -- the section ------------------------------------------------------------------------------------


class Section(QWidget):
    """One of the window's three sections, between the top bar and the footer. The window
    builds it, feeds it the search field's text (`set_query`), polls it (`tick`), reads its
    footer sentence, and tells it when the window closes. Every section keeps its own query,
    scroll and selection while the window lives. `on_change` is called when something the
    window shows for it (the footer) may have changed. The window lays a section out when its
    size changed and it is shown (LibraryWindow._fit), so a hidden one costs nothing on a resize."""

    name = ""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.query = ""
        self.built = False
        self.on_change: Callable[[], None] = lambda: None
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    def prepare(self) -> None:
        """Build the section if needed and fill it from its store."""
        if not self.built:
            self.built = True
            self._build()
        self._refresh(force=True)

    def _build(self) -> None:
        raise NotImplementedError

    def _refresh(self, force: bool = False) -> None:
        raise NotImplementedError

    def _layout(self) -> None:
        raise NotImplementedError

    def tick(self) -> None:
        self._refresh()

    def set_query(self, text: str) -> None:
        raise NotImplementedError

    def footer_text(self) -> str:
        return ""

    def closing(self) -> None:
        """The window is closing (it is only hidden, and may be shown again)."""

    def leaving(self) -> None:
        """Another section is about to be shown in this one's place."""

    def restyle(self) -> None:
        """Re-apply anything that holds colours (style sheets)."""

    def _confirm(self, message: str, info: str, ok: str, then: Callable[[], None]) -> None:
        confirm(self, message, info, ok, then)
