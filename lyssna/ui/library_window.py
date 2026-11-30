"""The one window for what Lyssna keeps: dictations, meetings and the dictionary, three sections
of one window rather than three windows behind a switch.

    [mark] ( Dictations | Meetings | Dictionary )                  [ Search dictations ]
    ------------------------------------------------------------------------------------
    the section: Dictations (history_window.DictationsSection), Meetings
    (meetings_window.MeetingsSection) or Dictionary (history_window.DictionarySection)
    ------------------------------------------------------------------------------------
    Kept for 30 days on this Mac    Lyssna is free and maintained by one person. ♥ Support it    Clear History…

What makes it one window is what does not change when the section does. The top bar: the
mark, the switch, and one search field at the right that searches the section you are in
(each section keeps its own query, and the field shows it again when you come back). The
footer: where the section's things are kept at the left, the heart link in the middle (once
the totals are worth a look, as the History window had it), the section's one bulk action at
the right (Clear History…). The window's size and place: switching never resizes or moves it,
and each section keeps its scroll, its selection and its query while the window lives. And
the pieces every section draws with the same code (library_parts.py): day headers, the row
tint, the hairlines between rows, the empty state, the row menus.

Keys: Command-1, 2 and 3 (Ctrl on Windows) switch sections, Command-F goes to the search, and
in Meetings the arrows choose, Delete asks to delete and Return renames, as before. Escape and
Command-W close the window, which is only hidden: the menu, the pill and the "Transcript ready"
toast show it again. The window says which section it shows (`on_section`), so the app can
open the pill's History on the section used last."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import datetime

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import QToolTip, QWidget

from .. import host, support
from ..dictation import history as history_mod
from ..dictation import vocabulary as vocabulary_mod
from ..meeting.store import DONE, FAILED, PROCESSING, MeetingStore
from . import theme
from .history_window import DictationsSection, DictionarySection, FieldBox, LineField
from .layout import library as LB
from .layout import meetings as ML
from .layout.history import (
    FIELD_PAD,
    LABEL_INSET,
    POLL,
    SEARCH_ICON_GAP,
    SEG_H,
    SEG_INSET,
    SEG_PAD,
    SEG_SIZE,
    SEG_SLIDE,
    SUPPORT_GAP,
    ease_out,
)
from .layout.window import CENTRED
from .library_parts import Section, forget_mouse_buttons
from .mark import MarkView
from .meetings_window import MeetingsSection
from .widgets import rounded
from .window import Hairline, Label, LyssnaWindow, TextButton, ink_left, place, text_frame_width

log = logging.getLogger("lyssna.ui.library")


class Segments(QWidget):
    """The switch: the sections' titles in one track, an accent capsule on the chosen one that
    slides to another in SEG_SLIDE seconds, easing out, and a soft capsule under the cursor on
    the others. `on_change(index)` runs when the user picks one. `tips` are the titles' tooltips
    (each with its key)."""

    def __init__(self, titles: list[str], on_change: Callable[[int], None], parent: QWidget, tips: list[str] | None = None):
        super().__init__(parent)
        self.titles = titles
        self.tips = tips or titles
        self.on_change = on_change
        self.font_ = theme.ui_font(SEG_SIZE, "medium")
        self.widths = [round(theme.text_width(t, self.font_)) + 2 * SEG_PAD for t in titles]
        self.lefts = [sum(self.widths[:i]) for i in range(len(self.widths))]
        self.selected = 0
        self.hover = -1
        self.pos_ = (self.lefts[0], self.widths[0])  # the capsule as drawn: (x, width)
        self.anim: QVariantAnimation | None = None
        self.setFixedSize(round(sum(self.widths)), round(SEG_H))
        self.setAccessibleName(" | ".join(titles))
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def index_at(self, x: float) -> int:
        return next((i for i, (left, w) in enumerate(zip(self.lefts, self.widths, strict=True)) if left <= x < left + w), -1)

    def select(self, index: int, animated: bool = True) -> None:
        if index == self.selected and self.anim is None:
            return
        self.selected = index
        target = (self.lefts[index], self.widths[index])
        self._stop()
        if not animated or not self.isVisible() or theme.reduce_motion():
            self.pos_ = target
            self.update()
            return
        start = self.pos_
        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(round(SEG_SLIDE * 1000))

        def step(t) -> None:
            k = ease_out(float(t))
            self.pos_ = (start[0] + (target[0] - start[0]) * k, start[1] + (target[1] - start[1]) * k)
            self.update()

        anim.valueChanged.connect(step)
        anim.finished.connect(self._finished)
        self.anim = anim
        anim.start()

    def _finished(self) -> None:
        self.anim = None
        self.pos_ = (self.lefts[self.selected], self.widths[self.selected])
        self.update()

    def _stop(self) -> None:
        if self.anim is not None:
            self.anim.stop()
            self.anim = None

    def set_hover(self, index: int) -> None:
        if index != self.hover:
            self.hover = index
            self.update()

    def mouseMoveEvent(self, ev) -> None:
        self.set_hover(self.index_at(ev.position().x()))
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.set_hover(-1)
        super().leaveEvent(ev)

    def mousePressEvent(self, ev) -> None:
        i = self.index_at(ev.position().x())
        if i >= 0 and i != self.selected:
            self.select(i)
            self.on_change(i)
        ev.accept()

    def event(self, ev) -> bool:
        if ev.type() == QEvent.Type.ToolTip:
            i = self.index_at(ev.pos().x())
            if i >= 0:
                QToolTip.showText(ev.globalPos(), self.tips[i], self)
            else:
                QToolTip.hideText()
            return True
        return super().event(ev)

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillPath(rounded(QRectF(self.rect()), SEG_H / 2), theme.fill_soft())
        if self.hover >= 0 and self.hover != self.selected:
            r = QRectF(self.lefts[self.hover] + SEG_INSET, SEG_INSET, self.widths[self.hover] - 2 * SEG_INSET,
                       SEG_H - 2 * SEG_INSET)
            p.fillPath(rounded(r, r.height() / 2), theme.content(LB.SWITCH_HOVER_ALPHA))
        x, w = self.pos_
        cap = QRectF(x + SEG_INSET, SEG_INSET, w - 2 * SEG_INSET, SEG_H - 2 * SEG_INSET)
        p.fillPath(rounded(cap, cap.height() / 2), theme.accent())
        for i, title in enumerate(self.titles):
            p.setPen(theme.on_accent() if i == self.selected else theme.content())
            theme.draw_text(p, QRectF(self.lefts[i], 0, self.widths[i], SEG_H), Qt.AlignmentFlag.AlignCenter, title, self.font_)
        p.end()


def shortcut_text(n: int) -> str:
    """How the system writes Command-n (Ctrl+n on Windows), for the switch's tooltips."""
    return QKeySequence(f"Ctrl+{n}").toString(QKeySequence.SequenceFormat.NativeText)


