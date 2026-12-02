"""Deterministic, model-free cleanup of a dictation transcript.

`light_clean` is the text that gets pasted whenever no cleanup model runs, or the guard
rejects a model's output, or the model misses its time budget. It only makes changes that are
safe without understanding the text: it removes filler sounds, collapses accidental word
repeats, and fixes sentence capitalization and the final period. It never paraphrases, so it
can never change a fact. `format_lists` lays out a spoken list ("number one, ... number two,
...") as "1. " lines; the pipeline applies it whenever cleanup is on, to the model's text as
well, since the small model leaves some spoken lists as sentences. The user's spellings are applied separately, by
`lyssna.dictation.vocabulary`, to whichever text is pasted.

Standard library only."""

from __future__ import annotations

import re

__all__ = ["FILLER_SOUNDS", "NUMBER_WORDS", "SWEDISH_FILLER_SOUNDS", "SWEDISH_FILLER_WORDS", "edit_distance",
           "format_lists", "light_clean"]

# Stand-alone filler sounds. Words such as "like", "you know" and "I mean" are deliberately
# absent: without a model it is not possible to tell when they carry meaning.
FILLER_SOUNDS: frozenset[str] = frozenset({"um", "umm", "uh", "uhh", "uhm", "er", "erm", "hmm", "mm"})

# Swedish (light_clean(..., language="sv")): the hesitation sounds, always removed, and a few
# words that are fillers only in a clear filler position: set off by commas ("det var, typ,
# tre") or opening a sentence before a comma ("Alltså, vi ..."). Anywhere else they are real
# words ("vilken typ av bil", "han är alltså sjuk") and stay. When unsure, the word stays.
SWEDISH_FILLER_SOUNDS: frozenset[str] = frozenset({"eh", "ehm", "öh", "öhm", "äh", "ähm", "hmm", "mm", "um", "uh"})
SWEDISH_FILLER_WORDS: frozenset[str] = frozenset({"liksom", "typ", "alltså", "ba"})
_SV_NUMBER_WORDS: frozenset[str] = frozenset(
    {
        "noll", "en", "ett", "två", "tre", "fyra", "fem", "sex", "sju", "åtta", "nio", "tio", "elva",
        "tolv", "tretton", "fjorton", "femton", "sexton", "sjutton", "arton", "nitton", "tjugo",
        "trettio", "fyrtio", "femtio", "sextio", "sjuttio", "åttio", "nittio", "hundra", "tusen",
        "miljon", "miljoner", "miljard", "halv", "halva", "kvart",
    }
)
_SV_KEEP_REPEATED: frozenset[str] = frozenset({"ja", "nej", "nä", "jo", "hej", "bra", "mycket", "så", "att", "det"})

# Spelled-out number words, so a spoken "four four two" is never collapsed as a repeat.
NUMBER_WORDS: frozenset[str] = frozenset(
    {
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
        "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
        "sixteen", "seventeen", "eighteen", "nineteen", "twenty", "thirty",
        "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
        "thousand", "million", "billion", "half", "quarter",
    }
)

# Repeats of these words are usually intended ("we had had enough", "no no"), so they stay.
_KEEP_REPEATED: frozenset[str] = frozenset({"had", "that", "very", "no", "bye"})

