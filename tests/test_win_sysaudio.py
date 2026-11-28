"""The Windows twin of the computer's sound (lyssna/win/sysaudio.py) says plainly it has none yet."""

import pytest

from lyssna.dictation.recorder import RecorderError
from lyssna.win import sysaudio


def test_it_is_not_available_and_says_so():
    assert sysaudio.AVAILABLE is False
    assert sysaudio.status() == "unavailable"


def test_request_answers_no_at_once():
    answers = []
    sysaudio.request(answers.append)
    assert answers == [False]


def test_open_fails_with_a_short_reason_and_close_is_harmless():
    inp = sysaudio.EngineInput()
    with pytest.raises(RecorderError, match="not available on Windows"):
        inp.open(lambda samples, rate: None, lambda: None)
    inp.close()
    inp.close()
