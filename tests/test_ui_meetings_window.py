"""The Meetings section (lyssna/ui/meetings_window.py) of the one window (lyssna/ui/library_window.py),
built offscreen and (but for the real clicks) never shown: what it shows from the meetings store,
and what its controls do, with the window's search. The store lives under the per-test temp dir;
the clipboard, the "Copied" timer, the save dialog and the confirmation are faked."""

from datetime import datetime, timedelta, timezone

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtWidgets import QWidget

from lyssna.meeting.store import MeetingStore
from lyssna.ui import library_window as LW
from lyssna.ui import meetings_window as MW
from lyssna.ui.layout import library as LB
from lyssna.ui.layout import meetings as L

TZ = timezone(timedelta(hours=1))
NOW = datetime(2026, 11, 28, 17, 0, tzinfo=TZ)
TURNS = [
    {"speaker": "s1", "start": 2.0, "end": 9.5, "text": "Shall we start with the budget?"},
    {"speaker": "me", "start": 10.0, "end": 12.0, "text": "Yes, I have the numbers."},
    {"speaker": "me", "start": 12.5, "end": 20.0, "text": "They are in the shared folder."},
    {"speaker": "s2", "start": 65.0, "end": 70.0, "text": "Send them to me after."},
]


@pytest.fixture(autouse=True)
def no_side_effects(qapp, monkeypatch):
    """No real clipboard, no timers."""
    copied = []
    monkeypatch.setattr(MW, "copy_to_clipboard", copied.append)
    monkeypatch.setattr(MW, "later", lambda delay, fn, context: None)
    monkeypatch.setattr(MW, "time_label", lambda when: f"{when.astimezone(TZ):%H:%M}")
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
def store(tmp_path, clock):
    return MeetingStore(directory=tmp_path / "meetings", now=clock)


@pytest.fixture
def make(qapp, store, clock):
    made = []

    def build(**kw):
        """The window on Meetings; returns the section (its window is w.window())."""
        lib = LW.LibraryWindow(meetings=store, now=clock, section="meetings", **kw)
        made.append(lib)
        lib.prepare()
        return lib.meetings

    yield build
    from PySide6.QtCore import QCoreApplication, QEvent

    for w in made:
        w.close()
        w.deleteLater()
    # Gone now, not at some later test's first event pump (a real click's timing would pay for it).
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def add(store, clock, title="Budget", when=None, turns=TURNS, seconds=34 * 60, status="done", speakers=None):
    clock.t = when or NOW - timedelta(hours=1)
    m = store.create(title)
    store.update(m.id, seconds=seconds)
    if status == "done":
        store.finish(m.id, turns, speakers)
    elif status == "failed":
        store.fail(m.id, "The meeting's recording is missing.")
    else:
        store.update(m.id, status=status)
    clock.t = NOW
    return m.id


def kinds(w):
    return [i.kind for i in w.items]


def list_texts(w):
    return [s for i in w.items for s in i.texts()]


def transcript(w) -> str:
    return w.transcript.toPlainText()


def key(w, k, mods=Qt.KeyboardModifier.NoModifier):
    w.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, k, mods))


# -- the list ------------------------------------------------------------------------------


def test_builds_in_the_window_on_meetings(make):
    w = make()
    lib = w.window()
    assert lib.windowTitle() == "Lyssna" and lib.section == "meetings"
    assert (lib.width(), lib.height()) == (LB.W, LB.H)
    assert w.width() == lib.width() and w.y() == LB.BAR_H + 1  # under the top bar, across the window
    assert not w.isHidden() and not lib.isVisible()


def test_empty_state(make):
    """A first-time user: no list at all, the empty state in the middle of the whole section,
    where every section has it."""
    w = make()
    assert w.items == [] and w.list_scroll.isHidden() and w.divider.isHidden()
    assert w.state.texts() == [L.EMPTY_TITLE, L.EMPTY_MENU_LINE]  # no button: the menu hint instead
    assert not w.state.isHidden() and w.transcript.isHidden() and w.title_view.isHidden()
    assert w.state.geometry() == w.rect()
    assert w.start_button.isHidden()
    assert w.window().footer_label.value() == LB.kept_text("meetings", MW.host.DEVICE)


def test_empty_state_starts_a_meeting(make, store, clock):
    started = []
    w = make(on_start=lambda: started.append(1))
    assert w.state.texts() == [L.EMPTY_TITLE, L.EMPTY_LINE]
    assert not w.start_button.isHidden() and w.start_button.primary and w.start_button.text() == L.START
    # Centred in the section, under the lines.
    assert abs(w.start_button.x() + w.start_button.width() / 2 - w.width() / 2) <= 1
    assert w.start_button.y() >= w.state.y() + w.state.reserved_top() + L.STATE_BUTTON_GAP - 1
    w.start_button.click()
    assert started == [1]
    add(store, clock)
    w._refresh(force=True)
    assert w.start_button.isHidden()


def test_grouped_by_day_newest_first_with_status_words(make, store, clock):
    add(store, clock, "Old one", NOW - timedelta(days=3), status="failed")
    add(store, clock, "Yesterday's", NOW - timedelta(days=1))
    add(store, clock, "Morning", NOW - timedelta(hours=6), seconds=90)
    add(store, clock, "Being written", NOW - timedelta(hours=2), status="processing")
    add(store, clock, "Live", NOW - timedelta(minutes=5), status="recording")
    w = make()
    assert kinds(w) == ["header", "meeting", "meeting", "meeting", "header", "meeting", "header", "meeting"]
    first = "Shall we start with the budget? Yes, I have the numbers. They are in the shared folder. Send them to me after."
    assert list_texts(w) == [
        "Today", "Live", "16:55 · Recording…", "Being written", "15:00 · Writing the transcript…",
        "Morning", "11:00 · 2 min", first,  # a done meeting's first words after its time
        "Yesterday", "Yesterday's", "17:00 · 34 min", first,
        "Wed 25 Nov", "Old one", "17:00 · Could not be transcribed",
    ]


def test_newest_is_selected_and_shown(make, store, clock):
    add(store, clock, "Older", NOW - timedelta(days=1))
    newest = add(store, clock, "Newest")
    w = make()
    assert w.selected_id() == newest
    assert [r.selected for r in w.rows()] == [True, False]
    assert w.title_view.text == "Newest"
    assert w.meta.value() == "28 Nov 2026, 16:00 · 34 min · 3 speakers"
    assert transcript(w).splitlines() == [
        "Speaker 1 0:02", "Shall we start with the budget?",
        "Me 0:10", "Yes, I have the numbers.", "They are in the shared folder.",  # a speaker going on: no new name
        "Speaker 2 1:05", "Send them to me after.",
    ]


