"""The one window for dictations, meetings and the dictionary (lyssna/ui/library_window.py), built
offscreen and never shown: what stays the same when the section changes (the top bar, the
footer, the window's size and place), what each section keeps (its scroll, its selection, its
query), the keys, and the pieces every section draws with the same code. The stores live under
the per-test temp dir."""

import itertools
from datetime import datetime, timedelta, timezone

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence

from lyssna.dictation.history import HistoryStore
from lyssna.dictation.types import DictationResult
from lyssna.dictation.vocabulary import Vocabulary
from lyssna.meeting.store import MeetingStore
from lyssna.ui import library_parts, theme
from lyssna.ui import library_window as LW
from lyssna.ui import meetings_window as MW
from lyssna.ui.layout import library as LB

TZ = timezone(timedelta(hours=1))
NOW = datetime(2026, 11, 28, 17, 0, tzinfo=TZ)
TURNS = [{"speaker": "s1", "start": 2.0, "end": 9.5, "text": "Shall we start with the budget?"},
         {"speaker": "me", "start": 10.0, "end": 12.0, "text": "Yes, I have the numbers."}]


class Clock:
    def __init__(self):
        self.t = NOW

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def stores(tmp_path, clock):
    return (HistoryStore(days=lambda: 30, now=clock), Vocabulary(),
            MeetingStore(directory=tmp_path / "meetings", now=clock))


@pytest.fixture
def make(qapp, stores, clock):
    made = []

    def build(**kw):
        history, vocab, meetings = stores
        w = LW.LibraryWindow(history=history, vocabulary=vocab, meetings=meetings, now=clock, **kw)
        made.append(w)
        w.prepare()
        return w

    yield build
    for w in made:
        w.close()
        w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def dictate(stores, clock, text, when):
    clock.t = when
    stores[0].add(DictationResult(text=text, raw=text.lower(), source="model", transcriber="parakeet", cleaner="s1-mini",
                                  audio_seconds=2.0, seconds={}, words=len(text.split())))
    clock.t = NOW


def meeting(stores, clock, title, when):
    clock.t = when
    m = stores[2].create(title)
    stores[2].update(m.id, seconds=600)
    stores[2].finish(m.id, TURNS)
    clock.t = NOW
    return m.id


def full(stores, clock, n=40):
    """Enough dictations and meetings that both lists scroll."""
    for i in range(n):
        dictate(stores, clock, f"Dictation {i}, long enough to take a line or two in the feed. " * 3,
                NOW - timedelta(minutes=30 * (n - i)))
        meeting(stores, clock, f"Meeting {i}", NOW - timedelta(hours=2 * (n - i)))


# -- one window ------------------------------------------------------------------------------


def test_one_window_with_three_sections(make):
    w = make()
    assert w.windowTitle() == "Lyssna"
    assert (w.width(), w.height()) == (LB.W, LB.H)
    assert (w.minimumWidth(), w.minimumHeight()) == (LB.MIN_W, LB.MIN_H)
    assert w.maximumWidth() > LB.W  # resizable
    assert w.switch.titles == ["Dictations", "Meetings", "Dictionary"]
    assert w.section == "dictations" and not w.dictations.isHidden()
    assert w.meetings.isHidden() and w.dictionary.isHidden()
    for s in w.sections.values():  # all three in the same place, between the bar and the footer
        assert s.geometry() == w.dictations.geometry()
    assert w.dictations.y() == LB.BAR_H + 1 and w.dictations.y() + w.dictations.height() == w.height() - LB.FOOTER_H


def test_the_top_bar_and_the_footer_do_not_move_between_sections(make, stores, clock, monkeypatch):
    from lyssna import support

    monkeypatch.setattr(support, "SITE_URL", "https://example.test")
    full(stores, clock)
    monkeypatch.setattr(HistoryStore, "stats", lambda self: {"words_this_week": 10, "words_total": 5000, "dictations": 40})
    w = make()

    def chrome():
        return [v.geometry() for v in (w.mark, w.switch, w.search_box, w.search_field, w.sep_top, w.sep_bottom,
                                       w.footer_label.parentWidget(), w.support_button)] + [w.footer_label.x()]

    first = chrome()
    for name in ("meetings", "dictionary", "dictations"):
        w.select(name)
        assert chrome() == first, name
    assert not w.support_button.isHidden()


