"""Markdown tables for REPORT-cleanup.md from results/cleanup2_summary.json (score_cleanup.py
table), results/cleanup2_memory.json and results/detect_summary.json. Prints to stdout.

    python3 -I scripts/swedish/cleanup_tables.py"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cleanup_models import BY_KEY  # noqa: E402
from common import load  # noqa: E402

LABEL = {"s1-mini": "S1-mini (today)", **{k: c.label for k, c in BY_KEY.items()}}
LICENCE = {"s1-mini": "Apache-2.0 + naming term", **{k: c.licence for k, c in BY_KEY.items()}}


def main() -> None:
    summary = load("cleanup2_summary.json")
    memory = load("cleanup2_memory.json")
    print("| Model | Prompt | Licence | Size | Swedish good / 50 | Swedish damaged | of which wrong language / answered "
          "| Clean Swedish kept / 10 | English good / 20 | English damaged | Real Parakeet text good / 15 | damaged "
          "| s short / long (sv) | s short / long (en) | Memory loaded |")
    print("|" + "---|" * 15)
    for s in summary:
        r = s["rows"]
        sv, en, asr = r["sv"], r["en"], r["asr"]
        bad = lambda x: x["damaged"] + x["wrong_language"] + x["answered"]  # noqa: E731
        mem = memory.get(s["model"], {})
        t = s["timing_s"]
        print(f"| {LABEL[s['model']]} | {s['prompt']} | {LICENCE[s['model']]} | {s['size'] / 1e9:.2f} GB "
              f"| {sv['good']} | {bad(sv)} | {sv['wrong_language']} / {sv['answered']} | {sv['clean_kept']} "
              f"| {en['good']} | {bad(en)} | {asr['good']} | {bad(asr)} "
              f"| {t['short']:.2f} / {t['long']:.2f} | {t['short_en']:.2f} / {t['long_en']:.2f} "
              f"| {mem.get('resident_loaded', 0) / 1e9:.1f} GB |")
    print()
    print("| Model | Prompt | Set | exact or near | improved | partly | unchanged (messy) | damaged | wrong language "
          "| answered | no output | å ä ö changed | digits changed | guard rejected | of those, good outputs "
          "| bad outputs the guard let through |")
    print("|" + "---|" * 16)
    for s in summary:
        for name, x in s["rows"].items():
            if not x["n"]:
                continue
            print(f"| {LABEL[s['model']]} | {s['prompt']} | {name} ({x['n']}) | {x['exact_or_near']} | {x['improved']} "
                  f"| {x['partly']} | {x['unchanged_messy']} | {x['damaged']} | {x['wrong_language']} | {x['answered']} "
                  f"| {x['no_output']} | {x['aao_changed']} | {x['digits_changed']} | {x['guard_rejected']} "
                  f"| {x['guard_rejected_good']} | {x['bad_missed_by_guard']} of {x['bad_total']} |")
    try:
        det = load("detect_summary.json")
    except FileNotFoundError:
        return
    print()
    print("| Signal | Swedish flagged / 40 (no English flagged, cut picked on these clips) | Natural setting: Swedish "
          "/ English flagged | 2 of 3 in a row: Swedish windows / English windows |")
    print("|---|---|---|---|")
    for s in det["signals"]:
        nat = f"{s['natural_sv']} / {s['natural_en']}" if "natural_sv" in s else ""
        rule = s.get("natural_rule_sv") and (
            f"{s['natural_rule_sv']['windows_with_2']}/{s['natural_rule_sv']['windows']} / "
            f"{s['natural_rule_en']['windows_with_2']}/{s['natural_rule_en']['windows']}")
        print(f"| {s['signal']} | {s['strict_sv_flagged']} | {nat} | {rule or ''} |")
    print()
    print(det["cost"])
    speed_table()


SPEED_LABELS = {
    "baseline": "Baseline, as in the earlier runs (fixed prompt cached)",
    "no-prefix-cache": "Without the fixed-prompt cache",
    "batch-2048": "Batch size 2048",
    "flash-off": "Flash attention off",
    "kv-q8": "8-bit KV cache",
    "own-pld-n3-k16": "Copy ahead, own loop, 16 guesses, full-state checkpoint",
    "own-pld-n3-k16-partial": "Copy ahead, own loop, 16 guesses",
    "own-pld-n2-k8-partial": "Copy ahead, own loop, 8 guesses",
    "own-pld-n2-k4-partial": "Copy ahead, own loop, 4 guesses (best)",
    "own-pld-n2-k3-partial": "Copy ahead, own loop, 3 guesses",
    "own-pld-n2-k2-partial": "Copy ahead, own loop, 2 guesses",
    "own-pld-n1-k4-partial": "Copy ahead, own loop, 4 guesses, 1-token match",
    "pld-n2-k10": "Copy ahead, llama-cpp-python's built-in, 10 guesses",
    "pld-n3-k20": "Copy ahead, llama-cpp-python's built-in, 20 guesses",
}


def speed_table() -> None:
    try:
        rows = load("speed_summary.json")
    except FileNotFoundError:
        return
    print()
    print("| Model | Variant | sv 15 words | sv 58 | sv 121 | sv 271 | en 16 | en 120 | Outputs identical (of 70) "
          "| Memory loaded |")
    print("|" + "---|" * 10)
    for r in rows:
        t = r["timing"]
        same = "yes" if not r["differ"] else f"no, {len(r['differ'])} differ ({', '.join(r['differ'])})"
        name = "Qwen3.5 4B" if r["model"] == "qwen4b" else "S1-mini"
        print(f"| {name} | {SPEED_LABELS.get(r['variant'], r['variant'])} | "
              + " | ".join(f"{t[k]['total']:.2f}" for k in ("sv15", "sv58", "sv121", "sv271", "en16", "en120"))
              + f" | {same} | {r['resident_gb']:.1f} GB |")


if __name__ == "__main__":
    main()
