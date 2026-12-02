"""Part 1 scoring: word error rate per set (case and punctuation removed), speed, size on disk,
wrong-language outputs, and side-by-side Swedish examples. Reads results/asr_*.json, writes
results/asr_summary.json.

Wrong language: for a Swedish clip, the output is labelled with lingua (sv/en only); English
output counts as wrong. Same the other way for English clips. For a mixed clip, each half is
checked separately: if fewer than 30% of that half's reference words appear in the output, the
half was dropped or translated, which counts as wrong.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/score_asr.py"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import jiwer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DOWNLOADS, RESULTS, dir_size, load, load_clips, normalize, save
from lang_id import lingua_detector, lingua_label

MODELS = [
    ("parakeet-v2", "Parakeet v2", DOWNLOADS / "parakeet-tdt-0.6b-v2"),
    ("parakeet-v3", "Parakeet v3", DOWNLOADS / "parakeet-tdt-0.6b-v3"),
    ("kb-whisper-small-auto", "KB-Whisper small, auto", DOWNLOADS / "kb-whisper-small" / "ggml-model-q5_0.bin"),
    ("kb-whisper-small-sv", "KB-Whisper small, sv", DOWNLOADS / "kb-whisper-small" / "ggml-model-q5_0.bin"),
    ("kb-whisper-medium-auto", "KB-Whisper medium, auto", DOWNLOADS / "kb-whisper-medium" / "ggml-model-q5_0.bin"),
    ("kb-whisper-medium-sv", "KB-Whisper medium, sv", DOWNLOADS / "kb-whisper-medium" / "ggml-model-q5_0.bin"),
    ("kb-whisper-small-en", "KB-Whisper small, en (extra)", DOWNLOADS / "kb-whisper-small" / "ggml-model-q5_0.bin"),
    ("kb-whisper-medium-en", "KB-Whisper medium, en (extra)", DOWNLOADS / "kb-whisper-medium" / "ggml-model-q5_0.bin"),
]
NUMBER_WORDS = re.compile(r"\d|\b(en|ett|två|tre|fyra|fem|sex|sju|åtta|nio|tio|elva|tolv|tjugo|trettio|fyrtio|femtio|"
                          r"hundra|tusen|miljon\w*|procent)\b", re.I)


def recall(ref: str, hyp: str) -> float:
    r = normalize(ref).split()
    h = set(normalize(hyp).split())
    return sum(w in h for w in r) / max(1, len(r))


def wer(pairs: list[tuple[str, str]]) -> float:
    refs = [normalize(r) for r, _ in pairs]
    hyps = [normalize(h) or "<empty>" for _, h in pairs]
    return jiwer.wer(refs, hyps)


def features(ref: str) -> set[str]:
    f = set()
    words = ref.split()
    if re.search(r"[åäöÅÄÖ]", ref):
        f.add("åäö")
    if NUMBER_WORDS.search(ref):
        f.add("number")
    if any(w[:1].isupper() for w in words[1:]):
        f.add("name")
    if any(len(re.sub(r"\W", "", w)) >= 13 for w in words):
        f.add("compound")
    return f


def main() -> None:
    clips = load_clips()
    by_id = {c["id"]: c for c in clips}
    det = lingua_detector()
    summary = {}
    hyps: dict[str, dict[str, str]] = {}
    for key, label, path in MODELS:
        f = RESULTS / f"asr_{key}.json"
        if not f.is_file():
            continue
        data = load(f.name)
        res = {r["id"]: r for r in data["results"]}
        hyps[key] = {i: r["hyp"] for i, r in res.items()}
        row = {"label": label, "bytes": dir_size(path)}
        for s in ("sv", "en", "mixed"):
            part = [c for c in clips if c["set"] == s]
            row[f"wer_{s}"] = round(100 * wer([(c["ref"], res[c["id"]]["hyp"]) for c in part]), 1)
        audio = sum(c["seconds"] for c in clips)
        compute = sum(r["compute_s"] for r in res.values())
        row["speed_x"] = round(audio / compute, 1)
        wrong = {"sv": [], "en": [], "mixed": []}
        for c in clips:
            hyp = res[c["id"]]["hyp"]
            if c["set"] in ("sv", "en"):
                if not hyp.strip() or lingua_label(det, hyp) != c["set"]:
                    wrong[c["set"]].append(c["id"])
            else:
                if recall(c["ref_sv"], hyp) < 0.3 or recall(c["ref_en"], hyp) < 0.3:
                    wrong["mixed"].append(c["id"])
        row["wrong_lang"] = {k: len(v) for k, v in wrong.items()}
        row["wrong_ids"] = wrong
        if "lang" in next(iter(res.values())):
            detected = {}
            for c in clips:
                if c["set"] != "mixed":
                    detected.setdefault(c["set"], {}).setdefault(res[c["id"]]["lang"], 0)
                    detected[c["set"]][res[c["id"]]["lang"]] += 1
            row["whisper_detected"] = detected
        summary[key] = row
        print(key, {k: v for k, v in row.items() if k != "wrong_ids"})

    # Examples: Swedish clips with å ä ö, numbers, names or long compounds, where models disagree.
    shown = ["parakeet-v3", "kb-whisper-small-sv", "kb-whisper-medium-sv", "parakeet-v2"]
    cands = []
    for c in clips:
        if c["set"] != "sv":
            continue
        feats = features(c["ref"])
        errs = {k: jiwer.wer(normalize(c["ref"]), normalize(hyps[k][c["id"]]) or "<empty>") for k in shown if k in hyps}
        score = len(feats) + (errs.get("parakeet-v3", 0) > 0) + (errs.get("kb-whisper-medium-sv", 1) < errs.get("parakeet-v3", 0))
        if c["seconds"] <= 14:
            score += 0.5
        cands.append((score, c["id"], sorted(feats), errs))
    cands.sort(key=lambda x: -x[0])
    examples = []
    for _score, cid, feats, errs in cands[:10]:
        examples.append({"id": cid, "ref": by_id[cid]["ref"], "features": feats,
                         "hyps": {k: hyps[k][cid] for k in shown if k in hyps},
                         "wer": {k: round(100 * v, 1) for k, v in errs.items()}})
    save("asr_summary.json", {"models": summary, "examples": examples,
                              "audio_seconds": {s: round(sum(c["seconds"] for c in clips if c["set"] == s), 1)
                                                for s in ("sv", "en", "mixed")}})


if __name__ == "__main__":
    main()
