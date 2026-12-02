"""Parakeet TDT 0.6B v2 and v3 through the app's own code (lyssna.dictation.transcribers.parakeet:
onnx-asr, int8, CPU, 4 threads), pointed at our own copy of the pinned model files.

Runs in the app's environment, not scripts/swedish/.venv:
    .venv/bin/python -I scripts/swedish/run_parakeet.py"""

from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import DOWNLOADS, REPO, load_clips, save  # noqa: E402

sys.path.insert(0, str(REPO))

import numpy as np  # noqa: E402

import lyssna.dictation.models as models  # noqa: E402

models.models_dir = lambda: DOWNLOADS  # our copies, never the app's data folder

from lyssna.dictation.transcribers import parakeet  # noqa: E402


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise SystemExit(f"{path}: unexpected format")
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return data.astype(np.float32) / 32768.0


def run(version: str, clips: list[dict]) -> dict:
    t = parakeet.ParakeetTranscriber({"model": version})
    language = "en" if version == "v2" else "sv"  # what the app passes; v2 is picked only for English
    model = t.model(language)
    assert model.directory.is_relative_to(DOWNLOADS), model.directory
    assert model.present(), f"{model.name} missing in {model.directory}"
    start = time.monotonic()
    parakeet._get_model(model)
    load_s = time.monotonic() - start
    t.transcribe(read_wav(clips[0]["path"]), language)  # warm-up, not timed
    out = []
    for c in clips:
        audio = read_wav(c["path"])
        start = time.monotonic()
        text = t.transcribe(audio, language)
        out.append({"id": c["id"], "hyp": text, "compute_s": round(time.monotonic() - start, 4)})
    return {"model": f"parakeet-{version}", "load_s": round(load_s, 2), "model_dir": str(model.directory),
            "threads": parakeet.THREADS, "device": "CPU", "results": out}


def main() -> None:
    clips = load_clips()
    for version in sys.argv[1:] or ["v2", "v3"]:
        res = run(version, clips)
        save(f"asr_parakeet-{version}.json", res)
        total = sum(r["compute_s"] for r in res["results"])
        audio = sum(c["seconds"] for c in clips)
        print(f"parakeet {version}: {len(clips)} clips, {audio:.0f}s audio in {total:.1f}s ({audio / total:.1f}x)")


if __name__ == "__main__":
    main()