class LibraryWindow(LyssnaWindow):
    """The window. `history`, `vocabulary` and `meetings` are the stores (the shared ones unless
    a test or a preview gives its own); `now` the clock for "Today". `progress`, `on_start` and
    `on_open_folder` are the Meetings section's (see MeetingsSection). `section` is the one to
    open on, and `on_section(name)` is called whenever the section shown changes, so the app
    remembers it. The app sets `ctl` (the dictations' retry and dictation key)."""

    def __init__(self, *, history: history_mod.HistoryStore | None = None,
                 vocabulary: vocabulary_mod.Vocabulary | None = None, meetings: MeetingStore | None = None,
                 now: Callable[[], datetime] | None = None, progress: Callable[[str], float | None] | None = None,
                 on_start: Callable[[], object] | None = None, on_open_folder: Callable[[str], None] | None = None,
                 section: str = LB.DEFAULT_SECTION, on_section: Callable[[str], None] | None = None):
        super().__init__(LB.WINDOW_TITLE)
        self.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint, True)  # resizable, and it minimises as on the Mac
        self.dictations = DictationsSection(self, store=history, vocabulary=vocabulary, now=now)
        self.meetings = MeetingsSection(self, meetings, on_open_folder, progress=progress, now=now, on_start=on_start)
        self.dictionary = DictionarySection(self, vocabulary=vocabulary)
        self.sections: dict[str, Section] = {s.name: s for s in (self.dictations, self.meetings, self.dictionary)}
        for s in self.sections.values():
            s.hide()
            s.on_change = self._update_footer
        self._section = LB.resolve_section(section)
        self.on_section = on_section
        self.built = False
        self._laid: dict[str, tuple[int, int]] = {}  # the size each section was last laid out at
        self._footers: dict[str, str] = {}
        self._timer = QTimer(self)
        self._timer.setInterval(round(POLL * 1000))
        self._timer.timeout.connect(self.tick)

    @property
    def ctl(self):
        return self.dictations.ctl

    @ctl.setter
    def ctl(self, value) -> None:
        self.dictations.ctl = value

    @property
    def section(self) -> str:
        """The name of the section shown: "dictations", "meetings" or "dictionary"."""
        return self._section

    @property
    def current(self) -> Section:
        return self.sections[self._section]

    # -- showing -------------------------------------------------------------------------

    def show(self, section: str | None = None) -> None:
        """Bring the window up (building it the first time), fresh from the stores, on
        `section` or on the one it showed last."""
        self.prepare()
        if section is not None:
            self.select(section, animated=False)
        if not self.isVisible():
            self.place_on_screen(CENTRED)  # centred on the screen under the mouse, as the Mac window opens
        self.setVisible(True)
        self.raise_()
        self.activateWindow()
        host.window.activate_app()
        forget_mouse_buttons(self)  # a button release lost before never outlives a reopen (only when none is down)
        self._timer.start()

    def show_meeting(self, meeting_id: str = "") -> None:
        """Open the window on Meetings, on one meeting (the toast's Open), or with none given on
        the meeting being recorded or written, if there is one. A search that would hide it is
        cleared."""
        self.prepare()
        self.select("meetings", animated=False)
        target = meeting_id or self.meetings.active_meeting()
        if target and self.meetings.reveal(target):
            self._sync_field()
        self.show()

    def prepare(self) -> None:
        """Build the window if needed and fill every section from its store, without putting it
        on screen. All three are made at once, so switching later is instant."""
        if not self.built:
            self._build()
        for s in self.sections.values():
            s.prepare()
        self._apply_section(animated=False)
        self._layout()

    def closeEvent(self, ev) -> None:
        self._timer.stop()
        for s in self.sections.values():
            s.closing()
        super().closeEvent(ev)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._layout()

    def tick(self) -> None:
        for s in self.sections.values():
            s.tick()

    # -- building ------------------------------------------------------------------------

    def _build(self) -> None:
        self.built = True
        self.setMinimumSize(round(LB.MIN_W), round(LB.MIN_H))
        self.resize(round(LB.W), round(LB.H))

        self.mark = MarkView(LB.MARK_H, self)
        tips = [f"{title}  {shortcut_text(i + 1)}" for i, title in enumerate(LB.SECTION_TITLES)]
        self.switch = Segments(list(LB.SECTION_TITLES), lambda i: self.select(LB.SECTIONS[i]), self, tips)
        self.search_box = FieldBox(self, icon="magnifyingglass")
        self.search_field = LineField(LB.SEARCH_HINTS[self._section], self.search_box)
        self.search_field.textChanged.connect(self._search_changed)
        self.sep_top = Hairline(self)

        self.sep_bottom = Hairline(self)
        self.footer_label = Label("", self, size=LB.FOOTER_SIZE, color=theme.content_dim)
        self.support_label = Label(support.HISTORY_LINE, self, size=LB.FOOTER_SIZE, color=theme.content_dim)
        self.support_button = TextButton(support.HISTORY_ACTION, self, size=LB.FOOTER_SIZE, link=True,
                                         symbol=support.SYMBOL, clicked=self.open_support)
        # Regular weight, like the sentence beside it.
        self.clear_button = TextButton("Clear History…", self, size=LB.FOOTER_SIZE, weight="regular",
                                       clicked=lambda: self.dictations.clear_history())

        self.shortcuts: dict[str, QShortcut] = {}
        for i, name in enumerate(LB.SECTIONS):
            sc = QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self)
            sc.activated.connect(lambda name=name: self.select(name))
            self.shortcuts[name] = sc
        self.shortcuts["find"] = QShortcut(QKeySequence.StandardKey.Find, self)
        self.shortcuts["find"].activated.connect(self.focus_search)
        self.restyle()

    def restyle(self) -> None:
        if not self.built:
            return
        self.search_field.restyle()
        for s in self.sections.values():
            s.restyle()

    # -- the sections --------------------------------------------------------------------

    def select(self, name: str, animated: bool = True) -> None:
        """Show the section `name`. The window keeps its size and place; the section keeps its
        scroll, its selection and its query, and the search field shows that query again."""
        name = LB.resolve_section(name)
        if name != self._section:
            if self.built:
                self.current.leaving()
            self._section = name
            if self.on_section is not None:
                self.on_section(name)
        if self.built:
            self._apply_section(animated)

    def _apply_section(self, animated: bool) -> None:
        target = self.current
        focus = self.focusWidget()
        for s in self.sections.values():
            s.setVisible(s is target)
        self._fit(target)
        self.switch.select(LB.section_index(self._section), animated=animated)
        self._sync_field()
        target.tick()  # anything that changed while it was out of sight
        if focus is not self.search_field:
            target.setFocus(Qt.FocusReason.OtherFocusReason)  # the arrows choose a meeting from here
        self._update_footer()

    def _fit(self, s: Section) -> None:
        """Lay `s` out for its size, unless it already was (switching back is instant)."""
        size = (s.width(), s.height())
        if s.built and self._laid.get(s.name) != size:
            self._laid[s.name] = size
            s._layout()

    def _sync_field(self) -> None:
        """The search field shows the section's own query and says what it searches."""
        target = self.current
        self.search_field.blockSignals(True)
        if self.search_field.text() != target.query:
            self.search_field.setText(target.query)
        self.search_field.setPlaceholderText(LB.SEARCH_HINTS[self._section])
        self.search_field.blockSignals(False)

    def _search_changed(self, text: str) -> None:
        self.current.set_query(text)

    def focus_search(self) -> None:
        self.search_field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_field.selectAll()

    def open_support(self) -> None:
        support.open_support("history")

    def keyPressEvent(self, ev) -> None:
        # The arrows choose a meeting from the search field too, as they did in the Meetings window.
        if ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self._section == "meetings" \
                and self.focusWidget() is self.search_field:
            self.meetings.keyPressEvent(ev)
            if ev.isAccepted():
                return
        super().keyPressEvent(ev)

    # -- layout --------------------------------------------------------------------------

    def _layout(self) -> None:
        if not self.built:
            return
        w, h = float(self.width()), float(self.height())

        # The top bar: the mark, the switch after it, the search field at the right.
        self.mark.move(round(LB.EDGE), round((LB.BAR_H - self.mark.height()) / 2))
        sx = LB.EDGE + self.mark.width() + LB.MARK_TO_SWITCH
        self.switch.move(round(sx), round((LB.BAR_H - SEG_H) / 2))
        room = w - LB.EDGE - (sx + self.switch.width() + LB.SWITCH_TO_SEARCH)
        sw = max(LB.SEARCH_MIN_W, min(LB.SEARCH_W, room))
        self.search_box.setGeometry(round(w - LB.EDGE - sw), round((LB.BAR_H - LB.FIELD_H) / 2), round(sw), round(LB.FIELD_H))
        text_x = FIELD_PAD + LB.SEARCH_ICON_BOX + SEARCH_ICON_GAP - LABEL_INSET  # QLineEdit keeps its text 2 px in, like the Mac's cell
        fh = self.search_field.sizeHint().height()
        self.search_field.setGeometry(round(text_x), round((LB.FIELD_H - fh) / 2), round(sw - text_x - FIELD_PAD), fh)
        self.sep_top.setGeometry(0, round(LB.BAR_H), round(w), 1)

        # The section between the bar and the footer: all three in the same place.
        top = LB.BAR_H + 1
        footer_top = h - LB.FOOTER_H
        for s in self.sections.values():
            s.setGeometry(0, round(top), round(w), round(max(0.0, footer_top - top)))
        self._fit(self.current)

        self.sep_bottom.setGeometry(0, round(footer_top), round(w), 1)
        self._layout_footer()

    def _update_footer(self) -> None:
        """The footer for the section shown: its sentence, its bulk action, the heart link."""
        if not self.built:
            return
        self._footers = {name: s.footer_text() for name, s in self.sections.items()}
        self.footer_label.set_text(self._footers[self._section])
        dictations = self._section == "dictations"
        self.clear_button.setVisible(dictations)
        self.clear_button.setEnabled(self.dictations.has_entries)
        self._layout_footer()

    def _layout_footer(self) -> None:
        w, h = float(self.width()), float(self.height())
        footer_top = h - LB.FOOTER_H
        mid = footer_top + LB.FOOTER_H / 2
        _, lh = self.footer_label.fit()
        place(self.footer_label, LB.EDGE - ink_left(self.footer_label.font(), self.footer_label.value()), mid - lh / 2)
        self.clear_button.resize(self.clear_button.sizeHint())
        cbw, cbh = self.clear_button.width(), self.clear_button.height()
        # Its frame reaches past the edge, so its centred title ends about on it.
        place(self.clear_button, w - LB.EDGE - cbw + 2 * LABEL_INSET, mid - cbh / 2)

        # The heart link in the middle, the same place in every section: with its sentence when
        # that fits beside the longest left sentence and the bulk action, else the link alone.
        shown = self.dictations.support_shown
        font = self.footer_label.font()
        left = LB.EDGE + max((text_frame_width(theme.text_width(t, font)) for t in self._footers.values()), default=0)
        right = w - LB.EDGE - cbw
        self.support_button.setText(support.HISTORY_ACTION)
        self.support_button.resize(self.support_button.sizeHint())
        _, slh = self.support_label.fit()
        full = self.support_label.exact_width() + SUPPORT_GAP + self.support_button.width()
        with_line = (w - full) / 2 >= left + LB.FOOTER_GAP and (w + full) / 2 <= right - LB.FOOTER_GAP
        self.support_label.setVisible(shown and with_line)
        self.support_button.setVisible(shown)
        if not shown:
            return
        if with_line:
            x = (w - full) / 2
            place(self.support_label, x, mid - slh / 2)
            bh = self.support_button.height()
            place(self.support_button, x + self.support_label.exact_width() + SUPPORT_GAP, mid - bh / 2)
        else:
            self.support_button.setText(support.MENU_TITLE)
            self.support_button.resize(self.support_button.sizeHint())
            bw, bh = self.support_button.width(), self.support_button.height()
            place(self.support_button, math.floor((w - bw) / 2), mid - bh / 2)