def test_clicking_a_row_and_the_arrow_keys_select(make, store, clock):
    a = add(store, clock, "A", NOW - timedelta(hours=3))
    b = add(store, clock, "B", NOW - timedelta(hours=2))
    c = add(store, clock, "C", NOW - timedelta(hours=1))
    w = make()
    assert w.selected_id() == c
    w.rows()[2].owner.select(a, focus_list=True)
    assert w.selected_id() == a and w.title_view.text == "A"
    key(w, Qt.Key.Key_Up)
    assert w.selected_id() == b
    key(w, Qt.Key.Key_Up)
    key(w, Qt.Key.Key_Up)
    assert w.selected_id() == c  # stops at the top
    key(w, Qt.Key.Key_Down)
    assert w.selected_id() == b
    assert [r.selected for r in w.rows()] == [False, True, False]


def test_show_meeting_selects_it_and_clears_a_search_that_hides_it(make, store, clock, monkeypatch):
    a = add(store, clock, "Alpha", NOW - timedelta(hours=2))
    add(store, clock, "Beta")
    w = make()
    monkeypatch.setattr(w.window(), "show", lambda section=None: None)
    w.window().search_field.setText("beta")
    w.window().show_meeting(a)
    assert w.window().search_field.text() == ""
    assert w.selected_id() == a and w.title_view.text == "Alpha"


def test_states_of_a_meeting_not_done(make, store, clock):
    rec = add(store, clock, "Live", status="recording")
    w = make(progress=lambda mid: 0.4 if mid == proc else None)
    assert w.state.texts() == [L.RECORDING, L.RECORDING_LINE]
    assert w.transcript.isHidden() and w.copy_button.isHidden() and w.more_button.isHidden()
    proc = add(store, clock, "Writing", NOW - timedelta(minutes=30), status="processing")
    w._refresh()
    w.select(proc)
    assert w.state.texts() == ["Writing the transcript… 40%", L.WRITING_LINE]
    assert not w.state.bar.isHidden() and w.state.bar.fraction == pytest.approx(0.4)
    failed = add(store, clock, "Broken", NOW - timedelta(minutes=40), status="failed")
    w._refresh()
    w.select(failed)
    assert w.state.texts() == [L.FAILED, "The meeting's recording is missing."]
    assert not w.more_button.isHidden() and w.copy_button.isHidden()  # it can still be deleted
    nobody = add(store, clock, "Silent", NOW - timedelta(minutes=50), turns=[])
    w._refresh()
    w.select(nobody)
    assert w.state.texts() == [L.NOBODY_LINE]
    assert rec


def test_progress_is_read_on_every_poll(make, store, clock):
    add(store, clock, "Writing", status="processing")
    fraction = {"f": 0.1}
    w = make(progress=lambda _id: fraction["f"])
    assert w.state.title == "Writing the transcript… 10%"
    fraction["f"] = 0.55
    w.tick()
    assert w.state.title == "Writing the transcript… 55%"


# -- renaming ------------------------------------------------------------------------------


def test_rename_the_meeting_in_place(make, store, clock):
    mid = add(store, clock, "Budget")
    w = make()
    w.title_view.on_click()
    assert not w.title_box.isHidden() and w.title_view.isHidden()
    assert w.title_field.text() == "Budget"
    w.title_field.setText("  Budget   review ")
    w.title_field.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert store.get(mid).title == "Budget review"
    assert w.title_view.text == "Budget review" and w.rows()[0].title == "Budget review"
    assert w.title_box.isHidden() and not w.title_view.isHidden()


def test_escape_cancels_a_rename_and_keeps_the_window(make, store, clock):
    mid = add(store, clock, "Budget")
    w = make()
    w.edit_title()
    w.title_field.setText("Something else")
    closed = []
    w.close = lambda: closed.append(True)
    w.title_field.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert store.get(mid).title == "Budget" and w.title_view.text == "Budget"
    assert closed == []


def test_an_empty_title_is_not_saved(make, store, clock):
    mid = add(store, clock, "Budget")
    w = make()
    w.edit_title()
    w.title_field.setText("   ")
    w.save_title()
    assert store.get(mid).title == "Budget"


def test_rename_a_speaker_everywhere_and_reset(make, store, clock):
    mid = add(store, clock, "Budget")
    w = make()
    head = w.transcript.heads["s1"]
    w.edit_speaker("s1", head)
    assert not w.speaker_box.isHidden()
    assert w.speaker_field.text() == "Speaker 1"
    # The field sits on the name: its box starts SPEAKER_FIELD_PAD before it, at least MIN wide,
    # and the turn's time stays beside it.
    x = w.transcript.head_line(head)[0]
    assert w.speaker_box.x() == round(x - L.SPEAKER_FIELD_PAD)
    assert L.SPEAKER_FIELD_MIN <= w.speaker_box.width() <= L.SPEAKER_FIELD_MAX
    assert not w.speaker_time.isHidden() and w.speaker_time.text == "0:02"
    assert w.speaker_time.x() > w.speaker_box.x() + w.speaker_box.width()
    narrow = w.speaker_box.width()
    w.speaker_field.setText("A much longer name for this speaker")
    assert w.speaker_box.width() > narrow  # it grows with the name
    w.speaker_field.setText("Maya")
    w.speaker_field.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert store.get(mid).speakers["s1"] == "Maya"
    assert transcript(w).splitlines()[0] == "Maya 0:02"
    assert w.speaker_box.isHidden() and w.speaker_time.isHidden()
    w.edit_speaker("s1")
    w.speaker_field.setText("")
    w.save_speaker()
    assert store.get(mid).speakers["s1"] == "Speaker 1"
    assert transcript(w).splitlines()[0] == "Speaker 1 0:02"


def test_escape_cancels_a_speaker_rename(make, store, clock):
    mid = add(store, clock, "Budget")
    w = make()
    w.edit_speaker("s2")
    w.speaker_field.setText("Jonas")
    w.speaker_field.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert store.get(mid).speakers["s2"] == "Speaker 2"
    assert w.speaker_box.isHidden()


def test_names_are_links_to_their_speaker(make, store, clock):
    add(store, clock, "Budget")
    w = make()
    doc = w.transcript.document()
    hrefs = set()
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            fmt = it.fragment().charFormat()
            if fmt.isAnchor():
                hrefs.add(fmt.anchorHref())
            it += 1
        block = block.next()
    assert hrefs == {"speaker:s1", "speaker:me", "speaker:s2"}
    edited = []
    w.edit_speaker = lambda k, n=None: edited.append(k)
    from PySide6.QtCore import QUrl

    w.transcript._anchor(QUrl("speaker:s2"))
    assert edited == ["s2"]


