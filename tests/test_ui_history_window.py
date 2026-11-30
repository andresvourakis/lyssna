"""The Dictations and Dictionary sections (lyssna/ui/history_window.py) of the one window
(lyssna/ui/library_window.py), built offscreen and never shown: what they show from the store and
the dictionary, and what their controls do, with the window's footer and search. The port of
tests/legacy/test_history_window.py. The store and the dictionary live under the per-test temp
dir; the clipboard, the copied-check timer and the confirmation are faked."""

import sys
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from lyssna import host, support
from lyssna.dictation.history import HistoryStore
from lyssna.dictation.types import DictationResult
from lyssna.dictation.vocabulary import Vocabulary
from lyssna.meeting.store import MeetingStore
from lyssna.ui import history_window as HW
from lyssna.ui import library_window as LW
from lyssna.ui.layout import history as layout
from lyssna.ui.layout import library as LB

NOW = datetime(2026, 11, 17, 16, 0, tzinfo=timezone(timedelta(hours=1)))  # a Tuesday


@pytest.fixture(autouse=True)
def no_side_effects(qapp, monkeypatch):
    """No real clipboard, no timers."""
    copied = []
    monkeypatch.setattr(HW, "copy_to_clipboard", copied.append)
    monkeypatch.setattr(HW, "later", lambda delay, fn, context: None)
    return copied


class Clock:
    def __init__(self):
        self.t = NOW

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def days():
    return {"days": 30}


@pytest.fixture
def store(clock, days):
    return HistoryStore(days=lambda: days["days"], now=clock)


@pytest.fixture
def vocab():
    return Vocabulary()


@pytest.fixture
def lib(qapp, store, vocab, clock, tmp_path):
    w = LW.LibraryWindow(history=store, vocabulary=vocab, meetings=MeetingStore(directory=tmp_path / "meetings"), now=clock)
    yield w
    from PySide6.QtCore import QCoreApplication, QEvent

    w.close()
    w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def win(lib):
    """The Dictations section."""
    return lib.dictations


@pytest.fixture
def dic(lib):
    """The Dictionary section, shown."""
    return lib.dictionary


def add(store, clock, text, when=None, raw=None):
    if when is not None:
        clock.t = when
    store.add(DictationResult(text=text, raw=raw if raw is not None else text.lower(), source="model",
                              transcriber="parakeet", cleaner="s1-mini", audio_seconds=2.0, seconds={},
                              words=len(text.split())))
    clock.t = NOW


def list_strings(w) -> list[str]:
    return [s for item in w.items for s in item.texts()]


def items(w):
    """The list's items under the line of totals."""
    return [i for i in w.items if i.kind != "stats"]


def kinds(w):
    return [i.kind for i in items(w)]


def strip(w):
    return next(i for i in w.items if i.kind == "stats")


# -- the pure helpers ----------------------------------------------------------------------------


def test_figure_has_thousands_separators():
    assert HW.figure(0) == "0"
    assert HW.figure(18930) == "18,930"
    assert HW.figure(1234567) == "1,234,567"


@pytest.mark.parametrize("value, mac, pc", [
    (30, "Kept for 30 days on this Mac", "Kept for 30 days on this PC"),
    (1, "Kept for 1 day on this Mac", "Kept for 1 day on this PC"),
    (-1, "Kept on this Mac until you clear it", "Kept on this PC until you clear it"),
    (0, "History is off", "History is off"),
])
def test_retention_text_names_the_computer(value, mac, pc):
    assert HW.retention_text(value) == mac  # what the Mac's legacy window gets
    assert HW.retention_text(value, "Mac") == mac
    assert HW.retention_text(value, "PC") == pc


def test_empty_state_names_the_dictation_key():
    assert layout.EMPTY_DICTATIONS == "Your dictations will appear here. Hold fn and speak."  # the Mac's, unchanged
    assert layout.empty_dictations("right Alt") == "Your dictations will appear here. Hold right Alt and speak."


def test_day_label():
    today = date(2026, 11, 17)
    assert HW.day_label(today, today) == "Today"
    assert HW.day_label(date(2026, 11, 16), today) == "Yesterday"
    assert HW.day_label(date(2026, 11, 14), today) == "Sat 14 Nov"
    assert HW.day_label(date(2025, 11, 14), today) == "Fri 14 Nov 2025"


def test_learned_text():
    assert HW.learned_text(["Mattias"]) == "Learned: Mattias"
    assert HW.learned_text(["Mattias", "Uppsala"]) == "Learned: Mattias, Uppsala"
    assert HW.learned_text([]) == ""


