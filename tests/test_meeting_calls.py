"""The call rules (lyssna/meeting/calls.py) on a fake clock: which apps count as call apps (a
browser's helper and Safari's WebKit process included), the hold before a call counts, one
offer per call, the grace period before it is over, and when no offer is made."""

from dataclasses import dataclass

import pytest

from lyssna.meeting.calls import CALL_APPS, END_SECONDS, HOLD_SECONDS, CallEvent, CallRules, call_app


@dataclass(frozen=True)
class C:
    bundle_id: str
    app_bundle_id: str = ""


ZOOM = C("us.zoom.xos")
CHROME = C("com.google.Chrome.helper", "com.google.Chrome")
WISPR = C("com.electron.wispr-flow.helper", "com.electron.wispr-flow")


def run(rules, start, stop, callers, step=2.0, **kw):
    """Feed the same callers every `step` seconds from `start` to `stop`; the events in order."""
    events, t = [], start
    while t <= stop + 1e-9:
        event = rules.update(t, callers, **kw)
        if event is not None:
            events.append((t, event))
        t += step
    return events


# -- which apps count ---------------------------------------------------------------------------


@pytest.mark.parametrize("caller, name", [
    (C("us.zoom.xos"), "Zoom"),
    (C("us.zoom.CptHost", "us.zoom.xos"), "Zoom"),                         # a Zoom helper, by its app
    (C("com.microsoft.teams"), "Microsoft Teams"),
    (C("com.microsoft.teams2.helper", "com.microsoft.teams2"), "Microsoft Teams"),
    (C("com.microsoft.teams2.modulehost"), "Microsoft Teams"),
    (C("com.apple.FaceTime"), "FaceTime"),
    (C("com.apple.avconferenced"), "FaceTime"),
    (C("com.tinyspeck.slackmacgap.helper", "com.tinyspeck.slackmacgap"), "Slack"),
    (C("Cisco-Systems.Spark"), "Webex"),
    (C("com.hnc.Discord.helper"), "Discord"),
    (C("net.whatsapp.WhatsApp"), "WhatsApp"),
    (C("com.google.Chrome.helper", "com.google.Chrome"), "Chrome"),
    (C("com.google.Chrome.helper"), "Chrome"),                              # the helper alone is enough
    (C("com.google.Chrome.canary.helper", "com.google.Chrome.canary"), "Chrome"),
    (C("com.google.Chrome.helper", "com.google.Chrome.app.kjgfgldnnfoeklkmfkjfagphfepbbdan"), "Google Meet"),
    (C("com.apple.WebKit.GPU", "com.apple.Safari"), "Safari"),              # Safari's microphone is in WebKit's process
    (C("company.thebrowser.Browser.helper", "company.thebrowser.Browser"), "Arc"),
    (C("com.microsoft.edgemac.helper", "com.microsoft.edgemac"), "Edge"),
    (C("org.mozilla.plugincontainer", "org.mozilla.firefox"), "Firefox"),
    (C("com.brave.Browser.helper", "com.brave.Browser"), "Brave"),
    (C("US.ZOOM.XOS"), "Zoom"),                                             # bundle ids compare without case
    # Windows: executables, and a WebView2 page by the app that started it
    (C("zoom.exe"), "Zoom"),
    (C("ms-teams.exe"), "Microsoft Teams"),
    (C("msedgewebview2.exe", "ms-teams.exe"), "Microsoft Teams"),
    (C("chrome.exe"), "Chrome"),
    (C("msedge.exe"), "Edge"),
    (C("firefox.exe"), "Firefox"),
    (C("slack.exe"), "Slack"),
    (C("ciscocollabhost.exe"), "Webex"),
])
def test_known_call_apps_and_their_helpers(caller, name):
    assert call_app(caller) == name


@pytest.mark.parametrize("caller", [
    C(""),                                                   # a command-line tool
    C("", "com.googlecode.iterm2"),                          # ...started from a terminal
    WISPR,                                                   # a dictation tool
    C("com.apple.WebKit.GPU"),                               # WebKit for an unknown app
    C("com.apple.WebKit.GPU", "com.apple.mail"),             # ...or for Mail
    C("com.google.Chromex"),                                 # a prefix must end at a dot
    C("com.microsoft.teamsfoo"),
    C("com.apple.QuickTimePlayerX"),
    C("io.github.andresvourakis.lyssna"),
    C("python.exe"),                                         # Windows: a script
    C("msedgewebview2.exe", "outlook.exe"),                  # ...a WebView2 page in a mail app
    C("msedgewebview2.exe"),                                 # ...or in an app not known
    C("lyssna.exe"),
])
def test_other_apps_never_count(caller):
    assert call_app(caller) is None


def test_the_responsible_app_wins_over_the_process_s_own_id():
    assert call_app(C("com.google.Chrome.helper", "com.apple.Safari")) == "Safari"


def test_every_table_entry_matches_itself():
    assert all(call_app(C(bid)) == name for bid, name in CALL_APPS.items())


