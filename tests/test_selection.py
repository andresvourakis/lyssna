import threading
import time

from lyssna.mac.events import Point
from lyssna.selection import AXSelection, SelectionWatcher, offers_button, selection_proof

BOX = (1.0, 2.0, 3.0, 4.0)
NONE = AXSelection(True, "", ("plain", 3, 0))
UNSUPPORTED = AXSelection(False, "")
OLD = AXSelection(True, "old words", ("plain", 20, 9), BOX)
NEW = AXSelection(True, "hello world", ("plain", 0, 11), BOX)


def make(selections, enabled=True, delays=(0, 0), copied=None, sources=None, before_timeout=0.5, slow_before=0.0,
         drawn=False):
    """`selections` are the AX answers in order: the before-snapshot first, then each after-probe.
    `copied` is the text someone else put on the clipboard since the press ("" or None: nothing);
    the source each shown button was offered for is appended to `sources`. `slow_before` makes
    the before-snapshot take that long (after taking its answer). `drawn` is the answer of the
    probe for pages that draw their own selection; its calls land in `w.drawn_calls`."""
    answers = list(selections)
    shown = []
    done = threading.Event()
    seen_counts = []
    woken = []
    calls = [0]
    drawn_calls = []

    def probe_selection():
        calls[0] += 1
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if calls[0] == 1 and slow_before:
            time.sleep(slow_before)
        return answer

    def present(p, bounds, source):
        shown.append((p, bounds))
        if sources is not None:
            sources.append(source)
        done.set()

    def probe_copied(count):
        seen_counts.append(count)
        return copied or ""

    def probe_drawn(press, release):
        drawn_calls.append((press, release))
        return drawn

    w = SelectionWatcher(
        probe_selection=probe_selection,
        present=present,
        enabled=lambda: enabled,
        delays=delays,
        before_timeout=before_timeout,
        probe_clipboard=lambda: 7,
        probe_copied=probe_copied,
        wake=lambda: woken.append(1),
        probe_drawn=probe_drawn,
    )
    w.seen_counts = seen_counts
    w.drawn_calls = drawn_calls
    w.woken = woken
    return w, shown, done


HERE = Point(10, 10)


def _join(before):
    for t in set(threading.enumerate()) - before:
        t.join(2)


def run(w, p=HERE):
    """Press and gesture, then wait for the worker threads to finish."""
    before = set(threading.enumerate())
    w.press(p)
    w.gesture(p)
    _join(before)


def test_new_selection_shows_as_a_selection_with_its_bounds():
    sources = []
    w, shown, _ = make([NONE, NEW], sources=sources)
    run(w)
    assert shown == [(Point(10, 10), BOX)]
    assert sources == ["selection"]


def test_ax_cannot_answer_and_nothing_copied_does_not_show():
    # A screenshot region drag over Chrome before it reports anything.
    w, shown, _ = make([UNSUPPORTED, UNSUPPORTED])
    run(w)
    assert shown == []


def test_same_selection_before_and_after_does_not_show():
    # A screenshot or slider drag over text that was already selected.
    w, shown, _ = make([OLD, OLD])
    run(w)
    assert shown == []


def test_missing_before_snapshot_shows_only_on_a_copy():
    w, shown, _ = make([NONE, NEW], before_timeout=0.01, slow_before=0.3)
    run(w)
    assert shown == []
    sources = []
    w, shown, _ = make([NONE, NEW], before_timeout=0.01, slow_before=0.3, copied="hello world", sources=sources)
    run(w)
    assert sources == ["clipboard"]
    assert shown[0][1] is None  # no Accessibility proof: the button sits by the cursor


def test_empty_selection_whose_range_moved_does_not_show():
    # iTerm2: the caret's range moves while output scrolls, with nothing selected.
    w, shown, _ = make([AXSelection(True, "", ("plain", 5, 0)), AXSelection(True, "", ("plain", 90, 0))])
    run(w)
    assert shown == []


def test_retry_catches_a_late_selection():
    w, shown, _ = make([NONE, NONE, NEW])
    run(w)
    assert len(shown) == 1


def test_double_click_compares_with_the_first_press():
    # The first press saw nothing selected; by the second press the app already shows the word.
    w, shown, _ = make([NONE, NEW, NEW])
    before = set(threading.enumerate())
    w.press(HERE, 1)
    _join(before)
    before = set(threading.enumerate())
    w.press(HERE, 2)
    w.gesture(HERE)
    _join(before)
    assert len(shown) == 1


def test_a_press_while_our_own_app_is_in_front_does_not_show():
    # With our app in front capture reads nothing (see test_mac_capture_ax_gate); no rule needed here.
    w, shown, _ = make([UNSUPPORTED, UNSUPPORTED])
    run(w)
    assert shown == []


