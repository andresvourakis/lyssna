"""The meeting indicator (lyssna/ui/meeting_indicator.py) and its pure rules
(lyssna/ui/layout/meeting_indicator.py): what it shows in each state, its width, where it goes
beside the pill on each edge without covering the pill or a toast, its buttons and its timing;
and the consent reminder (lyssna/ui/meeting_consent.py). Runs on the offscreen platform with a
fixed fake screen; nothing is shown and nothing is copied to the real clipboard."""

import time

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from lyssna.meeting.session import MeetingStatus
from lyssna.ui.layout import meeting_indicator as rules
from lyssna.ui.layout.meeting_indicator import (
    EDGE_GAP,
    GAP,
    OPEN,
    PILL_REACH,
    READY,
    WRITING,
    H,
    content,
    elapsed,
    origin,
    toast_anchor,
    width,
)
from lyssna.ui.layout.pill import DOCK_H, FREE_H, MENU_H
from lyssna.ui.layout.toast import BOTTOM, PAD_L, TOAST_H, toast_origin

SCREEN_H = 720.0
VF = (0.0, 0.0, 1280.0, 680.0)  # Mac-style: y up from the bottom


def overlaps(a, b) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def pump(seconds: float = 0.0, until=None) -> None:
    end = time.monotonic() + (seconds if until is None else 2.0)
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if until is not None and until():
            return
        time.sleep(0.005)