# A filler sound as a whole word. Hyphens and apostrophes count as part of the word, so
# "uh-huh" and "mm-hmm" are left alone.
_FILLER_RE = re.compile(
    r"(?P<pre>,\s*)?(?<![\w'-])(?:" + "|".join(sorted(FILLER_SOUNDS)) + r")(?![\w'-])(?P<post>\s*,)?",
    re.IGNORECASE,
)
_SV_FILLER_RE = re.compile(
    r"(?P<pre>,\s*)?(?<![\w'-])(?:" + "|".join(sorted(SWEDISH_FILLER_SOUNDS)) + r")(?![\w'-])(?P<post>\s*,)?",
    re.IGNORECASE,
)
_SV_WORDS = "|".join(sorted(SWEDISH_FILLER_WORDS))
_SV_FILLER_BETWEEN_COMMAS_RE = re.compile(r",\s*(?:" + _SV_WORDS + r")\s*,", re.IGNORECASE)
_SV_FILLER_OPENING_RE = re.compile(r"(^|[.?!]\s+)(?:" + _SV_WORDS + r")\s*,\s*", re.IGNORECASE)
_SV_SENTENCE_START_RE = re.compile(r"([.?!][\"')\]]*\s+)([a-zåäöéü])")
_WORD_CHAR_RE = re.compile(r"\w")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:?!])")
_REPEATED_COMMA_RE = re.compile(r",(?:\s*,)+")
_LEADING_PUNCT_RE = re.compile(r"^[\s,;:]+")
_SENTENCE_START_RE = re.compile(r"([.?!][\"')\]]*\s+)([a-z])")
_TERMINAL_RE = re.compile(r"[.?!][\"')\]]*$")
_DIGITS_RE = re.compile(r"^\d+(?:[.,:]\d+)*(?:st|nd|rd|th)?$", re.IGNORECASE)

# Punctuation that ends a phrase; a repeat is not collapsed across it.
_PHRASE_END = ".?!;:"


def light_clean(raw: str, language: str = "en") -> str:
    """`raw` with only safe, deterministic fixes applied.

    In order: collapse whitespace, remove filler sounds (with an adjacent comma), collapse an
    immediately repeated word or two-word phrase, capitalize sentence starts, and add a final
    period to texts of three or more words. Returns "" only when the input is empty or holds
    nothing but filler sounds. language="sv" uses the Swedish fillers, number words and
    repeats instead, and capitalizes å, ä and ö too."""
    text = " ".join(raw.split())
    if not text:
        return ""
    swedish = language == "sv"
    without_fillers = _remove_swedish_fillers(text) if swedish else _remove_fillers(text)
    if not _WORD_CHAR_RE.search(without_fillers):
        # Only fillers (and punctuation) were spoken: nothing to type. Input without any word
        # characters at all is returned untouched instead.
        return "" if _WORD_CHAR_RE.search(text) else text
    if swedish:
        text = _collapse_repeats(without_fillers, _SV_KEEP_REPEATED, _SV_NUMBER_WORDS)
        return _fix_capitalization_and_end(text, _SV_SENTENCE_START_RE)
    text = _collapse_repeats(without_fillers)
    return _fix_capitalization_and_end(text)


def _filler_replacement(match: re.Match[str]) -> str:
    """Between two commas ("Tuesday, um, because") one comma stays, because the sentence
    usually needs it. A single adjacent comma goes with the filler."""
    if match.group("pre") and match.group("post"):
        return ", "
    return " "


def _remove_fillers(text: str) -> str:
    text = _FILLER_RE.sub(_filler_replacement, text)
    text = " ".join(text.split())
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    text = _REPEATED_COMMA_RE.sub(",", text)
    text = _LEADING_PUNCT_RE.sub("", text)
    return text.strip()


def _remove_swedish_fillers(text: str) -> str:
    text = _SV_FILLER_RE.sub(_filler_replacement, text)
    text = _SV_FILLER_BETWEEN_COMMAS_RE.sub(",", text)
    text = _SV_FILLER_OPENING_RE.sub(lambda m: m.group(1), text)
    return _remove_fillers_tidy(text)


def _remove_fillers_tidy(text: str) -> str:
    text = " ".join(text.split())
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    text = _REPEATED_COMMA_RE.sub(",", text)
    text = _LEADING_PUNCT_RE.sub("", text)
    return text.strip()


def _is_number(word: str, numbers: frozenset[str] = NUMBER_WORDS) -> bool:
    return bool(_DIGITS_RE.match(word)) or word in numbers


def _key(token: str) -> str:
    """Comparison key for repeat detection: lowercase, outer punctuation removed."""
    return token.strip("\"'()[],.;:?!").lower()


