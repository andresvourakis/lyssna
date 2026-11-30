"""The meeting state machine with a fake capture, a fake processor and a hand-driven timer:
record, stop, transcript; stopping by itself; a lost track; cancel; failures; one meeting at a
time; quitting mid-meeting and picking it up at the next launch."""

import threading
import time

import pytest

from lyssna.meeting import session as session_mod
from lyssna.meeting.capture import CaptureError
from lyssna.meeting.process import ProcessError
from lyssna.meeting.session import MeetingSession
from lyssna.meeting.speakers import Cancelled
from lyssna.meeting.store import DONE, FAILED, PROCESSING, MeetingStore
from lyssna.meeting.wavfile import WavWriter

TURNS = [{"speaker": "me", "start": 0.0, "end": 1.0, "text": "Hello."},
         {"speaker": "s1", "start": 1.5, "end": 3.0, "text": "Hi there."}]


class FakeCapture:
    def __init__(self, folder, on_lost, on_silence, on_limit, fail=None):
        self.folder, self.on_lost, self.on_silence, self.on_limit = folder, on_lost, on_silence, on_limit
        self.fail = fail
        self.started = self.stopped = 0
        self.secs = 0.0

    def start(self):
        if self.fail is not None:
            raise self.fail
        self.started += 1
        w = WavWriter(self.folder / "me.wav")  # what a real capture leaves behind
        w.write([0.1] * 16000)
        w.close()

    def stop(self):
        self.stopped += 1
        return self.secs

    def seconds(self):
        return self.secs

    def level(self):
        return 0.5


class Factory:
    def __init__(self, fail=None):
        self.fail = fail
        self.made: list[FakeCapture] = []

    def __call__(self, folder, on_lost, on_silence, on_limit):
        cap = FakeCapture(folder, on_lost, on_silence, on_limit, self.fail)
        self.made.append(cap)
        return cap


class Processor:
    """Returns TURNS, or raises `error`; with `hold` it waits until cancelled or released."""

    def __init__(self, turns=TURNS, error=None, hold=False):
        self.turns, self.error, self.hold = turns, error, hold
        self.release = threading.Event()
        self.running = threading.Event()
        self.calls = []

    def __call__(self, folder, progress, cancel):
        self.calls.append(folder)
        self.running.set()
        progress(0.5)
        if self.hold:
            while not self.release.wait(0.01):
                if cancel():
                    raise Cancelled
        if self.error is not None:
            raise self.error
        progress(1.0)
        return list(self.turns)


class Timer:
    def __init__(self):
        self.pending = []

    def __call__(self, delay, fn):
        self.pending.append(fn)

    def fire(self):
        pending, self.pending = self.pending, []
        for fn in pending:
            fn()


def wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


@pytest.fixture
def meetings(tmp_path):
    return MeetingStore(tmp_path / "meetings")


@pytest.fixture
def make(meetings):
    built = []

    def make(factory=None, processor=None, **kwargs):
        s = MeetingSession(meetings, factory or Factory(), processor or Processor(), timer=kwargs.pop("timer", Timer()),
                           **kwargs)
        built.append(s)
        return s
    yield make
    for s in built:
        s.shutdown(timeout=3)


def recording(s):
    return wait_for(lambda: s.state == "recording" and s.status.meeting_id)


def test_record_stop_and_the_transcript_is_saved(make, meetings):
    seen = []
    factory, processor = Factory(), Processor()
    s = make(factory, processor)
    s.subscribe(seen.append)
    assert s.start()
    assert recording(s)
    meeting_id = s.status.meeting_id
    factory.made[0].secs = 75.0
    assert s.stop()
    assert wait_for(lambda: s.state == "done")
    status = s.status
    assert status.meeting_id == meeting_id and status.progress == 1.0 and status.seconds == 75.0
    m = meetings.get(meeting_id)
    assert m.status == DONE and m.turns == TURNS and m.seconds == 75.0
    assert meetings.audio(meeting_id) == []  # the audio goes once the transcript is made
    states = [x.state for x in seen]
    assert states[0] == "recording" and "processing" in states and states[-1] == "done"
    assert any(x.state == "processing" and x.progress == 0.5 for x in seen)


def test_the_audio_can_be_kept(make, meetings):
    s = make(keep_audio=lambda: True)
    s.start()
    assert recording(s)
    s.stop()
    assert wait_for(lambda: s.state == "done")
    assert [p.name for p in meetings.audio(s.status.meeting_id)] == ["me.wav"]


def test_one_meeting_at_a_time(make):
    processor = Processor(hold=True)
    s = make(processor=processor)
    assert s.start()
    assert not s.start()
    assert recording(s)
    s.stop()
    assert processor.running.wait(3)
    assert not s.start()  # still making the transcript
    processor.release.set()
    assert wait_for(lambda: s.state == "done")
    assert s.start()  # a new one after it is done
    assert s.status.session == 2


