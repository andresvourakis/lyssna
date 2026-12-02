"""Question B of REPORT-cleanup.md, the part that runs in scripts/swedish/.venv (it needs
pywhispercpp and wordfreq), after detect_app.py:

1. Whisper tiny's language detection (whisper.cpp ggml-tiny.bin, MIT, 78 MB) through pywhispercpp
   on the CPU with 4 threads: its probability for Swedish and English and its top language.
2. The share of words in Parakeet v2's output that are not among the 30,000 most common English
   words (wordfreq's list), and a repetition share (bigrams that occur more than once).
3. For every signal: how many of the 40 Swedish clips are flagged and how many of the 40 English
   clips are wrongly flagged, at a natural setting (the detector's top language is Swedish) and
   at the strictest cut that flags no English clip (picked on these same clips, so optimistic),
   and under the rule "offer after 2 flagged in 3 dictations in a row".

Writes results/detect_summary.json. Run from the repo root:
    scripts/swedish/.venv/bin/python -I scripts/swedish/detect_own.py"""

from __future__ import annotations

import itertools
import re
import sys
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import numpy as np  # noqa: E402
from common import DOWNLOADS, load, save  # noqa: E402

WHISPER = DOWNLOADS / "langid-whisper-tiny" / "ggml-tiny.bin"
TOP_N = 30_000
_WORD = re.compile(r"[a-zA-Z]+(?:'[a-zA-Z]+)?")


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return data.astype(np.float32) / 32768.0


def oov_share(text: str, vocab: set[str]) -> float:
    words = [w.lower() for w in _WORD.findall(text)]
    if not words:
        return 0.0
    return round(sum(w not in vocab for w in words) / len(words), 4)


def repeat_share(text: str) -> float:
    words = [w.lower() for w in _WORD.findall(text)]
    bigrams = list(itertools.pairwise(words))
    if not bigrams:
        return 0.0
    return round(1 - len(set(bigrams)) / len(bigrams), 4)


def two_of_three(flags: list[bool]) -> dict:
    windows = [flags[i:i + 3] for i in range(len(flags) - 2)]
    hit = sum(sum(w) >= 2 for w in windows)
    p = sum(flags) / len(flags) if flags else 0.0
    return {"windows": len(windows), "windows_with_2": hit,
            "p_offer_after_3": round(3 * p * p * (1 - p) + p ** 3, 4)}


def evaluate(rows: list[dict], key: str, natural=None) -> dict:
    sv = [r[key] for r in rows if r["set"] == "sv"]
    en = [r[key] for r in rows if r["set"] == "en"]
    res = {"signal": key, "sv_median": float(np.median(sv)), "en_median": float(np.median(en)),
           "en_max": float(max(en))}
    cut = max(en)
    res["strict_cut"] = cut
    res["strict_sv_flagged"] = sum(v > cut for v in sv)
    res["strict_en_flagged"] = 0
    second = sorted(en)[-2]
    res["one_fa_cut"] = second
    res["one_fa_sv_flagged"] = sum(v > second for v in sv)
    for name, test in (("strict", lambda v: v > cut), ("natural", natural)):
        if test is None:
            continue
        fs = [test(r[key]) for r in rows if r["set"] == "sv"]
        fe = [test(r[key]) for r in rows if r["set"] == "en"]
        res[f"{name}_sv"] = sum(fs)
        res[f"{name}_en"] = sum(fe)
        res[f"{name}_rule_sv"] = two_of_three(fs)
        res[f"{name}_rule_en"] = two_of_three(fe)
    return res


def main() -> None:
    from pywhispercpp.model import Model
    from wordfreq import top_n_list

    data = load("detect_app.json")
    rows = data["clips"]
    clips = {c["id"]: c for c in load("clips.json")}
    vocab = set(top_n_list("en", TOP_N))

    model = Model(str(WHISPER), n_threads=4, print_progress=False, print_realtime=False)
    model.auto_detect_language(read_wav(clips[rows[0]["id"]]["path"]))  # warm-up
    for r in rows:
        audio = read_wav(clips[r["id"]]["path"])
        start = time.monotonic()
        (top, _), probs = model.auto_detect_language(audio, n_threads=4)
        r["whisper_s"] = round(time.monotonic() - start, 4)
        r["whisper_sv"] = round(float(probs.get("sv", 0.0)), 4)
        r["whisper_en"] = round(float(probs.get("en", 0.0)), 4)
        r["whisper_top"] = top
        r["oov"] = oov_share(r["v2_text"], vocab)
        r["repeat"] = repeat_share(r["v2_text"])
        # An empty transcript has no tokens: it gives no evidence either way.
        r["neg_mean_logprob"] = -r["mean_logprob"] if r["mean_logprob"] is not None else 0.0
        r["low_share"] = r["low_share"] if r["low_share"] is not None else 0.0
        r["silero_margin"] = r["silero_sv"] - r["silero_en"]
        r["whisper_margin"] = r["whisper_sv"] - r["whisper_en"]
        r["whisper_top_sv"] = 1.0 if top == "sv" else 0.0
        r["silero_top_sv"] = 1.0 if r["silero_top"] == "sv" else 0.0
        r["s1_changed_v"] = r["s1_changed"] if r["s1_changed"] is not None else 0.0
        r["s1_rejected"] = 1.0 if r["s1_guard"] not in ("ok",) else 0.0
        print(f"{r['id']}: whisper {top} sv {r['whisper_sv']:.2f} en {r['whisper_en']:.2f} oov {r['oov']}", flush=True)

    signals = [
        evaluate(rows, "neg_mean_logprob"),
        evaluate(rows, "low_share"),
        evaluate(rows, "oov", natural=lambda v: v > 0.3),
        evaluate(rows, "repeat"),
        evaluate(rows, "s1_changed_v"),
        evaluate(rows, "s1_rejected", natural=lambda v: v > 0.5),
        evaluate(rows, "silero_margin", natural=lambda v: v > 0),
        evaluate(rows, "silero_top_sv", natural=lambda v: v > 0.5),
        evaluate(rows, "whisper_margin", natural=lambda v: v > 0),
        evaluate(rows, "whisper_top_sv", natural=lambda v: v > 0.5),
    ]
    cost = {
        "parakeet_logprobs_s": float(np.median([r["asr_s"] for r in rows])),
        "silero_s": float(np.median([r["silero_s"] for r in rows])),
        "whisper_s": float(np.median([r["whisper_s"] for r in rows])),
        "silero_mb": data["silero_size"] / 1e6,
        "whisper_mb": WHISPER.stat().st_size / 1e6,
        "clip_seconds_median": float(np.median([r["seconds"] for r in rows])),
    }
    save("detect_summary.json", {"signals": signals, "cost": cost, "rows": rows})
    for s in signals:
        print({k: v for k, v in s.items() if not k.endswith("_rule_sv") and not k.endswith("_rule_en")})
    print(cost)


if __name__ == "__main__":
    main()
