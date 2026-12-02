"""Setup's Languages view (lyssna/ui/setup_window.py): the line under the welcome that opens it,
the view itself in each state a language can be in, and the way the app and the menu open it.
Built against the setup window's fake controller (no downloads, no config), never shown."""

import pytest
from PySide6.QtCore import QCoreApplication, Qt

from lyssna import host


@pytest.fixture
def make(qapp):
    """make(**fake controller options, system="pc", languages=False) -> (window, controller)."""
    from lyssna.ui.setup_window import _FakeController, _preview

    made = []

    def build(system: str = "pc", languages: bool = False, tab: str = "listen", **state):
        ctl = _FakeController(ready=True, models=True, **state)
        w = _preview(ctl, system=system, languages=languages, tab=tab)
        made.append(w)
        return w, ctl

    yield build
    for w in made:
        w.hide()
        w.deleteLater()
    QCoreApplication.processEvents()


def shown(view) -> bool:
    return not view.isHidden()


def sv(w):
    return w.lang_cards[0]


def test_the_languages_button_sits_top_right_on_every_tab(make):
    from lyssna.ui.layout.setup import DICTATE, LISTEN, MARGIN, MEETINGS, W

    w, _ = make("mac")
    for tab in (LISTEN, DICTATE, MEETINGS):
        w._select_tab(tab)
        b = w.lang_button
        assert shown(b) and shown(w.switch) and not shown(w.lang_back)
        assert b.text() == "Languages" and not b.toolTip()
        assert b.geometry().right() + 1 == W - MARGIN
        assert b.geometry().center().y() == pytest.approx(w.mark.geometry().center().y(), abs=1)
        assert b.geometry().left() > w.mark.geometry().right() + 20  # clear of the logo
        assert b.geometry().bottom() < w.title.geometry().top()


def test_the_button_and_the_back_link_share_their_insets(make):
    from lyssna.ui.layout.setup import W

    w, _ = make()
    top_right = (w.lang_button.geometry().center().y(), W - 1 - w.lang_button.geometry().right())
    w.open_languages()
    assert not shown(w.lang_button)
    back = w.lang_back
    assert back.geometry().center().y() == pytest.approx(top_right[0], abs=1)
    assert back.geometry().left() + back.PAD == pytest.approx(top_right[1] - 1, abs=1)


def test_the_button_opens_the_view_and_back_returns_to_the_tab(make):
    from lyssna.ui.layout.setup import DICTATE

    w, _ = make()
    w._select_tab(DICTATE)
    w.lang_button.click()
    assert w.languages_open and shown(w.lang_back) and not shown(w.switch) and not shown(w.lang_button)
    assert w.title.value() == "Supported Languages" and not shown(w.dicon1)
    assert w.subtitle.value() == "Lyssna understands every language you add, at the same time. There is nothing to switch."
    w.lang_back.click()
    assert not w.languages_open and w.tab == DICTATE and shown(w.dicon1) and shown(w.switch)
    assert shown(w.lang_button)


def test_without_the_controllers_language_calls_there_is_no_button(make, monkeypatch):
    from lyssna.ui import setup_window

    monkeypatch.setattr(setup_window, "_optional_languages", lambda: {})
    ctl = setup_window._FakeController(ready=True)
    w = setup_window.SetupWindow(ctl)
    w.prepare()
    assert w.lang_cards == [] and not shown(w.lang_button)
    w.open_languages()
    assert not w.languages_open
    w.deleteLater()


def test_english_is_installed_and_swedish_offers_its_download(make):
    w, _ = make(languages=True)
    card = sv(w)
    assert shown(w.english_ready) and w.english_ready.label.value() == "Installed"
    assert card.name.value() == "Swedish"
    assert card.does.value() == "Dictation, meeting notes and read aloud in Swedish."
    assert card.note.value() == ("Swedish dictation is rougher than English. Filler words are removed, but the "
                                 "text is not polished. One download of about 650 MB.")
    assert shown(card.add) and card.add.text() == "Add Swedish" and card.add.primary
    assert not shown(card.progress) and not shown(card.ready) and not shown(card.remove)
    assert not w.done.primary  # one primary button: Add


@pytest.mark.parametrize("state", ["absent", "downloading", "ready", "error"])
def test_the_credit_is_the_last_line_of_the_card_in_every_state(make, state):
    w, _ = make(languages=True, swedish=state, swedish_error="The download stopped.")
    card = sv(w)
    assert shown(card.notice) and shown(card.rules)
    assert card.card.geometry().contains(card.notice.geometry()) and card.card.geometry().contains(card.rules.geometry())
    others = [v for v in (card.add, card.progress, card.ready, card.error) if shown(v)]
    assert all(v.geometry().bottom() < card.notice.geometry().top() for v in others)
    below = [v for v in w.content.children() if hasattr(v, "isHidden") and not v.isHidden()
             and v.geometry().top() > card.card.geometry().bottom()]
    assert below == []  # nothing under the cards