def test_time_label_is_hours_and_minutes(qapp):
    text = HW.time_label(NOW)
    local = NOW.astimezone()
    assert str(local.minute).zfill(2) in text and any(c.isdigit() for c in text)
    assert len(text) <= 9  # "4:00 PM" or "16:00", never with seconds


def test_time_label_comes_from_the_systems_formatter(monkeypatch):
    """Qt's system locale misses a Mac's 24-hour region setting, so times go through the twin."""
    from lyssna import host

    monkeypatch.setattr(host.appearance, "short_time", lambda when: f"<{when.minute}>")
    assert HW.time_label(NOW) == f"<{NOW.minute}>"


def test_content_column_stays_centred_on_wide_windows():
    assert HW.column(560) == (layout.MARGIN, 560 - 2 * layout.MARGIN)
    assert HW.column(900) == ((900 - layout.COLUMN_MAX) / 2, layout.COLUMN_MAX)


# -- the window ----------------------------------------------------------------------------------


def test_builds_offscreen_on_dictations(lib, win):
    lib.prepare()
    assert not lib.isVisible() and lib.section == "dictations"
    assert not win.isHidden() and lib.dictionary.isHidden() and lib.meetings.isHidden()
    assert lib.search_field.placeholderText() == "Search dictations"


def test_empty_state(lib, win):
    from lyssna.menu import key_name

    lib.prepare()
    assert kinds(win) == ["empty"]
    assert list_strings(win) == [LB.EMPTY_DICTATIONS_TITLE,
                                 LB.empty_dictations_line(key_name(host.DICTATION_KEY_DEFAULT))]  # this computer's key
    assert not lib.clear_button.isEnabled()
    assert not any(i.kind == "stats" for i in win.items)  # no totals of nothing


def test_empty_state_and_footer_on_a_pc(lib, win, monkeypatch):
    monkeypatch.setattr(host, "DEVICE", "PC")
    win.ctl = type("Ctl", (), {"cfg": {"dictation": {"hotkey": "right_control"}}})()
    lib.prepare()
    assert lib.footer_label.value() == "Kept for 30 days on this PC"
    from lyssna.menu import key_name

    assert LB.empty_dictations_line(key_name("right_control")) in list_strings(win)


def test_clear_history_matches_the_retention_line(lib, win):
    lib.prepare()
    assert lib.clear_button.font().weight() == lib.footer_label.font().weight()  # regular, not medium


def test_the_totals_are_one_quiet_line_at_the_top_of_the_feed(lib, win, store, clock):
    add(store, clock, "one two three", NOW - timedelta(days=8))  # last week
    add(store, clock, "four five")
    lib.prepare()
    assert win.items[0].kind == "stats" and win.items[1].kind == "header"
    assert strip(win).values == ["2", "5", "2"]
    assert strip(win).texts() == ["2 words this week", "5 words in total", "2 dictations"]
    assert strip(win).height() < 2 * layout.ROW_PAD_Y + layout.TEXT_LINE_H  # one line, not three big numbers
    assert strip(win).parentWidget() is win.doc  # inside the section's feed: it scrolls with it
    lib.search_field.setText("four")
    assert not any(i.kind == "stats" for i in win.items)  # a search narrows the list, the totals step aside


def test_stats_use_thousands_separators(lib, win, store, clock):
    add(store, clock, "word " * 1500)
    lib.prepare()
    assert strip(win).values[1] == "1,500"


def test_no_support_line_without_a_website(lib, win, store, clock, monkeypatch):
    monkeypatch.setattr(support, "SITE_URL", "")
    add(store, clock, "word " * 1500)
    lib.prepare()
    assert lib.support_label.isHidden() and lib.support_button.isHidden()


def test_support_line_waits_for_a_thousand_words(lib, win, store, clock, monkeypatch):
    opened = []
    monkeypatch.setattr(support, "SITE_URL", "https://example.test")
    monkeypatch.setattr(support, "_open", opened.append)
    add(store, clock, "word " * 999)
    lib.prepare()
    assert lib.support_label.isHidden() and lib.support_button.isHidden()
    add(store, clock, "one more")
    lib.tick()
    assert not lib.support_label.isHidden() and not lib.support_button.isHidden()
    assert lib.support_label.value() == support.HISTORY_LINE
    label, button = lib.support_label.geometry(), lib.support_button.geometry()
    assert button.x() >= label.x() + label.width()  # the link follows the sentence
    assert label.y() > lib.sep_bottom.y()  # in the footer
    assert abs((label.x() + button.x() + button.width()) / 2 - lib.width() / 2) <= 2  # in its middle
    assert lib.support_button.symbol == support.SYMBOL  # every support link carries the heart
    assert opened == []  # it never opens on its own
    lib.support_button.click()
    assert opened == ["https://example.test/?support=1"]
    for name in ("meetings", "dictionary"):  # the same link, in the same place, in every section
        lib.select(name)
        assert lib.support_button.geometry() == button and not lib.support_button.isHidden()


