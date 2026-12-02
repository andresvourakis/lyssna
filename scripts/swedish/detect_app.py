"""Question B of REPORT-cleanup.md, the part that runs in the app's environment: can Swedish
speech be noticed when only the English setup (Parakeet v2, S1-mini) is installed?

Per clip (the 40 Swedish and 40 English FLEURS clips from stage 1):
1. Parakeet v2 as the app loads it (onnx-asr, int8, CPU, 4 threads), asked for its tokens with
   their log-probabilities (onnx-asr's with_timestamps(); the same decoding as the app's plain
   recognize). Kept: the text, the mean and lowest token log-probability, the share of tokens
   below probability 0.5, and the time taken.
2. S1-mini's reaction to that text: the app's cleaner on the v2 output, the share of words it
   changed, and whether the guard rejected it.
3. Silero's 95-language classifier (MIT; an ONNX copy, 17 MB) through onnxruntime on the CPU:
   its probability for Swedish and for English, its top language, and the time taken.

Writes results/detect_app.json. Run from the repo root:
    .venv/bin/python -I scripts/swedish/detect_app.py"""

from __future__ import annotations

import difflib
import json
import math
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

from lyssna.dictation.cleaners import guard, s1mini  # noqa: E402
from lyssna.dictation.transcribers import parakeet  # noqa: E402

SILERO = DOWNLOADS / "langid-silero-lang95"
LOW = math.log(0.5)


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return data.astype(np.float32) / 32768.0


def changed_share(a: str, b: str) -> float:
    wa, wb = a.lower().split(), b.lower().split()
    if not wa:
        return 0.0
    m = difflib.SequenceMatcher(a=wa, b=wb, autojunk=False)
    kept = sum(block.size for block in m.get_matching_blocks())
    return round(1 - kept / max(len(wa), len(wb)), 3)


def main() -> None:
    import onnxruntime as rt

    clips = [c for c in load_clips() if c["set"] in ("sv", "en")]
    model = parakeet.PARAKEET_V2
    assert model.directory.is_relative_to(DOWNLOADS) and model.present()
    engine = parakeet._get_model(model).with_timestamps()
    engine.recognize(read_wav(clips[0]["path"]), sample_rate=16000)  # warm-up

    opts = rt.SessionOptions()
    opts.intra_op_num_threads = parakeet.THREADS
    sil = rt.InferenceSession(str(SILERO / "lang_classifier_95.onnx"), sess_options=opts,
                              providers=["CPUExecutionProvider"])
    langs = json.loads((SILERO / "lang_dict_95.json").read_text())
    # The classifier has two Swedish classes ("sv" and "sv-SE"); both count as Swedish.
    code = {int(k): v.split(",")[0].split("-")[0] for k, v in langs.items()}

    cleaner = s1mini.S1MiniCleaner({})
    s1mini._get_runner()
    cleaner.clean("um so this is a warm up")

    out = []
    for c in clips:
        audio = read_wav(c["path"])
        start = time.monotonic()
        res = engine.recognize(audio, sample_rate=16000)
        asr_s = time.monotonic() - start
        lp = res.logprobs or []
        text = (res.text or "").strip()

        start = time.monotonic()
        logits = sil.run(None, {"input": audio[None, :]})[0][0]
        sil_s = time.monotonic() - start
        assert logits.shape == (len(code),)
        p = np.exp(logits - logits.max())
        p /= p.sum()
        by_lang: dict[str, float] = {}
        for k, v in code.items():
            by_lang[v] = by_lang.get(v, 0.0) + float(p[k])

        cleaned = cleaner.clean(text, [])
        verdict = guard.check(text, cleaned, []) if cleaned is not None else None
        out.append({
            "id": c["id"], "set": c["set"], "seconds": c["seconds"], "v2_text": text,
            "n_tokens": len(lp), "mean_logprob": round(float(np.mean(lp)), 4) if lp else None,
            "min_logprob": round(float(np.min(lp)), 4) if lp else None,
            "low_share": round(float(np.mean([x < LOW for x in lp])), 4) if lp else None,
            "asr_s": round(asr_s, 4),
            "silero_sv": round(by_lang["sv"], 4), "silero_en": round(by_lang["en"], 4),
            "silero_top": max(by_lang, key=by_lang.get), "silero_s": round(sil_s, 4),
            "s1_output": cleaned, "s1_changed": changed_share(text, cleaned) if cleaned is not None else None,
            "s1_guard": verdict.reason if verdict else "no_output",
        })
        print(f"{c['id']}: lp {out[-1]['mean_logprob']} low {out[-1]['low_share']} silero sv {by_lang['sv']:.2f} "
              f"top {out[-1]['silero_top']} s1 {out[-1]['s1_changed']}", flush=True)
    s1mini.unload()
    save("detect_app.json", {"silero_size": (SILERO / "lang_classifier_95.onnx").stat().st_size, "clips": out})


if __name__ == "__main__":
    main()
