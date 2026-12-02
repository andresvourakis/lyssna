"""Part 3 checks that need no ears: for every WAV in audio-samples/, its length, loudness, peak
and clipping, speaking rate, and a round trip through KB-Whisper medium (Swedish forced, CPU;
the English passage uses Parakeet v2's transcript from roundtrip_en.py) scored against the
passage text, plus a check of the passage's key
words (numbers, names, compounds). Writes results/tts_checks.json.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/roundtrip.py"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import jiwer
import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import RESULTS, SAMPLES, normalize, save
from run_whisper import load, transcribe
from texts import PASSAGES


def norm_digits(text: str) -> str:
    """normalize(), then digit groups split by spaces joined ("24 500" and "13.30" become one).
    "%" is read as the word ("procent" in a Swedish text, "percent" in an English one)."""
    word = " percent " if re.search(r"\bthe\b", text, re.I) else " procent "
    t = normalize(text.replace("%", word))
    prev = None
    while prev != t:
        prev = t
        t = re.sub(r"\b(\d+) (\d{2,3})\b", r"\1\2", t)
    return t


def key_hits(transcript: str, items: list[list[str]]) -> tuple[int, list[str]]:
    t = " " + norm_digits(transcript) + " "
    missed = []
    for options in items:
        if not any(f" {norm_digits(o)} " in t for o in options):
            missed.append(options[0])
    return len(items) - len(missed), missed


def main() -> None:
    m, pw = load("medium")
    english = json.loads((RESULTS / "roundtrip_en.json").read_text("utf-8"))
    tmp = Path(tempfile.mkdtemp())
    rows = []
    for wav in sorted(SAMPLES.glob("*.wav")):
        voice, pid = wav.stem.split("__")
        lang, text, items = PASSAGES[pid]
        audio, rate = sf.read(wav, dtype="float32", always_2d=False)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        seconds = len(audio) / rate
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        clipped = float(np.mean(np.abs(audio) >= 0.999)) if audio.size else 0.0
        rms = float(np.sqrt(np.mean(audio ** 2))) if audio.size else 0.0
        small = tmp / f"{wav.stem}.wav"
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(wav), str(small)], check=True)
        a16, r16 = sf.read(small, dtype="float32")
        assert r16 == 16000
        if lang == "en":  # KB-Whisper answers English speech in Swedish; see roundtrip_en.py
            hyp, recognizer = english[wav.stem], "parakeet-v2"
        else:
            (hyp, _), recognizer = transcribe(m, pw, a16, lang), "kb-whisper-medium"
        w = jiwer.wer(norm_digits(text), norm_digits(hyp) or "<empty>")
        hits, missed = key_hits(hyp, items)
        rows.append({"voice": voice, "passage": pid, "seconds": round(seconds, 2), "rate": rate,
                     "peak": round(peak, 3), "clipped_fraction": round(clipped, 5), "rms_db": round(20 * np.log10(rms + 1e-9), 1),
                     "words_per_s": round(len(text.split()) / max(seconds, 1e-6), 2),
                     "recognizer": recognizer, "transcript": hyp, "wer": round(100 * w, 1), "key_hits": hits, "key_total": len(items),
                     "key_missed": missed})
        print(f"{voice:18} {pid:10} {seconds:5.1f}s peak {peak:.2f} wer {100 * w:5.1f}% keys {hits}/{len(items)}",
              flush=True)
    save("tts_checks.json", rows)


if __name__ == "__main__":
    main()