def test_rows_are_grouped_by_day_newest_first(lib, win, store, clock):
    add(store, clock, "Booked the train.", NOW - timedelta(days=3))
    add(store, clock, "Thanks, that works.", NOW - timedelta(days=1))
    add(store, clock, "First today.", NOW - timedelta(hours=3))
    add(store, clock, "Second today.", NOW - timedelta(hours=1))
    lib.prepare()
    assert kinds(win) == ["header", "dictation", "dictation", "header", "dictation", "header", "dictation"]
    headers = [i.text for i in win.items if i.kind == "header"]
    assert headers == ["Today", "Yesterday", "Sat 14 Nov"]
    texts = [i.entry.text for i in win.items if i.kind == "dictation"]
    assert texts == ["Second today.", "First today.", "Thanks, that works.", "Booked the train."]


def test_long_text_is_cut_to_four_lines_until_clicked(lib, win, store, clock):
    add(store, clock, "A long dictation that goes on. " * 40)
    lib.prepare()
    row = items(win)[1]
    collapsed = row.height()
    assert collapsed == round(2 * layout.ROW_PAD_Y + layout.TEXT_LINES * layout.TEXT_LINE_H)
    row.on_click()
    row = items(win)[1]
    assert row.expanded
    assert row.height() > collapsed * 2
    row.on_click()
    assert not items(win)[1].expanded


def test_hairlines_between_rows_but_not_beside_the_one_under_the_cursor(lib, win, store, clock):
    add(store, clock, "Yesterday.", NOW - timedelta(days=1))
    for i in range(3):
        add(store, clock, f"Row {i}.", NOW - timedelta(minutes=10 - i))
    lib.prepare()
    rows = [i for i in win.items if i.kind == "dictation"]
    assert len(win.doc.rules) == 2  # between the three of today, none across the day's end
    rule = win.doc.rules[0]
    assert rule.x() == rows[0].x() + layout.ROW_PAD_X and rule.width() == rows[0].width() - 2 * layout.ROW_PAD_X
    rows[1].set_hover(True)
    assert win.doc.rules == []


def test_row_actions_are_icons_with_tooltips(lib, win, store, clock):
    add(store, clock, "Icons please.")
    lib.prepare()
    row = items(win)[1]
    assert (row.copy.icon, row.copy.toolTip()) == ("doc.on.doc", "Copy")
    assert (row.more.icon, row.more.toolTip()) == ("ellipsis", "More")
    assert row.copy.width() == layout.ICON_BTN
    # both sit on the first line of the text, not the middle of the row
    assert row.copy.y() == row.more.y() < layout.ROW_PAD_Y + layout.TEXT_LINE_H


def test_copy_and_more_appear_on_hover(lib, win, store, clock):
    add(store, clock, "Hover me.")
    lib.prepare()
    row = items(win)[1]
    assert row.copy.isHidden() and row.more.isHidden()
    row.set_hover(True)
    assert not row.copy.isHidden() and not row.more.isHidden()
    row.set_hover(False)
    assert row.copy.isHidden()


def test_copy_puts_the_text_on_the_clipboard(lib, win, store, clock, no_side_effects, monkeypatch):
    add(store, clock, "Copy this exactly.")
    lib.prepare()
    row = items(win)[1]
    restore = []
    monkeypatch.setattr(HW, "later", lambda delay, fn, context: restore.append((delay, fn)))
    row.copy.perform_click()
    assert no_side_effects == ["Copy this exactly."]
    assert row.copy.icon == "checkmark"  # the copy icon turns into a check for a moment
    [(delay, fn)] = restore
    assert delay == layout.COPIED_FOR
    fn()
    assert row.copy.icon == "doc.on.doc"


def test_more_menu(lib, win, store, clock):
    add(store, clock, "Menu please.")
    lib.prepare()
    entry = store.entries()[0]
    menu = win._more_menu(entry)
    assert [a.text() for a in menu.actions()] == ["Show Original", "Fix a Word…", "", "Delete"]  # Delete last, alone