def _ends_phrase(token: str) -> bool:
    return token.rstrip("\"')]")[-1:] in _PHRASE_END


def _can_collapse(first: list[str], second: list[str], keep: frozenset[str] = _KEEP_REPEATED,
                  numbers: frozenset[str] = NUMBER_WORDS) -> bool:
    """Is `second` an accidental repeat of `first`?"""
    keys = [_key(t) for t in first]
    if not all(keys) or keys != [_key(t) for t in second]:
        return False
    if any(_ends_phrase(t) for t in first):
        return False
    if any(_is_number(k, numbers) for k in keys):
        return False
    return not (len(keys) == 1 and keys[0] in keep)


def _collapse_repeats(text: str, keep: frozenset[str] = _KEEP_REPEATED, numbers: frozenset[str] = NUMBER_WORDS) -> str:
    """Collapse "the the" and "we should we should" to one copy. The first copy keeps its
    casing and takes the trailing punctuation of the second, so "the, the main" becomes
    "the main"."""
    tokens = text.split(" ")
    changed = True
    while changed:
        changed = False
        out: list[str] = []
        i = 0
        while i < len(tokens):
            collapsed = False
            for size in (2, 1):
                first = tokens[i : i + size]
                second = tokens[i + size : i + 2 * size]
                if len(second) == size and _can_collapse(first, second, keep, numbers):
                    out.extend([*first[:-1], _with_trailing_punct(first[-1], second[-1])])
                    i += 2 * size
                    collapsed = changed = True
                    break
            if not collapsed:
                out.append(tokens[i])
                i += 1
        tokens = out
    return " ".join(tokens)


def _with_trailing_punct(word: str, source: str) -> str:
    core = word.rstrip(",.;:?!")
    return core + source[len(source.rstrip(",.;:?!")) :]


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance between two short strings."""
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        current = [i]
        for j, char_b in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char_a != char_b)))
        previous = current
    return previous[-1]


# -- spoken lists ---------------------------------------------------------------------------

_LIST_NUMBERS = {w: i + 1 for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split())}
_LIST_ORDINALS = {w: i + 1 for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth".split())}
_NUMBER = r"\d{1,2}|" + "|".join(_LIST_NUMBERS)
# A spoken list marker, then the punctuation that must follow it ("Number 2, ", "First: ",
# "1. "). Without that punctuation "number one priority" or "first in the race" is not a marker.
_LIST_ITEM_RE = re.compile(
    r"\b(?:(?P<named>number|point)\s+(?P<n>" + _NUMBER + r")"
    r"|(?P<ord>" + "|".join(_LIST_ORDINALS) + r")(?:ly)?"
    r"|(?P<bullet>bullet)(?:\s+point)?"
    r"|(?P<bare>" + _NUMBER + r"))"
    r"(?:\s*[,:;]|\.|\s+-)\s+",
    re.IGNORECASE,
)
# What may stand between one item and the next marker: a sentence end, or a comma, "and" or
# "then" ("the email sequence, and third, the pricing table").
_ITEM_JOIN_RE = re.compile(r"(?:[,;]?\s*\b(?:and\s+then|and|then)|[,;])\s*$", re.IGNORECASE)
_ITEM_END_RE = re.compile(r"[.!?](?=\s|$)")
# A list already laid out: a list marker at the start of a line after the first.
_LAID_OUT_RE = re.compile(r"\n[ \t]*(?:\d+[.)]|[-*•])[ \t]")


def _marker(match: re.Match[str]) -> tuple[str, int | None]:
    """The marker's kind and its number (None for a bullet)."""
    if match.group("named"):
        kind, word = match.group("named").lower(), match.group("n").lower()
    elif match.group("ord"):
        return "ordinal", _LIST_ORDINALS[match.group("ord").lower()]
    elif match.group("bullet"):
        return "bullet", None
    else:
        kind, word = "bare", match.group("bare").lower()
    return kind, int(word) if word.isdigit() else _LIST_NUMBERS[word]


