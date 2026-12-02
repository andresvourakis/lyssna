"""Part 3 voices that run in scripts/swedish/.venv: Piper sv_SE voices (piper-tts), Supertonic 3
(supertonic SDK, ONNX, our own copy of the weights), and the macOS voice Alva (say, written to a
file, never played). One WAV per passage per voice in audio-samples/, plus timings.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/tts_venv.py"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DOWNLOADS, RESULTS, SAMPLES, save
from texts import PASSAGES

THREADS = 4
SUPERTONIC_VOICES = ("F1", "M1")


def piper(results: dict) -> None:
    from piper import PiperVoice

    for name in ("nst", "lisa", "alma"):
        folder = DOWNLOADS / f"piper-sv_SE-{name}-medium" / "sv" / "sv_SE" / name / "medium"
        onnx = folder / f"sv_SE-{name}-medium.onnx"
        start = time.monotonic()
        voice = PiperVoice.load(onnx, config_path=onnx.with_suffix(".onnx.json"))
        load_s = time.monotonic() - start
        key = f"piper-{name}"
        entry = results.setdefault(key, {"load_s": round(load_s, 2), "passages": {}})
        warm = Path(tempfile.mkdtemp()) / "warm.wav"
        with wave.open(str(warm), "wb") as w:
            voice.synthesize_wav("Hej.", w)
        for pid, (lang, text, _) in PASSAGES.items():
            if lang != "sv":
                continue
            out = SAMPLES / f"{key}__{pid}.wav"
            start = time.monotonic()
            with wave.open(str(out), "wb") as w:
                voice.synthesize_wav(text, w)
            entry["passages"][pid] = round(time.monotonic() - start, 3)
        print(key, entry, flush=True)


def supertonic(results: dict) -> None:
    from supertonic import TTS

    start = time.monotonic()
    tts = TTS(model="supertonic-3", model_dir=DOWNLOADS / "supertonic-3", auto_download=False,
              intra_op_num_threads=THREADS)
    load_s = time.monotonic() - start
    for v in SUPERTONIC_VOICES:
        style = tts.get_voice_style(voice_name=v)
        tts.synthesize("Hej.", voice_style=style, lang="sv")  # warm-up
        key = f"supertonic3-{v}"
        entry = results.setdefault(key, {"load_s": round(load_s, 2), "passages": {}})
        for pid, (lang, text, _) in PASSAGES.items():
            start = time.monotonic()
            wav, _dur = tts.synthesize(text, voice_style=style, lang=lang)
            entry["passages"][pid] = round(time.monotonic() - start, 3)
            audio = np.asarray(wav, dtype=np.float32).reshape(-1)
            sf.write(SAMPLES / f"{key}__{pid}.wav", audio, tts.sample_rate, subtype="PCM_16")
        print(key, entry, flush=True)


def alva(results: dict) -> None:
    key = "macos-alva"
    entry = results.setdefault(key, {"load_s": 0.0, "passages": {}})
    tmp = Path(tempfile.mkdtemp())
    for pid, (lang, text, _) in PASSAGES.items():
        if lang != "sv":
            continue
        aiff = tmp / f"{pid}.aiff"
        start = time.monotonic()
        subprocess.run(["say", "-v", "Alva", "-o", str(aiff), text], check=True)  # writes a file, plays nothing
        entry["passages"][pid] = round(time.monotonic() - start, 3)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16", str(aiff), str(SAMPLES / f"{key}__{pid}.wav")],
                       check=True)
    print(key, entry, flush=True)


def main() -> None:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "tts_timings_venv.json"
    results: dict = {}
    which = sys.argv[1:] or ["piper", "supertonic", "alva"]
    for name in which:
        globals()[name](results)
    old = {}
    if path.is_file():
        import json

        old = json.loads(path.read_text("utf-8"))
    save(path.name, {**old, **results})


if __name__ == "__main__":
    main()