def test_the_status_ticks_while_recording_and_the_length_is_saved(make, meetings):
    timer, factory = Timer(), Factory()
    s = make(factory, timer=timer)
    seen = []
    s.subscribe(seen.append)
    s.start()
    assert recording(s)
    factory.made[0].secs = 12.0
    timer.fire()
    assert seen[-1].seconds == 12.0 and seen[-1].level == 0.5
    assert meetings.get(s.status.meeting_id).seconds == 12.0  # saved in case of a crash
    assert timer.pending  # armed again


def test_silence_stops_it_by_itself_with_a_message(make):
    factory = Factory()
    s = make(factory)
    seen = []
    s.subscribe(seen.append)
    s.start()
    assert recording(s)
    factory.made[0].on_silence()
    assert wait_for(lambda: s.state == "done")
    assert any(x.state == "processing" and x.message == session_mod.SILENT for x in seen)


def test_the_length_limit_stops_it(make):
    factory = Factory()
    s = make(factory)
    seen = []
    s.subscribe(seen.append)
    s.start()
    assert recording(s)
    factory.made[0].on_limit()
    assert wait_for(lambda: s.state == "done")
    assert any(x.message == session_mod.LIMIT for x in seen)


def test_the_stop_messages_say_the_configured_limits_in_words():
    assert session_mod.silent_message(1) == "Stopped after 1 minute of silence."
    assert session_mod.silent_message(10) == "Stopped after 10 minutes of silence."
    assert session_mod.limit_message(1) == "Stopped at the limit of 1 hour."
    assert session_mod.limit_message(3) == "Stopped at the limit of 3 hours."
    assert session_mod.limit_message(1.5) == "Stopped at the limit of 1.5 hours."
    assert session_mod.SILENT == session_mod.silent_message(10) and session_mod.LIMIT == session_mod.limit_message(3)


@pytest.mark.parametrize(("silence", "longest", "silent", "limit"), [
    (60.0, 3600.0, "Stopped after 1 minute of silence.", "Stopped at the limit of 1 hour."),
    (1200.0, 4 * 3600.0, "Stopped after 20 minutes of silence.", "Stopped at the limit of 4 hours."),
])
def test_stopping_by_itself_says_the_captures_own_limits(make, silence, longest, silent, limit):
    for trigger, said in (("on_silence", silent), ("on_limit", limit)):
        factory = Factory()
        s = make(factory)
        seen = []
        s.subscribe(seen.append)
        s.start()
        assert recording(s)
        cap = factory.made[0]
        cap.silence_seconds, cap.max_seconds = silence, longest
        getattr(cap, trigger)()
        assert wait_for(lambda s=s: s.state == "done")
        assert any(x.message == said for x in seen), (trigger, [x.message for x in seen])


def test_a_lost_computer_sound_keeps_recording_and_a_lost_microphone_stops(make):
    factory = Factory()
    s = make(factory)
    s.start()
    assert recording(s)
    factory.made[0].on_lost("others")
    assert s.state == "recording" and s.status.message == session_mod.SOUND_LOST
    seen = []
    s.subscribe(seen.append)
    factory.made[0].on_lost("me")
    assert wait_for(lambda: s.state == "done")
    assert any(x.message == session_mod.MIC_LOST for x in seen)


def test_cancel_while_recording_deletes_the_meeting(make, meetings):
    factory = Factory()
    s = make(factory)
    s.start()
    assert recording(s)
    meeting_id = s.status.meeting_id
    assert s.cancel()
    assert s.state == "idle"
    assert wait_for(lambda: meetings.get(meeting_id) is None)
    assert factory.made[0].stopped == 1


def test_cancel_while_processing_keeps_the_audio(make, meetings):
    processor = Processor(hold=True)
    s = make(processor=processor, keep_audio=lambda: False)
    s.start()
    assert recording(s)
    meeting_id = s.status.meeting_id
    s.stop()
    assert processor.running.wait(3)
    assert s.cancel()
    assert wait_for(lambda: s.state == "failed")
    assert s.status.message == session_mod.CANCELLED
    m = meetings.get(meeting_id)
    assert m.status == FAILED and m.error == session_mod.CANCELLED
    assert meetings.audio(meeting_id)
    assert not s.cancel()


def test_a_failed_transcript_says_why(make, meetings):
    s = make(processor=Processor(error=ProcessError("The speaker models are not downloaded yet.")))
    s.start()
    assert recording(s)
    s.stop()
    assert wait_for(lambda: s.state == "failed")
    assert s.status.message == "The speaker models are not downloaded yet."
    assert meetings.get(s.status.meeting_id).error == s.status.message


