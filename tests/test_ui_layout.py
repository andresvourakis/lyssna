"""The interface's look-and-layout rules (lyssna.ui.layout) import and run without any Mac
framework and without Qt, on a pretend Windows. (That the Mac's legacy interface hands out the
very same objects is checked in legacy/test_layout_sharing.py.)"""

import pkgutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import lyssna.ui.layout

MODULES = sorted(f"lyssna.ui.layout.{m.name}" for m in pkgutil.iter_modules(lyssna.ui.layout.__path__))

SCRIPT = textwrap.dedent(
    """
    import sys

    sys.platform = "win32"

    BLOCKED = {"AppKit", "Foundation", "Quartz", "objc", "rumps", "AVFoundation", "ApplicationServices",
               "CoreFoundation", "Security", "ServiceManagement", "PyObjCTools", "PySide6"}

    class NoMacFrameworks:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in BLOCKED:
                raise ImportError(f"{name} is blocked here")
            return None

    sys.meta_path.insert(0, NoMacFrameworks())

    import importlib
    for name in sys.argv[1:]:
        importlib.import_module(name)

    from datetime import date

    from lyssna.ui.layout import history, mark, pill, setup, toast, wave
    assert pill.pick_form("idle", "recording", False, True) == "dictate"
    assert pill.pick_form("playing", "idle", True, True) == "sliver"
    assert pill.pick_form("idle", "idle", False, False) == ""
    assert pill.pick_form("idle", "idle", False, False, "recording") == "meeting"
    assert pill.edge_frame((0.0, 0.0, 1000.0, 800.0), "bottom", -1.0, 60.0, 34.0) == ((470.0, 10.0), (60.0, 34.0))
    points = wave.wave_points(1.0, 0.0)
    assert len(points) == wave.STEPS + 1 and points[0] == (wave.WAVE_W / 2, wave.STROKE / 2)
    assert toast.toast_width(100.0, 0.0) == 136.0
    assert setup.steps_left([True, False, False]) == 2 and setup.tab_status(1) == "1 step left"
    assert history.day_label(date(2026, 11, 20), date(2026, 11, 21)) == "Yesterday"
    stem, line, width = mark.mark_geometry(((0.0, 0.0), (292.0, 240.0)))
    assert stem == (0.0, 0.0, 48.0, 240.0, 24.0) and width == 44.0 and len(line) == mark.WAVE_STEPS + 1

    blocked = sorted(m for m in sys.modules if m.split(".")[0] in BLOCKED)
    assert not blocked, blocked
    print("imported", len(sys.argv) - 1, "modules")
    """
)


