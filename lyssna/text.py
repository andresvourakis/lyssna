"""Turn whatever the user copied (markdown, code, LinkedIn posts, terminal output)
into clean, speakable chunks."""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_CHUNK_CHARS = 320   # one sentence per chunk; very long sentences are split at commas
MIN_CHUNK_CHARS = 30    # sentences shorter than this are merged with the next one
MAX_TITLE_CHARS = 80    # a standalone line this short with no closing punctuation is read as a title
MIN_WRAP_WIDTH = 60     # blocks narrower than this are never treated as hard-wrapped prose

PAUSE_TITLE = 0.6       # seconds of silence after a title, at 1.0x
PAUSE_PARAGRAPH = 0.45  # after the last chunk of a paragraph
PAUSE_LINE = 0.3        # after a list item or another standalone line

_CODE_NOTE = "(code block omitted)"
_CODE_FENCE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_URL = re.compile(r"https?://\S+|www\.\S+")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]*(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_EMPHASIS = re.compile(r"(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1")
_BULLET = re.compile(r"^\s*(?:[-*+•–—·‣◦▪]|\d+[.)])\s+", re.MULTILINE)
_BLOCKQUOTE = re.compile(r"^\s*>\s?", re.MULTILINE)
_TABLE_RULE = re.compile(r"^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$", re.MULTILINE)
_TABLE_ROW = re.compile(r"^[ \t]*\|(.+)\|[ \t]*$", re.MULTILINE)
_HTML_TAG = re.compile(r"<[^>\n]{1,80}>")
_HASHTAG = re.compile(r"(?<!\w)#(\w+)")
_BOX_DRAWING = re.compile(r"[─-╿▀-▟]+")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_MULTI_SPACE = re.compile(r"[ \t]+")
_INLINE_SEPARATOR = re.compile(r"(?<=\S) [·•|] (?=\S)")
_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")
_LINE_SEPARATORS = str.maketrans({"\u2028": "\n", "\u0085": "\n", "\u2029": "\n\n", "\x0b": "\n", "\x0c": "\n"})
_GLUED_BULLET = re.compile(r"(?<=\S)(?=[•‣◦▪] )")  # "order.• Next": a list item that lost its line break
_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")
_CLOSERS = "\"'”’»)]}"
_CLOSING_PUNCTUATION = ".!?:;,…"
_ABBREVIATIONS = {
    "dr", "mr", "mrs", "ms", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e", "inc", "ltd", "co", "fig", "no", "approx",
    "dept", "est", "al",
}


@dataclass
class _Unit:
    """One stretch of text that starts and ends at a hard boundary: a title, a list item or a standalone line."""
    text: str
    kind: str  # title | item | line


def _heading_to_sentence(m: re.Match) -> str:
    title = m.group(1).strip()
    return title if title[-1:] in ".!?:" else title + "."


def _table_row(m: re.Match) -> str:
    cells = [c.strip() for c in m.group(1).split("|")]
    cells = [c for c in cells if c]
    return ", ".join(cells) + "." if cells else ""


def _line_kind(line: str) -> str:
    if line.strip() == _CODE_NOTE:
        return "code"
    if _HEADING.match(line):
        return "heading"
    if _TABLE_ROW.match(line):
        return "table"
    if _BULLET.match(line):
        return "item"
    return "text"


def _continues(kind: str, prev: str, line: str, line_kind: str, width: int) -> bool:
    """Whether `line` carries on the unit that `prev` belongs to, rather than starting a new one."""
    if kind not in ("item", "text") or line_kind != "text":
        return False
    if kind == "item" and line[:1].isspace():
        return True  # an indented continuation of a list item
    # Hard-wrapped: the next line's first word would not have fitted on this one.
    return width >= MIN_WRAP_WIDTH and len(prev.rstrip()) + 1 + len(line.split()[0]) > width


def _is_closed(text: str) -> bool:
    core = text.rstrip(_CLOSERS)
    return not core or core[-1] in _CLOSING_PUNCTUATION


def _clean_unit(kind: str, raw: str) -> str:
    text = _MD_IMAGE.sub("", raw)
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub("", text)
    text = _HTML_TAG.sub("", text)
    if kind == "heading":
        text = _HEADING.sub(_heading_to_sentence, text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _EMPHASIS.sub(r"\2", text)
    if kind == "item":
        text = _BULLET.sub("", text, count=1)
    if kind == "table":
        text = _TABLE_ROW.sub(_table_row, text)
    text = _HASHTAG.sub(r"\1", text)
    text = _BOX_DRAWING.sub(" ", text)
    text = _MULTI_SPACE.sub(" ", text).strip()
    if kind != "table":
        text = _INLINE_SEPARATOR.sub(", ", text)
    return text


def _blocks(text: str) -> list[list[_Unit]]:
    """Paragraphs (split at blank lines), each a list of units split at hard line breaks."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u200b", " ")  # a zero-width space marks a word boundary; the other marks sit inside words
    text = _ZERO_WIDTH.sub("", text).translate(_LINE_SEPARATORS)
    text = _GLUED_BULLET.sub("\n", text)
    text = _ANSI.sub("", text)
    text = _CODE_FENCE.sub(f"\n{_CODE_NOTE}\n", text)
    text = _TABLE_RULE.sub("", text)
    paragraphs: list[list[_Unit]] = []
    for paragraph in re.split(r"\n\s*\n", text):
        lines = [_BLOCKQUOTE.sub("", line, count=1) for line in paragraph.split("\n") if line.strip()]
        lines = [line for line in lines if line.strip()]
        if not lines:
            continue
        width = max(len(line.rstrip()) for line in lines)
        raw_units: list[tuple[str, list[str]]] = []
        for line in lines:
            line_kind = _line_kind(line)
            if raw_units and _continues(raw_units[-1][0], raw_units[-1][1][-1], line, line_kind, width):
                raw_units[-1][1].append(line)
            else:
                raw_units.append((line_kind, [line]))
        units: list[_Unit] = []
        for kind, unit_lines in raw_units:
            unit = _clean_unit(kind, " ".join(line.strip() for line in unit_lines))
            if not unit:
                continue
            if kind == "heading":
                units.append(_Unit(unit, "title"))
            elif kind in ("code", "table"):
                units.append(_Unit(unit, "line"))
            elif _is_closed(unit):
                units.append(_Unit(unit, kind if kind == "item" else "line"))
            else:
                title = kind == "text" and len(unit) <= MAX_TITLE_CHARS
                units.append(_Unit(unit + ".", "title?" if title else ("item" if kind == "item" else "line")))
        if units:
            paragraphs.append(units)
    # A short unpunctuated line is a title when it opens its paragraph or follows another title
    # (a title with a date line under it), unless it is the very last thing in the text ("Thanks").
    for i, units in enumerate(paragraphs):
        for j, unit in enumerate(units):
            if unit.kind == "title?":
                last = i == len(paragraphs) - 1 and j == len(units) - 1
                opens = j == 0 or units[j - 1].kind == "title"
                unit.kind = "title" if opens and not last else "line"
    return paragraphs


def clean(text: str) -> str:
    """Strip markup that sounds terrible when read aloud. Hard-broken lines (titles, list items,
    standalone lines) stay on lines of their own; paragraphs are separated by a blank line."""
    return "\n\n".join("\n".join(unit.text for unit in units) for units in _blocks(text))


def _split_sentences(paragraph: str) -> list[str]:
    parts = [p.strip() for p in _SENTENCE_END.split(paragraph) if p and p.strip()]
    merged: list[str] = []
    for part in parts:
        if merged and merged[-1].rstrip(".").rsplit(" ", 1)[-1].lower() in _ABBREVIATIONS:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


def _split_long(sentence: str, limit: int) -> list[str]:
    """Last resort for a single sentence longer than the limit: cut at commas or spaces."""
    out: list[str] = []
    while len(sentence) > limit:
        cut = max(sentence.rfind(", ", 0, limit), sentence.rfind(" ", 0, limit))
        if cut <= 0:
            cut = limit
        out.append(sentence[:cut].strip())
        sentence = sentence[cut:].strip()
    if sentence:
        out.append(sentence)
    return out


def _groups(units: list[_Unit]) -> list[list[_Unit]]:
    """Runs of units whose sentences may merge: a title alone, consecutive list items, consecutive lines."""
    groups: list[list[_Unit]] = []
    for unit in units:
        if groups and unit.kind != "title" and groups[-1][-1].kind == unit.kind:
            groups[-1].append(unit)
        else:
            groups.append([unit])
    return groups


def _assemble(paragraphs: list[list[_Unit]], limit: int, min_chars: int) -> tuple[list[str], list[float]]:
    chunks: list[str] = []
    pauses: list[float] = []
    for units in paragraphs:
        first_in_paragraph = len(chunks)
        for group in _groups(units):
            first_in_group = len(chunks)
            pending, pending_pause = "", 0.0
            for unit in group:
                pieces = [piece for sentence in _split_sentences(unit.text) for piece in _split_long(sentence, limit)]
                end_pause = PAUSE_TITLE if unit.kind == "title" else PAUSE_LINE
                for k, piece in enumerate(pieces):
                    pending = f"{pending} {piece}".strip()
                    pending_pause = end_pause if k == len(pieces) - 1 else 0.0
                    if len(pending) >= min_chars:
                        chunks.append(pending)
                        pauses.append(pending_pause)
                        pending = ""
            if pending:
                if len(chunks) > first_in_group and len(chunks[-1]) + 1 + len(pending) <= limit:
                    chunks[-1] = f"{chunks[-1]} {pending}"  # trailing fragment joins its group's last sentence
                    pauses[-1] = pending_pause
                else:
                    chunks.append(pending)
                    pauses.append(pending_pause)
        if len(chunks) > first_in_paragraph:
            pauses[-1] = max(pauses[-1], PAUSE_PARAGRAPH)
    if pauses:
        pauses[-1] = 0.0
    return chunks, pauses


def chunk(text: str, limit: int = MAX_CHUNK_CHARS, min_chars: int = MIN_CHUNK_CHARS) -> list[str]:
    """Split clean text into one sentence per chunk.

    Tiny sentences ("Really?", "Yes.") are merged with the following one so a chunk is
    worth a request; a sentence longer than `limit` is cut at commas. A line break is a
    hard sentence boundary, and merges never cross a paragraph boundary, so paragraph
    pauses stay where the author put them.
    """
    paragraphs = [[_Unit(line.strip(), "line") for line in p.split("\n") if line.strip()] for p in text.split("\n\n")]
    return _assemble([p for p in paragraphs if p], limit, min_chars)[0]


def plan(text: str) -> tuple[list[str], list[float]]:
    """The chunks to read for `text`, and the seconds of silence to leave after each one at 1.0x."""
    return _assemble(_blocks(text), MAX_CHUNK_CHARS, MIN_CHUNK_CHARS)


def prepare(text: str) -> list[str]:
    return plan(text)[0]


def preview(text: str, width: int = 48) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"