# -- copy, export, delete ------------------------------------------------------------------


def test_copy_transcript(make, store, clock, no_side_effects):
    mid = add(store, clock, "Budget")
    w = make()
    w.copy_button.click()
    assert no_side_effects == [store.export_text(mid)]
    assert w.copy_button.text() == L.COPIED and w.copy_button.symbol == "checkmark"


def test_one_main_action_and_a_quiet_one_and_no_copy_for_ai(make, store, clock):
    add(store, clock, "Budget")
    w = make()
    assert not hasattr(w, "ai_button") and not hasattr(L, "COPY_AI") and not hasattr(store, "for_ai")
    assert (w.copy_button.look, w.export_button.look) == ("pill", "quiet")
    assert (w.copy_button.symbol, w.export_button.symbol) == ("doc.on.doc", "square.and.arrow.up")
    assert w.export_button.x() > w.copy_button.x() + w.copy_button.width()  # Export right of the pill, apart
    widths = [b.width() for b in (w.copy_button, w.export_button)]
    w.copy_button.click()
    assert [b.width() for b in (w.copy_button, w.export_button)] == widths  # nothing moves


def test_the_header_shares_the_columns_left_edge(make, store, clock):
    from lyssna.ui.window import ink_left

    add(store, clock, "Budget")
    w = make()
    cx = L.LIST_W + 1 + L.column(w.width() - L.LIST_W - 1)[0]
    meta = w.meta.x() + w.meta.paint_offset.x() + ink_left(w.meta.font(), w.meta.value())
    title = w.title_view.x() + L.TITLE_EDIT_PAD  # where the view puts the first glyph's ink
    assert meta == pytest.approx(cx) and title == cx and w.copy_button.x() == cx
    assert L.RULE_X - L.DOT_R == 0  # the dots' left edge on the same line


def test_wide_windows_keep_a_readable_measure_on_the_left(make, store, clock):
    add(store, clock, "Budget")
    w = make()
    w.window().resize(1600, 800)
    w.window()._layout()
    assert w.transcript.left == L.PANE_PAD and w.transcript.col_w == L.COLUMN_MAX
    assert L.COLUMN_MAX - L.INDENT == L.READING_MAX


def test_copied_goes_back_after_a_moment(make, store, clock, monkeypatch):
    add(store, clock, "Budget")
    calls = []
    monkeypatch.setattr(MW, "later", lambda delay, fn, context: calls.append((delay, fn)))
    w = make()
    w.copy_transcript()
    assert calls and calls[0][0] == L.COPIED_FOR
    calls[0][1]()
    assert w.copy_button.text() == L.COPY


def test_command_c_with_nothing_selected_copies_the_transcript(make, store, clock, no_side_effects):
    mid = add(store, clock, "Budget")
    w = make()
    w.transcript.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier))
    assert QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier).matches(QKeySequence.StandardKey.Copy)
    assert no_side_effects == [store.export_text(mid)]
    key(w, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert len(no_side_effects) == 2


def test_command_c_with_a_selection_copies_only_that(make, store, clock, no_side_effects):
    add(store, clock, "Budget")
    w = make()
    cursor = w.transcript.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(5, cursor.MoveMode.KeepAnchor)
    w.transcript.setTextCursor(cursor)
    w.transcript.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier))
    assert no_side_effects == []  # the text browser copied the selection itself


@pytest.mark.parametrize("name, chosen, kind", [
    ("notes.md", "", "markdown"),
    ("notes.txt", "", "text"),
    ("notes", L.EXPORT_FILTERS[1], "text"),
    ("notes", L.EXPORT_FILTERS[0], "markdown"),
])
def test_export_writes_by_extension(make, store, clock, tmp_path, monkeypatch, name, chosen, kind):
    mid = add(store, clock, "Q4: plan / budget?")
    asked = []

    def ask(parent, suggested):
        asked.append(suggested)
        return str(tmp_path / name), chosen

    monkeypatch.setattr(MW, "ask_save_path", ask)
    w = make()
    w.export_button.click()
    assert asked[0].endswith("Q4 plan budget.md")
    written = list(tmp_path.glob("notes*"))
    assert len(written) == 1
    expected = store.export_markdown(mid) if kind == "markdown" else store.export_text(mid)
    assert written[0].read_text(encoding="utf-8") == expected
    assert written[0].suffix == (".md" if kind == "markdown" else ".txt")


def test_export_cancelled_writes_nothing(make, store, clock, tmp_path, monkeypatch):
    add(store, clock)
    monkeypatch.setattr(MW, "ask_save_path", lambda parent, suggested: ("", ""))
    w = make()
    w.export()
    assert list(tmp_path.glob("*.md")) == []


def test_export_that_fails_says_so(make, store, clock, tmp_path, monkeypatch):
    add(store, clock)
    monkeypatch.setattr(MW, "ask_save_path", lambda parent, suggested: (str(tmp_path / "no" / "such" / "x.md"), ""))
    w = make()
    w.export()
    assert w.export_button.text() == L.NOT_SAVED


def test_delete_asks_first_then_selects_the_next(make, store, clock):
    a = add(store, clock, "A", NOW - timedelta(hours=3))
    b = add(store, clock, "B", NOW - timedelta(hours=2))
    c = add(store, clock, "C", NOW - timedelta(hours=1))
    w = make()
    w.select(b)
    asked = []
    w._confirm = lambda message, info, ok, then: asked.append((message, info, ok, then))
    rows = w._more_rows()
    assert [r[0] for r in rows if r] == [L.MENU_RENAME, L.MENU_COPY, L.MENU_EXPORT, L.DELETE]
    rows[-1][2](b)
    assert asked[0][:3] == ("Delete this meeting?", "The transcript is removed from this computer.", "Delete")
    assert store.get(b) is not None  # nothing yet
    asked[0][3]()
    assert store.get(b) is None
    assert w.selected_id() == a  # the next one down
    assert [r.title for r in w.rows()] == ["C", "A"]
    assert c


def test_deleting_the_last_meeting_shows_the_empty_state(make, store, clock):
    add(store, clock)
    w = make()
    w._confirm = lambda message, info, ok, then: then()
    w.delete_meeting()
    assert w.items == [] and w.state.texts() == [L.EMPTY_TITLE, L.EMPTY_MENU_LINE]