def test_the_native_menu_has_symbols_and_opens_on_a_right_click(lib, win, store, clock, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QContextMenuEvent

    shown = []

    def pop_up_menu(rows, x, y, picked):
        shown.append((rows, x, y))
        picked(1)  # Fix a Word…
        return True

    monkeypatch.setattr(host, "window", SimpleNamespace(NATIVE_MENUS=True, pop_up_menu=pop_up_menu))
    add(store, clock, "Right-click me.")
    lib.prepare()
    row = items(win)[1]
    row.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(30, 40)))
    rows, x, y = shown[0]
    # The same native menu as a meeting's: Title Case, each row's SF Symbol, Delete last on its own.
    assert rows == [("Show Original", False, True, "eye"), ("Fix a Word…", False, True, "pencil"), None,
                    ("Delete", False, True, "trash")]
    assert (x, y) == (30, 40)  # where it was clicked
    assert win._editing == row.entry_id


def test_more_menu_actions_act_on_their_entry(lib, win, store, clock):
    add(store, clock, "Delete me from the menu.")
    lib.prepare()
    menu = win._more_menu(store.entries()[0])
    menu.actions()[3].trigger()
    assert store.entries() == []


def test_show_original_is_off_without_one(lib, win, store, clock):
    add(store, clock, "Nothing raw.", raw="")
    lib.prepare()
    assert not win._more_menu(store.entries()[0]).actions()[0].isEnabled()


def test_show_original_toggles_the_raw_transcript(lib, win, store, clock):
    add(store, clock, "Send it to Mattias.", raw="send it to matias")
    lib.prepare()
    entry_id = items(win)[1].entry_id
    assert "send it to matias" not in list_strings(win)
    win.toggle_original(entry_id)
    assert "send it to matias" in list_strings(win)
    assert win._more_menu(store.entries()[0]).actions()[0].text() == "Hide Original"
    win.toggle_original(entry_id)
    assert "send it to matias" not in list_strings(win)


def test_delete_from_the_menu(lib, win, store, clock):
    add(store, clock, "Keep me.", NOW - timedelta(minutes=5))
    add(store, clock, "Delete me.")
    lib.prepare()
    win.delete_entry(store.entries()[0].id)
    assert [e.text for e in store.entries()] == ["Keep me."]
    assert "Delete me." not in list_strings(win)


def test_fix_a_word_learns_the_term_and_saves_the_text(lib, win, store, vocab, clock):
    add(store, clock, "Send the draft to Matias before lunch.")
    lib.prepare()
    entry_id = items(win)[1].entry_id
    win.fix_word(entry_id)
    row = win._row(entry_id)
    assert row.editing and row.edit_field is not None
    assert row.edit_field.text() == "Send the draft to Matias before lunch."
    assert row.copy.isHidden() and row.hover_views == []
    row.edit_field.setPlainText("Send the draft to Mattias before lunch.")
    row.save.click()
    assert store.entries()[0].text == "Send the draft to Mattias before lunch."
    assert "Mattias" in vocab.terms()
    assert "Learned: Mattias" in list_strings(win)
    assert not win._row(entry_id).editing


def test_return_saves_and_escape_cancels_a_fix(lib, win, store, clock):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    add(store, clock, "Meet at the cafe at noon.")
    lib.prepare()
    entry_id = items(win)[1].entry_id
    win.fix_word(entry_id)
    field = win._row(entry_id).edit_field
    field.setPlainText("Meet at the bar at noon.")
    field.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert store.entries()[0].text == "Meet at the bar at noon."
    win.fix_word(entry_id)
    field = win._row(entry_id).edit_field
    field.setPlainText("Changed my mind.")
    field.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert store.entries()[0].text == "Meet at the bar at noon."
    assert not win._row(entry_id).editing


def test_fix_a_word_with_nothing_to_learn_says_nothing(lib, win, store, vocab, clock):
    add(store, clock, "Meet at the cafe at noon.")
    lib.prepare()
    entry_id = items(win)[1].entry_id
    win.fix_word(entry_id)
    row = win._row(entry_id)
    row.edit_field.setPlainText("Meet at the bar at noon.")
    win.save_fix()
    assert store.entries()[0].text == "Meet at the bar at noon."
    assert vocab.terms() == []
    assert not any(s.startswith("Learned") for s in list_strings(win))