def test_an_unexpected_error_gets_a_plain_message(make):
    s = make(processor=Processor(error=RuntimeError("boom")))
    s.start()
    assert recording(s)
    s.stop()
    assert wait_for(lambda: s.state == "failed")
    assert s.status.message == session_mod.FAILED


def test_nobody_heard(make):
    s = make(processor=Processor(turns=[]))
    s.start()
    assert recording(s)
    s.stop()
    assert wait_for(lambda: s.state == "done")
    assert s.status.message == session_mod.NOBODY


def test_a_microphone_that_cannot_start(make, meetings):
    s = make(Factory(fail=CaptureError("Lyssna can't use the microphone.")))
    assert s.start()
    assert wait_for(lambda: s.state == "failed")
    assert s.status.message == "Lyssna can't use the microphone."
    assert meetings.meetings() == []


def test_quitting_while_recording_keeps_the_meeting_for_the_next_launch(make, meetings):
    factory = Factory()
    s = make(factory)
    s.start()
    assert recording(s)
    meeting_id = s.status.meeting_id
    factory.made[0].secs = 30.0
    s.shutdown()
    assert factory.made[0].stopped == 1 and not s.thread.is_alive()
    m = meetings.get(meeting_id)
    assert m.status == PROCESSING and m.seconds == 30.0 and meetings.audio(meeting_id)
    assert not s.start()

    processor = Processor()
    again = make(processor=processor)
    assert again.resume_unfinished() == 1
    assert wait_for(lambda: again.state == "done")
    assert meetings.get(meeting_id).status == DONE and processor.calls == [meetings.folder(meeting_id)]


def test_quitting_while_processing_leaves_it_processing(make, meetings):
    processor = Processor(hold=True)
    s = make(processor=processor)
    s.start()
    assert recording(s)
    meeting_id = s.status.meeting_id
    s.stop()
    assert processor.running.wait(3)
    s.shutdown()
    assert not s.thread.is_alive()
    assert meetings.get(meeting_id).status == PROCESSING
    assert [m.id for m in meetings.unfinished()] == [meeting_id]


def test_an_unfinished_meeting_without_audio_fails_plainly(make, meetings):
    m = meetings.create()
    s = make()
    assert s.resume_unfinished() == 1
    assert wait_for(lambda: s.state == "failed")
    assert s.status.message == session_mod.NO_AUDIO and meetings.get(m.id).status == FAILED


def test_unfinished_meetings_wait_for_the_one_recording(make, meetings):
    old = meetings.create()
    w = WavWriter(meetings.folder(old.id) / "me.wav")
    w.write([0.1] * 16000)
    w.flush()  # left open, as after a crash
    s = make()
    s.start()
    assert recording(s)
    s.resume_unfinished()
    time.sleep(0.05)
    assert s.state == "recording"  # not taken over
    s.stop()
    assert wait_for(lambda: meetings.get(old.id).status == DONE)
    w.close()


class SlowFactory(Factory):
    """A capture whose inputs take a while to open."""

    def __init__(self):
        super().__init__()
        self.opening = threading.Event()
        self.go = threading.Event()

    def __call__(self, folder, on_lost, on_silence, on_limit):
        cap = super().__call__(folder, on_lost, on_silence, on_limit)
        start = cap.start

        def slow_start():
            self.opening.set()
            self.go.wait(3)
            start()
        cap.start = slow_start
        return cap


def test_stop_while_the_inputs_open_still_makes_the_transcript(make, meetings):
    factory = SlowFactory()
    s = make(factory)
    s.start()
    assert factory.opening.wait(3)
    assert s.stop()
    factory.go.set()
    assert wait_for(lambda: s.state == "done")
    assert factory.made[0].stopped == 1
    assert [m.status for m in meetings.meetings()] == [DONE]


def test_cancel_while_the_inputs_open_closes_them_and_deletes_the_meeting(make, meetings):
    factory = SlowFactory()
    s = make(factory)
    s.start()
    assert factory.opening.wait(3)
    assert s.cancel()
    factory.go.set()
    assert wait_for(lambda: factory.made[0].stopped == 1)
    assert wait_for(lambda: meetings.meetings() == [])
    assert s.state == "idle"


def test_stop_before_anything_opened_goes_back_to_idle(meetings):
    blocker = threading.Event()
    s = MeetingSession(meetings, Factory(), Processor(), timer=Timer())
    s._jobs.put(lambda: blocker.wait(3))  # the worker is busy for a moment
    try:
        s.start()
        s.stop()
        blocker.set()
        assert wait_for(lambda: s.state == "idle")
        assert meetings.meetings() == []
    finally:
        blocker.set()
        s.shutdown(timeout=3)