def test_press_asks_the_front_app_to_report():
    w, _, _ = make([NONE, NONE])
    run(w)
    assert w.woken == [1]


def test_newer_press_cancels_pending_check():
    w, shown, done = make([NONE, NEW], delays=(0.2,))
    w.press(Point(1, 1))
    w.gesture(Point(1, 1))
    w.press(Point(2, 2))  # before the first check's delay elapses
    assert not done.wait(0.4)
    assert shown == []


def test_disabled_never_presents():
    w, shown, _ = make([NONE, NEW], enabled=False)
    run(w)
    assert shown == []


# -- the decision itself, from the facts the watcher gathers ----------------------------


def test_a_new_word_selection_is_proof():
    assert selection_proof(OLD, NEW)
    assert selection_proof(NONE, NEW)
    assert selection_proof(UNSUPPORTED, NEW)  # a reading was taken; the app could not answer then


def test_the_same_text_in_a_new_place_is_proof():
    assert selection_proof(NEW, NEW._replace(range=("plain", 40, 11)))


def test_unchanged_selection_is_no_proof():
    assert not offers_button(NEW, NEW)
    assert not offers_button(UNSUPPORTED, UNSUPPORTED)


def test_missing_before_snapshot_is_no_proof():
    assert not offers_button(None, NEW)
    assert offers_button(None, NEW, copied=True)


def test_nothing_selected_never_shows():
    assert not offers_button(OLD, NONE)
    assert not offers_button(OLD, AXSelection(True, "   "))


def test_single_character_is_not_a_word():
    assert not offers_button(NONE, AXSelection(True, "a"))
    assert not offers_button(NONE, AXSelection(True, " , "))
    assert offers_button(NONE, AXSelection(True, "ab"))


# -- clipboard evidence: programs that copy their own selection -------------------------


def test_copy_on_select_shows_when_ax_says_nothing_selected():
    # A terminal program draws its own selection and copies it; the terminal reports no selection.
    sources = []
    w, shown, _ = make([NONE, NONE], copied="ls -la is a word", sources=sources)
    run(w)
    assert len(shown) == 1 and sources == ["clipboard"]
    assert shown[0][1] is None  # Accessibility has no rectangle for it: the button sits by the cursor
    assert set(w.seen_counts) == {7}  # compared against the change count read at the press


def test_copy_on_select_shows_when_ax_cannot_answer():
    sources = []
    w, _, _ = make([UNSUPPORTED, UNSUPPORTED], copied="hello there", sources=sources)
    run(w)
    assert sources == ["clipboard"]


def test_copy_on_select_over_an_unchanged_old_selection_reads_the_clipboard():
    sources = []
    w, _, _ = make([OLD, OLD], copied="hello there", sources=sources)
    run(w)
    assert sources == ["clipboard"]


def test_copied_text_without_a_word_does_not_show():
    w, shown, _ = make([NONE, NONE], copied=" . ")
    run(w)
    assert shown == []


def test_nothing_copied_still_needs_a_selection():
    w, shown, _ = make([NONE, NONE], copied="")
    run(w)
    assert shown == []


def test_an_accessibility_selection_is_read_as_a_selection():
    sources = []
    w, _, _ = make([NONE, NEW], copied="hello world", sources=sources)
    run(w)
    assert sources == ["selection"]


def test_offers_button_takes_the_copy_as_evidence():
    assert offers_button(NONE, NONE, copied=True)
    assert offers_button(UNSUPPORTED, UNSUPPORTED, copied=True)
    assert offers_button(NEW, NEW, copied=True)  # an old selection, but a fresh copy


# -- pages that draw their own selection: Google Docs (hidden) and Drive's preview (drawn) ----


PAGE = (0.0, 0.0, 100.0, 100.0)
HIDDEN = AXSelection(True, "", ("plain", 0, 1), None, hidden=True, page=PAGE)
CARET = AXSelection(True, "", ("plain", 1, 0))  # Docs with only the caret


def test_a_new_hidden_selection_shows_as_a_selection_without_bounds():
    sources = []
    w, shown, _ = make([CARET, HIDDEN], sources=sources)
    run(w)
    assert shown == [(HERE, None)]
    assert sources == ["selection"]


def test_a_hidden_selection_already_there_counts_for_a_press_inside_the_page():
    sources = []
    w, shown, _ = make([HIDDEN, HIDDEN], sources=sources)
    run(w, Point(50, 50))
    assert sources == ["selection"] and shown[0][1] is None


def test_a_hidden_selection_already_there_does_not_count_for_a_press_outside_the_page():
    # A window drag by its title bar while Docs has text selected.
    w, shown, _ = make([HIDDEN, HIDDEN])
    run(w, Point(150, 50))
    assert shown == []