def test_the_fix_field_grows_with_its_text(lib, win, store, clock):
    add(store, clock, "Short.")
    lib.prepare()
    entry_id = items(win)[1].entry_id
    win.fix_word(entry_id)
    row = win._row(entry_id)
    before = row.height()
    row.edit_field.setPlainText("Much longer now. " * 30)
    assert win._row(entry_id).height() > before


def test_cancel_fix_keeps_the_text(lib, win, store, clock):
    add(store, clock, "Leave this alone.")
    lib.prepare()
    entry_id = items(win)[1].entry_id
    win.fix_word(entry_id)
    win._row(entry_id).edit_field.setPlainText("Changed my mind.")
    win._row(entry_id).cancel.click()
    assert store.entries()[0].text == "Leave this alone."
    assert not win._row(entry_id).editing


def test_a_new_dictation_does_not_sweep_away_a_fix_in_progress(lib, win, store, clock):
    add(store, clock, "Being fixed.", NOW - timedelta(minutes=5))
    lib.prepare()
    entry_id = items(win)[1].entry_id
    win.fix_word(entry_id)
    win._row(entry_id).edit_field.setPlainText("Being fixed by hand.")
    add(store, clock, "Arrived meanwhile.")
    win.tick()
    assert win._row(entry_id).editing
    assert win._row(entry_id).edit_field.text() == "Being fixed by hand."
    assert strip(win).values[2] == "2"  # the totals still move
    win.cancel_fix()
    assert "Arrived meanwhile." in list_strings(win)


def test_a_rebuild_while_fixing_keeps_what_was_typed(lib, win, store, clock):
    add(store, clock, "Other row.", NOW - timedelta(minutes=5))
    add(store, clock, "Being fixed.")
    lib.prepare()
    fixing, other = items(win)[1].entry_id, items(win)[2].entry_id
    win.fix_word(fixing)
    win._row(fixing).edit_field.setPlainText("Typed so far")
    win._toggle_expanded(other)
    assert win._row(fixing).edit_field.text() == "Typed so far"


def test_search_filters_the_list(lib, win, store, clock):
    add(store, clock, "Lunch with Mattias.", NOW - timedelta(minutes=5))
    add(store, clock, "Ship the build.")
    lib.prepare()
    lib.search_field.setText("mattias")
    assert [i.entry.text for i in win.items if i.kind == "dictation"] == ["Lunch with Mattias."]
    lib.search_field.setText("nothing like it")
    assert kinds(win) == ["empty"]
    assert list_strings(win) == [LB.NO_MATCH["dictations"]]


def test_long_lists_are_capped_with_show_older(lib, win, store, clock, days, monkeypatch):
    monkeypatch.setattr(HW, "ROW_CAP", 5)
    win._cap = 5
    days["days"] = -1
    for i in range(12):
        add(store, clock, f"note {i}", NOW - timedelta(minutes=i))
    lib.prepare()
    assert sum(k == "dictation" for k in kinds(win)) == 5
    assert kinds(win)[-1] == "pill"
    assert items(win)[-1].texts() == ["Show Older"]
    items(win)[-1].button.click()
    assert sum(k == "dictation" for k in kinds(win)) == 10
    win.show_older()
    assert sum(k == "dictation" for k in kinds(win)) == 12
    assert kinds(win)[-1] != "pill"


def test_clear_history_asks_first_and_keeps_totals(lib, win, store, clock, monkeypatch):
    add(store, clock, "one two three")
    lib.prepare()
    asked = []
    monkeypatch.setattr(win, "_confirm", lambda message, info, ok, then: asked.append((message, info, ok, then)))
    lib.clear_button.click()
    [(message, info, ok, then)] = asked
    assert message == "Delete all saved dictations?" and info == "Word totals are kept." and ok == "Delete"
    assert store.entries()  # nothing until the user agrees
    then()
    assert store.entries() == []
    assert kinds(win) == ["empty"]
    assert strip(win).values[1] == "3"  # the totals are kept, and still shown


def test_the_confirmation_does_nothing_on_cancel(lib, win, store, clock):
    add(store, clock, "Keep me.")
    lib.prepare()
    from PySide6.QtWidgets import QMessageBox

    agreed = []
    win._confirm("Delete all saved dictations?", "Word totals are kept.", "Delete", lambda: agreed.append(True))
    box = win.findChild(QMessageBox)
    assert box.text() == "Delete all saved dictations?" and box.informativeText() == "Word totals are kept."
    assert sorted(b.text() for b in box.buttons()) == ["Cancel", "Delete"]
    box.escapeButton().click()
    assert agreed == []


