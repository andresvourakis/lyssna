"""Reading a web selection line by line through text markers (lyssna/mac/capture.py), so its line
breaks survive. The Accessibility functions are faked; nothing touches the real API. Each
marker here is a character offset into a fake page."""

import os
import threading

import ApplicationServices

from lyssna.mac import capture

OWN = os.getpid()
OTHER = OWN + 1

# The visual lines Chrome gave for a selection, as measured: one soft wrap ("projects, " then
# "certificate"), and a break before "Talking points" that is already in the text.
LINES = [
    "Career Accelerator session: topic outline",
    "\u200bDec 20, 2026 · \u200b@Andres Vourakis",
    "\nTalking points for Tuesday 22 December, in no particular order.",
    "• Confidence from the bootcamp is not the same as knowing how to sell yourself",
    "• Spend your time on how you present yourself, not on another project",
    "• Where the bootcamp goes on the resume: summary, skills, experience, projects, ",
    "certificate",
    "• LinkedIn headline and featured section",
]
PAGE = "".join(LINES) + "• Text after the selection that the walk must not read"
SELECTION_END = len("".join(LINES))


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


def _marker(offset):
    data = str(offset).encode()
    return ApplicationServices.AXTextMarkerCreate(None, data, len(data))


def _offset(marker):
    return int(capture._marker_bytes(marker).decode())


def _span(markers):
    return (_offset(ApplicationServices.AXTextMarkerRangeCopyStartMarker(markers)),
            _offset(ApplicationServices.AXTextMarkerRangeCopyEndMarker(markers)))


class _FakeApp:
    def __init__(self, pid):
        self.pid = pid

    def processIdentifier(self):
        return self.pid


class _FakeWorkspace:
    def sharedWorkspace(self):
        return self

    def frontmostApplication(self):
        return _FakeApp(OTHER)


class _App:
    def isActive(self):
        return False


class _WebAX:
    """Chrome's focused web area: both routes give the selection as one lossy string; line
    ends come from the page's visual lines and keep going past the selection's end."""

    def __init__(self, start=0, end=SELECTION_END, fail_at_step=None, tamper=False):
        self.start, self.end = start, end
        self.fail_at_step, self.tamper = fail_at_step, tamper
        self.line_ends = [sum(len(s) for s in LINES[: i + 1]) for i in range(len(LINES))] + [len(PAGE)]
        self.param_calls = []

    def install(self, monkeypatch):
        monkeypatch.setattr(capture, "NSWorkspace", _FakeWorkspace())
        monkeypatch.setattr(capture, "NSApp", lambda: _App())
        monkeypatch.setattr(ApplicationServices, "AXUIElementCreateSystemWide", lambda: "system")
        monkeypatch.setattr(ApplicationServices, "AXUIElementCopyAttributeValue", self.copy)
        monkeypatch.setattr(ApplicationServices, "AXUIElementCopyParameterizedAttributeValue", self.copy_param)
        monkeypatch.setattr(ApplicationServices, "AXUIElementGetPid", lambda el, out: (0, OTHER))

    def lossy(self):
        return PAGE[self.start:self.end]

    def copy(self, element, name, out):
        if element == "system":
            return 0, "focused"
        name = str(name)
        if name == "AXSelectedText":
            return 0, self.lossy()
        if name == "AXSelectedTextMarkerRange":
            return 0, ApplicationServices.AXTextMarkerRangeCreate(None, _marker(self.start), _marker(self.end))
        return -25205, None

    def copy_param(self, element, name, param, out):
        name = str(name)
        self.param_calls.append(name)
        if name == "AXNextLineEndTextMarkerForTextMarker":
            steps = self.param_calls.count(name)
            if self.fail_at_step is not None and steps >= self.fail_at_step:
                return -25204, None
            here = _offset(param)
            return 0, _marker(next((e for e in self.line_ends if e > here), here + 10))
        if name == "AXStringForTextMarkerRange":
            a, b = _span(param)
            text = PAGE[a:b]
            if self.tamper and (a, b) != (self.start, self.end):
                text = text.replace("bootcamp", "boot camp!")
            return 0, text
        return -25205, None


def test_line_walk_keeps_each_line_and_joins_the_soft_wrap(monkeypatch):
    _WebAX().install(monkeypatch)
    text = _in_worker(capture.ax_selected_text)
    assert text.split("\n") == [
        "Career Accelerator session: topic outline",
        "\u200bDec 20, 2026 · \u200b@Andres Vourakis",
        "Talking points for Tuesday 22 December, in no particular order.",
        "• Confidence from the bootcamp is not the same as knowing how to sell yourself",
        "• Spend your time on how you present yourself, not on another project",
        "• Where the bootcamp goes on the resume: summary, skills, experience, projects, certificate",
        "• LinkedIn headline and featured section",
    ]


def test_line_walk_stops_at_a_selection_ending_mid_line(monkeypatch):
    end = SELECTION_END - len(" and featured section")
    _WebAX(end=end).install(monkeypatch)
    text = _in_worker(capture.ax_selected_text)
    assert text.endswith("not on another project\n• Where the bootcamp goes on the resume: summary, skills, experience, "
                         "projects, certificate\n• LinkedIn headline")


def test_line_walk_starting_mid_line(monkeypatch):
    start = len(LINES[0]) + len(LINES[1]) + len("\nTalking points for ")
    _WebAX(start=start).install(monkeypatch)
    text = _in_worker(capture.ax_selected_text)
    assert text.split("\n")[:2] == [
        "Tuesday 22 December, in no particular order.",
        "• Confidence from the bootcamp is not the same as knowing how to sell yourself",
    ]


def test_falls_back_to_the_one_string_on_an_error_mid_walk(monkeypatch):
    ax = _WebAX(fail_at_step=3)
    ax.install(monkeypatch)
    assert _in_worker(capture.ax_selected_text) == ax.lossy()


def test_falls_back_to_the_one_string_over_budget(monkeypatch):
    ax = _WebAX()
    ax.install(monkeypatch)
    monkeypatch.setattr(capture, "_LINE_WALK_MAX_LINES", 3)
    assert _in_worker(capture.ax_selected_text) == ax.lossy()
    monkeypatch.setattr(capture, "_LINE_WALK_MAX_LINES", 400)
    monkeypatch.setattr(capture, "_LINE_WALK_MAX_SECONDS", -1.0)
    assert _in_worker(capture.ax_selected_text) == ax.lossy()


def test_falls_back_to_the_one_string_when_the_lines_do_not_match(monkeypatch):
    ax = _WebAX(tamper=True)
    ax.install(monkeypatch)
    assert _in_worker(capture.ax_selected_text) == ax.lossy()


def test_selection_watcher_probe_does_not_walk_lines(monkeypatch):
    ax = _WebAX()
    ax.install(monkeypatch)
    selection = _in_worker(capture.ax_selection)
    assert selection == capture.AXSelection(True, ax.lossy())
    assert "AXNextLineEndTextMarkerForTextMarker" not in ax.param_calls