# -- previews (python -m lyssna.ui.preview) -------------------------------------------------
#
# Real stores in a fresh temporary folder (never the user's), with one fixed clock, so the
# shots are the same every time. The old History and Meetings previews keep their names and
# now show this window on that section.

_PREVIEW_NOW = datetime(2026, 11, 28, 17, 10)  # a Saturday, local time

_PREVIEW_ENTRIES = (  # (days ago, hour, minute, text, original)
    (0, 15, 42, "Can you send the updated deck to Mattias before the call? He wants to check the numbers on slide four.",
     "can you send the updated deck to matias before the call he wants to check the numbers on slide four"),
    (0, 11, 8, "Booked the train to Uppsala for Thursday morning. Back the same evening.", ""),
    (0, 9, 30, "Notes from the standup. The build is green again after the font fix. Parakeet is now the default "
               "on Apple silicon and the cleanup model stays under two seconds on every machine we tried. Next we "
               "look at the Windows installer, the history window and the dictionary tab, then the side by side "
               "comparison with the Mac app. Kokoro needs one more pass on long sentences. Someone should also look "
               "at why the pill flickers when the screen sleeps, and we still owe the design review a short write-up.",
     ""),
    (1, 18, 5, "Thanks, that works for me. Let's keep the meeting at three.", ""),
    (1, 10, 12, "Remind me to call the dentist tomorrow.", ""),
    (4, 14, 20, "The quarterly summary is in the shared folder.", ""),
)


