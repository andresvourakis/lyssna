"""When an app on the computer is in a call, so Lyssna can offer to record it, and when that call
is over. No Qt and no platform code: host.calls says which processes hold the microphone, and
the controller feeds that here with the time.

Which apps make calls. A table of bundle ids (CALL_APPS), each matching itself and anything
under it (`com.google.Chrome` matches `com.google.Chrome.helper`, never `com.google.Chromex`).
On Windows the "bundle id" is the executable's file name in lower case (`zoom.exe`), and the
table has those too.
A caller is matched on the bundle id of the app responsible for it first, then on its own: a
browser holds the microphone in a helper process, and Safari in the WebKit GPU process that
every WebKit app has a copy of, so only the responsible app tells Safari from a mail preview.
FaceTime's sound runs in the system's avconferenced, which is in the table too. An app that is
not in the table (a dictation tool, a recorder, a terminal) never counts.

The rules, fed with (time, callers) at every poll:

- A call starts when a known app has held the microphone for HOLD_SECONDS without a break, so
  a quick microphone check or a short voice message does not count.
- It is over when no known app has held the microphone for END_SECONDS: a call app that lets
  go for a moment (muting, switching devices) is still the same call.
- One offer per call, and only when offering is allowed: never while a Lyssna meeting records
  (that call then gets no offer at all) and not while the option is off, Lyssna is dictating or
  a transcript is being written (the offer waits until then). Once made, an offer is never made
  again for that call, whether the person took it, closed it or let it go."""

from __future__ import annotations

from dataclasses import dataclass

HOLD_SECONDS = 5.0   # a known app holds the microphone this long before it counts as a call
END_SECONDS = 20.0   # the call is over when no known app has held it for this long

# Bundle id -> the name the offer uses ("Call in Zoom. Record it?"). Browsers are named by the
# browser, since the call's site is not known.
CALL_APPS: dict[str, str] = {
    "us.zoom.xos": "Zoom",
    "com.microsoft.teams": "Microsoft Teams",      # the classic app
    "com.microsoft.teams2": "Microsoft Teams",     # the new one, and its helpers
    "com.apple.FaceTime": "FaceTime",
    "com.apple.avconferenced": "FaceTime",         # the system process FaceTime's sound runs in
    "com.tinyspeck.slackmacgap": "Slack",          # huddles, in its helper
    "com.cisco.webexmeetingsapp": "Webex",
    "com.webex.meetingmanager": "Webex",
    "Cisco-Systems.Spark": "Webex",                # the Webex app
    "com.hnc.Discord": "Discord",
    "net.whatsapp.WhatsApp": "WhatsApp",
    "desktop.WhatsApp": "WhatsApp",                # the older desktop app
    # Google Meet installed as an app from Chrome; the call itself runs in Chrome's helper.
    "com.google.Chrome.app.kjgfgldnnfoeklkmfkjfagphfepbbdan": "Google Meet",
    "com.google.Chrome": "Chrome",                 # and its helpers, Beta and Canary
    "com.apple.Safari": "Safari",
    "com.apple.SafariTechnologyPreview": "Safari",
    "company.thebrowser.Browser": "Arc",
    "com.microsoft.edgemac": "Edge",
    "org.mozilla.firefox": "Firefox",
    "org.mozilla.firefoxdeveloperedition": "Firefox",
    "org.mozilla.nightly": "Firefox",
    "com.brave.Browser": "Brave",
    # Windows: the executables that hold the microphone. A WebView2 app's pages run in
    # msedgewebview2.exe, which carries the app's executable as its app bundle id (lyssna/win/calls.py).
    "zoom.exe": "Zoom",
    "ms-teams.exe": "Microsoft Teams",             # the new app
    "teams.exe": "Microsoft Teams",                # the classic one
    "slack.exe": "Slack",
    "ciscocollabhost.exe": "Webex",                # the Webex app
    "atmgr.exe": "Webex",                          # Webex Meetings
    "discord.exe": "Discord",
    "whatsapp.exe": "WhatsApp",
    "chrome.exe": "Chrome",
    "msedge.exe": "Edge",
    "firefox.exe": "Firefox",
    "brave.exe": "Brave",
    "arc.exe": "Arc",
}

_BY_PREFIX = sorted(((k.lower(), v) for k, v in CALL_APPS.items()), key=lambda kv: -len(kv[0]))  # longest first


def _match(bundle_id: str) -> str | None:
    bid = bundle_id.strip().lower()
    if not bid:
        return None
    for prefix, name in _BY_PREFIX:
        if bid == prefix or bid.startswith(prefix + "."):
            return name
    return None


def call_app(caller) -> str | None:
    """The call app's name for a caller (anything with `bundle_id` and `app_bundle_id`), or
    None when it is not a known call app."""
    return _match(getattr(caller, "app_bundle_id", "") or "") or _match(getattr(caller, "bundle_id", "") or "")


@dataclass(frozen=True)
class CallEvent:
    """What update() says: "offer" (ask to record a call in `app`) or "ended" (the call is over)."""

    kind: str
    app: str


class CallRules:
    """The rules above, as a small state machine. `active` is True during a call, `app` names
    it. Not thread-safe: the caller feeds it from one thread or holds a lock."""

    def __init__(self, hold: float = HOLD_SECONDS, end: float = END_SECONDS):
        self.hold = hold
        self.end = end
        self.active = False
        self.app = ""
        self._since: dict[str, float] = {}  # a known app -> since when it has held the microphone
        self._last_held = 0.0               # during a call: the last time a known app held it
        self._handled = False               # this call had its offer, or was recorded

    def update(self, now: float, callers, *, allowed: bool = True, recording: bool = False) -> CallEvent | None:
        """Feed the callers seen at `now` (seconds, any steady clock). `allowed` is False while
        an offer must wait (option off, dictating, a transcript being written); `recording` is
        True while a Lyssna meeting records."""
        held = []
        for caller in callers:
            name = call_app(caller)
            if name is not None and name not in held:
                held.append(name)
        self._since = {name: self._since.get(name, now) for name in held}
        if not self.active:
            ready = [name for name in held if now - self._since[name] >= self.hold]
            if not ready:
                return None
            self.active, self.app, self._handled = True, min(ready, key=self._since.__getitem__), False
            self._last_held = now
        elif held:
            self._last_held = now
        elif now - self._last_held >= self.end:
            app = self.app
            self.active, self.app = False, ""
            return CallEvent("ended", app)
        if recording:
            self._handled = True
        elif allowed and not self._handled:
            self._handled = True
            return CallEvent("offer", self.app)
        return None
