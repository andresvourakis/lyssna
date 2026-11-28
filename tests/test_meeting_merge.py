"""The merge from timed words to paragraphs: words from tokens, a speaker per word by its own
time, speaker changes snapped to sentence ends, short replies kept, "Me" and the others in
order, and long paragraphs broken."""

from types import SimpleNamespace as Seg

from lyssna.meeting import merge
from lyssna.meeting.merge import Word


def words(spec, piece=0, speaker="", fixed=False):
    """spec: [(start, text), ...]; each word lasts until the next starts."""
    out = [Word(t, t, text, t, speaker=speaker, fixed=fixed, piece=piece) for t, text in spec]
    for i, w in enumerate(out):
        w.end = min(out[i + 1].start if i + 1 < len(out) else w.start + 0.4, w.start + 1.0)
    return out


def test_tokens_become_words_with_times():
    ws = merge.words_from_tokens([" Hel", "lo", " there", ".", " Bye"], [0.0, 0.1, 0.4, 0.6, 2.5], offset=10.0, end=13.0)
    assert [w.text for w in ws] == ["Hello", "there.", "Bye"]
    assert [w.start for w in ws] == [10.0, 10.4, 12.5]
    assert ws[0].end == 10.4 and ws[1].end == 11.4  # until the next word, at most a second
    assert ws[1].last == 10.6
    assert ws[2].end == 13.0
    assert merge.words_from_tokens([], []) == []


def test_each_word_goes_to_the_speaker_covering_most_of_it():
    ws = words([(0.0, "a"), (1.0, "b"), (2.0, "c"), (5.0, "d")])
    segments = [Seg(start=0.0, end=1.2, speaker=0), Seg(start=1.2, end=3.0, speaker=1), Seg(start=6.0, end=7.0, speaker=0)]
    merge.label(ws, segments)
    assert [w.speaker for w in ws] == ["s0", "s1", "s1", "s0"]  # d: no turn covers it, the nearest is s0


def test_a_change_inside_a_sentence_moves_to_the_sentence_end():
    # "That's okay." is one sentence; the change was detected one word early.
    ws = words([(0.0, "I"), (0.3, "agree."), (0.6, "That's"), (0.9, "okay."), (1.2, "Next"), (1.5, "point.")])
    for w, s in zip(ws, ["s1", "s1", "s1", "s2", "s2", "s2"], strict=True):
        w.speaker = s
    merge.snap(ws)
    assert [w.speaker for w in ws] == ["s1", "s1", "s1", "s1", "s2", "s2"]


def test_a_change_one_word_late_moves_back():
    ws = words([(0.0, "Right."), (0.3, "So"), (0.6, "we"), (0.9, "start.")])
    for w, s in zip(ws, ["s1", "s1", "s2", "s2"], strict=True):
        w.speaker = s
    merge.snap(ws)
    assert [w.speaker for w in ws] == ["s1", "s2", "s2", "s2"]


def test_a_short_reply_keeps_its_own_turn():
    ws = words([(0.0, "Is"), (0.3, "that"), (0.6, "clear?"), (1.0, "Yeah."), (1.4, "Good,"), (1.7, "so")])
    for w, s in zip(ws, ["s1", "s1", "s1", "s2", "s1", "s1"], strict=True):
        w.speaker = s
    merge.snap(ws)
    turns = merge.paragraphs(ws)
    assert [(t["speaker"], t["text"]) for t in turns] == [("s1", "Is that clear?"), ("s2", "Yeah."), ("s1", "Good, so")]


def test_the_microphone_words_are_never_moved_and_tracks_interleave_by_time():
    me = words([(2.0, "Sounds"), (2.3, "good.")], piece=0, speaker="me", fixed=True)
    others = words([(0.0, "Shall"), (0.3, "we"), (0.6, "begin?"), (4.0, "Great,"), (4.3, "thanks.")], piece=1)
    segments = [Seg(start=0.0, end=10.0, speaker=0)]
    turns = merge.merge([me, others], segments)
    assert [(t["speaker"], t["text"]) for t in turns] == [("s0", "Shall we begin?"), ("me", "Sounds good."),
                                                          ("s0", "Great, thanks.")]


def test_talking_over_each_other_keeps_each_piece_together():
    me = words([(0.5, "yes"), (0.8, "exactly")], piece=0, speaker="me", fixed=True)
    others = words([(0.0, "and"), (0.3, "then"), (0.6, "we"), (0.9, "ship")], piece=1)
    turns = merge.merge([me, others], [Seg(start=0.0, end=5.0, speaker=0)])
    assert [t["text"] for t in turns] == ["And then we ship", "Yes exactly"]


def test_a_long_paragraph_breaks_at_a_sentence_end_after_a_minute():
    spec = []
    t = 0.0
    for n in range(40):
        spec += [(t, "word"), (t + 0.8, "end." if n % 5 == 4 else "more")]
        t += 2.0
    ws = words(spec, speaker="s1")
    turns = merge.paragraphs(ws)
    assert len(turns) == 2
    assert 60.0 <= turns[0]["end"] - turns[0]["start"] <= 72.0 and turns[0]["text"].endswith("end.")
    assert turns[1]["start"] > turns[0]["end"] - 1.0


def test_paragraphs_start_with_a_capital():
    turns = merge.paragraphs(words([(0.0, "okay."), (0.5, "fine.")], speaker="s1"))
    assert turns[0]["text"] == "Okay. fine."