def test_footer_tells_the_retention(lib, win, days):
    lib.prepare()
    assert lib.footer_label.value() == f"Kept for 30 days on this {host.DEVICE}"
    days["days"] = -1
    lib.tick()
    assert lib.footer_label.value() == f"Kept on this {host.DEVICE} until you clear it"
    days["days"] = 0
    lib.tick()
    assert lib.footer_label.value() == "History is off"


def test_the_window_picks_up_a_new_dictation(lib, win, store, clock):
    lib.prepare()
    assert kinds(win) == ["empty"]
    add(store, clock, "Just arrived.")
    win.tick()
    assert "Just arrived." in list_strings(win)


def test_nothing_is_rebuilt_while_nothing_changed(lib, win, store, clock):
    add(store, clock, "Still here.")
    lib.prepare()
    first = list(win.items)
    win.tick()
    assert win.items == first


def test_resizing_keeps_the_layout(lib, win, store, clock):
    add(store, clock, "Some words. " * 30)
    lib.prepare()
    lib.resize(round(LB.MIN_W), round(LB.MIN_H))
    lib._layout()
    assert win.scroll.width() == LB.MIN_W
    assert items(win)[1].width() <= LB.MIN_W


def test_a_wide_window_centres_the_column(lib, win, store, clock):
    add(store, clock, "Centre me.")
    lib.prepare()
    lib.resize(1300, round(LB.H))
    lib._layout()
    x0, inner = HW.column(1300)
    assert inner == layout.COLUMN_MAX and x0 == (1300 - inner) / 2
    assert items(win)[1].x() == x0 - layout.ROW_PAD_X
    lib.select("dictionary")  # laid out when it is shown
    assert lib.dictionary.add_box.x() == x0  # the dictionary in the same column


def test_closing_forgets_what_was_open(lib, win, store, clock):
    add(store, clock, "Open me.", raw="open me")
    lib.prepare()
    entry_id = items(win)[1].entry_id
    win.toggle_original(entry_id)
    win._toggle_expanded(entry_id)
    lib.close()
    assert not win._originals and not win._expanded and not lib._timer.isActive()


# -- the dictionary ------------------------------------------------------------------------------


def test_the_dictionary_section(lib, dic):
    lib.prepare()
    lib.select("dictionary")
    assert not dic.isHidden() and lib.dictations.isHidden()
    assert not dic.add_box.isHidden() and lib.clear_button.isHidden()  # no bulk action here
    assert lib.footer_label.value() == f"Kept on this {host.DEVICE}"
    assert lib.search_field.placeholderText() == "Search words"


def test_dictionary_empty_state(lib, dic):
    lib.prepare()
    assert kinds(dic) == ["empty"]
    assert list_strings(dic) == [LB.EMPTY_DICTIONARY_TITLE, layout.EMPTY_DICTIONARY]


def test_dictionary_rows(lib, dic, vocab):
    vocab.add("Parakeet")
    vocab.learn("Matias", "Mattias")
    vocab.learn("Mathias", "Mattias")
    vocab.used("Mattias Mattias")
    lib.prepare()
    rows = [i for i in dic.items if i.kind == "term"]
    assert [r.term for r in rows] == ["Mattias", "Parakeet"]  # most used first
    assert [r.badge_text for r in rows] == ["Learned", "Added"]
    assert "heard as: mathias, matias" in list_strings(dic)  # most seen first, then by name
    assert rows[0].delete.isHidden()
    rows[0].set_hover(True)
    assert not rows[0].delete.isHidden()


def test_the_search_filters_the_words(lib, dic, vocab):
    vocab.add("Parakeet")
    vocab.learn("Matias", "Mattias")
    vocab.add("Uppsala")
    lib.prepare()
    lib.select("dictionary")
    lib.search_field.setText("PARA")
    assert [i.term for i in dic.items] == ["Parakeet"]
    lib.search_field.setText("matias")  # how a word was heard finds it too
    assert [i.term for i in dic.items] == ["Mattias"]
    lib.search_field.setText("nothing like it")
    assert kinds(dic) == ["empty"] and list_strings(dic) == [LB.NO_MATCH["dictionary"]]


def test_add_a_word_from_the_field(lib, dic, vocab):
    lib.prepare()
    dic.add_field.setText("  Uppsala ")
    dic.add_field.returnPressed.emit()  # Return adds
    assert vocab.terms() == ["Uppsala"]
    assert dic.add_field.text() == ""
    assert [i.term for i in dic.items if i.kind == "term"] == ["Uppsala"]
    dic.add_field.setText("Kokoro")
    dic.add_button.click()
    assert "Kokoro" in vocab.terms()