class _PreviewStore(history_mod.HistoryStore):
    """The store with totals worth looking at (past the support line's threshold)."""

    def stats(self) -> dict:
        return {"words_this_week": 1204, "words_total": 18930, "dictations": 412, "minutes": 0.0, "wpm": 0}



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

_OTHER_MEETINGS = (  # (days ago, hour, minute, title, minutes, status, the first words)
    (0, 11, 0, "Design review: settings window", 52, DONE, "Let's go through the settings window screen by screen."),
    (1, 16, 30, "Hiring debrief", 28, DONE, "I liked her answer on the system design question a lot."),
    (1, 9, 15, "Weekly planning", 41, DONE, "Three things this week, and the release is the big one."),
    (3, 14, 0, "Customer call with Nordbank, the support team and their new operations lead", 47, DONE,
     "Thanks for making the time, we have about forty minutes."),
    (4, 10, 5, "", 12, FAILED, ""),
)


def _turns(script) -> list[dict]:
    turns = []
    for i, (speaker, start, text) in enumerate(script):
        nxt = script[i + 1][1] if i + 1 < len(script) else start + 6
        turns.append({"speaker": speaker, "start": float(start), "end": float(max(start + 1, nxt - 1)), "text": text})
    return turns


def _preview_meetings(folder, *, meetings: bool = True, writing: bool = False,
                      nobody: bool = False) -> tuple[MeetingStore, Callable[[], datetime]]:
    from datetime import timedelta

    clock_ = {"t": _PREVIEW_NOW.astimezone()}
    store = MeetingStore(directory=folder, now=lambda: clock_["t"])
    if meetings:
        short = _turns(_PRODUCT_SYNC[:8])
        for days_ago, hour, minute, title, minutes, status, first in reversed(_OTHER_MEETINGS):
            clock_["t"] = (_PREVIEW_NOW - timedelta(days=days_ago)).replace(hour=hour, minute=minute).astimezone()
            m = store.create(title)
            store.update(m.id, seconds=minutes * 60)
            if status == FAILED:
                store.fail(m.id, "The meeting's recording is missing.")
            else:
                store.finish(m.id, [dict(short[0], text=first), *short[1:]], {"s1": "Maya", "s2": "Jonas"})
        clock_["t"] = _PREVIEW_NOW.replace(hour=15, minute=30).astimezone()
        m = store.create("Product sync")
        store.update(m.id, seconds=35 * 60 + 12)
        store.finish(m.id, _turns(_PRODUCT_SYNC), {"s1": "Maya", "s2": "Jonas"})
        if writing:
            clock_["t"] = _PREVIEW_NOW.replace(hour=16, minute=20).astimezone()
            w = store.create("Roadmap check-in")
            store.update(w.id, seconds=38 * 60, status=PROCESSING)
        if nobody:  # a few seconds, and nobody heard
            clock_["t"] = _PREVIEW_NOW.replace(hour=16, minute=52).astimezone()
            n = store.create("")
            store.update(n.id, seconds=6)
            store.finish(n.id, [], {})
    clock_["t"] = _PREVIEW_NOW.astimezone()
    return store, lambda: clock_["t"]


