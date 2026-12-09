"""Pages that draw their own selection: Google Docs' hidden selection and the text lines of a
Google file preview (lyssna/mac/capture.py). The Accessibility functions are fakes, as in
test_mac_capture_ax_gate.py, so nothing touches the real Accessibility API."""

import os
import threading

import ApplicationServices
import pytest

from lyssna.gestures import Point
from lyssna.mac import capture

OTHER = os.getpid() + 1


def _in_worker(fn):
    out = {}

    def run():
        try:
            out["value"] = fn()
        except BaseException as e:  # surface assertion failures on the test thread
            out["error"] = e

    t = threading.Thread(target=run)
    t.start()
    t.join(5)
    if "error" in out:
        raise out["error"]
    return out["value"]


def _front(monkeypatch, pid):
    class _App:
        def processIdentifier(self):
            return pid

    class _Workspace:
        def sharedWorkspace(self):
            return self

        def frontmostApplication(self):
            return _App()

    class _NSApp:
        def isActive(self):
            return False

    monkeypatch.setattr(capture, "NSWorkspace", _Workspace())
    monkeypatch.setattr(capture, "NSApp", lambda: _NSApp())


def _cf_range(location, length):
    return ApplicationServices.AXValueCreate(
        ApplicationServices.kAXValueTypeCFRange, ApplicationServices.CFRangeMake(location, length))


def _cg_rect(x, y, w, h):
    return ApplicationServices.AXValueCreate(ApplicationServices.kAXValueTypeCGRect, ((x, y), (w, h)))


# -- the address of a Google file preview -------------------------------------------------------


@pytest.mark.parametrize("url", [
    "https://drive.google.com/viewer/main?origin=https://drive.google.com&id=abc",
    "https://drive.google.com/file/d/abc/view",
    "https://drive.google.com/file/d/abc/preview",
    "https://docs.google.com/viewer?url=x",
    "https://drive.google.com/file/u/1/d/abc/view?usp=sharing",
    "https://drive.google.com/a/example.com/file/d/abc/view",
])
def test_file_preview_urls_are_accepted(url):
    assert capture._file_preview_url(url)


@pytest.mark.parametrize("url", [
    "https://docs.google.com/document/d/abc/edit",
    "https://example.com/viewer/x",
    "https://drive.google.com.evil.com/viewer/x",
    "http://drive.google.com/viewer/x",
    "about:blank",
    "",
])
def test_other_urls_are_rejected(url):
    assert not capture._file_preview_url(url)


# -- did the gesture run over a text line -------------------------------------------------------

LINES = [(100.0, 100.0, 300.0, 14.0), (100.0, 120.0, 250.0, 14.0)]


def test_a_drag_across_a_line_is_over_it():
    assert capture._gesture_over(Point(90, 105), Point(420, 108), LINES)


def test_a_double_click_on_a_line_is_over_it():
    assert capture._gesture_over(Point(200, 125), Point(200, 125), LINES)


def test_a_gesture_beside_every_line_is_not_over_one():
    assert not capture._gesture_over(Point(500, 300), Point(600, 320), LINES)
    assert not capture._gesture_over(Point(200, 90), Point(200, 90), LINES, grow=4.0)  # 10 points above
    assert capture._gesture_over(Point(200, 97), Point(200, 97), LINES, grow=4.0)  # within the margin


def test_zero_size_frames_are_ignored():
    assert not capture._gesture_over(Point(10, 10), Point(10, 10), [(10.0, 10.0, 0.0, 14.0), (10.0, 10.0, 30.0, 0.0)])


# -- fakes: a tree of elements named by strings ------------------------------------------------


class _TreeAX:
    """Another app's Accessibility: `attrs` maps an element name to its attributes, each
    (error, value); the system-wide element's focus is "focused"."""

    def __init__(self, attrs):
        self.attrs = attrs

    def install(self, monkeypatch):
        _front(monkeypatch, OTHER)
        monkeypatch.setattr(ApplicationServices, "AXUIElementCreateSystemWide", lambda: "system")
        monkeypatch.setattr(ApplicationServices, "AXUIElementCopyAttributeValue", self.copy)
        monkeypatch.setattr(ApplicationServices, "AXUIElementCopyParameterizedAttributeValue",
                            lambda *a: (-25205, None))
        monkeypatch.setattr(ApplicationServices, "AXUIElementGetPid", lambda el, out: (0, OTHER))

    def copy(self, element, name, out):
        if element == "system":
            return 0, "focused"
        return self.attrs.get(element, {}).get(str(name), (-25205, None))