def test_open_folder_is_offered_when_the_app_gives_it(make, store, clock):
    mid = add(store, clock)
    opened = []
    w = make(on_open_folder=opened.append)
    rows = w._more_rows()
    assert [r[0] for r in rows if r][-2:] == [L.OPEN_FOLDER, L.DELETE]
    rows[-3][2](mid)
    assert opened == [mid]
    menu = w._more_menu()
    assert [a.text() for a in menu.actions()][-3:] == [L.OPEN_FOLDER, "", L.DELETE]
    assert [a.text() for a in menu.actions() if not a.isSeparator()][-2:] == [L.OPEN_FOLDER, L.DELETE]


# -- search --------------------------------------------------------------------------------


def test_search_filters_and_highlights(make, store, clock):
    add(store, clock, "Hiring", NOW - timedelta(hours=3),
        turns=[{"speaker": "s1", "start": 1.0, "end": 2.0, "text": "We hire two people."}])
    budget = add(store, clock, "Budget", NOW - timedelta(hours=2))
    w = make()
    w.window().search_field.setText("NUMBERS")
    assert [r.title for r in w.rows()] == ["Budget"]
    assert w.selected_id() == budget
    hits = w.transcript.extraSelections()
    assert len(hits) == 1 and hits[0].cursor.selectedText().lower() == "numbers"
    w.window().search_field.setText("")
    assert len(w.rows()) == 2
    assert w.transcript.extraSelections() == []


def test_search_with_no_hits(make, store, clock):
    add(store, clock)
    w = make()
    w.window().search_field.setText("nothing like it")
    assert kinds(w) == ["empty"] and list_texts(w) == [LB.NO_MATCH["meetings"]]
    assert w.selected_id() is None
    assert w.title_view.isHidden() and w.transcript.isHidden() and w.state.isHidden()
    assert not w.window().search_box.isHidden()


def test_find_shortcut_focuses_search(make, store, clock):
    add(store, clock)
    w = make()
    w.window().search_field.setText("abc")
    w.window().focus_search()
    assert w.window().search_field.selectedText() == "abc"


# -- live updates --------------------------------------------------------------------------


def test_live_refresh_keeps_the_selection_and_the_scroll(make, store, clock):
    long_turns = [{"speaker": f"s{i % 3 + 1}", "start": i * 5.0, "end": i * 5.0 + 4, "text": "Words that go on. " * 12}
                  for i in range(120)]
    older = add(store, clock, "Long", NOW - timedelta(hours=2), turns=long_turns)
    add(store, clock, "Short", NOW - timedelta(hours=1))
    w = make()
    w.select(older)
    bar = w.transcript.verticalScrollBar()
    assert bar.maximum() > 1000
    bar.setValue(900)
    add(store, clock, "Newer still", NOW - timedelta(minutes=10))
    w.tick()
    assert [r.title for r in w.rows()] == ["Newer still", "Short", "Long"]
    assert w.selected_id() == older
    assert bar.value() == 900  # the transcript was not even redrawn
    store.rename_speaker(older, "s2", "Jonas")
    w.tick()
    assert "Jonas" in transcript(w)
    assert bar.value() == 900  # redrawn, at the same place


def test_a_meeting_that_finishes_while_shown_gets_its_transcript(make, store, clock):
    clock.t = NOW - timedelta(minutes=40)
    m = store.create("Live")
    store.update(m.id, status="processing", seconds=600)
    clock.t = NOW
    w = make()
    assert w.transcript.isHidden()
    store.finish(m.id, TURNS)
    w.tick()
    assert not w.transcript.isHidden() and "Send them to me after." in transcript(w)
    assert not w.copy_button.isHidden()


def test_a_change_while_a_speaker_is_renamed_waits(make, store, clock):
    mid = add(store, clock)
    w = make()
    w.edit_speaker("s1")
    w.speaker_field.setText("Maya")
    store.rename(mid, "Renamed elsewhere")
    w.tick()
    assert not w.speaker_box.isHidden() and w.speaker_field.text() == "Maya"  # not swept away
    w.save_speaker()
    assert w.title_view.text == "Renamed elsewhere" and store.get(mid).speakers["s1"] == "Maya"


def test_scheme_change_redraws_the_transcript(make, store, clock):
    from lyssna.ui import theme

    add(store, clock)
    w = make()
    before = w.transcript.document()
    theme.set_scheme("dark")
    try:
        w.window()._scheme_changed()
        assert w.transcript.document() is not before
        assert "Send them to me after." in transcript(w)
    finally:
        theme.set_scheme(None)


def test_a_long_meeting_opens_quickly(make, store, clock):
    import time

    turns = [{"speaker": ("me", "s1", "s2", "s3")[i % 4], "start": i * 4.8, "end": i * 4.8 + 4,
              "text": "We should look at the numbers again before we ship this. " * (1 + i % 4)} for i in range(1500)]
    add(store, clock, "Two hours", seconds=7200, turns=turns)
    t0 = time.perf_counter()
    w = make()
    elapsed = time.perf_counter() - t0
    assert w.transcript.document().blockCount() >= 1500
    assert elapsed < 3.0  # about a quarter of a second on a recent Mac; generous for slow CI


def test_previews_build(qapp):
    for name, factory in LW.PREVIEWS.items():
        widget = factory()
        assert widget.width() > 0, name
        widget.close()
        widget.deleteLater()


# -- the list: right-click, keys, rename in place ---------------------------------


def three(store, clock):
    a = add(store, clock, "A", NOW - timedelta(hours=3))
    b = add(store, clock, "B", NOW - timedelta(hours=2))
    c = add(store, clock, "C", NOW - timedelta(hours=1))
    return a, b, c


def asks(w):
    asked = []
    w._confirm = lambda message, info, ok, then: asked.append((message, info, ok, then))
    return asked


def test_the_row_menu_acts_on_the_clicked_row_and_selects_it(make, store, clock, monkeypatch, no_side_effects):
    from types import SimpleNamespace

    from PySide6.QtCore import QPoint

    from lyssna import host

    a, b, c = three(store, clock)
    opened = []
    w = make(on_open_folder=opened.append)
    popped = []
    monkeypatch.setattr(host, "window", SimpleNamespace(NATIVE_MENUS=False))
    monkeypatch.setattr(MW.QMenu, "popup", lambda self, at: popped.append(at))
    row = next(r for r in w.rows() if r.meeting_id == b)
    w.row_menu(row.meeting_id, QPoint(10, 20))
    assert w.selected_id() == b and popped == [QPoint(10, 20)]
    acts = w._menu.actions()
    # Title Case, in groups as Notes' note menu; Delete alone at the end, without an ellipsis.
    assert [x.text() for x in acts] == [L.MENU_RENAME, "", "Copy Transcript", "Export…", "",
                                        "Show in Folder", "", "Delete"]
    assert [x.isSeparator() for x in acts] == [False, True, False, False, True, False, True, False]
    assert all(x.isEnabled() for x in acts)
    acts[2].trigger()
    assert no_side_effects == [store.export_text(b)]
    acts[5].trigger()
    assert opened == [b]
    asked = asks(w)
    acts[7].trigger()
    assert asked[0][:3] == (L.DELETE_ASK, L.DELETE_INFO, L.DELETE_OK)
    asked[0][3]()
    assert store.get(b) is None and w.selected_id() == a  # the next one down
    assert c


