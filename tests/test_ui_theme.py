"""The themes: classic draws exactly the colours the interface always had, the others draw the
warm base with an accent only on what is live, every accent reads against its surfaces, the
choice round-trips through the config and the menu, and a switch repaints live."""

import tomllib

import pytest
from PySide6.QtGui import QColor, QImage, QPainter

from lyssna import config
from lyssna.menu import THEME_TITLE, THEME_TITLES, theme_title
from lyssna.ui.layout.tokens import (
    ACCENTS,
    BASES,
    CREAM,
    DEFAULT_THEME,
    INK,
    INK_TEXT,
    PANEL_BG,
    SUCCESS,
    THEMES,
    WARM_FOREST,
    WARM_NIGHT,
    WARM_OAT,
    resolve_theme,
)


@pytest.fixture
def scheme(qapp):
    from lyssna.ui import theme

    yield theme.set_scheme
    theme.set_scheme(None)


def _rgb(c: QColor) -> tuple[int, int, int]:
    return (c.red(), c.green(), c.blue())


# -- the colours -----------------------------------------------------------------------------


def test_classic_is_the_brand_cream_and_ink_with_no_accent(scheme):
    from lyssna.ui import theme

    assert theme.theme_name() == "classic"  # what a bare module (and every test) draws
    for mode, surface, content in (("light", CREAM, INK_TEXT), ("dark", INK, CREAM)):
        scheme(mode)
        assert _rgb(theme.surface()) == surface and _rgb(theme.content()) == content
        assert theme.accent() == theme.content()  # live things in the content colour, as always
        assert theme.on_accent() == theme.surface()  # the play disc's glyph, as always
        assert theme.accent(0.5) == theme.content(0.5)


def test_the_coloured_themes_share_the_warm_base(scheme):
    from lyssna.ui import theme

    for name in ("orange", "pink", "green", "yellow"):
        theme.set_theme(name)
        scheme("light")
        assert _rgb(theme.surface()) == WARM_OAT and _rgb(theme.content()) == WARM_FOREST
        assert _rgb(theme.accent()) == ACCENTS[name][0]
        scheme("dark")
        assert _rgb(theme.surface()) == WARM_NIGHT == (0x13, 0x12, 0x10) and _rgb(theme.content()) == WARM_OAT
        assert _rgb(theme.accent()) == ACCENTS[name][1]
        assert _rgb(theme.accent_on_dark()) == ACCENTS[name][1]
        assert _rgb(theme.hairline()) == WARM_OAT  # derived colours follow the base


def test_the_legacy_names_keep_their_meaning():
    assert CREAM == (0xF4, 0xEF, 0xE6) and INK == (0x0F, 0x0F, 0x11) and INK_TEXT == (0x14, 0x14, 0x14)
    assert BASES["classic"] == {"light": (CREAM, INK_TEXT), "dark": (INK, CREAM)}


def test_every_accent_shows_on_its_surfaces_and_carries_a_readable_glyph(qapp):
    from lyssna.ui import theme

    panel = tuple(round(v * 255) for v in PANEL_BG[:3])
    for name, (base, accent) in THEMES.items():
        if accent is None:
            continue
        light, dark = ACCENTS[accent]
        # Live indicators, also told apart by shape and motion: a sanity floor against the surface.
        assert theme.contrast(light, BASES[base]["light"][0]) >= 1.5, name
        assert theme.contrast(dark, BASES[base]["dark"][0]) >= 1.5, name
        assert theme.contrast(dark, panel) >= 1.5, name  # accent_on_dark, on the fixed dark panel
        for is_dark, fill in ((False, light), (True, dark)):
            glyph = theme.on_accent_rgb(is_dark, name)
            assert glyph in (BASES[base]["light"][0], BASES[base]["light"][1])  # ink or cream
            assert theme.contrast(glyph, fill) >= 3.0, (name, is_dark)


def test_contrast_is_the_wcag_ratio(qapp):
    from lyssna.ui import theme

    assert theme.contrast((0, 0, 0), (255, 255, 255)) == pytest.approx(21.0)
    assert theme.contrast((10, 20, 30), (10, 20, 30)) == pytest.approx(1.0)


# -- choosing ----------------------------------------------------------------------------------


def test_unknown_themes_fall_back_to_orange(qapp):
    from lyssna.ui import theme

    assert DEFAULT_THEME == "orange"
    for value in (None, "", "purple", 3, "Classic"):
        assert resolve_theme(value) == "orange"
    assert resolve_theme("classic") == "classic"
    assert theme.set_theme("no such theme") == "orange" and theme.theme_name() == "orange"


