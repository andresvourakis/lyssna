"""Part 2: Swedish text through the app's cleanup path: S1-mini by Superwhisper
(lyssna.dictation.cleaners.s1mini, its fixed prompt, llama.cpp with Metal), within the
pipeline's time budget (pipeline.clean_within + cleanup_budget), then the guard
(cleaners.guard.check); a rejected or missing output falls back to rules.light_clean, as in
DictationPipeline. Our own copy of the model, never the app's folder.

Inputs: 15 Parakeet v3 outputs on the Swedish FLEURS clips (results/asr_parakeet-v3.json) and
the 5 made-up dictations in texts.DICTATIONS.

Runs in the app's environment: .venv/bin/python -I scripts/swedish/run_cleanup.py"""

from __future__ import annotations

import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import DOWNLOADS, REPO, load, load_clips, save  # noqa: E402
from texts import DICTATIONS  # noqa: E402

sys.path.insert(0, str(REPO))

import lyssna.dictation.models as models  # noqa: E402

models.models_dir = lambda: DOWNLOADS

from lyssna.dictation import pipeline  # noqa: E402
from lyssna.dictation.cleaners import guard, rules, s1mini  # noqa: E402

N_ASR = 15


def main() -> None:
    clips = {c["id"]: c for c in load_clips()}
    v3 = [r for r in load("asr_parakeet-v3.json")["results"] if clips[r["id"]]["set"] == "sv"][:N_ASR]
    inputs = [{"id": r["id"], "kind": "parakeet-v3", "text": r["hyp"], "ref": clips[r["id"]]["ref"]} for r in v3]
    inputs += [{"id": f"made-up-{i + 1}", "kind": "made-up", "text": t, "ref": ""} for i, t in enumerate(DICTATIONS)]

    assert models.S1_MINI.directory.is_relative_to(DOWNLOADS)
    cleaner = s1mini.S1MiniCleaner({})
    assert cleaner.can_run() and cleaner.configured(), "S1-mini cannot run here"
    start = time.monotonic()
    s1mini._get_runner()
    load_s = time.monotonic() - start
    cleaner.clean("um so this is a warm up")  # warm-up, not counted

    out = []
    for item in inputs:
        text = item["text"]
        budget = pipeline.cleanup_budget(cleaner, text)
        start = time.monotonic()
        cleaned, timed_out = pipeline.clean_within(cleaner, text, [], budget)
        took = time.monotonic() - start
        if timed_out:
            final, source = rules.light_clean(text), "rules:timeout"
        elif cleaned is None:
            final, source = rules.light_clean(text), "rules:no_output"
        else:
            verdict = guard.check(text, cleaned, [])
            final, source = ((cleaned.strip(), "model") if verdict.ok
                             else (rules.light_clean(text), f"rules:{verdict.reason}"))
        final = rules.format_lists(final)
        out.append({**item, "model_output": cleaned, "final": final, "source": source, "seconds": round(took, 3),
                    "rules_only": rules.light_clean(text)})
        print(f"{item['id']}: {source} ({took:.2f}s)", flush=True)
    s1mini.unload()
    save("cleanup.json", {"load_s": round(load_s, 2), "items": out})


if __name__ == "__main__":
    main()