def test_the_native_row_menu_gets_a_separator_and_the_rows_actions(make, store, clock, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtCore import QPoint

    from lyssna import host

    a, b, _c = three(store, clock)
    shown = []

    def pop_up_menu(rows, x, y, picked):
        shown.append(rows)
        picked(0)  # Rename
        return True

    monkeypatch.setattr(host, "window", SimpleNamespace(NATIVE_MENUS=True, pop_up_menu=pop_up_menu))
    w = make()
    w.row_menu(a, QPoint(0, 0))
    assert shown[0] == [(L.MENU_RENAME, False, True, "pencil"), None,
                        (L.MENU_COPY, False, True, "doc.on.doc"),
                        (L.MENU_EXPORT, False, True, "square.and.arrow.up"), None,
                        (L.DELETE, False, True, "trash")]
    assert w.selected_id() == a and w._renaming == a
    assert b


def test_a_meeting_being_written_or_recorded_cannot_be_deleted_from_the_list(make, store, clock, monkeypatch):
    proc = add(store, clock, "Writing", NOW - timedelta(hours=1), status="processing")
    rec = add(store, clock, "Live", NOW - timedelta(minutes=5), status="recording")
    w = make(on_open_folder=lambda _id: None)
    asked = asks(w)
    for mid in (proc, rec):
        meeting = store.get(mid)
        rows = [r for r in w._row_menu_rows(meeting) if r is not None]
        assert [(t, e) for t, _s, _a, e in rows] == [(L.MENU_RENAME, True), (L.MENU_COPY, False), (L.MENU_EXPORT, False),
                                                     (L.OPEN_FOLDER, False), (L.DELETE, False)]
        w.select(mid, focus_list=True)
        key(w, Qt.Key.Key_Delete)
        w.delete_from_list(mid)
    assert asked == [] and store.get(proc) is not None and store.get(rec) is not None


def test_delete_and_backspace_ask_then_delete_on_ok(make, store, clock):
    a, b, c = three(store, clock)
    w = make()
    w.select(c, focus_list=True)
    for k, mods in ((Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier),
                    (Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier),
                    (Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)):  # Command-Backspace on the Mac
        asked = asks(w)
        key(w, k, mods)
        assert len(asked) == 1 and asked[0][:3] == (L.DELETE_ASK, L.DELETE_INFO, L.DELETE_OK)
    assert store.get(c) is not None  # nothing yet
    asked[0][3]()
    assert store.get(c) is None and w.selected_id() == b
    # The last one in the list: the one above is chosen.
    w.select(a, focus_list=True)
    asked = asks(w)
    key(w, Qt.Key.Key_Delete)
    asked[0][3]()
    assert w.selected_id() == b and [r.title for r in w.rows()] == ["B"]
    asked = asks(w)
    key(w, Qt.Key.Key_Delete)
    asked[0][3]()
    assert kinds(w) == [] and w.state.texts() == [L.EMPTY_TITLE, L.EMPTY_MENU_LINE]


def test_cancel_deletes_nothing(make, store, clock):
    _a, b, _c = three(store, clock)
    w = make()
    w.select(b, focus_list=True)
    w._confirm = lambda message, info, ok, then: None  # Cancel
    key(w, Qt.Key.Key_Delete)
    assert store.get(b) is not None and w.selected_id() == b and len(w.rows()) == 3


def test_keys_in_the_search_or_a_rename_field_do_not_delete(make, store, clock):
    from PySide6.QtWidgets import QApplication

    _a, b, _c = three(store, clock)
    w = make()
    w.select(b, focus_list=True)
    asked = asks(w)
    w.window().search_field.setFocus()
    assert not w.list_focused()
    for k in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete, Qt.Key.Key_Return):
        QApplication.sendEvent(w.window().search_field, QKeyEvent(QKeyEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier))
        key(w, k)  # as if the field had passed it on
    w.transcript.setFocus()
    key(w, Qt.Key.Key_Backspace)
    assert asked == [] and w._renaming is None
    w.rename_in_list(b)
    field = w._row(b).edit_field
    field.setText("Bud")
    QApplication.sendEvent(field, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier))
    key(w, Qt.Key.Key_Delete)
    assert asked == [] and field.text() == "Bu" and store.get(b) is not None
    w.edit_title()
    key(w, Qt.Key.Key_Delete)
    assert asked == []


def test_return_renames_the_row_in_place(make, store, clock):
    _a, b, _c = three(store, clock)
    w = make()
    w.select(b, focus_list=True)
    key(w, Qt.Key.Key_Return)
    row = w._row(b)
    assert w._renaming == b and row.editing and row.edit_field.text() == "B"
    assert row.edit_field.selectedText() == "B"
    # The field's text where the title was: the same x, on the same baseline.
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QFontMetricsF

    assert row.edit_field.mapTo(row, QPoint(0, 0)).x() + 2 == L.ROW_PAD_X
    h, fm = row.edit_field.height(), QFontMetricsF(row.edit_field.font())
    baseline = row.edit_field.mapTo(row, QPoint(0, 0)).y() + (h - fm.height()) / 2 + fm.ascent()
    assert abs(baseline - row.title_baseline()) <= 0.5
    store.rename(b, "Changed elsewhere")
    w.tick()
    assert w._row(b).edit_field is row.edit_field  # a change meanwhile does not sweep the field away
    row.edit_field.setText("Budget  review")
    row.edit_field.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert store.get(b).title == "Budget review" and w._renaming is None
    assert w._row(b).title == "Budget review" and w.title_view.text == "Budget review"
    key(w, Qt.Key.Key_Return)
    w._row(b).edit_field.setText("Other")
    w._row(b).edit_field.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert store.get(b).title == "Budget review" and not w._row(b).editing


def test_choosing_another_row_saves_a_rename(make, store, clock):
    a, b, _c = three(store, clock)
    w = make()
    w.rename_in_list(b)
    w._row(b).edit_field.setText("Saved")
    w.select(a, focus_list=True)
    assert store.get(b).title == "Saved" and w._renaming is None and w.selected_id() == a


