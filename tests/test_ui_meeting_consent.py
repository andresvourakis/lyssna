"""The consent reminder (lyssna/ui/meeting_consent.py) and its words and measurements
(lyssna/ui/layout/meeting_consent.py). Runs on the offscreen platform; nothing is shown and
nothing is copied to the real clipboard."""

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from lyssna.ui.layout import meeting_consent as rules


def test_wording_is_plain():
    words = [rules.CONSENT_TITLE, rules.CONSENT_BODY, rules.CONSENT_MESSAGE_CAPTION, rules.CONSENT_COPY,
             rules.CONSENT_START, rules.CONSENT_CANCEL, rules.CONSENT_WINDOW_TITLE]
    for text in words:
        assert "\u2014" not in text and "!" not in text, text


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

def test_it_opens_with_nothing_focused_and_no_system_focus_box(consent):
    """Start Recording does not take the keyboard on open (no ring round it), and no widget lets
    the Mac draw its own blue box. Return still starts (test_return_starts)."""
    import time

    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QWidget

    consent.present(lambda: None)
    end = time.monotonic() + 0.5
    while time.monotonic() < end and QApplication.activeWindow() is not consent:
        QCoreApplication.processEvents()
        time.sleep(0.005)
    assert consent.focusWidget() is consent and not consent.start_button.hasFocus()
    assert not any(c.testAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect)
                   for c in (consent, *consent.findChildren(QWidget)))
