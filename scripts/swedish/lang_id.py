"""Part 4: is a text Swedish or English? Two cheap ways on texts.LANG_TEXTS:
(1) a heuristic: å ä ö count strongly for Swedish, then very common function words of each
    language are counted; ties go to English (the app's default today);
(2) lingua-language-detector restricted to Swedish and English.

Also importable: `heuristic(text)` is reused to label ASR output in score_asr.py.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/lang_id.py"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

SV_WORDS = set("""
och att det som en på är av för med till den har de inte om ett han men var jag sig från vi så kan
man när år säga under också efter eller nu sin där vid mot ska skulle kommer ut får finns vara hade
alla andra mycket än här då sedan över bara in blir upp även vad få två vill mellan hur dag mer
måste ju något detta hon nya utan sina inga denna dessa vilket redan sen honom henne oss dem kan du
dig mig min mitt mina din ditt dina vår våra er eran tack hej ja nej okej idag imorgon igår också
""".split())
EN_WORDS = set("""
the of and to in is it you that he was for on are with as i his they be at one have this from or
had by not but what some we can out other were all there when up use your how said an each she
which do their if will way about many then them would like so these her see him has more could go
come did my no than been who its now people may down only over also after any just me our should
please thanks hi hello yes ok okay today tomorrow yesterday i'm don't it's we're let's
""".split())
_WORD = re.compile(r"[a-zåäöéü']+")


def heuristic(text: str) -> str:
    t = text.lower()
    words = _WORD.findall(t)
    sv = sum(w in SV_WORDS for w in words)
    en = sum(w in EN_WORDS for w in words)
    if re.search(r"[åäö]", t):
        # å ä ö in a word that is not a capitalised name counts as Swedish text
        for raw in re.findall(r"\w+", text):
            if re.search(r"[åäöÅÄÖ]", raw) and not (raw[0].isupper() and en > sv):
                sv += 2
    if sv > en:
        return "sv"
    return "en"


def lingua_detector():
    from lingua import Language, LanguageDetectorBuilder

    return LanguageDetectorBuilder.from_languages(Language.SWEDISH, Language.ENGLISH).build()


def lingua_label(detector, text: str) -> str:
    from lingua import Language

    lang = detector.detect_language_of(text)
    return {Language.SWEDISH: "sv", Language.ENGLISH: "en"}.get(lang, "en")


def main() -> None:
    import lingua
    from common import dir_size, save
    from texts import LANG_TEXTS

    start = time.monotonic()
    det = lingua_detector()
    det.detect_language_of("warm up")
    load_s = time.monotonic() - start
    rows = []
    t_h = t_l = 0.0
    for i, (text, expected) in enumerate(LANG_TEXTS):
        group = "sv" if i < 20 else "en" if i < 40 else "tricky"
        s = time.perf_counter()
        h = heuristic(text)
        t_h += time.perf_counter() - s
        s = time.perf_counter()
        lg = lingua_label(det, text)
        t_l += time.perf_counter() - s
        rows.append({"text": text, "expected": expected, "group": group, "heuristic": h, "lingua": lg})

    def acc(key, group=None):
        part = [r for r in rows if group is None or r["group"] == group]
        ok = sum(r["expected"] in ("any", r[key]) for r in part)
        return ok, len(part)

    pkg = Path(lingua.__file__).parent  # the wheel compiles every language's model into one library
    summary = {
        "heuristic": {g or "all": acc("heuristic", g) for g in (None, "sv", "en", "tricky")},
        "lingua": {g or "all": acc("lingua", g) for g in (None, "sv", "en", "tricky")},
        "lingua_package_bytes": dir_size(pkg),
        "lingua_load_s": round(load_s, 3),
        "ms_per_text": {"heuristic": round(1000 * t_h / len(rows), 3), "lingua": round(1000 * t_l / len(rows), 3)},
    }
    save("lang_id.json", {"summary": summary, "rows": rows})
    print(summary)
    for r in rows:
        if r["expected"] != "any" and (r["heuristic"] != r["expected"] or r["lingua"] != r["expected"]):
            print(" miss:", r)


if __name__ == "__main__":
    main()