def test_add_a_word_that_is_too_long(lib, dic, vocab):
    lib.prepare()
    dic.add_field.setText("x" * 200)
    dic.add_term()
    assert vocab.terms() == []
    assert dic.add_note_label.value() == "That is too long for the dictionary." and not dic.add_note_label.isHidden()


def test_remove_a_word(lib, dic, vocab):
    vocab.add("Kokoro")
    lib.prepare()
    row = dic.items[0]
    row.delete.perform_click()
    assert vocab.terms() == []
    assert kinds(dic) == ["empty"]


def test_an_entry_from_another_source_reads_added(lib, dic, vocab):
    vocab.add("Mattias", source="imported")  # a source value an older vocabulary file may hold
    lib.prepare()
    assert [(r.term, r.badge_text) for r in dic.items if r.kind == "term"] == [("Mattias", "Added")]
    assert kinds(dic) == ["term"]  # the list ends with the last word


def test_the_dictionary_picks_up_a_learned_word(lib, dic, vocab):
    lib.prepare()
    lib.select("dictionary")
    vocab.add("Lyssna")
    lib.tick()
    assert [i.term for i in dic.items if i.kind == "term"] == ["Lyssna"]


# -- speed and privacy ---------------------------------------------------------------------------


def test_a_full_page_of_rows_builds_quickly(lib, win, store, clock, days):
    import time

    days["days"] = -1
    for i in range(layout.ROW_CAP + 20):
        add(store, clock, f"Dictation number {i}, with a sentence or two of ordinary length to wrap. " * 2,
            NOW - timedelta(minutes=10 * i))
    started = time.perf_counter()
    lib.prepare()
    built = time.perf_counter() - started
    assert sum(k == "dictation" for k in kinds(win)) == layout.ROW_CAP and kinds(win)[-1] == "pill"
    assert built < 2.0, f"building {layout.ROW_CAP} rows took {built:.2f} s"


def test_nothing_dictated_reaches_the_log(lib, win, store, vocab, clock, caplog):
    secret = "The door code for Matias is in the blue folder."
    add(store, clock, secret)
    with caplog.at_level("DEBUG"):
        lib.prepare()
        entry_id = items(win)[1].entry_id
        win.fix_word(entry_id)
        row = win._row(entry_id)
        row.edit_field.setPlainText(secret.replace("Matias", "Mattias"))
        win.save_fix()
        win.delete_entry(entry_id)
    logged = "\n".join(r.getMessage() for r in caplog.records).lower()
    for word in ("door", "folder", "blue", "matias", "mattias"):
        assert word not in logged


# -- a failed dictation ----------------------------------------------------------------------------


TONE = (0.25 * np.sin(np.arange(32000) / 7)).astype(np.float32)


class FakeCtl:
    def __init__(self, start=True):
        self.calls = []
        self.start = start
        self.cfg = {}

    def retry_dictation(self, entry_id, paste=True, on_done=None):
        self.calls.append((entry_id, paste))
        self.on_done = on_done
        return self.start


def add_failed(store, clock, seconds=12.0, when=None):
    if when is not None:
        clock.t = when
    entry = store.add_failed(TONE, seconds, "openai")
    clock.t = NOW
    return entry


def test_failed_text():
    assert HW.failed_text(12.2) == "Couldn't transcribe. 12 s of audio"
    assert HW.failed_text(0.3) == "Couldn't transcribe. 1 s of audio"


def test_a_failed_row_shows_retry_and_more_always(lib, win, store, clock):
    add(store, clock, "A normal one.", when=NOW - timedelta(minutes=5))
    add_failed(store, clock)
    lib.prepare()
    assert kinds(win) == ["header", "dictation", "dictation"]
    row = items(win)[1]
    assert isinstance(row, HW.FailedRow)
    assert row.texts()[1:] == ["Couldn't transcribe. 12 s of audio", "Retry"]
    assert not row.retry.isHidden() and not row.more.isHidden()  # not hover-only
    assert row.retry.isEnabled() and row.retry.height() == round(layout.SMALL_PILL_H)
    row.set_hover(True)
    row.set_hover(False)
    assert not row.retry.isHidden() and not row.more.isHidden()
    # Retry and More sit on the first line, right-aligned like a dictation row's icons, without overlapping
    other = items(win)[2]
    assert row.more.x() == other.more.x() and row.more.y() == other.more.y()
    assert row.retry.geometry().right() < row.more.x()
    assert row.text_x + row.text_w <= row.retry.x()
    assert row.height() == round(2 * layout.ROW_PAD_Y + layout.TEXT_LINE_H)