def test_rows_have_no_buttons(make, store, clock):
    """As in Notes, a row is only a row: nothing to click by mistake, under the cursor or not."""
    _a, b, _c = three(store, clock)
    w = make()
    row = w._row(b)
    row.set_hover(True)
    assert [c for c in row.children() if isinstance(c, QWidget) and not c.isHidden()] == []


def test_both_menus_are_one_menu(make, store, clock):
    """The "…" button's menu has the right-click menu's rows, symbols and groups; its Rename
    renames in the header."""
    mid = add(store, clock)
    w = make(on_open_folder=lambda _id: None)
    strip = lambda rows: [None if r is None else (r[0], r[1], r[3]) for r in rows]  # noqa: E731
    assert strip(w._more_rows()) == strip(w._row_menu_rows(store.get(mid)))
    w._more_rows()[0][2](mid)
    assert w._editing_title and w._renaming is None


def test_a_row_shows_the_meetings_first_words(make, store, clock):
    add(store, clock, "Silent", NOW - timedelta(hours=2), turns=[], seconds=6)
    add(store, clock, "Budget")
    w = make()
    assert w.rows()[0].snippet.startswith("Shall we start with the budget?")
    assert w.rows()[1].texts() == ["Silent", "15:00 · 6 s", "Nobody was heard"]
    assert L.snippet(["  Two   words ", "more"]) == "Two words more"
    assert len(L.snippet(["word " * 100])) == L.SNIPPET_MAX


def test_hairlines_between_rows_but_not_beside_the_chosen_one(make, store, clock):
    a = add(store, clock, "A", NOW - timedelta(hours=4))
    b = add(store, clock, "B", NOW - timedelta(hours=3))
    c = add(store, clock, "C", NOW - timedelta(hours=2))
    d = add(store, clock, "D", NOW - timedelta(hours=1))
    add(store, clock, "Yesterday", NOW - timedelta(days=1))
    w = make()

    def below():  # the rows with a hairline under them
        rows = {r.meeting_id: r for r in w.rows()}
        return {mid for mid, r in rows.items() for rule in w.doc.rules if rule.y() == r.y() + r.height()}

    assert below() == {c, b}  # D is chosen: nothing under it; nothing across the day's end under A
    rule = w.doc.rules[0]
    row = w.rows()[0]
    assert rule.x() == row.x() + L.ROW_PAD_X and rule.width() == row.width() - 2 * L.ROW_PAD_X and rule.height() == 1
    w.select(b)
    assert below() == {d}  # not above or below B
    w._row(d).set_hover(True)
    assert below() == set()
    assert a


def test_the_menu_button_sits_at_the_windows_edge_at_every_width(make, store, clock):
    add(store, clock, "A title long enough to run under the menu button if nothing stopped it " * 3)
    w = make()
    for width in (LB.MIN_W, 1000, 1500, 2400):
        w.window().resize(round(width), round(LB.H))
        w.window()._layout()  # a hidden window hears no resize event
        b = w.more_button
        glyph_right = b.x() + (L.MORE_BTN + L.MORE_ICON) / 2
        assert glyph_right == pytest.approx(width - L.PANE_PAD, abs=0.5)  # mirrors the header's left inset
        assert w.title_view.x() + w.title_view.width() <= b.x() + (b.width() - L.MORE_BTN) / 2 - L.ACTION_GAP + 0.5
        assert w.title_field.x() + w.title_field.width() + w.title_box.x() <= b.x()
        assert w.rule.x() == L.LIST_W + 1 and w.rule.x() + w.rule.width() == width
        assert w.transcript.col_w <= L.COLUMN_MAX  # the reading column is as it was


def test_a_meeting_nobody_was_heard_in_has_no_action_row_and_a_centred_line(make, store, clock):
    add(store, clock, "Quick", turns=[], seconds=6)
    w = make()
    assert w.state.texts() == [L.NOBODY_LINE]
    assert all(b.isHidden() for b in (w.copy_button, w.export_button))
    block, _lines = w.state._block()
    assert w.state._top(block) == round((w.state.height() - block) / 2)


# -- real mouse events on the rows -------------------------------------------------------------


def owners_four(store, clock):
    """The owner's list: three meetings nobody was heard in and one with words."""
    words = " ".join(["word"] * 100)
    ids = []
    for hours, secs, turns in ((5, 8, []), (4, 60, [{"speaker": "me", "start": 0.0, "end": 50.0, "text": words}]),
                               (3, 2, []), (2, 5, [])):
        ids.append(add(store, clock, "", NOW - timedelta(hours=hours), turns=turns, seconds=secs))
    return ids


@pytest.fixture
def shown(make, store, clock):
    owners_four(store, clock)
    w = make()
    w.window().resize(990, 730)
    w.window().show()
    yield w
    w.window().hide()


def click(row, travel=(0, 0)):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    c = row.rect().center()
    QTest.mouseMove(row, c)
    QTest.mousePress(row, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c)
    end = c + QPoint(*travel)
    if travel != (0, 0):
        QTest.mouseMove(row, end)
    QTest.mouseRelease(row, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)


def test_a_real_click_with_a_little_travel_chooses_the_row(shown):
    w = shown
    row = w.rows()[2]
    click(row, travel=(2, 1))  # a hand moves a little between press and release
    assert w.selected_id() == row.meeting_id and w._row(row.meeting_id).selected


def test_ten_alternating_real_clicks_each_choose_their_row_quickly(shown, caplog):
    import logging
    import statistics
    import time

    w = shown
    caplog.set_level(logging.INFO, logger="lyssna.ui.meetings")
    took = []
    for i in range(10):
        row = w.rows()[(2, 1, 3, 0)[i % 4]]
        t0 = time.perf_counter()
        click(row, travel=(1, 1))
        took.append(time.perf_counter() - t0)
        assert w.selected_id() == row.meeting_id, i
        assert w.title_view.text == w._store().get(row.meeting_id).title  # the header follows, empty meetings too
    # The regression this guards made every click take hundreds of ms. A few ms here; the median
    # ignores one click that a shared CI machine stalls (0.13 s was seen once on GitHub's Mac),
    # and the slowest click still has to stay well under the regression's time.
    took.sort()
    assert statistics.median(took) < 0.05, took
    assert took[-1] < 0.3, took
    released = [r.getMessage() for r in caplog.records if "release on row" in r.getMessage()]
    assert len(released) == 10 and all("same row widget True" in m and "inside True" in m for m in released)


def test_idle_polling_does_not_recreate_rows(shown):
    w = shown
    rows = [id(r) for r in w.rows()]
    for _ in range(6):
        w.tick()
    w.rows()[1].set_hover(True)
    w.tick()
    assert [id(r) for r in w.rows()] == rows