def test_switching_keeps_size_place_scroll_and_selection(make, stores, clock):
    full(stores, clock)
    w = make()
    w.show()  # a scroll range is only kept up to date on screen
    w.resize(1100, 760)
    w.move(140, 90)
    QCoreApplication.processEvents()
    place = (w.x(), w.y(), w.width(), w.height())
    feed = w.dictations.scroll.verticalScrollBar()
    assert feed.maximum() > 300
    feed.setValue(300)
    w.select("meetings")
    m = w.meetings
    chosen = m.rows()[5].meeting_id
    m.select(chosen)
    m.list_scroll.verticalScrollBar().setValue(120)
    w.select("dictionary")
    w.select("dictations")
    assert feed.value() == 300
    w.select("meetings")
    assert m.selected_id() == chosen and m.list_scroll.verticalScrollBar().value() == 120
    QCoreApplication.processEvents()
    assert (w.x(), w.y(), w.width(), w.height()) == place
    w.hide()


def test_switching_is_instant_and_rebuilds_nothing(make, stores, clock):
    import time

    full(stores, clock)
    w = make()
    for name in LB.SECTIONS:  # each laid out once at this size
        w.select(name)
    rows = {name: list(s.items) for name, s in w.sections.items()}
    t0 = time.perf_counter()
    for name in ("meetings", "dictionary", "dictations", "meetings"):
        w.select(name, animated=False)
    assert time.perf_counter() - t0 < 0.1
    assert {name: list(s.items) for name, s in w.sections.items()} == rows


def test_the_window_opens_on_the_section_it_is_given_and_says_when_it_changes(make):
    said = []
    w = make(section="dictionary", on_section=said.append)
    assert w.section == "dictionary" and not w.dictionary.isHidden() and w.switch.selected == 2
    w.select("dictionary")
    assert said == []  # nothing changed
    w.switch.on_change(1)  # a click on Meetings
    w.select("dictations")
    assert said == ["meetings", "dictations"]
    assert make(section="nonsense").section == "dictations"


def test_show_meeting_opens_meetings_on_the_meeting(make, stores, clock, monkeypatch):
    a = meeting(stores, clock, "Alpha", NOW - timedelta(hours=2))
    meeting(stores, clock, "Beta", NOW - timedelta(hours=1))
    w = make()
    monkeypatch.setattr(w, "show", lambda section=None: None)
    w.select("meetings")
    w.search_field.setText("beta")
    w.select("dictations")
    w.show_meeting(a)
    assert w.section == "meetings" and w.meetings.selected_id() == a
    assert w.search_field.text() == "" and w.meetings.query == ""  # the search that hid it is gone


def test_show_meeting_without_one_finds_the_meeting_being_recorded(make, stores, clock, monkeypatch):
    meeting(stores, clock, "Done", NOW - timedelta(hours=2))
    clock.t = NOW - timedelta(minutes=5)
    live = stores[2].create("Live")
    clock.t = NOW
    meeting(stores, clock, "Newest", NOW - timedelta(minutes=1))
    w = make()
    monkeypatch.setattr(w, "show", lambda section=None: None)
    w.show_meeting()
    assert w.meetings.selected_id() == live.id


# -- search ------------------------------------------------------------------------------------


def test_the_search_searches_the_section_shown_and_each_keeps_its_own(make, stores, clock):
    dictate(stores, clock, "Lunch with Mattias.", NOW - timedelta(hours=1))
    dictate(stores, clock, "Ship the build.", NOW - timedelta(minutes=30))
    meeting(stores, clock, "Budget", NOW - timedelta(hours=3))
    meeting(stores, clock, "Hiring", NOW - timedelta(hours=2))
    w = make()
    assert w.search_field.placeholderText() == "Search dictations"
    w.search_field.setText("mattias")
    assert [i.entry.text for i in w.dictations.items if i.kind == "dictation"] == ["Lunch with Mattias."]
    w.select("meetings")
    assert w.search_field.text() == "" and w.search_field.placeholderText() == "Search meetings"
    assert len(w.meetings.rows()) == 2  # the dictations' query does not reach the meetings
    w.search_field.setText("hiring")
    assert [r.title for r in w.meetings.rows()] == ["Hiring"]
    w.select("dictionary")
    assert w.search_field.text() == "" and w.search_field.placeholderText() == "Search words"
    w.select("dictations")
    assert w.search_field.text() == "mattias"  # its own query, back
    assert [i.entry.text for i in w.dictations.items if i.kind == "dictation"] == ["Lunch with Mattias."]
    w.select("meetings")
    assert w.search_field.text() == "hiring" and [r.title for r in w.meetings.rows()] == ["Hiring"]