def test_a_failed_rows_more_menu_holds_retry_and_delete(lib, win, store, clock):
    entry = add_failed(store, clock)
    win.ctl = FakeCtl()
    lib.prepare()
    menu = win._more_menu(store.entries()[0])
    assert [a.text() for a in menu.actions()] == ["Retry", "", "Delete"]
    menu.actions()[0].trigger()
    assert win.ctl.calls == [(entry.id, False)]
    assert not win._more_menu(store.entries()[0]).actions()[0].isEnabled()  # running: Retry is off


def test_retry_from_the_row_does_not_paste_and_shows_retrying(lib, win, store, clock):
    entry = add_failed(store, clock)
    win.ctl = FakeCtl()
    lib.prepare()
    items(win)[1].retry.click()
    assert win.ctl.calls == [(entry.id, False)]
    row = items(win)[1]
    assert row.retry.text() == "Retrying…" and not row.retry.isEnabled()
    win.retry_entry(entry.id)  # a second press while it runs does nothing
    assert len(win.ctl.calls) == 1
    # it worked: the store holds the text now, and the row turns into a normal one
    store.complete(entry.id, DictationResult(text="Second try.", raw="second try", source="model",
                                             transcriber="openai", cleaner="s1-mini", audio_seconds=12.0,
                                             seconds={}, words=2))
    win.ctl.on_done(True)
    row = items(win)[1]
    assert isinstance(row, HW.DictationRow) and "Second try." in row.texts()


def test_retrying_survives_a_close(lib, win, store, clock):
    entry = add_failed(store, clock)
    win.ctl = FakeCtl()
    lib.prepare()
    win.retry_entry(entry.id)
    lib.close()
    lib.prepare()
    assert items(win)[1].retry.text() == "Retrying…"


def test_a_failed_retry_leaves_the_row(lib, win, store, clock):
    entry = add_failed(store, clock)
    win.ctl = FakeCtl()
    lib.prepare()
    win.retry_entry(entry.id)
    win.ctl.on_done(False)
    row = items(win)[1]
    assert isinstance(row, HW.FailedRow) and row.retry.text() == "Retry" and row.retry.isEnabled()
    assert store.entries()[0].id == entry.id


def test_a_retry_that_cannot_start_resets_the_pill(lib, win, store, clock):
    add_failed(store, clock)
    win.ctl = FakeCtl(start=False)
    lib.prepare()
    items(win)[1].retry.click()
    assert items(win)[1].retry.text() == "Retry" and items(win)[1].retry.isEnabled()


def test_delete_a_failed_row_removes_its_recording(lib, win, store, clock):
    entry = add_failed(store, clock)
    lib.prepare()
    win._more_menu(store.entries()[0]).actions()[2].trigger()
    assert store.entries() == [] and not store.recordings.exists(entry.id)
    assert kinds(win) == ["empty"]


def test_search_leaves_failed_rows_out(lib, win, store, clock):
    add(store, clock, "Findable words.")
    add_failed(store, clock)
    lib.prepare()
    assert len(items(win)) == 3
    lib.search_field.setText("find")
    assert [type(i).__name__ for i in win.items] == ["DayHeader", "DictationRow"]


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit's own letter positions")
def test_the_fix_field_puts_each_letter_where_appkit_does():
    """The fix field lays its text out itself (a QTextEdit); on the Mac each letter gets AppKit's
    advance, so a line ends where the Mac's field editor ends it rather than up to a pixel short.
    The typed text itself is untouched."""
    from PySide6.QtWidgets import QWidget

    from lyssna.mac import appearance
    from lyssna.ui import theme

    holder = QWidget()
    field = HW.FixField(HW.FieldBox(holder), lambda: None, lambda: None, lambda: None)
    text = "Can you send the updated deck to Mattias before the call?"
    field.setPlainText(text)
    field.document().setTextWidth(2000)
    line = field.document().begin().layout().lineAt(0)
    want = appearance.text_offsets(text, theme.text_style(field.font()))
    got = [line.cursorToX(i)[0] for i in range(len(text) + 1)]
    assert max(abs(a - b) for a, b in zip(got, want, strict=True)) < 0.1
    assert field.text() == text