def _preview_history(folder, entries: bool, terms: bool):
    from datetime import timedelta

    from ..dictation.types import DictationResult

    clock = {"t": _PREVIEW_NOW.astimezone()}
    store = (_PreviewStore if entries else history_mod.HistoryStore)(
        path=folder / "history.json", days=lambda: 30, now=lambda: clock["t"])
    vocab = vocabulary_mod.Vocabulary(path=folder / "vocabulary.json")
    if entries:
        for days_ago, hour, minute, text, raw in reversed(_PREVIEW_ENTRIES):
            clock["t"] = (_PREVIEW_NOW - timedelta(days=days_ago)).replace(hour=hour, minute=minute).astimezone()
            store.add(DictationResult(text=text, raw=raw or text.lower(), source="model", transcriber="parakeet",
                                      cleaner="s1-mini", audio_seconds=2.0, seconds={}, words=len(text.split())))
        clock["t"] = _PREVIEW_NOW.astimezone()
    if terms:
        vocab.add("Parakeet")
        vocab.learn("Matias", "Mattias")
        vocab.learn("Mathias", "Mattias")
        vocab.used("Mattias Mattias")
        vocab.add("Uppsala")
        vocab.learn("cocoro", "Kokoro")
    return store, vocab


def _preview_window(section: str = "dictations", *, entries: bool = True, terms: bool = True, meetings: bool = True,
                    writing: bool = False, nobody: bool = False, width: float = LB.W, height: float = LB.H,
                    supporter: bool = True) -> LibraryWindow:
    import tempfile
    from pathlib import Path
    from unittest import mock

    folder = Path(tempfile.mkdtemp(prefix="lyssna-library-preview-"))
    store, vocab = _preview_history(folder, entries, terms)
    meeting_store, now = _preview_meetings(folder / "meetings", meetings=meetings, writing=writing, nobody=nobody)
    w = LibraryWindow(history=store, vocabulary=vocab, meetings=meeting_store, now=now, progress=lambda _id: 0.4,
                      on_start=lambda: None, on_open_folder=lambda _id: None, section=section)
    with mock.patch.object(support, "SITE_URL", "https://example.test" if supporter else ""):
        w.prepare()
    w.resize(round(width), round(height))
    w._layout()
    return w


