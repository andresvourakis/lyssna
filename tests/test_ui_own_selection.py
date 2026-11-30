"""Text selected in Lyssna's own windows (lyssna/ui/own_selection.py): read from the Qt widget,
offered the play button by the same selection watcher as any app, and read by the button and
the hotkey, while the button never takes the selection or the focus away. Built offscreen on a
meetings store in the per-test temp dir; the active window is set by hand."""

import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QLineEdit

from lyssna.meeting.store import MeetingStore
from lyssna.selection import AXSelection, SelectionWatcher
from lyssna.ui import library_window as LW
from lyssna.ui import own_selection

TZ = timezone(timedelta(hours=1))
NOW = datetime(2026, 11, 28, 17, 0, tzinfo=TZ)
TURNS = [
    {"speaker": "s1", "start": 2.0, "end": 9.5, "text": "Shall we start with the budget?"},
    {"speaker": "me", "start": 10.0, "end": 12.0, "text": "Yes, I have the numbers."},
]


def pump(until, seconds: float = 3.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if until():
            return
        time.sleep(0.005)
    assert until(), "never happened"


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    """The library window on a meeting, its transcript focused, and taken as the active window."""
    store = MeetingStore(directory=tmp_path / "meetings", now=lambda: NOW)
    m = store.create("Budget")
    store.update(m.id, seconds=600)
    store.finish(m.id, TURNS)
    lib = LW.LibraryWindow(meetings=store, now=lambda: NOW, section="meetings")
    lib.prepare()
    lib.resize(1000, 700)
    lib.show()
    lib.meetings.transcript.setFocus()
    monkeypatch.setattr(own_selection, "QApplication", SimpleNamespace(activeWindow=lambda: lib))
    yield lib
    monkeypatch.undo()
    lib.close()
    lib.deleteLater()


def select(view, start: int, end: int) -> None:
    cursor = QTextCursor(view.document())
    cursor.setPosition(start)
    cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
    view.setTextCursor(cursor)


def test_a_transcript_selection_reads_what_shows_with_each_time_once(window):
    view = window.meetings.transcript
    assert window.focusWidget() is view
    plain = view.toPlainText()
    end = plain.index("Yes, I have") + len("Yes, I have")
    select(view, 0, end)
    sel = own_selection.read()
    assert sel.supported
    assert sel.text == "Speaker 1 0:02\nShall we start with the budget?\nMe 0:10\nYes, I have"
    assert sel.text.count("0:02") == 1 and sel.text.count("0:10") == 1
    assert not any(c in sel.text for c in "  ￼")
    x, y, w, h = sel.bounds
    top_left = view.viewport().mapToGlobal(view.viewport().rect().topLeft())
    assert w > 0 and h > 0 and x >= top_left.x() and y >= top_left.y()
    assert sel.range[0] == "qt" and sel.range[2:] == (0, end)


def test_one_line_bounds_run_from_the_start_to_the_end_of_the_selection(window):
    view = window.meetings.transcript
    at = view.toPlainText().index("Shall")
    select(view, at, at + len("Shall we"))
    sel = own_selection.read()
    assert sel.text == "Shall we"
    x, _y, w, _h = sel.bounds
    first = QTextCursor(view.document())
    first.setPosition(at)
    start = view.viewport().mapToGlobal(view.cursorRect(first).topLeft())
    assert x == start.x() and 0 < w < view.viewport().width() / 2


def test_nothing_selected_in_our_window_is_said_and_another_apps_window_is_none(window, monkeypatch):
    sel = own_selection.read()
    assert sel.supported and sel.text == "" and sel.bounds is None
    monkeypatch.setattr(own_selection, "QApplication", SimpleNamespace(activeWindow=lambda: None))
    assert own_selection.read() is None and own_selection.selected_text() is None


def test_a_password_field_is_never_read(window):
    field = QLineEdit(window)
    field.setText("secret words here")
    field.show()
    field.setFocus()
    field.selectAll()
    assert window.focusWidget() is field and own_selection.read().text == "secret words here"
    field.setEchoMode(QLineEdit.EchoMode.Password)
    assert own_selection.read().text == ""


def test_visible_text_drops_what_is_never_drawn():
    assert own_selection.visible_text("Me 0:10 Hi​ there￼ again") == "Me 0:10\nHi there\nagain"
    assert own_selection.visible_text("￼  ") == ""


def test_a_transcript_selection_shows_the_button_and_the_button_reads_it(window):
    """The whole path: the press snapshot and the after check run on worker threads, which hop to
    the GUI thread; the new selection is the proof, and the play button's read gets its text."""
    view = window.meetings.transcript
    shown = []
    watcher = SelectionWatcher(probe_selection=lambda: own_selection.probe() or AXSelection(False, ""),
                               present=lambda p, bounds, source: shown.append((bounds, source)),
                               enabled=lambda: True, delays=(0.0,), before_timeout=2.0)
    watcher.press(SimpleNamespace(x=10.0, y=10.0))
    pump(lambda: watcher._press.ready.is_set())
    assert watcher._press.before.text == ""  # nothing selected at the press
    at = view.toPlainText().index("Shall")
    select(view, at, at + len("Shall we start"))
    watcher.gesture(SimpleNamespace(x=200.0, y=40.0))
    pump(lambda: shown)
    assert shown[0][1] == "selection" and shown[0][0] is not None
    read = []
    reader = threading.Thread(target=lambda: read.append(own_selection.selected_text()))
    reader.start()
    pump(lambda: read)
    reader.join()
    assert read == ["Shall we start"]


def test_the_same_selection_again_is_no_proof(window):
    view = window.meetings.transcript
    at = view.toPlainText().index("Shall")
    select(view, at, at + len("Shall we"))
    before = own_selection.read()
    from lyssna.selection import selection_proof

    assert not selection_proof(before, own_selection.read())  # a window drag over an old selection


def test_the_play_button_keeps_the_selection_and_the_focus(window):
    from lyssna.ui.selection_button import SelectionButton

    view = window.meetings.transcript
    at = view.toPlainText().index("Shall")
    select(view, at, at + len("Shall we"))
    button = SelectionButton()
    played = []
    button.on_play = lambda: played.append(own_selection.read().text)
    try:
        flags = button.panel.windowFlags()
        assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
        assert button.panel.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        button._present(100.0, 100.0, None, own_selection.read().bounds)
        assert view.textCursor().selectedText() == "Shall we" and window.focusWidget() is view
        button.button.clicked()
        assert played == ["Shall we"]
        assert view.textCursor().selectedText() == "Shall we" and window.focusWidget() is view
    finally:
        button.hide()
