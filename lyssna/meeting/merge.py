"""From timed words and speaker turns to the transcript's paragraphs. Pure functions, no models.

1. Words come from the speech model's tokens: a token that starts with a space starts a word.
   A word lasts until the next one starts, at most WORD_MAX.
2. Each word goes to the speaker whose turns cover most of it (the nearest turn if none does).
3. A speaker change in the middle of a sentence is usually one word off, so a change that is
   not at a sentence end or a pause moves by one word when that puts it at one. A run of words
   is never emptied by this, so a short reply ("Yeah.") keeps its own paragraph.
4. Words from the two tracks are put in order by phrases (one speaker's words up to a sentence
   end or a pause of PHRASE_PAUSE), so a reply lands where it was said, while talking over
   each other does not shred both paragraphs word by word.
5. Consecutive blocks of one speaker form a paragraph; one longer than PARAGRAPH seconds is
   broken at the next sentence end (or, failing that, a long pause).

Nothing here logs: the words are the transcript."""

from __future__ import annotations

import bisect
from dataclasses import dataclass

WORD_MIN, WORD_MAX = 0.08, 1.0  # seconds a word lasts, at least and at most
PAUSE = 0.35          # seconds between two words that count as a pause
PHRASE_PAUSE = 0.8    # seconds from one word's last token to the next word that end a phrase
PARAGRAPH = 60.0      # seconds after which a paragraph is broken at the next sentence end
LONG_PAUSE = 1.5      # a pause that may break an over-long paragraph with no sentence end
ENDS = (".", "?", "!")


@dataclass
class Word:
    start: float
    end: float
    text: str
    last: float = 0.0     # time of the word's last token, for pauses
    speaker: str = ""
    fixed: bool = False   # the speaker is certain (the microphone track): never moved
    piece: int = 0        # which speech piece it came from

    @property
    def sentence_end(self) -> bool:
        return self.text.endswith(ENDS)


def words_from_tokens(tokens, timestamps, offset: float = 0.0, *, piece: int = 0, end: float | None = None) -> list[Word]:
    """Words from one piece's tokens and their times (seconds into the piece). `offset` moves
    them to meeting time; `end` is where the piece ends, which bounds its last word."""
    words: list[Word] = []
    for token, t in zip(tokens or (), timestamps or (), strict=False):
        t = float(t) + offset
        if not words or token.startswith(" "):
            text = token.strip()
            if not text:
                continue
            words.append(Word(t, t, text, t, piece=piece))
        else:
            words[-1].text += token
            words[-1].last = t
    for i, w in enumerate(words):
        nxt = words[i + 1].start if i + 1 < len(words) else (end if end is not None else w.last + 0.5)
        w.end = min(max(nxt, w.last + WORD_MIN), w.start + WORD_MAX)
    return words


def label(words: list[Word], segments) -> None:
    """Give each word the speaker (segments: objects with start, end, speaker) that covers
    most of it, or the nearest one when none covers it."""
    segs = sorted(segments, key=lambda s: s.start)
    if not segs:
        return
    starts = [s.start for s in segs]
    longest = max(s.end - s.start for s in segs)
    for w in words:
        if w.fixed:
            continue
        lo = bisect.bisect_left(starts, w.start - longest)
        best, overlap = None, 0.0
        for s in segs[lo: bisect.bisect_right(starts, w.end)]:
            o = min(w.end, s.end) - max(w.start, s.start)
            if o > overlap:
                best, overlap = s, o
        if best is None:
            mid = (w.start + w.end) / 2
            i = bisect.bisect_left(starts, mid)
            near = segs[max(0, i - 3): i + 3]
            best = min(near, key=lambda s: 0.0 if s.start <= mid <= s.end else min(abs(mid - s.start), abs(mid - s.end)))
        w.speaker = _key(best.speaker)


def _key(speaker) -> str:
    return speaker if isinstance(speaker, str) else f"s{int(speaker)}"


def _clean_after(words: list[Word], i: int) -> bool:
    """A sentence end or a pause right after word i (or the end of the piece)."""
    if i < 0:
        return True
    if i + 1 >= len(words) or words[i + 1].piece != words[i].piece:
        return True
    return words[i].sentence_end or words[i + 1].start - words[i].last >= PAUSE


def snap(words: list[Word]) -> None:
    """Move each speaker change that falls inside a sentence by one word onto a sentence end or
    pause, when one is there. Only between words whose speaker is not fixed, and never so that
    a run of words disappears."""
    i = 1
    while i < len(words):
        a, b = words[i - 1], words[i]
        if a.speaker == b.speaker or a.fixed or b.fixed or a.piece != b.piece or _clean_after(words, i - 1):
            i += 1
            continue
        run_a = _run_length(words, i - 1, -1)
        run_b = _run_length(words, i, 1)
        if run_b > 1 and _clean_after(words, i):  # the change belongs one word later
            b.speaker = a.speaker
        elif run_a > 1 and _clean_after(words, i - 2):  # one word earlier
            a.speaker = b.speaker
        i += 1


def _run_length(words: list[Word], i: int, direction: int) -> int:
    n, j = 0, i
    while 0 <= j < len(words) and words[j].speaker == words[i].speaker and words[j].piece == words[i].piece:
        n += 1
        j += direction
    return n


def blocks(words: list[Word]) -> list[list[Word]]:
    """Phrases: runs of one speaker within one piece up to a sentence end or a pause, in order
    of their first word."""
    out: list[list[Word]] = []
    for w in words:
        prev = out[-1][-1] if out else None
        if (prev is not None and prev.speaker == w.speaker and prev.piece == w.piece and not prev.sentence_end
                and w.start - prev.last < PHRASE_PAUSE):
            out[-1].append(w)
        else:
            out.append([w])
    out.sort(key=lambda blk: blk[0].start)
    return out


def paragraphs(words: list[Word], *, limit: float = PARAGRAPH) -> list[dict]:
    """Turns ({speaker, start, end, text}) from labelled words, in time order."""
    turns: list[list[Word]] = []
    for blk in blocks(words):
        if turns and turns[-1][-1].speaker == blk[0].speaker:
            turns[-1].extend(blk)
        else:
            turns.append(list(blk))
    out = []
    for turn in turns:
        for part in _break(turn, limit):
            text = " ".join(w.text for w in part)
            out.append({"speaker": part[0].speaker, "start": round(part[0].start, 2), "end": round(part[-1].end, 2),
                        "text": text[:1].upper() + text[1:]})
    return out


def _break(turn: list[Word], limit: float) -> list[list[Word]]:
    parts: list[list[Word]] = [[]]
    for i, w in enumerate(turn):
        parts[-1].append(w)
        if i + 1 == len(turn):
            break
        length = w.end - parts[-1][0].start
        pause = turn[i + 1].start - w.last
        if (length >= limit and w.sentence_end) or (length >= 1.5 * limit and pause >= LONG_PAUSE):
            parts.append([])
    return parts


def merge(word_lists: list[list[Word]], segments=()) -> list[dict]:
    """The whole merge: label the words that need a speaker, snap the changes, make turns."""
    words = sorted((w for ws in word_lists for w in ws), key=lambda w: (w.piece, w.start))
    label([w for w in words if not w.fixed], segments)
    snap(words)
    return paragraphs(words)