def _context(text: str, start: int) -> tuple[str, int]:
    """Where a marker at `start` stands: "start" (the text's start or after a sentence end),
    "join" (after a comma, "and" or "then"), or "inside"; and where the text before it ends."""
    before = text[:start].rstrip()
    if not before or before[-1] in ".!?:":
        return "start", len(before)
    join = _ITEM_JOIN_RE.search(before)
    if join:
        return "join", join.start()
    return "inside", len(before)


def _list_runs(text: str) -> list[list[tuple[re.Match[str], int]]]:
    """Runs of at least two markers of one kind counting up from one (bullets need no count),
    each with where the text before it ends. A bare number ("One, ", "2. ") counts only at a
    sentence start; the others may also follow a comma, "and" or "then"."""
    runs, current, kind, last = [], [], None, None
    for match in _LIST_ITEM_RE.finditer(text):
        where, cut = _context(text, match.start())
        k, n = _marker(match)
        allowed = where == "start" or (where == "join" and k != "bare")
        follows = current and k == kind and (n is None or n == last + 1) and allowed
        if follows and text[current[-1][0].end() : cut].strip(" ,;"):
            current.append((match, cut))
            last = n
            continue
        if len(current) >= 2:
            runs.append(current)
        current, kind, last = ([(match, cut)], k, n) if allowed and n in (None, 1) else ([], None, None)
    if len(current) >= 2:
        runs.append(current)
    return runs


def _item(text: str) -> str:
    text = text.strip().rstrip(",;").strip()
    if not _TERMINAL_RE.search(text):
        text += "."
    return text[0].upper() + text[1:]


def format_lists(text: str) -> str:
    """Turn a spoken list into lines: "We need three things. Number one, the slides. Number
    two, the budget." becomes "We need three things:\\n1. The slides.\\n2. The budget." Only
    a run of at least two markers counting up from one ("number one", "first", "point one",
    "one", "1.") or of "bullet" markers, each followed by punctuation, is a list; ordered runs
    get "1. " lines and bullets "- " lines. The spoken markers are dropped and every other word
    stays; the text before the list stays above it, and the text after the last item's
    sentence stays below it. A text that is already laid out as a list, or has no such run,
    is returned unchanged."""
    if _LAID_OUT_RE.search(text):
        return text
    runs = _list_runs(text)
    if not runs:
        return text
    out, position = [], 0
    for run in runs:
        last_start = run[-1][0].end()
        end = _ITEM_END_RE.search(text, last_start)
        if run[0][1] < position or not text[last_start : end.end() if end else len(text)].strip(" ,;.!?"):
            continue  # starts inside the list before it, or its last item is empty
        lead = text[position : run[0][1]].strip().rstrip(",;").strip()
        if lead:
            out.append(lead[:-1] + ":" if lead.endswith(".") else lead if lead[-1] in "!?:" else lead + ":")
        ends = [cut for _, cut in run[1:]]
        ends.append(end.end() if end else len(text))
        bullet = run[0][0].group("bullet") is not None
        for number, ((match, _), stop) in enumerate(zip(run, ends, strict=True), start=1):
            out.append(f"{'-' if bullet else f'{number}.'} {_item(text[match.end() : stop])}")
        position = ends[-1]
    rest = text[position:].strip()
    if rest:
        out.append(rest)
    return "\n".join(out)


def _fix_capitalization_and_end(text: str, sentence_start: re.Pattern[str] = _SENTENCE_START_RE) -> str:
    """Capitalize the first letter and letters after ". ? !"; end with a period."""
    for index, char in enumerate(text):
        if char.isalpha():
            text = text[:index] + char.upper() + text[index + 1 :]
            break
    text = sentence_start.sub(lambda m: m.group(1) + m.group(2).upper(), text)
    if len(text.split()) >= 3 and not _TERMINAL_RE.search(text):
        text = text.rstrip(",;: ") + "."
    return text