def _first_row(w: LibraryWindow):
    from .history_window import DictationRow

    return next(i for i in w.dictations.items if isinstance(i, DictationRow))


def _dictation_rows(w: LibraryWindow) -> list:
    from .history_window import DictationRow

    return [i for i in w.dictations.items if isinstance(i, DictationRow)]


# The History window's previews, now the Dictations and Dictionary sections.

def _preview_expanded() -> QWidget:
    w = _preview_window(supporter=False)
    d = w.dictations
    rows = _dictation_rows(w)
    long_row = next(r for r in rows if len(r.entry.text) > 300)
    d._expanded.add(long_row.entry_id)
    d._originals.add(rows[0].entry_id)
    d._rebuild_list()
    return w


def _preview_learned() -> QWidget:
    from .layout.history import learned_text

    w = _preview_window(supporter=False)
    row = _first_row(w)
    w.dictations._learned[row.entry_id] = learned_text(["Mattias"])
    w.dictations._rebuild_list()
    return w


def _preview_hover() -> QWidget:
    w = _preview_window(supporter=False)
    _first_row(w).set_hover(True)
    rows = _dictation_rows(w)
    rows[1].set_hover(True)
    rows[1].copy.set_icon("checkmark")  # just copied
    rows[1].more.set_hover(True)
    return w


