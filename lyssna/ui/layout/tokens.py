"""Lyssna's colours as plain numbers: the brand cream and ink as 0-255 RGB tuples, the alphas
the interface draws them at, and the few fixed colours that do not follow light and dark mode.
Shared so the Qt interface and the Mac's legacy one (legacy/ui/theme.py, legacy/ui/widgets.py,
legacy/ui/panel.py) build their colours from the same values."""

from __future__ import annotations

CREAM = (0xF4, 0xEF, 0xE6)    # #F4EFE6
INK = (0x0F, 0x0F, 0x11)      # #0F0F11, the dark surface (the logo tile)
INK_TEXT = (0x14, 0x14, 0x14)  # #141414, text and marks on cream

CONTENT_DIM_ALPHA = 0.60  # secondary text
HAIRLINE_ALPHA = 0.12     # borders and separators
FILL_SOFT_ALPHA = 0.08    # soft pills, keycaps, tracks

# The hover glows: content at this alpha on brand surfaces, white at this alpha on dark ones.
CLEAR_GLOW_ALPHA = 0.10
WHITE_GLOW_ALPHA = 0.16

# The idle squiggle's colours, the same in light and dark mode: a quiet dark shape with a soft white outline
# reads on any background and asks for less attention than the brand colours did.
SQUIGGLE_FILL = (0x2C / 255, 0x2C / 255, 0x2E / 255, 0.95)   # dark gray, sRGB + alpha
SQUIGGLE_OUTLINE = (1.0, 1.0, 1.0, 0.55)                     # soft white, sRGB + alpha

# The fixed dark background of a floating panel that does not use the brand surface, RGB + alpha in 0..1.
PANEL_BG = (0.10, 0.10, 0.11, 0.96)

# -- themes (the Qt interface only; the legacy one keeps the brand cream and ink) --------------
#
# A theme is a base, the two colours surface and content in light and dark mode, and an accent.
# Everything else the windows draw (dim text, hairlines, soft fills, glows) is the content colour
# at an alpha, so it follows the base. "classic" is the brand cream and ink above with no accent:
# the app as it always looked. The other themes share the "warm" base, the website's oat and
# forest in light mode and oat on a warm near-black in dark, each with its accent. PANEL_BG and
# the squiggle's colours are the same in every theme.
WARM_OAT = (0xEE, 0xEA, 0xE3)     # #EEEAE3, the warm light surface and the warm dark text
WARM_FOREST = (0x22, 0x30, 0x2B)  # #22302B, the warm light text
WARM_NIGHT = (0x13, 0x12, 0x10)   # #131210, the warm dark surface (a warm near-black, the website's dark player)

# base: {"light": (surface, content), "dark": (surface, content)}
BASES: dict[str, dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]]] = {
    "warm": {"light": (WARM_OAT, WARM_FOREST), "dark": (WARM_NIGHT, WARM_OAT)},
    "classic": {"light": (CREAM, INK_TEXT), "dark": (INK, CREAM)},
}

# The accent marks what is live right now (the dictation and meeting wave, the play disc, the
# progress fill, the download and transcript progress), nothing else. Each has a value for light
# surfaces and one for dark ones: the website's brand colours. What they mark is also carried by
# shape and motion, so they need not reach 3:1 against the surface; the glyph drawn on an accent
# disc does reach 3:1 against it.
ACCENTS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "orange": ((0xFF, 0x7A, 0x3D), (0xFF, 0x7A, 0x3D)),    # #FF7A3D / #FF7A3D, the website's
    "pink": ((0xE2, 0x8C, 0x82), (0xE9, 0xA7, 0xA0)),      # #E28C82 / #E9A7A0
    "green": ((0x63, 0xA5, 0x8C), (0x8F, 0xB8, 0xA8)),     # #63A58C / #8FB8A8
    "yellow": ((0xE9, 0xB6, 0x2F), (0xF0, 0xC7, 0x5E)),    # #E9B62F / #F0C75E
}

# "Done" and "saved" in the colour themes (the setup window's checks and its success notes): a
# muted brand green for light and for dark surfaces, in place of the Mac's bright system green,
# which clashes with the warm base. The check drawn on it reaches 3:1. Classic keeps the system
# green; errors keep the system red in every theme.
SUCCESS = ((0x45, 0x7F, 0x6A), (0x8F, 0xB8, 0xA8))   # #457F6A / #8FB8A8

# The themes a user chooses from (`ui.theme`), in the menu's order: (base, accent), None for no
# accent (the content colour, the monochrome look).
THEMES: dict[str, tuple[str, str | None]] = {
    "orange": ("warm", "orange"),
    "pink": ("warm", "pink"),
    "green": ("warm", "green"),
    "yellow": ("warm", "yellow"),
    "classic": ("classic", None),
}
DEFAULT_THEME = "orange"


def resolve_theme(name: object) -> str:
    """The theme to draw for the config's `ui.theme`: an unknown or missing one is DEFAULT_THEME."""
    return name if isinstance(name, str) and name in THEMES else DEFAULT_THEME