# -- the hold before a call counts --------------------------------------------------------------


def test_a_call_app_holding_the_microphone_for_five_seconds_gets_one_offer():
    rules = CallRules()
    assert run(rules, 0.0, 4.0, [ZOOM]) == []
    assert not rules.active
    assert rules.update(HOLD_SECONDS, [ZOOM]) == CallEvent("offer", "Zoom")
    assert rules.active and rules.app == "Zoom"
    assert run(rules, 7.0, 600.0, [ZOOM]) == []  # once per call, however long it lasts


def test_a_short_hold_never_counts_and_the_hold_restarts_after_a_break():
    rules = CallRules()
    assert run(rules, 0.0, 4.0, [CHROME]) == []
    assert rules.update(4.5, []) is None  # let go before 5 s: a microphone check
    assert run(rules, 6.0, 10.0, [CHROME]) == []  # 4 s since it came back
    assert rules.update(11.0, [CHROME]) == CallEvent("offer", "Chrome")


def test_unknown_apps_never_get_an_offer():
    rules = CallRules()
    assert run(rules, 0.0, 300.0, [WISPR, C("")]) == []
    assert not rules.active


def test_the_app_that_held_longest_names_the_call():
    rules = CallRules()
    rules.update(0.0, [CHROME])
    rules.update(3.0, [ZOOM, CHROME])
    assert rules.update(5.0, [ZOOM, CHROME]) == CallEvent("offer", "Chrome")


# -- when the call is over ----------------------------------------------------------------------


def test_the_call_ends_twenty_seconds_after_every_call_app_let_go():
    rules = CallRules()
    run(rules, 0.0, 60.0, [ZOOM])  # last seen holding it at 60
    assert run(rules, 62.0, 78.0, []) == []
    assert rules.active
    assert rules.update(60.0 + END_SECONDS, []) == CallEvent("ended", "Zoom")
    assert not rules.active


def test_the_ended_event_comes_at_the_grace_period():
    rules = CallRules()
    run(rules, 0.0, 10.0, [ZOOM])
    assert rules.update(29.9, []) is None
    assert rules.update(30.0, []) == CallEvent("ended", "Zoom")
    assert not rules.active and rules.app == ""


def test_a_short_break_is_still_the_same_call():
    rules = CallRules()
    events = run(rules, 0.0, 10.0, [ZOOM])
    assert [e for _, e in events] == [CallEvent("offer", "Zoom")]
    assert run(rules, 12.0, 28.0, []) == []        # 18 s with nobody holding: muted, or a device switch
    assert run(rules, 30.0, 120.0, [ZOOM]) == []   # back: no second offer
    assert rules.active


def test_another_call_app_keeps_the_call_going():
    rules = CallRules()
    run(rules, 0.0, 10.0, [ZOOM])
    assert run(rules, 12.0, 100.0, [CHROME]) == []
    assert rules.active


def test_a_new_call_after_one_ended_gets_its_own_offer():
    rules = CallRules()
    run(rules, 0.0, 10.0, [ZOOM])
    assert rules.update(30.0, []).kind == "ended"
    assert rules.update(40.0, [ZOOM]) is None
    assert rules.update(45.0, [ZOOM]) == CallEvent("offer", "Zoom")


def test_unknown_apps_do_not_keep_a_call_going():
    rules = CallRules()
    run(rules, 0.0, 10.0, [ZOOM])
    assert rules.update(30.0, [WISPR]) == CallEvent("ended", "Zoom")


# -- when no offer is made ----------------------------------------------------------------------


def test_no_offer_while_not_allowed_and_one_once_it_is():
    """Dictating, the option off, or a transcript being written: the offer waits."""
    rules = CallRules()
    assert run(rules, 0.0, 30.0, [ZOOM], allowed=False) == []
    assert rules.active
    assert rules.update(32.0, [ZOOM]) == CallEvent("offer", "Zoom")


def test_no_offer_for_a_call_a_meeting_recorded():
    rules = CallRules()
    assert run(rules, 0.0, 30.0, [ZOOM], recording=True) == []
    assert run(rules, 32.0, 120.0, [ZOOM]) == []  # the meeting was stopped mid-call: still no offer
    assert rules.update(140.0, []) == CallEvent("ended", "Zoom")


def test_recording_wins_over_allowed():
    rules = CallRules()
    assert run(rules, 0.0, 10.0, [ZOOM], allowed=True, recording=True) == []


def test_a_closed_or_ignored_offer_is_not_made_again_for_that_call():
    rules = CallRules()
    assert len(run(rules, 0.0, 10.0, [ZOOM])) == 1
    assert run(rules, 12.0, 30.0, [ZOOM], allowed=False) == []  # e.g. a dictation in between
    assert run(rules, 32.0, 300.0, [ZOOM]) == []


def test_the_numbers():
    assert HOLD_SECONDS == 5.0 and END_SECONDS == 20.0