def test_command_f_goes_to_the_search_in_every_section(make, stores, clock):
    w = make()
    find = w.shortcuts["find"]
    assert find.key() == QKeySequence(QKeySequence.StandardKey.Find)
    for name in LB.SECTIONS:
        w.select(name)
        w.search_field.setText(f"q {name}")
        w.setFocus()
        find.activated.emit()
        assert w.focusWidget() is w.search_field and w.search_field.selectedText() == f"q {name}"


def test_the_arrows_in_the_search_choose_a_meeting(make, stores, clock):
    meeting(stores, clock, "A", NOW - timedelta(hours=2))
    b = meeting(stores, clock, "B", NOW - timedelta(hours=1))
    w = make(section="meetings")
    first = w.meetings.selected_id()
    w.search_field.setFocus()
    w.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier))
    assert w.meetings.selected_id() != first
    w.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier))
    assert w.meetings.selected_id() == b == first


# -- keys -----------------------------------------------------------------------------------------


def test_command_1_2_3_switch_sections(make):
    w = make()
    for n, name in enumerate(LB.SECTIONS, start=1):
        assert w.shortcuts[name].key() == QKeySequence(f"Ctrl+{n}")  # Command on the Mac
    w.shortcuts["dictionary"].activated.emit()
    assert w.section == "dictionary" and w.switch.selected == 2
    w.shortcuts["meetings"].activated.emit()
    assert w.section == "meetings" and not w.meetings.isHidden() and w.dictionary.isHidden()
    w.shortcuts["dictations"].activated.emit()
    assert w.section == "dictations"
    assert "Meetings" in w.switch.tips[1] and LW.shortcut_text(2) in w.switch.tips[1]


def test_leaving_meetings_keeps_a_name_being_typed(make, stores, clock):
    mid = meeting(stores, clock, "Budget", NOW - timedelta(hours=1))
    w = make(section="meetings")
    w.meetings.rename_in_list(mid)
    w.meetings._row(mid).edit_field.setText("Budget review")
    w.select("dictations")
    assert stores[2].get(mid).title == "Budget review" and w.meetings._renaming is None


# -- the switch, the narrow window ------------------------------------------------------------------


def test_the_switch_shows_where_the_cursor_is(make):
    w = make()
    s = w.switch
    assert s.index_at(s.lefts[1] + 5) == 1 and s.index_at(-1) == -1
    s.set_hover(1)
    assert s.hover == 1
    picked = []
    s.on_change = picked.append
    s.leaveEvent(QEvent(QEvent.Type.Leave))
    assert s.hover == -1


@pytest.mark.parametrize("fonts", ["mac", "windows"])
def test_the_top_bar_fits_at_the_narrowest_in_both_fonts(qapp, stores, clock, fonts):
    theme.use_fonts(fonts)
    try:
        history, vocab, meetings = stores
        w = LW.LibraryWindow(history=history, vocabulary=vocab, meetings=meetings, now=clock)
        w.prepare()
        w.resize(round(LB.MIN_W), round(LB.MIN_H))
        w._layout()
        switch_end = w.switch.x() + w.switch.width()
        assert switch_end + LB.SWITCH_TO_SEARCH <= w.search_box.x()
        assert w.search_box.width() >= LB.SEARCH_W - 1  # it has its full width even then
        assert w.search_box.x() + w.search_box.width() == round(LB.MIN_W - LB.EDGE)
        w.close()
        w.deleteLater()
    finally:
        theme.use_fonts(None)


