"""Turn results/*.json into the tables of REPORT.md. The plain-language top section and the
judgements (cleanup labels, conclusions) are written by hand in report_head.txt and
report_notes.txt next to the results; this script only renders the measured numbers.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/build_report.py"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DOWNLOADS, OUT, RESULTS, SAMPLES, dir_size, load
from texts import PASSAGES


def mb(n: int) -> str:
    return f"{n / 1e6:,.0f} MB"


def table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def part1() -> str:
    s = load("asr_summary.json")
    rows = []
    for m in s["models"].values():
        w = m["wrong_lang"]
        rows.append([m["label"], f"{m['wer_sv']}%", f"{m['wer_en']}%", f"{m['wer_mixed']}%", f"{m['speed_x']}x",
                     mb(m["bytes"]), f"{w['sv']}/40", f"{w['en']}/40", f"{w['mixed']}/10"])
    a = s["audio_seconds"]
    lines = ["## Part 1: understanding spoken Swedish", "",
             f"Test audio: Google FLEURS test split (CC-BY-4.0), 40 Swedish clips ({a['sv']:.0f} s), 40 English clips "
             f"({a['en']:.0f} s), and 10 mixed clips ({a['mixed']:.0f} s) made of one further Swedish clip, 0.8 s of "
             "silence and one further English clip. Word error rate (WER) after lower-casing and removing punctuation; "
             "lower is better. Speed is seconds of audio per second of compute over all 90 clips, CPU only, 4 threads, "
             "on this Mac, model already loaded. Wrong language: Swedish clips whose output is English text (or "
             "the reverse), judged by lingua; for a mixed clip, either half dropped or translated.", "",
             table(["Model", "WER sv", "WER en", "WER mixed", "Speed", "Size on disk", "Wrong lang sv", "Wrong lang en",
                    "Mixed half lost"], rows), ""]
    det = {k: m["whisper_detected"] for k, m in s["models"].items() if "whisper_detected" in m and k.endswith("auto")}
    if det:
        lines += ["Language KB-Whisper itself detected in auto mode (clip counts):", ""]
        names = {"sv": "Swedish", "en": "English"}

        def said(counts):
            return ", ".join(f"{n} as {names.get(lang, lang)}" for lang, n in counts.items())

        for k, d in det.items():
            lines.append(f"- {s['models'][k]['label']}: 40 Swedish clips: {said(d.get('sv', {}))}; "
                         f"40 English clips: {said(d.get('en', {}))}")
        lines.append("")
    metal = RESULTS / "asr_whisper_metal_speed.json"
    if metal.is_file():
        m = json.loads(metal.read_text())
        lines += [f"For reference, KB-Whisper with Metal (GPU) on, Swedish clips: small {m.get('small')}x, "
                  f"medium {m.get('medium')}x realtime.", ""]
    lines += ["### Typical Swedish mistakes (reference, then each model)", ""]
    labels = {"parakeet-v3": "Parakeet v3", "kb-whisper-small-sv": "KB-Whisper small (sv)",
              "kb-whisper-medium-sv": "KB-Whisper medium (sv)", "parakeet-v2": "Parakeet v2"}
    for i, ex in enumerate(s["examples"], 1):
        lines.append(f"{i}. **Reference:** {ex['ref']}  ")
        for k, h in ex["hyps"].items():
            lines.append(f"   {labels[k]} ({ex['wer'][k]:.0f}% WER): {h}  ")
        lines.append("")
    return "\n".join(lines)


def part2() -> str:
    c = load("cleanup.json")
    labels = json.loads((RESULTS / "cleanup_labels.json").read_text("utf-8"))
    counts: dict[str, int] = {k: 0 for k in ("unchanged", "improved", "partly improved", "damaged", "no output")}
    for it in c["items"]:
        lab = labels[it["id"]]["label"]
        counts[lab] = counts.get(lab, 0) + 1
    rejected = sum(1 for it in c["items"] if it["source"].startswith("rules:") and it["source"] not in
                   ("rules:no_output", "rules:timeout"))
    no_output = sum(1 for it in c["items"] if it["source"] in ("rules:no_output", "rules:timeout"))
    lines = ["## Part 2: cleanup (S1-mini) on Swedish", "",
             "Same path as dictation: S1-mini by Superwhisper with its fixed prompt and settings, within the "
             "pipeline's time budget, then the guard; a rejected output is replaced by the rules-only text. "
             f"20 inputs: 15 Parakeet v3 outputs on Swedish clips and 5 made-up dictations with fillers. "
             f"Model load {c['load_s']} s.", "",
             table(["Outcome of the model's own output", "Count"], [[k, v] for k, v in counts.items()]
                   + [["Rejected by the guard (rules text pasted instead)", rejected],
                      ["No usable output in time (rules text pasted instead)", no_output]]), "",
             "Each item (input, the model's output, what would be pasted, label):", ""]
    for it in c["items"]:
        lab = labels[it["id"]]
        lines.append(f"- **{it['id']}** ({lab['label']}; {it['source']}, {it['seconds']} s)  ")
        lines.append(f"  In: {it['text']}  ")  # inputs are single lines
        shown = (it["model_output"] or "(nothing)").replace("\n", " / ")
        lines.append(f"  S1-mini: {shown}  ")
        if it["source"] != "model":
            lines.append(f"  Pasted (rules): {it['final'].replace(chr(10), ' / ')}  ")
        if lab.get("note"):
            lines.append(f"  Note: {lab['note']}  ")
    return "\n".join(lines) + "\n"


VOICES = [
    ("piper-nst", "Piper sv_SE nst medium", "piper-sv_SE-nst-medium"),
    ("piper-lisa", "Piper sv_SE lisa medium", "piper-sv_SE-lisa-medium"),
    ("piper-alma", "Piper sv_SE alma medium", "piper-sv_SE-alma-medium"),
    ("swedish-kokoro", "Swedish Kokoro (sv_female)", "swedish-kokoro"),
    ("supertonic3-F1", "Supertonic 3 F1", "supertonic-3"),
    ("supertonic3-M1", "Supertonic 3 M1", "supertonic-3"),
    ("macos-alva", "macOS Alva", None),
    ("kokoro-af_heart", "Kokoro af_heart (English today)", "kokoro-82m"),
]


def part3() -> str:
    timings = {}
    for f in ("tts_timings_venv.json", "tts_timings_app.json"):
        if (RESULTS / f).is_file():
            timings.update(load(f))
    checks = load("tts_checks.json")
    rows = []
    for key, label, folder in VOICES:
        mine = [c for c in checks if c["voice"] == key]
        if not mine:
            continue
        sv = [c for c in mine if PASSAGES[c["passage"]][0] == "sv"]
        en = [c for c in mine if PASSAGES[c["passage"]][0] == "en"]
        size = mb(dir_size(DOWNLOADS / folder)) if folder else "built into macOS"
        t = timings.get(key, {}).get("passages", {})
        per = ", ".join(f"{p[0]} {t[p]:.2f}" for p in t)
        hits = sum(c["key_hits"] for c in sv)
        total = sum(c["key_total"] for c in sv)
        wer_sv = sum(c["wer"] for c in sv) / len(sv) if sv else None
        wer_en = en[0]["wer"] if en else None
        problems = [f"{c['passage'][0]}: peak {c['peak']}" for c in mine if c["clipped_fraction"] > 0.001 or c["seconds"] < 3]
        rows.append([label, size, per, f"{wer_sv:.1f}%" if wer_sv is not None else "",
                     f"{hits}/{total}" if total else "", f"{wer_en:.1f}%" if wer_en is not None else "",
                     ", ".join(problems) or "none"])
    lines = ["## Part 3: reading Swedish aloud", "",
             "Files: `audio-samples/<voice>__<passage>.wav`; open `audio-samples/index.html` to listen. Passages: "
             "a email, b numbers/date/time/kronor, c English names in Swedish, d news with compounds, e English. "
             "Round trip: each Swedish file transcribed back by KB-Whisper medium (Swedish forced), the English ones by "
             "Parakeet v2, and compared with the text (digits and \"%\" normalised); "
             "key words are the numbers, names and compounds each passage must get across.", "",
             table(["Voice", "Size on disk", "Seconds to synthesise per passage", "Round-trip WER (sv, mean)",
                    "Key words heard (sv)", "Round-trip WER (en)", "Clipped or empty"], rows), "",
             "Per file:", "",
             table(["Voice", "Passage", "Length", "Words/s", "Peak", "Round-trip WER", "Key words", "Missed"],
                   [[c["voice"], c["passage"], f"{c['seconds']} s", c["words_per_s"], c["peak"], f"{c['wer']}%",
                     f"{c['key_hits']}/{c['key_total']}", ", ".join(c["key_missed"])] for c in checks]), ""]
    return "\n".join(lines)


def part4() -> str:
    d = load("lang_id.json")
    s = d["summary"]

    def f(x):
        return f"{x[0]}/{x[1]}"

    lines = ["## Part 4: telling Swedish from English text", "",
             "60 short texts: 20 Swedish, 20 English, 20 tricky (one word, names only, numbers only, Swedish without "
             "å ä ö, Swedish with English names, English with Swedish place names). Texts where either voice is fine "
             "(numbers only, names only) count as right whatever the answer.", "",
             table(["Method", "All", "Swedish", "English", "Tricky", "Added size", "Licence", "Time per text"],
                   [["Heuristic (å ä ö plus common words)", f(s["heuristic"]["all"]), f(s["heuristic"]["sv"]),
                     f(s["heuristic"]["en"]), f(s["heuristic"]["tricky"]), "a few KB of code", "ours",
                     f"{s['ms_per_text']['heuristic']} ms"],
                    ["lingua (sv and en only)", f(s["lingua"]["all"]), f(s["lingua"]["sv"]), f(s["lingua"]["en"]),
                     f(s["lingua"]["tricky"]), mb(s["lingua_package_bytes"]), "Apache-2.0",
                     f"{s['ms_per_text']['lingua']} ms"]]), "",
             "Misses:", ""]
    for r in d["rows"]:
        if r["expected"] != "any" and (r["heuristic"] != r["expected"] or r["lingua"] != r["expected"]):
            lines.append(f"- \"{r['text']}\" (should be {r['expected']}): heuristic {r['heuristic']}, lingua {r['lingua']}")
    return "\n".join(lines) + "\n"


def downloads() -> str:
    man = json.loads((DOWNLOADS / "manifest.json").read_text())
    net = sum(m["size"] for m in man if m.get("network", True))
    local = sum(m["size"] for m in man if not m.get("network", True))
    return "\n".join(["## Downloads", "",
                      f"Over the network: {mb(net)} (Hugging Face only, pinned commits; every file, URL and SHA-256 in "
                      "`downloads/manifest.json`). Not downloaded again: Parakeet v2, v3 and S1-mini "
                      f"({mb(local)}), copied from the dictation bake-off folder after checking each file against "
                      f"the app's pinned SHA-256. Disk used by `downloads/`: {mb(dir_size(DOWNLOADS))}.", ""])


def main() -> None:
    head = (RESULTS / "report_head.txt").read_text("utf-8")
    notes = (RESULTS / "report_notes.txt").read_text("utf-8") if (RESULTS / "report_notes.txt").is_file() else ""
    text = "\n\n".join([head.strip(), part1(), part2(), part3(), part4(), notes.strip(), downloads()])
    for bad in ("—", "–"):
        text = text.replace(bad, ",")
    (OUT / "REPORT.md").write_text(text + "\n", encoding="utf-8")
    print(OUT / "REPORT.md", len(text.splitlines()), "lines")
    _ = SAMPLES


if __name__ == "__main__":
    main()
