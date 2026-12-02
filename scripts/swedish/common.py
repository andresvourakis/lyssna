"""Shared paths and helpers for the Swedish measurement scripts (standard library only, so both
the app's own environment and scripts/swedish/.venv can import it).

Order, from the repo root (APP = .venv/bin/python -I, OWN = scripts/swedish/.venv/bin/python -I;
OWN is made with `uv venv` and `uv pip install pywhispercpp piper-tts supertonic
lingua-language-detector jiwer soundfile numpy`):
    APP fetch.py, OWN prepare_clips.py, APP run_parakeet.py, OWN run_whisper.py --metal,
    OWN run_whisper.py --modes=en, OWN lang_id.py, OWN score_asr.py, APP run_cleanup.py,
    OWN tts_venv.py, APP tts_app.py, APP roundtrip_en.py, OWN roundtrip.py, OWN make_index.py,
    OWN build_report.py (needs results/cleanup_labels.json, report_head.txt, report_notes.txt).
Outputs go to ../lyssna-swedish-test (OUT)."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
OUT = REPO.parent / "lyssna-swedish-test"
DOWNLOADS = OUT / "downloads"
SAMPLES = OUT / "audio-samples"
RESULTS = OUT / "results"  # intermediate JSON from each step; REPORT.md is built from these

SAMPLE_RATE = 16_000


def save(name: str, data) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def load(name: str):
    return json.loads((RESULTS / name).read_text(encoding="utf-8"))


_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def normalize(text: str) -> str:
    """Lower case, punctuation removed (apostrophes and hyphens become spaces), whitespace
    collapsed. Letters å ä ö are kept as they are: losing them counts as an error."""
    text = unicodedata.normalize("NFC", text).lower()
    text = text.replace("’", "'").replace("-", " ").replace("'", " ")
    text = _PUNCT.sub(" ", text)
    return " ".join(text.split())


def dir_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*")
               if p.is_file() and not p.is_symlink() and not p.name.endswith(".part"))


def load_clips():
    """[(lang, clip dict with 'path', 'ref', 'seconds')] from the FLEURS picks and mixed clips."""
    return json.loads((RESULTS / "clips.json").read_text(encoding="utf-8"))