def test_shared_ui_imports_on_pretend_windows_without_mac_frameworks():
    repo = Path(__file__).resolve().parent.parent
    result = subprocess.run([sys.executable, "-c", SCRIPT, *MODULES], cwd=repo, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_a_docked_form_owns_the_strip_between_it_and_its_edge():
    from lyssna.ui.layout.pill import DOCK_GAP, hover_inside

    # An open pill 46 wide, DOCK_GAP in from the right edge at x = 1440, from y = 300 to 502.
    frame = (1440 - DOCK_GAP - 46, 300.0, 46.0, 202.0)
    assert hover_inside(1439.0, 400.0, frame, 6.0, "right", 1440.0)  # pressed against the edge
    assert not hover_inside(1439.0, 400.0, frame, 6.0)  # the frame-only rule of old: outside
    assert hover_inside(1439.0, 507.0, frame, 6.0, "right", 1440.0)  # within the margin past its end
    assert not hover_inside(1439.0, 509.0, frame, 6.0, "right", 1440.0)  # past it
    assert not hover_inside(1440 - DOCK_GAP - 46 - 7, 400.0, frame, 6.0, "right", 1440.0)  # beside it, away from the edge
    left = (DOCK_GAP, 300.0, 46.0, 202.0)
    assert hover_inside(0.0, 400.0, left, 6.0, "left", 0.0) and not hover_inside(0.0, 400.0, left, 6.0)
    flat = (500.0, 25 + DOCK_GAP, 202.0, 46.0)
    assert hover_inside(600.0, 25.0, flat, 6.0, "bottom", 25.0) and not hover_inside(600.0, 25.0, flat, 6.0)
    assert hover_inside(600.0, 19.0, flat, 6.0, "bottom", 25.0) and not hover_inside(600.0, 18.0, flat, 6.0, "bottom", 25.0)


def test_titled_windows_open_by_the_legacy_rules_for_their_whole_frame():
    from lyssna.ui.layout.window import CENTRED, LIFTED, UPPER, open_at

    vf = (0.0, 37.0, 1512.0, 945.0)  # below a 37 point menu bar
    assert open_at(vf, (540.0, 708.0), CENTRED) == (486, round(37 + (945 - 708) / 2))
    assert open_at(vf, (540.0, 708.0), LIFTED) == (486, round(37 + (945 - 708) / 2 - 0.08 * 945))
    assert open_at(vf, (460.0, 322.0), UPPER) == (526, round(37 + 0.4 * (945 - 322)))
    assert open_at(vf, (540.0, 940.0), LIFTED)[1] == 37  # never above the visible frame


def test_the_pill_shows_dictation_then_reading_then_the_meeting_then_rest():
    from lyssna.ui.layout.pill import pick_form

    for meeting in ("recording", "processing"):
        assert pick_form("idle", "recording", False, True, meeting) == "dictate"
        assert pick_form("idle", "working", True, True, meeting) == "dictate"
        assert pick_form("playing", "idle", False, True, meeting) == "card"
        assert pick_form("paused", "idle", True, True, meeting) == "sliver"
        assert pick_form("idle", "idle", True, True, meeting) == "meeting"
        assert pick_form("idle", "idle", False, False, meeting) == "meeting"  # also with the squiggle off
    for meeting in ("idle", "done", "failed"):
        assert pick_form("idle", "idle", False, True, meeting) == "rest"
        assert pick_form("idle", "idle", False, False, meeting) == ""


def test_the_meeting_time_and_percent():
    from lyssna.ui.layout.pill import clock, percent, steady

    assert [clock(s) for s in (0, 9.7, 754, 3599, 3725, 4354)] == ["0:00", "0:09", "12:34", "59:59", "1:02:05", "1:12:34"]
    assert [percent(f) for f in (0.0, 0.404, 1.0, 1.5, -1.0)] == ["0%", "40%", "100%", "100%", "0%"]
    assert steady("1:23") == "00:00" and steady("12:34") == "00:00" and steady("1:12:34") == "0:00:00"
    assert steady("1:23", "") == "0:00" and steady("40%", "") == "00%"


def test_the_meeting_capsule_and_its_open_form_are_siblings_of_the_dictation_capsule():
    from lyssna.ui.layout.pill import (
        CAP_W,
        COMPACT_H,
        FINISH_D,
        MEET_ACROSS,
        MEET_H,
        MEET_MARK,
        MEET_STOP_GAP,
        MEET_TEXT_GAP,
        MEET_WAVE_AT,
        meeting_open_parts,
        meeting_start_scale,
    )
    from lyssna.ui.layout.wave import CAPSULE_INSET, WAVE_H

    assert MEET_ACROSS == CAPSULE_INSET + CAP_W  # flush with the edge, the capsule as far in as the dictation one
    assert MEET_H - MEET_WAVE_AT - WAVE_H == (COMPACT_H - WAVE_H) / 2  # the wave's end margin is the dictation one
    assert MEET_WAVE_AT == 28.0 and MEET_MARK == 12.0  # the ring, larger than the 8 pt dot, centred where it is

    flat = meeting_open_parts(36.0, True, upright=False)
    (w, h), (mx, my, mw, mh), (tx, ty, tw, th), (sx, sy, sd, _) = flat["size"], flat["mark"], flat["text"], flat["stop"]
    assert h == CAP_W and w == 101.0
    assert (mx + mw / 2, my + mh / 2) == (CAP_W / 2, CAP_W / 2)  # the mark concentric with the left end
    assert (sx + sd / 2, sy + sd / 2) == (w - CAP_W / 2, CAP_W / 2) and sd == FINISH_D  # the stop with the right end
    assert tx == CAP_W / 2 + 4 + MEET_TEXT_GAP == 28 and sx == tx + tw + MEET_STOP_GAP and (ty, th) == (0.0, CAP_W)
    hours = meeting_open_parts(48.0, True, upright=False)
    assert hours["size"][0] == w + 12  # longer by the digits only
    writing = meeting_open_parts(30.0, False, upright=False)
    assert writing["stop"] is None and writing["size"][0] < w

    up = meeting_open_parts(36.0, True, upright=True)
    (uw, uh), (umx, umy, umw, umh), (_tx, _ty, utw, _th), (usx, usy, usd, _) = up["size"], up["mark"], up["text"], up["stop"]
    assert uw == 56.0 and umx + umw / 2 == uw / 2 == usx + usd / 2 and utw == 36.0
    assert uh - (umy + umh / 2) == CAP_W / 2 and usy == (uw - FINISH_D) / 2  # the stop concentric with the bottom end
    assert meeting_open_parts(10.0, True, upright=True)["size"][0] == CAP_W  # never narrower than the capsule

    assert meeting_start_scale(101.0, 34.0) == pytest.approx(MEET_H / 101.0)  # flat: from the capsule's length
    assert meeting_start_scale(34.0, 101.0) == pytest.approx(34.0 / 101.0)  # sideways: from its thickness
    assert meeting_start_scale(50.0, 30.0) == 1.0
