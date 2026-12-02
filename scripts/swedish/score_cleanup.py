"""Scores for REPORT-cleanup.md Question A, from results/cleanup2_<model>_<prompt>.json and the
labels I gave by reading (results/cleanup2_labels.json).

    python3 -I scripts/swedish/score_cleanup.py show <model> <prompt> [all]   # items to read
    python3 -I scripts/swedish/score_cleanup.py label <model> <prompt> id=label[:note] ...
    python3 -I scripts/swedish/score_cleanup.py table                         # summary JSON

Automatic labels, applied first:
- exact: the model's output equals the ideal text (whitespace aside);
- near: equal to the ideal after lower-casing and removing punctuation;
- unchanged: equal to the input after the same normalisation (for a clean input this is right);
- no_output: nothing usable (cut off by the output cap, or empty).
Everything else gets a label by reading: improved, partly (improved, something still missing,
nothing wrong), damaged, wrong_language, answered. Reading wins over an automatic label.

Also counted per output: letters å ä ö lost or invented (a word that differs from every input
word only in those letters), and digits changed (the digit groups differ from the ideal's, or
from the input's when there is no ideal), and whether the guard rejected it."""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import RESULTS, load, normalize, save  # noqa: E402

GOOD = {"exact", "near", "improved"}
LABELS_FILE = "cleanup2_labels.json"
_DIGITS = re.compile(r"\d+(?:[ .,:]\d+)*")


