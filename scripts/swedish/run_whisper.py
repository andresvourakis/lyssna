"""KB-Whisper (KBLab) small and medium, GGML q5_0, through whisper.cpp (pywhispercpp), on the CPU
with 4 threads (use_gpu off, like the app's Parakeet), greedy decoding. Each model runs twice:
language auto-detect and language forced to Swedish (`--modes=en` adds a run forced to English).

Also used as a module: `load(size)` and `transcribe(...)` serve the voice round trip in Part 3.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/run_whisper.py [small|medium ...] [--modes=auto,sv,en] [--metal]"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DOWNLOADS, SAMPLE_RATE, load_clips, save

THREADS = 4


def model_path(size: str) -> Path:
    return DOWNLOADS / f"kb-whisper-{size}" / "ggml-model-q5_0.bin"


def load(size: str, gpu: bool = False):
    import _pywhispercpp as pw
    from pywhispercpp.model import Model

    m = Model(str(model_path(size)), redirect_whispercpp_logs_to=None, context_params={"use_gpu": gpu},
              n_threads=THREADS, print_progress=False, print_realtime=False, print_timestamps=False,
              no_timestamps=False, translate=False)
    return m, pw


def transcribe(m, pw, audio: np.ndarray, language: str) -> tuple[str, str]:
    """(text, language whisper used). language "auto" lets whisper detect it."""
    segs = m.transcribe(audio, language=language, detect_language=False, translate=False)
    text = " ".join(s.text.strip() for s in segs).strip()
    lang = pw.whisper_lang_str(pw.whisper_full_lang_id(m._ctx))
    return text, lang


def read(path: str) -> np.ndarray:
    audio, rate = sf.read(path, dtype="float32")
    assert rate == SAMPLE_RATE
    return audio


def main() -> None:
    clips = load_clips()
    sizes = [a for a in sys.argv[1:] if not a.startswith("--")] or ["small", "medium"]
    for size in sizes:
        start = time.monotonic()
        m, pw = load(size)
        load_s = time.monotonic() - start
        transcribe(m, pw, read(clips[0]["path"]), "sv")  # warm-up
        modes = next((a.split("=", 1)[1].split(",") for a in sys.argv if a.startswith("--modes=")), ["auto", "sv"])
        for mode in modes:
            out = []
            for c in clips:
                audio = read(c["path"])
                start = time.monotonic()
                text, lang = transcribe(m, pw, audio, mode)
                out.append({"id": c["id"], "hyp": text, "lang": lang, "compute_s": round(time.monotonic() - start, 4)})
            name = f"kb-whisper-{size}-{mode}"
            save(f"asr_{name}.json", {"model": name, "load_s": round(load_s, 2), "threads": THREADS, "device": "CPU",
                                       "file": str(model_path(size)), "results": out})
            total = sum(r["compute_s"] for r in out)
            audio_s = sum(c["seconds"] for c in clips)
            print(f"{name}: {audio_s:.0f}s audio in {total:.1f}s ({audio_s / total:.1f}x)", flush=True)
        del m
    # One reference figure with Metal (GPU) on, Swedish clips only, forced sv: not what the app
    # would do on Windows, but shows the headroom on a Mac.
    if "--metal" in sys.argv:
        metal = {}
        sv = [c for c in clips if c["set"] == "sv"]
        for size in sizes:
            m, pw = load(size, gpu=True)
            transcribe(m, pw, read(sv[0]["path"]), "sv")
            start = time.monotonic()
            for c in sv:
                transcribe(m, pw, read(c["path"]), "sv")
            metal[size] = round(sum(c["seconds"] for c in sv) / (time.monotonic() - start), 2)
            del m
        save("asr_whisper_metal_speed.json", metal)
        print("metal speed (x realtime):", metal)


if __name__ == "__main__":
    main()