@pytest.mark.parametrize("fonts", ["mac", "windows"])
def test_the_footer_fits_at_the_narrowest(make, stores, clock, monkeypatch, fonts):
    from lyssna import support

    monkeypatch.setattr(support, "SITE_URL", "https://example.test")
    monkeypatch.setattr(HistoryStore, "stats", lambda self: {"words_this_week": 10, "words_total": 5000, "dictations": 40})
    dictate(stores, clock, "Something.", NOW)
    theme.use_fonts(fonts)
    try:
        w = make()
        for width in (LB.MIN_W, LB.W):
            w.resize(round(width), round(LB.H))
            w._layout()
            for name in LB.SECTIONS:
                w.select(name)
                parts = [v.geometry() for v in (w.footer_label, w.support_label, w.support_button, w.clear_button)
                         if not v.isHidden()]
                for a, b in itertools.pairwise(parts):
                    assert a.x() + a.width() < b.x(), (width, name)
                assert parts[-1].x() + parts[-1].width() <= width
        assert not w.support_label.isHidden()  # at the usual width the sentence still has room
    finally:
        theme.use_fonts(None)


def test_the_meetings_section_keeps_its_narrow_layout(make, stores, clock):
    meeting(stores, clock, "A title long enough to be cut where the list ends, and then some more", NOW - timedelta(hours=1))
    w = make(section="meetings")
    w.resize(round(LB.MIN_W), round(LB.MIN_H))
    w._layout()
    m = w.meetings
    assert m.list_scroll.width() == MW.L.LIST_W and m.rule.x() == MW.L.LIST_W + 1
    assert m.more_button.x() + m.more_button.width() < LB.MIN_W
    assert m.transcript.width() == LB.MIN_W - MW.L.LIST_W - 1


# -- shared pieces ------------------------------------------------------------------------------


def test_day_headers_tints_and_empty_states_are_the_same_code(make, stores, clock):
    dictate(stores, clock, "Hello.", NOW - timedelta(hours=1))
    meeting(stores, clock, "Budget", NOW - timedelta(hours=1))
    w = make()
    d_header = next(i for i in w.dictations.items if i.kind == "header")
    m_header = next(i for i in w.meetings.items if i.kind == "header")
    assert type(d_header) is type(m_header) is library_parts.DayHeader
    assert d_header.font_ == m_header.font_ and d_header.texts() == m_header.texts() == ["Today"]
    assert isinstance(w.dictations.doc, library_parts.RuledCanvas) and isinstance(w.meetings.doc, library_parts.RuledCanvas)
    empty = make(section="dictionary")
    assert isinstance(empty.dictionary.items[0].block, library_parts.EmptyBlock)
    assert isinstance(empty.meetings.state.block, library_parts.EmptyBlock)


def test_every_section_says_where_its_things_are_kept(make, monkeypatch):
    from lyssna import host

    monkeypatch.setattr(host, "DEVICE", "PC")
    w = make()
    said = {}
    for name in LB.SECTIONS:
        w.select(name)
        said[name] = (w.footer_label.value(), not w.clear_button.isHidden())
    assert said == {"dictations": ("Kept for 30 days on this PC", True),
                    "meetings": ("Kept on this PC until you delete them", False),
                    "dictionary": ("Kept on this PC", False)}


def test_the_previews_build_in_every_theme(qapp):
    from lyssna.ui import preview

    names = ["library.dictations", "library.meetings", "library.dictionary", "library.meetings-empty",
             "library.narrow-meetings", "library.switch-hover", "history.dictations", "meetings.transcript"]
    try:
        for name in ("classic", "orange"):
            theme.set_theme(name)
            for key in names:
                widget = LW.PREVIEWS[key]()
                img = preview.render(widget)
                assert img.width() > 0, (name, key)
                widget.close()
                widget.deleteLater()
    finally:
        theme.set_theme("orange")


def test_the_empty_states_sit_in_the_same_place_in_every_section(make):
    """A first-time user: the mark and the title of each section's empty state are at one height."""
    w = make()
    tops = {}
    for name in LB.SECTIONS:
        w.select(name)
        s = w.sections[name]
        if name == "meetings":
            tops[name] = s.state.y() + s.state._top()
        else:
            note = s.items[0]
            tops[name] = s.scroll.y() + note.y() + note.top  # where the layout puts it (on screen the viewport is at 0)
    # Dictionary's line is two lines long: its block is one line taller, so it starts half a line higher.
    assert tops["dictations"] == tops["meetings"]
    assert 0 <= tops["dictations"] - tops["dictionary"] <= 12