def test_a_hidden_selection_needs_the_before_snapshot():
    w, shown, _ = make([CARET, HIDDEN], before_timeout=0.01, slow_before=0.3)
    run(w)
    assert shown == []
    assert not selection_proof(None, HIDDEN, HERE)


def test_hidden_selection_proof():
    assert selection_proof(CARET, HIDDEN)
    assert selection_proof(UNSUPPORTED, HIDDEN)
    assert selection_proof(HIDDEN, HIDDEN, Point(1, 1))
    assert not selection_proof(HIDDEN, HIDDEN, Point(101, 1))
    assert not selection_proof(HIDDEN, HIDDEN)  # press unknown
    assert not selection_proof(HIDDEN, HIDDEN._replace(page=None), Point(1, 1))
    assert offers_button(HIDDEN, HIDDEN, press=Point(1, 1))


def test_a_drawn_selection_shows_when_nothing_else_proves_it():
    sources = []
    w, shown, _ = make([NONE, NONE], drawn=True, sources=sources)
    run(w)
    assert shown == [(HERE, None)]
    assert sources == ["selection"]
    assert w.drawn_calls == [(HERE, HERE)]


def test_no_drawn_selection_shows_nothing():
    w, shown, _ = make([NONE, NONE], drawn=False)
    run(w)
    assert shown == []
    assert len(w.drawn_calls) == 2  # asked once per attempt


def test_drawn_probe_is_not_asked_when_the_selection_proved_it():
    sources = []
    w, _, _ = make([NONE, NEW], drawn=True, sources=sources)
    run(w)
    assert sources == ["selection"]
    assert w.drawn_calls == []


def test_drawn_probe_is_not_asked_without_the_before_snapshot():
    w, shown, _ = make([NONE, NONE], drawn=True, before_timeout=0.01, slow_before=0.3)
    run(w)
    assert shown == []
    assert w.drawn_calls == []


def test_drawn_probe_is_not_asked_when_the_clipboard_proved_it():
    sources = []
    w, _, _ = make([NONE, NONE], drawn=True, copied="hello there", sources=sources)
    run(w)
    assert sources == ["clipboard"]
    assert w.drawn_calls == []


def test_the_log_says_which_proof_showed_the_button(caplog):
    caplog.set_level("INFO", logger="lyssna.selection")
    w, _, _ = make([CARET, HIDDEN])
    run(w)
    w, _, _ = make([NONE, NONE], drawn=True)
    run(w)
    lines = [r.getMessage() for r in caplog.records]
    assert any(line.endswith("-> show (hidden)") and "hidden=True" in line for line in lines)
    assert any(line.endswith("-> show (drawn)") and "hidden=False" in line for line in lines)


# -- capture: which clipboard changes count -----------------------------------------


class Pasteboard:
    def __init__(self, count, text):
        self.count, self.text = count, text

    def changeCount(self):
        return self.count

    def stringForType_(self, kind):
        return self.text


def test_copied_since_ignores_our_own_writes(monkeypatch):
    from lyssna.mac import capture

    pb = Pasteboard(10, "hello world")
    class General:
        @staticmethod
        def generalPasteboard():
            return pb

    monkeypatch.setattr(capture, "NSPasteboard", General)
    monkeypatch.setattr(capture, "_own_counts", capture.deque(maxlen=64))
    assert capture.copied_since(10) == ""  # unchanged
    assert capture.copied_since(None) == ""  # count unknown at the press
    assert capture.copied_since(9) == "hello world"  # someone else copied
    capture.note_own_changes(9, 10)  # ...unless it was us
    assert capture.copied_since(9) == ""
    assert capture.own_change(10) and not capture.own_change(9)


def test_our_paste_and_restore_are_noted_as_ours(monkeypatch):
    from lyssna.mac import capture, insert

    class Board:
        def __init__(self):
            self.count, self.items = 3, []

        def changeCount(self):
            return self.count

        def clearContents(self):
            self.count += 1
            self.items = []

        def writeObjects_(self, items):
            self.count += 1
            self.items.extend(items)
            return True

        def pasteboardItems(self):
            return list(self.items)

    monkeypatch.setattr(capture, "_own_counts", capture.deque(maxlen=64))
    board = Board()
    monkeypatch.setattr(insert, "_pasteboard", lambda: board)
    count = insert.put_text("dictated words", transient=True)
    assert count == 5 and capture.own_change(4) and capture.own_change(5)
    capture.restore_pasteboard(board, [{"public.utf8-plain-text": b"before"}])
    assert capture.own_change(board.changeCount())