# -- clicks after a menu, a delete or a rename -------------------------------------------------
#
# Qt's view of a Mac window (QNSView) keeps the set of mouse buttons it believes are held: a
# press adds its button, a release takes it away, and every mouse event carries the set. A
# native menu opened on a right-button press (pop_up_menu, an NSMenu) runs its own loop, which
# swallows that button's release, so the set kept the right button. Qt's own menus reset the set
# afterwards (QCocoaMenu::showPopup calls the view's resetMouseButtons); Lyssna's did not, and
# from then on Qt took every left click in the window for a second button: the press went to the
# row right-clicked before (or, once that row was gone, the release was dropped), so no row could
# be chosen until Lyssna was restarted. `Mac` models that view; the events go through Qt's own
# routing (QWidgetWindow), as a real click does.


class Mac:
    """The button set of Qt's view of the window (QNSView's m_buttons) and the buttons really
    held, a native menu that swallows the release of the press that opened it, the confirmation
    sheet, and forget_mouse_buttons (the view's resetMouseButtons)."""

    NATIVE_MENUS = True

    def __init__(self, window, pick: str | None = None):
        from lyssna import host

        self.base = host.window  # everything else, as the tests' host has it
        self.window = window
        self.held = Qt.MouseButton.NoButton   # what Qt's view believes
        self.down = Qt.MouseButton.NoButton   # what the hand holds
        self.pick = pick                      # the menu row chosen, by title (None: dismissed)
        self.menus: list[list] = []
        self.sheets: list = []
        self.resets = 0

    def __getattr__(self, name):
        return getattr(self.base, name)

    # the view
    def _send(self, kind, widget, button, at=None):
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication

        local = at if at is not None else widget.rect().center()
        pos = QPointF(widget.mapTo(self.window, local))
        ev = QMouseEvent(kind, pos, pos, QPointF(widget.mapToGlobal(local)), button, self.held,
                         Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(self.window.windowHandle(), ev)

    def press(self, widget, button=Qt.MouseButton.LeftButton, at=None):
        from PySide6.QtCore import QEvent

        self._send(QEvent.Type.MouseMove, widget, Qt.MouseButton.NoButton, at)  # the hand comes to it first
        self.held |= button
        self.down |= button
        self._send(QEvent.Type.MouseButtonPress, widget, button, at)

    def release(self, widget, button=Qt.MouseButton.LeftButton, at=None):
        from PySide6.QtCore import QEvent

        self.held &= ~button
        self.down &= ~button
        self._send(QEvent.Type.MouseButtonRelease, widget, button, at)

    def click(self, widget):
        self.press(widget)
        self.release(widget)

    def right_click(self, widget):
        """A right-click on `widget`: the menu opens on the press and its loop takes the release."""
        self.press(widget, Qt.MouseButton.RightButton)
        self.down &= ~Qt.MouseButton.RightButton  # let go over the menu: the view never hears it

    # host.window
    def pop_up_menu(self, rows, x, y, picked):
        self.menus.append(rows)
        titles = [None if r is None else r[0] for r in rows]
        if self.pick is not None:
            picked(titles.index(self.pick))
        return True

    def confirm_sheet(self, widget, message, info, ok, then):
        self.sheets.append(then)
        return True

    def forget_mouse_buttons(self, widget, force=False):
        if self.down and not force:
            return False
        self.held = Qt.MouseButton.NoButton
        self.resets += 1
        return True


def distinct(store, clock, n=4):
    """`n` meetings an hour apart, each with its own words; newest first in the list."""
    ids = []
    for i in range(n):
        turns = [{"speaker": "s1", "start": 1.0, "end": 5.0, "text": f"Meeting number {i} says this."}]
        ids.append(add(store, clock, f"M{i}", NOW - timedelta(hours=n - i), turns=turns))
    return ids


@pytest.fixture
def on_mac(make, store, clock, monkeypatch):
    from lyssna import host

    distinct(store, clock)
    w = make()
    lib = w.window()
    lib.resize(990, 730)
    lib.show()
    mac = Mac(lib)
    monkeypatch.setattr(host, "window", mac)
    yield w, mac
    lib.hide()


def flush():
    """What the event loop does between two clicks: the rows a rebuild let go are deleted."""
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def every_row_chooses(w, mac):
    """Click every row in turn, twice round: each click chooses its meeting and shows its words."""
    for _ in range(2):
        for i in range(len(w.rows())):
            row = w.rows()[i]
            mac.click(row)
            flush()
            m = w._store().get(row.meeting_id)
            assert w.selected_id() == m.id and w._row(m.id).selected, (i, m.title)
            assert w.title_view.text == m.title and m.turns[0]["text"] in transcript(w), (i, m.title)


def healed(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "would have been ignored" in r.getMessage()]


@pytest.mark.parametrize("pick", [L.DELETE, L.MENU_COPY, L.MENU_RENAME, None])
def test_rows_choose_after_the_right_click_menu(on_mac, caplog, pick):
    """The owner's report: after deleting a meeting from its right-click menu no other meeting
    could be chosen. Any row of that menu (or none) left the window so, delete or not: the menu
    took the right button's release. Now the window is told no button is held once the menu
    closes, before its choice runs, and every click chooses as before (the fallback below is
    not needed)."""
    import logging

    caplog.set_level(logging.INFO, logger="lyssna.ui.meetings")
    w, mac = on_mac
    mac.pick = pick
    gone = w.rows()[1].meeting_id
    mac.right_click(w.rows()[1])
    assert len(mac.menus) == 1 and w.selected_id() == gone
    assert mac.resets >= 1 and mac.held == Qt.MouseButton.NoButton
    if pick == L.DELETE:
        assert len(mac.sheets) == 1
        mac.sheets[0]()  # Delete
        assert w._store().get(gone) is None and len(w.rows()) == 3
    if pick == L.MENU_RENAME:
        assert w._renaming == gone  # the field stays open until a click elsewhere saves it
    flush()
    every_row_chooses(w, mac)
    assert w._renaming is None and healed(caplog) == []


def test_the_menus_choice_runs_after_the_window_hears_no_button_is_held(on_mac):
    w, mac = on_mac
    seen = []
    mac.pick = L.MENU_COPY
    real = w._copy_from_list
    w._copy_from_list = lambda mid: (seen.append(mac.held), real(mid))
    for row in w.rows():
        row.owner = w
    mac.right_click(w.rows()[2])
    assert seen == [Qt.MouseButton.NoButton]  # an Export… dialog opened by the choice finds the window sound


def test_a_click_qt_counts_another_button_for_still_chooses_and_says_why(on_mac, caplog):
    """The fallback: a release lost some other way (Qt still counts the right button as held,
    nothing pressed before is left): the press chooses, the window is told no button is held,
    and one line in the log says why the click would have been ignored."""
    import logging

    caplog.set_level(logging.INFO, logger="lyssna.ui.meetings")
    w, mac = on_mac
    mac.held = Qt.MouseButton.RightButton
    row = w.rows()[3]
    mac.click(row)
    flush()
    assert w.selected_id() == row.meeting_id
    lines = healed(caplog)
    assert len(lines) == 1 and lines[0].startswith("meetings: ") and "the right button" in lines[0]
    assert row.meeting_id in lines[0] and "reset" in lines[0]
    every_row_chooses(w, mac)
    assert len(healed(caplog)) == 1  # once healed, clicks are plain clicks again


def test_a_click_qt_gives_to_the_row_pressed_before_still_chooses_and_says_why(on_mac, caplog):
    """The fallback, when the menu's own reset was missed: the press goes to the row
    right-clicked before (the pointer is not on it); the row under the pointer is chosen."""
    import logging

    caplog.set_level(logging.INFO, logger="lyssna.ui.meetings")
    w, mac = on_mac
    mac.pick = L.MENU_COPY
    real = mac.forget_mouse_buttons
    mac.forget_mouse_buttons = lambda widget, force=False: False  # this one time, as before the fix
    first = w.rows()[0]
    mac.right_click(first)
    assert mac.held == Qt.MouseButton.RightButton
    mac.forget_mouse_buttons = real
    other = w.rows()[2]
    mac.click(other)
    flush()
    assert w.selected_id() == other.meeting_id
    assert len(healed(caplog)) == 1
    every_row_chooses(w, mac)
    assert len(healed(caplog)) == 1


def test_a_rebuilt_list_and_a_reopened_window_forget_a_lost_release(on_mac, store, clock):
    w, mac = on_mac
    mac.held = Qt.MouseButton.RightButton
    add(store, clock, "New", NOW - timedelta(minutes=5))
    w.tick()  # the store changed: the list is rebuilt
    assert mac.held == Qt.MouseButton.NoButton
    mac.held = Qt.MouseButton.RightButton
    w.window().hide()
    w.window().show()
    assert mac.held == Qt.MouseButton.NoButton
    mac.held = mac.down = Qt.MouseButton.LeftButton  # a button really held is never forgotten
    add(store, clock, "Newer", NOW - timedelta(minutes=1))
    w.tick()
    assert mac.held == Qt.MouseButton.LeftButton
    mac.held = mac.down = Qt.MouseButton.NoButton
    every_row_chooses(w, mac)


def test_rows_choose_while_a_transcript_is_written(on_mac, store, clock):
    """A meeting being written changes the store on every poll, so the list is rebuilt between
    the clicks (and its menu cannot delete it): every click still chooses."""
    w, mac = on_mac
    writing = add(store, clock, "Writing", NOW - timedelta(minutes=30), status="processing")
    w.tick()
    mac.pick = L.DELETE  # disabled for it: nothing happens
    mac.menus.clear()
    mac.pick = None
    mac.right_click(w._row(writing))
    assert w.selected_id() == writing and not mac.sheets
    for n in range(8):
        store.update(writing, seconds=60 + n)
        w.tick()
        row = w.rows()[n % len(w.rows())]
        mac.click(row)
        flush()
        assert w.selected_id() == row.meeting_id, n


# -- the delete question, answered whenever ------------------------------------------------


def test_a_late_answer_deletes_and_keeps_another_choice(on_mac, store):
    """The sheet's answer may come after the list was rebuilt and another meeting chosen: the
    meeting asked about is deleted, the choice made meanwhile stays."""
    w, mac = on_mac
    asked = w.selected_id()
    key(w, Qt.Key.Key_Delete)
    other = w.rows()[2].meeting_id
    w.select(other)
    w._refresh(force=True)
    mac.sheets[0]()
    flush()
    assert store.get(asked) is None and w.selected_id() == other
    every_row_chooses(w, mac)


def test_an_answer_twice_deletes_once(on_mac, store, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="lyssna.ui.meetings")
    w, mac = on_mac
    ids = [r.meeting_id for r in w.rows()]
    key(w, Qt.Key.Key_Delete)
    mac.sheets[0]()
    chosen = w.selected_id()
    mac.sheets[0]()
    assert [m.id for m in store.meetings()] == ids[1:] and w.selected_id() == chosen
    assert any("second answer" in r.getMessage() for r in caplog.records)
    every_row_chooses(w, mac)


def test_no_answer_leaves_nothing_behind(on_mac, store):
    """Cancel never calls back: nothing was set while asking, so the list works on."""
    w, mac = on_mac
    mac.right_click(w.rows()[1])  # the menu dismissed
    mac.pick = L.DELETE
    mac.right_click(w.rows()[2])
    assert len(mac.sheets) == 1  # and never answered
    flush()
    every_row_chooses(w, mac)
    assert len(store.meetings()) == 4


def test_an_answer_after_the_window_closed_or_went(qapp, store, clock, monkeypatch):
    from lyssna import host

    a, b, c = three(store, clock)
    lib = LW.LibraryWindow(meetings=store, now=clock, section="meetings")
    lib.prepare()
    w = lib.meetings
    mac = Mac(lib)
    monkeypatch.setattr(host, "window", mac)
    key(w, Qt.Key.Key_Delete)
    lib.close()  # only hidden
    mac.sheets[0]()
    assert store.get(c) is None and w.selected_id() == b
    w.select(a)
    key(w, Qt.Key.Key_Delete)
    import shiboken6

    shiboken6.delete(lib)  # the window itself is gone
    mac.sheets[1]()
    assert store.get(a) is None and store.get(b) is not None


def test_rows_choose_after_a_delete_from_the_more_menu(on_mac):
    w, mac = on_mac
    mac.pick = L.DELETE
    gone = w.selected_id()
    mac.click(w.more_button)
    assert len(mac.menus) == 1 and len(mac.sheets) == 1
    mac.sheets[0]()
    flush()
    assert w._store().get(gone) is None
    every_row_chooses(w, mac)


@pytest.mark.parametrize("confirm", [True, False])
def test_rows_choose_after_the_delete_key(on_mac, confirm):
    """Deleting from the "…" menu or with the Delete key never lost a release (the menu opens on
    the button's release); they are tested all the same."""
    w, mac = on_mac
    mac.click(w.rows()[2])
    gone = w.selected_id()
    key(w, Qt.Key.Key_Delete)
    assert len(mac.sheets) == 1
    if confirm:
        mac.sheets[0]()
    flush()
    assert (w._store().get(gone) is None) == confirm
    every_row_chooses(w, mac)