def _deaccent(word: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", word) if unicodedata.category(ch) != "Mn")


def aao_changed(inp: str, out: str) -> bool:
    """An output word that is in no input word but matches one when å ä ö are read as a a o:
    such a letter was lost or invented."""
    ins = set(normalize(inp).split())
    plain = {_deaccent(w) for w in ins}
    return any(w not in ins and _deaccent(w) in plain for w in normalize(out).split())


_LIST_MARKER = re.compile(r"(?m)^[ \t]*\d+[.)][ \t]")


def digits(text: str) -> Counter:
    """Digit groups of a text, list numbering ("1. ") left out."""
    text = _LIST_MARKER.sub("", text)
    return Counter(re.sub(r"\D", "", m) for m in _DIGITS.findall(text))


def auto_label(item: dict) -> str | None:
    out = item.get("output")
    if not out:
        return "no_output" if normalize(item["text"]) else "unchanged"
    if item["ideal"] is not None:
        if " ".join(out.split()) == " ".join(item["ideal"].split()):
            return "exact"
        if normalize(out) == normalize(item["ideal"]):
            return "near"
    if normalize(out) == normalize(item["text"]):
        return "unchanged"
    return None


def labels() -> dict:
    path = RESULTS / LABELS_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def labelled(model: str, prompt: str) -> list[dict]:
    res = load(f"cleanup2_{model}_{prompt}.json")
    manual = labels().get(f"{model}/{prompt}", {})
    out = []
    for item in res["items"]:
        auto = auto_label(item)
        lab = manual.get(item["id"], {}).get("label") or auto
        out.append({**item, "auto": auto, "label": lab, "note": manual.get(item["id"], {}).get("note", ""),
                    "aao": bool(item.get("output")) and aao_changed(item["text"], item["output"]),
                    "digits_changed": bool(item.get("output")) and digits(item["output"]) != digits(
                        item["ideal"] if item["ideal"] is not None else item["text"]),
                    "guard_rejected": item["source"].startswith("rules:") and item["source"] != "rules:no_output"})
    return out


def show(model: str, prompt: str, everything: bool) -> None:
    for it in labelled(model, prompt):
        if it["label"] and not everything:
            continue
        print(f"--- {it['id']} [{it['kind']}] label={it['label']} auto={it['auto']} guard={it['source']}"
              f"{' AAO' if it['aao'] else ''}{' DIGITS' if it['digits_changed'] else ''}")
        print(f"IN : {it['text']}")
        if it["ideal"] is not None:
            print(f"IDE: {it['ideal']!r}")
        print(f"OUT: {it['output']!r}")


def summary(model: str, prompt: str) -> dict:
    items = labelled(model, prompt)
    res = load(f"cleanup2_{model}_{prompt}.json")
    rows = {}
    for group, pick in (("sv", lambda i: i["lang"] == "sv" and i["kind"] != "parakeet-v3"),
                        ("en", lambda i: i["lang"] == "en"),
                        ("asr", lambda i: i["kind"] == "parakeet-v3")):
        sel = [i for i in items if pick(i)]
        c = Counter(i["label"] for i in sel)
        clean = [i for i in sel if i["kind"] == "clean"]
        messy = [i for i in sel if i["kind"] != "clean"]
        bad = [i for i in sel if i["label"] in ("damaged", "wrong_language", "answered")]
        rows[group] = {
            "n": len(sel),
            "exact_or_near": c["exact"] + c["near"],
            # Good: exact, near or improved, or a clean input left as it was. For the real
            # Parakeet texts (no ideal) an unchanged output is safe but not counted as good.
            "good": sum(i["label"] in GOOD or (i["kind"] == "clean" and i["label"] == "unchanged") for i in sel),
            "unchanged": c["unchanged"],
            "unchanged_messy": sum(i["label"] == "unchanged" for i in messy),
            "clean_kept": sum(i["label"] in ("unchanged", "exact", "near") for i in clean),
            "improved": c["improved"] + c["exact"] + c["near"] - len([i for i in clean if i["label"] in ("exact", "near")]),
            "partly": c["partly"],
            "damaged": c["damaged"],
            "wrong_language": c["wrong_language"],
            "answered": c["answered"],
            "no_output": c["no_output"],
            "aao_changed": sum(i["aao"] for i in sel),
            "digits_changed": sum(i["digits_changed"] for i in sel),
            "guard_rejected": sum(i["guard_rejected"] for i in sel),
            "guard_rejected_good": sum(i["guard_rejected"] and i["label"] in GOOD | {"unchanged", "partly"} for i in sel),
            "bad_missed_by_guard": sum(not i["guard_rejected"] for i in bad),
            "bad_total": len(bad),
            "unlabelled": sum(i["label"] is None for i in sel),
        }
    return {"model": model, "prompt": prompt, "timing_s": res["timing_s"], "size": res["size"],
            "load_s": res["load_s"], "rows": rows}


def add_labels(model: str, prompt: str, pairs: list[str]) -> None:
    data = labels()
    run = data.setdefault(f"{model}/{prompt}", {})
    allowed = {"improved", "partly", "damaged", "wrong_language", "answered", "unchanged", "no_output", "exact", "near"}
    for pair in pairs:
        iid, rest = pair.split("=", 1)
        label, _, note = rest.partition(":")
        assert label in allowed, label
        run[iid] = {"label": label, "note": note}
    save(LABELS_FILE, data)


def main() -> None:
    if sys.argv[1] == "label":
        add_labels(sys.argv[2], sys.argv[3], sys.argv[4:])
        return
    if sys.argv[1] == "show":
        show(sys.argv[2], sys.argv[3], len(sys.argv) > 4)
        return
    out = []
    for path in sorted(RESULTS.glob("cleanup2_*_*.json")):
        name = path.stem.removeprefix("cleanup2_")
        if name in ("labels", "memory", "summary"):
            continue
        model, prompt = name.rsplit("_", 1)
        out.append(summary(model, prompt))
    save("cleanup2_summary.json", out)
    for s in out:
        r = s["rows"]
        parts = [f"{g} good {r[g]['good']:2d} bad {r[g]['bad_total']:2d}" for g in ("sv", "en", "asr")]
        unl = sum(r[g]["unlabelled"] for g in r)
        print(f"{s['model']:14s} {s['prompt']:8s} " + " | ".join(parts) + f" | unlabelled {unl}")


if __name__ == "__main__":
    main()
