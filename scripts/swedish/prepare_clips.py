"""Pick the test clips: 40 Swedish and 40 English FLEURS test clips, plus 10 mixed clips (one
further Swedish clip, 0.8 s of silence, one further English clip). Writes results/clips.json
and every clip as a 16 kHz mono 16-bit WAV to OUT/clips/.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/prepare_clips.py"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DOWNLOADS, OUT, SAMPLE_RATE, save

MAIN = 40
MIXED = 10
SILENCE_S = 0.8


def read(path: Path) -> np.ndarray:
    audio, rate = sf.read(path, dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if rate != SAMPLE_RATE:
        raise SystemExit(f"{path.name}: {rate} Hz, expected {SAMPLE_RATE}")
    return audio


def main() -> None:
    picks = {}
    for lang in ("sv_se", "en_us"):
        folder = DOWNLOADS / "fleurs" / lang
        picks[lang] = [(folder / c["file"], c) for c in json.loads((folder / "chosen.json").read_text("utf-8"))]
        if len(picks[lang]) < MAIN + MIXED:
            raise SystemExit(f"{lang}: only {len(picks[lang])} clips")
    clips = []
    clip_dir = OUT / "clips"
    clip_dir.mkdir(parents=True, exist_ok=True)
    for lang, code in (("sv_se", "sv"), ("en_us", "en")):
        for path, c in picks[lang][:MAIN]:
            audio = read(path)
            out = clip_dir / f"{code}-{c['id']}.wav"  # same audio, as 16-bit PCM for every reader
            sf.write(out, audio, SAMPLE_RATE, subtype="PCM_16")
            clips.append({"id": f"{code}-{c['id']}", "set": code, "path": str(out), "ref": c["raw"],
                          "seconds": round(len(audio) / SAMPLE_RATE, 2)})
    mixed_dir = clip_dir
    silence = np.zeros(int(SILENCE_S * SAMPLE_RATE), dtype=np.float32)
    for i in range(MIXED):
        sv_path, sv = picks["sv_se"][MAIN + i]
        en_path, en = picks["en_us"][MAIN + i]
        audio = np.concatenate([read(sv_path), silence, read(en_path)])
        out = mixed_dir / f"mixed-{i:02d}.wav"
        sf.write(out, audio, SAMPLE_RATE, subtype="PCM_16")
        clips.append({"id": f"mixed-{i:02d}", "set": "mixed", "path": str(out), "ref": f"{sv['raw']} {en['raw']}",
                      "ref_sv": sv["raw"], "ref_en": en["raw"], "seconds": round(len(audio) / SAMPLE_RATE, 2)})
    save("clips.json", clips)
    for s in ("sv", "en", "mixed"):
        part = [c for c in clips if c["set"] == s]
        print(s, len(part), "clips,", round(sum(c["seconds"] for c in part)), "s of audio")


if __name__ == "__main__":
    main()