def test_the_voice_licence_line_and_its_link(make, monkeypatch):
    w, _ = make(languages=True)
    card = sv(w)
    assert card.notice.value() == "The Swedish voice is Supertonic by Supertone. Its licence does not allow some uses."
    assert shown(card.notice) and shown(card.rules) and card.rules.text() == "Read the rules"
    inner = card.card.geometry().adjusted(12, 0, -12, 0)
    assert card.notice.geometry().left() == inner.left()  # inside the card, on its text's edge
    assert card.rules.geometry().right() <= inner.right()
    assert card.card.geometry().contains(card.rules.geometry())
    assert card.notice.geometry().top() > card.add.geometry().bottom()  # its last line
    assert card.card.geometry().bottom() - card.rules.geometry().bottom() <= 13  # the card's padding below
    assert len(card.notice.lines()) == 2 and card.notice.lines()[1] == "Its licence does not allow some uses."
    opened = []
    monkeypatch.setattr(host, "open_target", lambda url: opened.append(url))
    card.rules.click()
    assert opened == ["https://huggingface.co/Supertone/supertonic-3/blob/main/LICENSE"]


def test_downloading_shows_the_bar_and_percentage(make):
    w, _ = make(languages=True, swedish="downloading", swedish_fraction=0.4)
    card = sv(w)
    assert shown(card.progress) and card.progress_text.value() == "40%"
    assert not shown(card.add) and w.done.primary


def test_ready_shows_the_check_and_remove(make):
    w, _ = make(languages=True, swedish="ready")
    card = sv(w)
    assert shown(card.ready) and card.ready.done and shown(card.remove) and not shown(card.add)
    assert card.note.value() == "Swedish dictation is rougher than English. Filler words are removed, but the text is not polished."
    assert w.done.primary
    assert card.remove.symbol == "trash"
    ready_base = card.ready.mapTo(w.content, card.ready.label.pos()).y() + card.ready.label.fontMetrics().ascent()
    remove_base = card.remove.y() + (card.remove.height() - card.remove.fontMetrics().height()) / 2 \
        + card.remove.fontMetrics().ascent()
    assert remove_base == pytest.approx(ready_base, abs=1)  # on Ready's baseline
    assert card.remove.geometry().right() == sv(w).card.geometry().right() - 12  # the card's inner edge


def asking(monkeypatch, answer: bool):
    """Replace the confirmation: record what it asks, and agree or not."""
    from lyssna.ui import setup_window

    asked = []

    def confirm(view, message, info, ok, then):
        asked.append((message, info, ok))
        if answer:
            then()

    monkeypatch.setattr(setup_window, "confirm", confirm)
    return asked


def test_remove_asks_first_and_cancel_changes_nothing(make, monkeypatch):
    asked = asking(monkeypatch, False)
    w, ctl = make(languages=True, swedish="ready")
    sv(w).remove.click()
    assert asked == [("Remove Swedish?", "Its files are deleted from this computer, about 650 MB. "
                      "You can add Swedish again later.", "Remove")]
    assert ctl.language_calls == [] and shown(sv(w).ready) and shown(sv(w).remove)


def test_confirmed_remove_calls_the_controller_and_the_card_offers_add_again(make, monkeypatch):
    asking(monkeypatch, True)
    w, ctl = make(languages=True, swedish="ready")
    sv(w).remove.click()
    assert ctl.language_calls == [("remove", "sv")]
    assert shown(sv(w).add) and sv(w).add.text() == "Add Swedish"
    assert sv(w).note.value().endswith("One download of about 650 MB.")  # the size again


def test_an_error_says_why_and_offers_try_again(make):
    w, _ = make(languages=True, swedish="error", swedish_error="The download stopped.")
    card = sv(w)
    assert shown(card.error) and card.error.value() == "The download stopped."
    assert shown(card.add) and card.add.text() == "Try Again"


def test_add_calls_the_controller_and_the_observer_updates_the_view(make):
    w, ctl = make(languages=True)
    sv(w).add.click()
    assert ctl.language_calls == [("add", "sv")]
    assert shown(sv(w).progress) and not shown(sv(w).add)
    ctl.languages["sv"].status = "ready"
    for fn in ctl.language_observers:
        fn("sv")
    assert shown(sv(w).ready) and shown(sv(w).remove)


def test_the_view_fits_its_texts_at_the_windows_width(make):
    from lyssna.ui.layout.setup import MARGIN, W

    for system in ("mac", "pc"):
        for state in ("absent", "downloading", "ready", "error"):
            w, _ = make(system, languages=True, swedish=state, swedish_error="The download stopped.")
            for view in w.content.children():
                if hasattr(view, "isHidden") and not view.isHidden():
                    g = view.geometry()
                    assert g.left() >= MARGIN - 2 and g.right() <= W - MARGIN + 2, (system, state, view)


def test_show_languages_opens_the_view(make):
    w, _ = make()
    w.show_languages()
    try:
        assert w.languages_open and w.isVisible()
    finally:
        w._timer.stop()
        w.hide()
    w.show()  # opened again from Setup…: back on the tabs
    assert not w.languages_open
    w._timer.stop()



def test_return_or_space_on_the_focused_button_opens_the_page(make):
    from PySide6.QtTest import QTest

    for key in (Qt.Key.Key_Return, Qt.Key.Key_Space):
        w, _ = make()
        w.show()
        try:
            w.lang_button.setFocus()
            QTest.keyClick(w.lang_button if key == Qt.Key.Key_Space else w, key)
            assert w.languages_open and w.isVisible()  # the page, not Done
        finally:
            w._timer.stop()
            w.hide()
