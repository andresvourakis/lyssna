"""English round trip for Part 3: KB-Whisper turns English speech into Swedish text even when told
the language is English, so the English reference files are transcribed back with Parakeet v2
(the app's English model, through the app's code) instead. Writes results/roundtrip_en.json,
which roundtrip.py then scores.

Runs in the app's environment: .venv/bin/python -I scripts/swedish/roundtrip_en.py"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import SAMPLES, save  # noqa: E402
from run_parakeet import parakeet, read_wav  # noqa: E402
from texts import PASSAGES  # noqa: E402


def main() -> None:
    t = parakeet.ParakeetTranscriber({"model": "v2"})
    tmp = Path(tempfile.mkdtemp())
    out = {}
    for pid, (lang, _, _) in PASSAGES.items():
        if lang != "en":
            continue
        for wav in sorted(SAMPLES.glob(f"*__{pid}.wav")):
            small = tmp / wav.name
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(wav), str(small)], check=True)
            out[wav.stem] = t.transcribe(read_wav(str(small)), "en")
            print(wav.stem, out[wav.stem], flush=True)
    save("roundtrip_en.json", out)


if __name__ == "__main__":
    main()