def click(widget) -> None:
    centre = QPointF(widget.width() / 2, widget.height() / 2)
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        ev = QMouseEvent(kind, centre, widget.mapToGlobal(centre), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(widget, ev)


# -- the rules -----------------------------------------------------------------------------------


def test_the_running_time():
    assert [elapsed(s) for s in (0, 9.7, 754, 3599, 3725)] == ["0:00", "0:09", "12:34", "59:59", "1:02:05"]


def test_what_shows_in_each_state():
    assert content("idle") is None
    assert content("recording", seconds=754) == ("recording", "12:34", "", "")
    assert content("processing", progress=0.404) == ("processing", WRITING, "40%", "")
    assert content("done", meeting_id="m1") == ("done", READY, "", OPEN)
    assert content("done", message="Nobody was heard in this meeting.", meeting_id="m1")[1].startswith("Nobody")
    assert content("failed", message="The meeting could not start.") == ("failed", "The meeting could not start.", "", "")
    assert content("failed", message="The transcript could not be made.", meeting_id="m1")[3] == OPEN


def test_width_rule():
    assert width("recording", 40) == PAD_L + rules.DOT + rules.DOT_GAP + 40 + rules.TEXT_GAP + rules.STOP + rules.STOP_RIGHT
    assert width("processing", 150, 30) == PAD_L + 150 + rules.PERCENT_GAP + 30 + PAD_L
    assert width("done", 110, 0, 34) == PAD_L + 110 + rules.TEXT_GAP + 34 + 2 * rules.ACTION_PAD + rules.ACTION_RIGHT


def test_wording_is_plain():
    words = [rules.WRITING, rules.READY, rules.OPEN, rules.STOP_TIP, rules.CONSENT_TITLE, rules.CONSENT_BODY,
             rules.CONSENT_MESSAGE_CAPTION, rules.CONSENT_COPY, rules.CONSENT_START, rules.CONSENT_CANCEL, rules.CONSENT_WINDOW_TITLE]
    for text in words:
        assert "—" not in text and "!" not in text, text


def pill_on(edge: str, frac: float = 0.5, thickness: float = 12.0, length: float = 40.0):
    vx, vy, vw, vh = VF
    if edge == "bottom":
        return (vx + vw * frac - length / 2, vy, length, thickness), edge
    x = vx if edge == "left" else vx + vw - thickness
    return (x, vy + vh * frac - length / 2, thickness, length), edge


@pytest.mark.parametrize("edge", ["bottom", "left", "right"])
def test_beside_the_pill_past_its_longest_form(edge):
    anchor = pill_on(edge)
    (px, py, pw, ph), _ = anchor
    w = 120.0
    x, y = origin(VF, w, anchor)
    me = (x, y, w, H)
    vx, vy, vw, vh = VF
    assert vx <= x and x + w <= vx + vw and vy <= y and y + H <= vy + vh
    cx, cy = px + pw / 2, py + ph / 2
    for along in (DOCK_H, MENU_H, FREE_H):  # every form the pill opens into, centred on its spot
        if edge == "bottom":
            form = (cx - along / 2, vy, along, 60.0)
        else:
            form = (px, cy - along / 2, 60.0, along)
        assert not overlaps(me, form), along
    if edge == "bottom":
        assert x == round(cx + PILL_REACH + GAP) and y == vy + BOTTOM
    else:
        assert y == round(cy + PILL_REACH + GAP)
        assert x == (vx + EDGE_GAP if edge == "left" else vx + vw - EDGE_GAP - w)


def test_it_goes_to_the_other_side_where_the_screen_ends():
    anchor = pill_on("bottom", frac=0.95)
    (px, _, pw, _), _ = anchor
    x, _ = origin(VF, 120.0, anchor)
    assert x + 120.0 <= px + pw / 2 - PILL_REACH
    anchor = pill_on("left", frac=0.95)
    (_, py, _, ph), _ = anchor
    _, y = origin(VF, 120.0, anchor)
    assert y + H <= py + ph / 2 - PILL_REACH


def test_with_no_pill_it_sits_where_a_toast_would_and_lifts_over_the_card():
    x, y = origin(VF, 120.0)
    assert (x, y) == (round((1280 - 120) / 2), BOTTOM)
    card = (540.0, 10.0, 300.0, 120.0)
    x, y = origin(VF, 120.0, None, card)
    assert not overlaps((x, y, 120.0, H), card) and y == 10 + 120 + GAP


@pytest.mark.parametrize("edge", ["bottom", "left", "right", None])
def test_a_toast_beside_both_covers_neither(edge):
    anchor = pill_on(edge) if edge else None
    w = 120.0
    x, y = origin(VF, w, anchor)
    me = (x, y, w, H)
    for toast_w in (180.0, 640.0):
        tx, ty = toast_origin(VF, toast_w, toast_anchor(me, anchor))
        toast = (tx, ty, toast_w, TOAST_H)
        assert not overlaps(toast, me)
        if anchor is not None:
            assert not overlaps(toast, anchor[0])


# -- the panel -----------------------------------------------------------------------------------


@pytest.fixture
def screen(qapp, monkeypatch):
    from lyssna.ui import coords

    monkeypatch.setattr(coords, "primary_height", lambda: SCREEN_H)
    monkeypatch.setattr(coords, "visible_frame", lambda screen=None: (0.0, 40.0, 1280.0, 680.0))
    monkeypatch.setattr(coords, "visible_frame_mac", lambda screen=None: VF)
    monkeypatch.setattr(coords, "screen_under_mouse", lambda: None)


@pytest.fixture
def indicator(screen):
    from lyssna.ui.meeting_indicator import MeetingIndicator

    ind = MeetingIndicator()
    ind.stops, ind.opened = [], []
    ind.on_stop = lambda: ind.stops.append(1)
    ind.on_open = ind.opened.append
    yield ind
    ind._follow.stop()
    ind._expire.stop()
    ind._pulse.stop()
    ind.hide()


def status(state, **kw) -> MeetingStatus:
    return MeetingStatus(state=state, session=kw.pop("session", 1), **kw)


def test_recording_shows_the_dot_the_time_and_stop(indicator):
    indicator.update(status("recording", seconds=754))
    assert indicator.visible() and indicator.kind == "recording"
    assert indicator.text.text == "12:34"
    assert indicator.dot.isVisibleTo(indicator.panel) and indicator.stop.isVisibleTo(indicator.panel)
    assert not indicator.action.isVisibleTo(indicator.panel) and not indicator.detail.isVisibleTo(indicator.panel)
    assert indicator.stop.geometry().right() < indicator.frame()[2]
    click(indicator.stop)
    assert indicator.stops == [1]


def test_the_capsule_does_not_twitch_as_the_seconds_count(indicator):
    indicator.update(status("recording", seconds=61))
    w = indicator.frame()[2]
    indicator.update(status("recording", seconds=78))
    assert indicator.frame()[2] == w


def test_the_dot_breathes_unless_motion_is_reduced(indicator, monkeypatch):

    from lyssna.ui import theme

    indicator.update(status("recording", seconds=1))
    assert indicator._pulse.isActive()
    indicator._breathe(0.5)
    assert indicator.dot.level == pytest.approx(rules.PULSE_LOW)
    indicator._breathe(0.0)
    assert indicator.dot.level == pytest.approx(1.0)
    monkeypatch.setattr(theme, "reduce_motion", lambda: True)
    indicator.update(status("recording", seconds=2))
    assert not indicator._pulse.isActive() and indicator.dot.level == 1.0


def test_processing_shows_progress_without_stop(indicator):
    indicator.update(status("recording", seconds=5))
    indicator.update(status("processing", progress=0.4, meeting_id="m1"))
    assert indicator.text.text == WRITING and indicator.detail.text == "40%"
    assert not indicator.stop.isVisibleTo(indicator.panel) and not indicator.dot.isVisibleTo(indicator.panel)
    assert not indicator.action.isVisibleTo(indicator.panel)


def test_ready_offers_open_then_hides_and_stays_hidden(indicator, monkeypatch):
    monkeypatch.setattr(rules, "READY_SECS", 0.05)
    from lyssna.ui import meeting_indicator as mod

    monkeypatch.setattr(mod, "hide_after", lambda kind: 0.05 if kind in ("done", "failed") else None)
    done = status("done", meeting_id="m1", progress=1.0)
    indicator.update(done)
    assert indicator.action.isVisibleTo(indicator.panel) and indicator.action.title == OPEN
    pump(until=lambda: indicator.kind is None)
    assert indicator.kind is None
    indicator.update(done)  # the same finished meeting again: its time is over
    assert indicator.kind is None
    indicator.update(status("recording", seconds=1, session=2))
    assert indicator.kind == "recording"


def test_open_opens_that_meeting_and_hides(indicator):
    indicator.update(status("failed", meeting_id="m7", message="The transcript could not be made."))
    click(indicator.action)
    assert indicator.opened == ["m7"] and indicator.kind is None


def test_idle_hides_it(indicator):
    indicator.update(status("recording", seconds=1))
    indicator.update(status("idle"))
    assert indicator.kind is None


def test_it_sits_beside_the_pill_and_the_toast_goes_beside_both(indicator):
    from lyssna.ui import coords

    anchor = pill_on("bottom")
    indicator.anchor_fn = lambda: (None, anchor, None)
    indicator.update(status("recording", seconds=1))
    frame = coords.mac_rect_from_qt(indicator.frame())
    x, y = origin(VF, frame[2], anchor)
    assert frame[:2] == (x, y)
    joined = indicator.toast_anchor(anchor)
    assert joined[1] == "bottom" and joined[0][2] > anchor[0][2]
    indicator.dismiss()
    assert indicator.toast_anchor(anchor) == anchor


def test_it_follows_the_pill_to_another_edge(indicator):
    from lyssna.ui import coords

    spot = [pill_on("bottom")]
    indicator.anchor_fn = lambda: (None, spot[0], None)
    indicator.update(status("recording", seconds=1))
    spot[0] = pill_on("right")
    indicator.place()
    x, _, w, _ = coords.mac_rect_from_qt(indicator.frame())
    assert x == 1280 - EDGE_GAP - w


def test_it_never_takes_focus(indicator):
    assert indicator.panel.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert indicator.panel.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus


# -- the consent reminder ------------------------------------------------------------------------


@pytest.fixture
def consent(qapp):
    from lyssna.ui.meeting_consent import ConsentWindow

    w = ConsentWindow()
    w.copied = []
    w.copy = w.copied.append
    yield w
    w.hide()
    w.deleteLater()


def test_the_reminder_says_it_plainly(consent):
    from lyssna.controller import MEETING_CHAT_MESSAGE

    assert consent.title.value() == rules.CONSENT_TITLE and consent.body.value() == rules.CONSENT_BODY
    assert consent.caption.value() == rules.CONSENT_MESSAGE_CAPTION
    assert consent.message_box.message.value() == MEETING_CHAT_MESSAGE
    assert consent.copy_button.text() == rules.CONSENT_COPY and consent.copy_button.symbol == "doc.on.doc"
    assert consent.start_button.primary and not consent.cancel_button.primary
    assert consent.start_button.x() > consent.cancel_button.x()


def test_start_recording_starts_once(consent):
    started = []
    consent.present(lambda: started.append(1))
    consent.start_button.click()
    consent.start_button.click()
    assert started == [1] and not consent.isVisible()


@pytest.mark.parametrize("how", ["cancel", "close", "escape"])
def test_cancel_and_close_start_nothing(consent, how):
    from PySide6.QtGui import QKeyEvent

    started = []
    consent.present(lambda: started.append(1))
    if how == "cancel":
        consent.cancel_button.click()
    elif how == "close":
        consent.close()
    else:
        QApplication.sendEvent(consent, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    consent.start()  # nothing is waiting any more
    assert started == [] and not consent.isVisible()


def test_return_starts(consent):
    from PySide6.QtGui import QKeyEvent

    started = []
    consent.present(lambda: started.append(1))
    QApplication.sendEvent(consent, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert started == [1]


def test_copy_puts_the_chat_message_on_the_clipboard(consent):
    from lyssna.controller import MEETING_CHAT_MESSAGE

    box = consent.message_box
    right_before = consent.copy_button.geometry().right()
    message_before = box.message.geometry()
    consent.copy_button.click()
    assert consent.copied == [MEETING_CHAT_MESSAGE]
    assert consent.copy_button.text() == rules.CONSENT_COPIED and consent.copy_button.symbol == "checkmark"
    assert consent.copy_button.geometry().right() == right_before  # it grows to the left
    assert box.message.geometry() == message_before  # the message keeps its lines
    assert consent.copy_button.geometry().left() > box.message.geometry().right()


def test_a_click_on_the_message_box_copies_too(consent):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    from lyssna.controller import MEETING_CHAT_MESSAGE

    QTest.mouseClick(consent.message_box, Qt.MouseButton.LeftButton, pos=QPoint(20, 10))
    assert consent.copied == [MEETING_CHAT_MESSAGE]


def test_the_reminder_lines_up(consent):
    """The title's, body's and caption's first glyphs and the message box's edge share the left
    margin; the box ends on Start Recording's right edge (both drawn half a point inside)."""
    from lyssna.ui.window import ink_left

    m = rules.CONSENT_MARGIN
    for label in (consent.title, consent.body, consent.caption):
        ink = label.x() + label.paint_offset.x() + ink_left(label.font(), label.value())
        assert ink == pytest.approx(m, abs=1e-6), label.value()
    box = consent.message_box
    assert box.x() == m
    assert box.x() + box.width() == consent.start_button.x() + consent.start_button.width() == rules.CONSENT_W - m
    # The groups: the action row has clearly more room above it than the groups above.
    assert rules.CONSENT_BOX_TO_BUTTONS > rules.CONSENT_BODY_TO_CAPTION > rules.CONSENT_TITLE_TO_BODY
    assert consent.start_button.y() == box.y() + box.height() + rules.CONSENT_BOX_TO_BUTTONS
    assert consent.width() <= 460