class _Composite(QWidget):
    """A window with a menu drawn over it where it would pop up (a menu is its own window, so
    a shot of the window alone would not show it)."""

    def __init__(self, base: QWidget, overlay: QWidget, at: QPoint):
        super().__init__()
        self.base, self.overlay, self.at = base, overlay, at
        self.resize(max(base.width(), at.x() + overlay.width()), max(base.height(), at.y() + overlay.height()))

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.drawPixmap(0, 0, _sharp(self.base))
        p.drawPixmap(self.at, _sharp(self.overlay))
        p.end()


def _sharp(widget: QWidget):
    """The widget as a pixmap at twice its size, as the shots are taken."""
    from PySide6.QtGui import QPixmap

    pm = QPixmap(widget.size() * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    widget.render(pm, QPoint(0, 0))
    return pm


def _preview_more_menu() -> QWidget:
    w = _preview_window(supporter=False)
    row = _first_row(w)
    row.set_hover(True)
    row.more.set_hover(True)
    menu = w.dictations._more_menu(row.entry)
    menu.ensurePolished()
    menu.adjustSize()
    at = row.more.mapTo(w, QPoint(0, row.more.height() + 4))
    return _Composite(w, menu, at)


def _preview_fix() -> QWidget:
    w = _preview_window(supporter=False)
    d = w.dictations
    row = _first_row(w)
    d.fix_word(row.entry_id)
    row = d._row(row.entry_id)
    row.edit_field.setPlainText(row.entry.text.replace("Mattias", "Matias"))
    d._layout_list()
    row.edit_box.set_focused(True)
    return w


def _preview_search(query: str, section: str = "dictations") -> QWidget:
    w = _preview_window(section, supporter=False)
    w.search_field.setText(query)
    w.search_box.set_focused(True)
    return w


def _preview_dictionary(terms: bool = True, note: str = "") -> QWidget:
    from .history_window import TermRow

    w = _preview_window("dictionary", supporter=False, terms=terms)
    if note:
        w.dictionary._add_note = note
        w.dictionary._layout()
    if terms:
        next(i for i in w.dictionary.items if isinstance(i, TermRow)).set_hover(True)
    return w


# The Meetings window's previews, now the Meetings section.

def _meetings(**kw) -> LibraryWindow:
    return _preview_window("meetings", **kw)


def _preview_meetings_hover() -> QWidget:
    w = _meetings()
    w.meetings.rows()[2].set_hover(True)
    w.meetings.title_view.hovered = True
    return w


def _preview_row_menu() -> QWidget:
    w = _meetings()
    m = w.meetings
    row = m.rows()[2]
    m.select(row.meeting_id)
    row = m._row(row.meeting_id)
    row.set_hover(True)
    menu = m._row_menu(row.meeting)
    menu.ensurePolished()
    menu.adjustSize()
    at = row.mapTo(w, QPoint(round(ML.ROW_PAD_X + 40), round(row.height() / 2)))  # where it was clicked
    return _Composite(w, menu, at)


def _preview_meeting_more_menu() -> QWidget:
    """The chosen meeting's "…" menu, open under its button."""
    w = _meetings()
    m = w.meetings
    menu = m._more_menu()
    menu.ensurePolished()
    menu.adjustSize()
    at = m.more_button.mapTo(w, QPoint(0, m.more_button.height() + 4))
    return _Composite(w, menu, at)


def _preview_row_rename() -> QWidget:
    w = _meetings()
    w.meetings.rename_in_list(w.meetings.rows()[1].meeting_id)
    return w


def _preview_rename_speaker() -> QWidget:
    w = _meetings()
    w.meetings.edit_speaker("s3")
    w.meetings.speaker_field.setText("Lena")
    w.meetings.speaker_box.set_focused(True)
    return w


def _preview_rename_title() -> QWidget:
    w = _meetings()
    w.meetings.edit_title()
    w.meetings.title_box.set_focused(True)
    return w


def _preview_failed() -> QWidget:
    w = _meetings()
    w.meetings.select(w.meetings.rows()[-1].meeting_id)
    return w


def _preview_scrolled() -> QWidget:
    from PySide6.QtWidgets import QApplication

    w = _meetings()
    QApplication.processEvents()  # the scroll range follows the view's final height
    bar = w.meetings.transcript.verticalScrollBar()
    bar.setValue(bar.maximum())
    return w


# The one window: each section at the default size, empty (a first-time user), at the
# narrowest, and the switch under the cursor.

def _preview_first_time(section: str) -> QWidget:
    return _preview_window(section, entries=False, terms=False, meetings=False, supporter=False)


def _preview_narrow(section: str) -> QWidget:
    return _preview_window(section, width=LB.MIN_W, height=LB.MIN_H)


def _preview_switch_hover() -> QWidget:
    w = _preview_window()
    w.switch.set_hover(LB.section_index("meetings"))
    return w


PREVIEWS = {
    "library.dictations": lambda: _preview_window("dictations"),
    "library.meetings": lambda: _preview_window("meetings"),
    "library.dictionary": lambda: _preview_window("dictionary"),
    "library.dictations-empty": lambda: _preview_first_time("dictations"),
    "library.meetings-empty": lambda: _preview_first_time("meetings"),
    "library.dictionary-empty": lambda: _preview_first_time("dictionary"),
    "library.narrow-dictations": lambda: _preview_narrow("dictations"),
    "library.narrow-meetings": lambda: _preview_narrow("meetings"),
    "library.narrow-dictionary": lambda: _preview_narrow("dictionary"),
    "library.switch-hover": _preview_switch_hover,
    "history.dictations": lambda: _preview_window("dictations"),
    "history.expanded": _preview_expanded,
    "history.learned": _preview_learned,
    "history.hover": _preview_hover,
    "history.more-menu": _preview_more_menu,
    "history.fix": _preview_fix,
    "history.search": lambda: _preview_search("mattias"),
    "history.search-none": lambda: _preview_search("nothing like it"),
    "history.empty": lambda: _preview_window(entries=False, supporter=False),
    "history.dictionary": _preview_dictionary,
    "history.dictionary-empty": lambda: _preview_dictionary(terms=False),
    "history.dictionary-too-long": lambda: _preview_dictionary(note="That is too long for the dictionary."),
    "history.wide": lambda: _preview_window(width=1360.0, height=820.0),
    "meetings.transcript": _meetings,
    "meetings.end": _preview_scrolled,
    "meetings.hover": _preview_meetings_hover,
    "meetings.row-menu": _preview_row_menu,
    "meetings.more-menu": _preview_meeting_more_menu,
    "meetings.row-rename": _preview_row_rename,
    "meetings.empty": lambda: _meetings(meetings=False),
    "meetings.writing": lambda: _meetings(writing=True),
    "meetings.nobody": lambda: _meetings(nobody=True),
    "meetings.search": lambda: _preview_search("pricing", "meetings"),
    "meetings.rename-speaker": _preview_rename_speaker,
    "meetings.rename-title": _preview_rename_title,
    "meetings.failed": _preview_failed,
    "meetings.narrow": lambda: _meetings(width=LB.MIN_W, height=LB.MIN_H),
    "meetings.wide": lambda: _meetings(width=1360.0, height=820.0),
}