def _docs(value, location, length):
    """Google Docs: the document's text area inside an about:blank web area inside the page."""
    return {
        "focused": {
            "AXRole": (0, "AXTextArea"),
            "AXSelectedText": (0, value[location:location + length]),
            "AXSelectedTextRange": (0, _cf_range(location, length)),
            "AXValue": (0, value),
            "AXParent": (0, "blank"),
        },
        "blank": {"AXRole": (0, "AXWebArea"), "AXParent": (0, "group"), "AXFrame": (0, _cg_rect(0, 0, 10, 10))},
        "group": {"AXRole": (0, "AXGroup"), "AXParent": (0, "page")},
        "page": {"AXRole": (0, "AXWebArea"), "AXParent": (0, "window"), "AXFrame": (0, _cg_rect(0, 80, 1200, 700))},
        "window": {"AXRole": (0, "AXWindow")},
    }


def test_docs_selection_reads_as_hidden_with_the_page(monkeypatch):
    _TreeAX(_docs(" ", 0, 1)).install(monkeypatch)
    assert _in_worker(capture.ax_selection) == capture.AXSelection(
        True, "", ("plain", 0, 1), None, hidden=True, page=(0.0, 80.0, 1200.0, 700.0))


def test_docs_caret_is_not_hidden(monkeypatch):
    _TreeAX(_docs("​​", 1, 0)).install(monkeypatch)
    selection = _in_worker(capture.ax_selection)
    assert selection == capture.AXSelection(True, "", ("plain", 1, 0))
    assert not selection.hidden


def test_a_selected_plain_space_is_not_hidden(monkeypatch):
    _TreeAX(_docs(" ", 0, 1)).install(monkeypatch)
    assert not _in_worker(capture.ax_selection).hidden


def _preview(url):
    """A Drive PDF preview: a comment button has the focus; the page has two text lines and a
    toolbar whose label is static text too."""
    return {
        "focused": {"AXRole": (0, "AXButton"), "AXParent": (0, "viewer")},
        "viewer": {"AXRole": (0, "AXWebArea"), "AXURL": (0, url), "AXParent": (0, "drive"),
                   "AXChildren": (0, ["toolbar", "pdf"])},
        "drive": {"AXRole": (0, "AXWebArea"), "AXURL": (0, "https://drive.google.com/drive/my-drive")},
        "toolbar": {"AXRole": (0, "AXToolbar"), "AXChildren": (0, ["label"])},
        "label": {"AXRole": (0, "AXStaticText"), "AXFrame": (0, _cg_rect(0, 0, 400, 40))},
        "pdf": {"AXRole": (0, "AXGroup"), "AXChildren": (0, ["line1", "line2"])},
        "line1": {"AXRole": (0, "AXStaticText"), "AXFrame": (0, _cg_rect(100, 100, 300, 14))},
        "line2": {"AXRole": (0, "AXStaticText"), "AXFrame": (0, _cg_rect(100, 120, 250, 14))},
    }


def test_drawn_selection_over_a_text_line_of_a_file_preview(monkeypatch):
    _TreeAX(_preview("https://drive.google.com/viewer/main?id=abc")).install(monkeypatch)
    assert _in_worker(lambda: capture.drawn_selection(Point(90, 105), Point(300, 108)))
    assert not _in_worker(lambda: capture.drawn_selection(Point(600, 300), Point(700, 300)))
    # The toolbar's label is not the page's text.
    assert not _in_worker(lambda: capture.drawn_selection(Point(50, 20), Point(50, 20)))


def test_drawn_selection_needs_a_file_preview(monkeypatch):
    _TreeAX(_preview("https://example.com/viewer/x")).install(monkeypatch)
    assert not _in_worker(lambda: capture.drawn_selection(Point(90, 105), Point(300, 108)))
