"""Languages beside English. English is what Lyssna installs; another language is opt-in
(Setup > Languages, or the offer when Lyssna hears it): adding one writes its code into
`[languages] added` and downloads what it needs once, a speech model, the small helper that
tells the languages apart, and a voice for reading aloud.

With a language added and downloaded, dictation and meeting notes decide per recording (per
piece in a meeting) which language was spoken: English still goes to Parakeet, Swedish to
KB-Whisper (lyssna.dictation.transcribers.whisper). Reading aloud picks the voice by the text's
language (text_language).

Nothing here imports a model runtime; the voice module is imported lazily."""

from __future__ import annotations

import re
from dataclasses import dataclass

ENGLISH, SWEDISH = "en", "sv"


@dataclass(frozen=True)
class Language:
    code: str
    name: str        # in English, for the UI ("Swedish")
    native: str      # in the language itself ("Svenska")
    note: str        # the honest one-liner shown in Setup

    @property
    def download_mb(self) -> int:
        """Everything models(code) downloads, in MB. Worked out on use, so importing this module
        never imports the voice provider (which may itself import this module)."""
        return _download_mb(self.code)


SWEDISH_NOTE = "Swedish dictation is rougher than English. Filler words are removed, but the text is not polished."


def _voice_model(code: str):
    """The read-aloud voice for a language, or None while its provider is not in this build."""
    if code != SWEDISH:
        return None
    try:
        from .providers import supertonic
    except ImportError:
        return None
    try:
        return supertonic.model()
    except Exception:
        return None


def models(code: str) -> list:
    """Every download the language needs (speech model, helper, voice). Each has .present(),
    .download() and .total_bytes, like lyssna.dictation.models.ModelSet."""
    if code != SWEDISH:
        return []
    from .dictation.models import KB_WHISPER_SMALL, WHISPER_TINY

    voice = _voice_model(code)
    return [KB_WHISPER_SMALL, WHISPER_TINY, *([voice] if voice is not None else [])]


def _download_mb(code: str) -> int:
    try:
        return round(sum(int(getattr(m, "total_bytes", 0)) for m in models(code)) / 1_000_000)
    except Exception:
        return 0


OPTIONAL: dict[str, Language] = {
    SWEDISH: Language(SWEDISH, "Swedish", "Svenska", SWEDISH_NOTE),
}


def _codes(cfg: dict, key: str) -> list[str]:
    section = cfg.get("languages") if isinstance(cfg, dict) else None
    values = section.get(key) if isinstance(section, dict) else None
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    for v in values:
        code = str(v).strip().lower()
        if code in OPTIONAL and code not in out:
            out.append(code)
    return out


def added(cfg: dict) -> list[str]:
    """The codes the user added (`[languages] added`), known codes only, in order, no repeats."""
    return _codes(cfg, "added")


def offered(cfg: dict) -> list[str]:
    """The codes Lyssna already offered once (`[languages] offered`)."""
    return _codes(cfg, "offered")


def ready(code: str) -> bool:
    """Every download of the language is in place."""
    ms = models(code)
    return bool(ms) and all(m.present() for m in ms)


def listening_ready(code: str) -> bool:
    """The speech model and the helper are in place (dictation and meetings can use the
    language; the voice is only needed for reading aloud)."""
    from .dictation.models import KB_WHISPER_SMALL, WHISPER_TINY

    return code == SWEDISH and KB_WHISPER_SMALL.present() and WHISPER_TINY.present()


def active(cfg: dict) -> list[str]:
    """The added languages dictation and meetings listen for now: added and downloaded."""
    return [c for c in added(cfg) if listening_ready(c)]


# -- which language a text is in ------------------------------------------------------------
# Very common short words of each language. A word-list rule got 59 of 60 test texts right
# (scripts/swedish/lang_id.py); ties and unknown text go to English.

_SV_WORDS = frozenset("""
och att det som en på är av för med till den har de inte om ett han men var jag sig från vi så kan
man när år under också efter eller nu sin där vid mot ska skulle kommer ut får finns vara hade
alla andra mycket än här då sedan över bara in blir upp även vad få två vill mellan hur dag mer
måste ju något detta hon nya utan sina inga denna dessa vilket redan sen honom henne oss dem du
dig mig min mitt mina din ditt dina vår våra er tack hej ja nej okej idag imorgon igår
""".split())
_EN_WORDS = frozenset("""
the of and to in is it you that he was for on are with as i his they be at one have this from or
had by not but what some we can out other were all there when up use your how said an each she
which do their if will way about many then them would like so these her see him has more could go
come did my no than been who its now people may down only over also after any just me our should
please thanks hi hello yes ok okay today tomorrow yesterday i'm don't it's we're let's
""".split())
_WORD = re.compile(r"[a-zåäöéü']+")
_SV_LETTER = re.compile(r"[åäöÅÄÖ]")


def text_language(text: str, among=(ENGLISH, SWEDISH)) -> str:
    """"sv" or "en" for a text, by counting common words of each language (a word with å, ä or
    ö counts double for Swedish, unless it looks like a name in mostly English text). "en" when
    unsure, or when `among` has fewer than two languages."""
    among = tuple(among or ())
    if len(among) < 2 or SWEDISH not in among:
        return ENGLISH
    words = _WORD.findall(text.lower())
    sv = sum(w in _SV_WORDS for w in words)
    en = sum(w in _EN_WORDS for w in words)
    if _SV_LETTER.search(text):
        for raw in re.findall(r"\w+", text):
            if _SV_LETTER.search(raw) and not (raw[0].isupper() and en > sv):
                sv += 2
    return SWEDISH if sv > en else ENGLISH


# -- noticing Swedish while only English is installed ----------------------------------------
# Parakeet v2 writes Swedish speech as English-looking words, many of them not English words at
# all. The share of words outside the bundled list of common English words is free to compute
# from the text it wrote: on the test clips every English clip stayed at or below 0.24 and most
# Swedish ones were above it. The cut leaves room for names and jargon in English dictations.

LIKELY_SWEDISH_SHARE = 0.3
LIKELY_MIN_WORDS = 6
_EN_TOKEN = re.compile(r"[a-zA-Z]+(?:'[a-zA-Z]+)?")


def unknown_share(text: str, known: frozenset[str] | set[str] = frozenset()) -> tuple[float, int]:
    """(share of words not in the common English words nor `known`, number of words)."""
    from .dictation.vocabulary import common_words

    vocab = common_words()
    words = [w.lower() for w in _EN_TOKEN.findall(text)]
    if not words:
        return 0.0, 0
    unknown = sum(w not in vocab and w.split("'")[0] not in vocab and w not in known for w in words)
    return unknown / len(words), len(words)


def sounds_swedish(english_text: str, known: frozenset[str] | set[str] = frozenset()) -> bool:
    """True when an English model's transcript was probably Swedish speech."""
    share, n = unknown_share(english_text, known)
    return n >= LIKELY_MIN_WORDS and share > LIKELY_SWEDISH_SHARE
