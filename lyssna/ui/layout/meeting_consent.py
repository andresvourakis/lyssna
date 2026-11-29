"""The consent reminder's words and measurements, with no drawing (lyssna/ui/meeting_consent.py
draws them): the window shown the first time ever a meeting starts."""

from __future__ import annotations

from .history import FIELD_RADIUS

CONSENT_WINDOW_TITLE = "Start Meeting"
CONSENT_TITLE = "Tell the others you are recording"
CONSENT_BODY = ("Before you start, let everyone in the meeting know that Lyssna is recording it. "
                "In some places it is against the law to record people without their consent.")
CONSENT_MESSAGE_CAPTION = "A message you can paste in the call's chat"
CONSENT_COPY = "Copy"
CONSENT_COPIED = "Copied"
CONSENT_START = "Start Recording"
CONSENT_CANCEL = "Cancel"
CONSENT_COPIED_SECS = 2.0

# The consent window's measurements. Every text's first glyph and the message box's outer edge
# sit on CONSENT_MARGIN; the box and Start Recording end CONSENT_MARGIN from the right.
CONSENT_W = 420.0
CONSENT_MARGIN = 28.0
CONSENT_TOP = 26.0
CONSENT_TITLE_SIZE = 20.0
CONSENT_TITLE_TO_BODY = 10.0
CONSENT_BODY_SIZE = 13.0
CONSENT_BODY_LINE_H = 19.0
CONSENT_BODY_TO_CAPTION = 18.0   # the body to the caption and message box, one group
CONSENT_CAPTION_SIZE = 12.0
CONSENT_CAPTION_TO_BOX = 6.0
CONSENT_BOX_RADIUS = FIELD_RADIUS  # the message box is rounded as the app's fields are
CONSENT_BOX_PAD_X = 12.0         # the message's ink and the Copy button in from the box's sides
CONSENT_BOX_PAD_Y = 10.0
CONSENT_BOX_GAP = 12.0           # the message to the Copy button
CONSENT_MESSAGE_LINE_H = 18.0
CONSENT_COPY_SIZE = 12.0
CONSENT_BOX_TO_BUTTONS = 28.0    # clearly more than between the groups above
CONSENT_BUTTON_GAP = 10.0
CONSENT_BOTTOM = 22.0