def test_the_theme_is_orange_by_default_and_round_trips(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(config.TEMPLATE, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    monkeypatch.setattr(config, "ensure_dirs", lambda: None)
    assert config.DEFAULTS["ui"]["theme"] == "orange"
    assert tomllib.loads(config.TEMPLATE)["ui"]["theme"] == "orange"
    assert "accent" not in config.DEFAULTS["ui"]
    assert config.update(**{"ui.theme": "classic"})["ui"]["theme"] == "classic"
    assert tomllib.loads(path.read_text(encoding="utf-8"))["ui"]["theme"] == "classic"
    assert "# The colours, also under Theme in the menu" in path.read_text(encoding="utf-8")


def test_an_older_config_gains_the_theme_line(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('[ui]\nwave = true\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    monkeypatch.setattr(config, "ensure_dirs", lambda: None)
    assert config.load()["ui"]["theme"] == "orange"
    assert config.update(**{"ui.theme": "green"})["ui"]["theme"] == "green"
    assert tomllib.loads(path.read_text(encoding="utf-8"))["ui"] == {"wave": True, "theme": "green"}


def test_the_controller_reads_and_saves_the_theme():
    from lyssna.controller import Controller

    ctl = Controller()
    assert ctl.theme() == "orange"
    assert ctl.set_theme("pink") == "pink"
    assert config.load()["ui"]["theme"] == "pink"
    assert ctl.set_theme("nonsense") == "orange"
    ctl.cfg["ui"]["theme"] = "mauve"  # edited by hand to something unknown
    assert ctl.theme() == "orange"


def test_the_menu_titles_follow_the_themes():
    assert list(THEME_TITLES) == list(THEMES)
    assert THEME_TITLE == "Theme"
    assert all(t == t.title() for t in THEME_TITLES.values())
    assert theme_title("orange") == "Theme: Orange" and theme_title("classic") == "Theme: Classic"


# -- the menu ----------------------------------------------------------------------------------


def _tray(style: str):
    from lyssna.ui.tray import _preview_tray, label_of

    stage = _preview_tray("theme", style=style)
    return stage, stage._tray, label_of


@pytest.mark.parametrize("style", ["mac", "windows"])
def test_the_theme_submenu_lists_the_themes_with_dots_and_marks_the_current(qapp, style):
    from lyssna.ui import theme

    stage, tray, label_of = _tray(style)
    rows = [label_of(a) for a in tray.theme_menu.actions()]
    assert rows == list(THEME_TITLES.values())
    titles = [label_of(a) for a in tray.menu.actions()]
    # beside the other preferences, with Languages between Theme and Settings
    assert titles.index("Theme: Classic") == titles.index("Supported Languages…") - 1 == titles.index("Settings") - 2
    assert all(not a.icon().isNull() for a in tray.theme_menu.actions())
    # The Mac's native menu shows a check beside a row's image: checkable rows. Where Qt draws the
    # menu a checked row's image would be framed instead: plain rows, the dot carries the check.
    assert all(a.isCheckable() == (style == "mac") for a in tray.theme_menu.actions())
    if style == "mac":
        assert [a.isChecked() for a in tray.theme_menu.actions()] == [n == "classic" for n in THEMES]
    before = {n: a.icon().pixmap(32).toImage() for n, a in tray.theme_items.items()}
    tray.theme_items["green"].trigger()
    assert theme.theme_name() == "green"
    assert tray.theme_menu.title() == "Theme: Green"  # the row names the theme, live
    after = {n: a.icon().pixmap(32).toImage() for n, a in tray.theme_items.items()}
    if style == "mac":
        assert [a.isChecked() for a in tray.theme_menu.actions()] == [n == "green" for n in THEMES]
    else:  # the check moved from Classic's dot to Green's
        assert before["green"] != after["green"] and before["classic"] != after["classic"]
    stage.deleteLater()


def test_where_the_menu_shows_no_check_beside_an_icon_the_dot_carries_it(qapp):
    from lyssna.ui import theme

    theme.set_theme("orange")
    stages = {}
    for style in ("mac", "windows"):
        stage, tray, _label = _tray(style)
        stages[style] = (stage, tray)
    mac = stages["mac"][1].theme_items["orange"].icon().pixmap(32).toImage()
    win = stages["windows"][1].theme_items["orange"].icon().pixmap(32).toImage()
    assert mac != win  # the Windows dot has the check drawn in it
    plain = stages["windows"][1].theme_items["pink"].icon().pixmap(32).toImage()
    other = stages["mac"][1].theme_items["pink"].icon().pixmap(32).toImage()
    assert plain == other  # an unchecked dot is the same everywhere
    for stage, _t in stages.values():
        stage.deleteLater()


def test_classics_dot_is_cream_and_ink_in_both_modes(scheme):
    from lyssna.ui.tray import CLASSIC_HALVES

    assert CLASSIC_HALVES == ((0xF4, 0xEF, 0xE6), (0x0F, 0x0F, 0x11))
    shots = []
    for mode in ("light", "dark"):
        scheme(mode)
        stage, tray, _label = _tray("mac")
        img = tray.theme_items["classic"].icon().pixmap(32).toImage()
        found = {_rgb(QColor(img.pixel(x, y))) for x in range(img.width()) for y in range(img.height())
                 if QColor(img.pixel(x, y)).alpha() == 255}
        assert CLASSIC_HALVES[0] in found and CLASSIC_HALVES[1] in found
        shots.append(img)
        stage.deleteLater()
    assert shots[0] == shots[1]


# -- live switching ----------------------------------------------------------------------------


def test_a_theme_switch_is_announced_once(scheme):
    from lyssna.ui import theme

    heard = []
    unsubscribe = theme.on_scheme_change(lambda: heard.append(theme.theme_name()))
    theme.set_theme("pink")
    theme.set_theme("pink")  # no change, no news
    theme.set_theme("classic")
    unsubscribe()
    assert heard == ["pink", "classic"]


def test_a_theme_switch_repaints_a_window_and_the_live_wave(scheme):
    from PySide6.QtCore import QPoint

    from lyssna.ui import theme
    from lyssna.ui.wave import WaveView
    from lyssna.ui.window import LyssnaWindow

    scheme("light")
    w = LyssnaWindow("Test")
    w.resize(120, 120)
    wave = WaveView(w)
    wave.move(40, 20)

    def shot() -> QImage:
        img = QImage(w.size(), QImage.Format.Format_ARGB32)
        p = QPainter(img)
        w.render(p, QPoint(0, 0))
        p.end()
        return img

    def colours(img: QImage) -> set[tuple[int, int, int]]:
        return {_rgb(QColor(img.pixel(x, y))) for x in range(img.width()) for y in range(img.height())}

    before = shot()
    assert _rgb(QColor(before.pixel(5, 5))) == CREAM
    theme.set_theme("orange")
    after = shot()
    assert _rgb(QColor(after.pixel(5, 5))) == WARM_OAT
    assert ACCENTS["orange"][0] in colours(after)  # the wave's line, in the accent
    theme.set_theme("classic")
    assert shot() == before
    w.deleteLater()


def test_the_theme_sheet_and_every_preview_draw_in_any_theme(qapp, tmp_path):
    from lyssna.ui import preview, theme

    names = ["themes", "player.card", "setup.downloading", "meetings.writing", "tray.menu.theme"]
    theme.set_theme("yellow")
    files = preview.shots(tmp_path, names)
    assert {f.name for f in files} == {f"{n}-{s}.png" for n in names for s in ("light", "dark")}
    assert theme.theme_name() == "yellow"  # the sheet puts the theme back after drawing each one


# -- the accent in the windows -------------------------------------------------------------------


def _shot(widget) -> QImage:
    from PySide6.QtCore import QPoint

    img = QImage(widget.size(), QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    p = QPainter(img)
    widget.render(p, QPoint(0, 0))
    p.end()
    return img


def _controls():
    """The library's switch, the setup window's chosen tab and a primary button, built in the
    theme drawn now, each with the point inside its accent fill clear of its label."""
    from PySide6.QtWidgets import QWidget

    from lyssna.ui.library_window import Segments
    from lyssna.ui.setup_window import TabButton
    from lyssna.ui.widgets import PillButton

    host = QWidget()
    seg = Segments(["Dictations", "Meetings", "Dictionary"], lambda i: None, host)
    tab = TabButton("Listen", host)
    tab.resize(160, 40)
    tab.setChecked(True)
    pill = PillButton("Done", host, primary=True)
    return host, [(seg, (8, seg.height() // 2)), (tab, (6, 20)), (pill, (6, pill.height() // 2))]


@pytest.mark.parametrize("name", ["orange", "pink", "green", "yellow"])
def test_the_chosen_tab_and_the_primary_button_take_the_accent(scheme, name):
    from lyssna.ui import theme

    theme.set_theme(name)
    for mode in ("light", "dark"):
        scheme(mode)
        host, controls = _controls()
        fill = _rgb(theme.accent())
        label = _rgb(theme.on_accent())
        assert theme.contrast(label, fill) >= 3.0, (name, mode)
        for widget, (x, y) in controls:
            img = _shot(widget)
            got = _rgb(QColor(img.pixel(x, y)))
            assert max(abs(a - b) for a, b in zip(got, fill, strict=True)) <= 2, (name, mode, type(widget).__name__, got)
            colours = {_rgb(QColor(img.pixel(i, j))) for i in range(img.width()) for j in range(img.height())}
            assert label in colours, (name, mode, type(widget).__name__)  # the label in on_accent
        host.deleteLater()


def test_pressed_primary_darkens_on_the_accent(scheme):
    from lyssna.ui import theme
    from lyssna.ui.widgets import PillButton

    theme.set_theme("yellow")
    scheme("light")
    pill = PillButton("Done", None, primary=True)
    rest = _rgb(QColor(_shot(pill).pixel(6, pill.height() // 2)))
    pill.set_pressed(True)
    down = _rgb(QColor(_shot(pill).pixel(6, pill.height() // 2)))
    assert sum(down) < sum(rest) - 30  # visibly darker, not washed out
    pill.deleteLater()


def test_classic_keeps_the_content_colour_on_the_tab_and_the_button(scheme):
    from lyssna.ui import theme

    for mode in ("light", "dark"):
        scheme(mode)
        host, controls = _controls()
        for widget, (x, y) in controls:
            assert _rgb(QColor(_shot(widget).pixel(x, y))) == _rgb(theme.content()), (mode, type(widget).__name__)
        assert theme.on_accent() == theme.surface() and theme.accent_pressed() == theme.surface(0.18)
        assert theme.field_focus(0.45) == theme.content(0.45) and theme.field_selection() is None
        host.deleteLater()


def test_fields_take_the_accent_for_focus_and_selection(scheme):
    from lyssna.ui import theme
    from lyssna.ui.window import css, selection_style

    for name in ("orange", "pink", "green", "yellow"):
        theme.set_theme(name)
        for mode in ("light", "dark"):
            scheme(mode)
            assert theme.field_focus(0.45) == theme.accent()
            sel = theme.field_selection()
            assert sel is not None and sel != theme.accent() and sel != theme.surface()
            assert css(sel) in selection_style("QLineEdit")
            assert theme.contrast(_rgb(theme.content()), _rgb(sel)) >= 4.5, (name, mode)  # selected text stays readable


# -- done and saved ------------------------------------------------------------------------------


def test_success_is_the_muted_brand_green_in_the_colour_themes_and_the_system_green_in_classic(scheme):
    from lyssna.ui import theme, window

    for mode in ("light", "dark"):
        scheme(mode)
        theme.set_theme("classic")
        assert theme.success() == theme.system_color("green") == window.good()
        assert _rgb(theme.on_success()) == (255, 255, 255)  # the white check, as always
        assert window.bad() == theme.system_color("red")
        for name in ("orange", "pink", "green", "yellow"):
            theme.set_theme(name)
            fill = SUCCESS[mode == "dark"]
            assert _rgb(theme.success()) == _rgb(window.good()) == fill, (name, mode)
            assert window.bad() == theme.system_color("red")  # errors keep the system red
            assert theme.contrast(_rgb(theme.on_success()), fill) >= 3.0, (name, mode)  # the drawn check
            assert theme.contrast(_rgb(theme.surface()), fill) >= 3.0, (name, mode)  # the disc, and the Mac's cut-out check
            assert fill not in {ACCENTS[n][mode == "dark"] for n in ACCENTS if n != "green"}, (name, mode)


def test_the_setup_checks_are_drawn_in_the_success_colour(scheme):
    from lyssna.ui import theme
    from lyssna.ui.setup_window import StatusRow

    theme.set_theme("orange")
    for mode in ("light", "dark"):
        scheme(mode)
        row = StatusRow("Ready", None)
        img = _shot(row)
        colours = {_rgb(QColor(img.pixel(x, y))) for x in range(16) for y in range(img.height())}
        assert SUCCESS[mode == "dark"] in colours, mode
        row.deleteLater()
