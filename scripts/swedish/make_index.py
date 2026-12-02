"""Write audio-samples/index.html: each passage's text with one audio player per voice (relative
paths, no autoplay), so the voices can be compared by ear.

Run: scripts/swedish/.venv/bin/python -I scripts/swedish/make_index.py"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import RESULTS, SAMPLES
from texts import PASSAGES

TITLES = {
    "a-email": "A. A plain email",
    "b-numbers": "B. Numbers, a date, a time and a price",
    "c-names": "C. English product and person names in Swedish text",
    "d-news": "D. News with long compound words",
    "e-english": "E. English reference",
}
VOICE_NAMES = {
    "piper-nst": "Piper sv_SE nst (medium)",
    "piper-lisa": "Piper sv_SE lisa (medium)",
    "piper-alma": "Piper sv_SE alma (medium)",
    "swedish-kokoro": "Swedish Kokoro (community fine-tune), sv_female",
    "supertonic3-F1": "Supertonic 3, voice F1",
    "supertonic3-M1": "Supertonic 3, voice M1",
    "macos-alva": "macOS Alva",
    "kokoro-af_heart": "Kokoro af_heart (the app's English voice today)",
}


def main() -> None:
    checks = {}
    path = RESULTS / "tts_checks.json"
    if path.is_file():
        checks = {(r["voice"], r["passage"]): r for r in json.loads(path.read_text("utf-8"))}
    parts = ["<!doctype html>", '<html lang="sv"><head><meta charset="utf-8">',
             "<title>Lyssna: Swedish voice samples</title>",
             "<style>body{font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:860px;margin:2em auto;padding:0 1em;"
             "color:#222}h2{margin-top:2em}blockquote{background:#f5f5f5;margin:0;padding:.8em 1em;border-radius:6px}"
             "table{border-collapse:collapse;width:100%}td{padding:.35em .5em;border-bottom:1px solid #eee;vertical-align:middle}"
             "td.n{color:#666;font-size:13px}audio{width:320px}</style></head><body>",
             "<h1>Swedish voice samples</h1>",
             "<p>Each passage is read by every voice that can read it. Nothing plays until you press play. "
             "The small grey note is what KB-Whisper heard when it transcribed the file back "
             "(key words heard out of all key words).</p>"]
    for pid, (lang, text, _) in PASSAGES.items():
        parts.append(f"<h2>{html.escape(TITLES[pid])}</h2>")
        parts.append(f'<blockquote lang="{lang}">{html.escape(text)}</blockquote><table>')
        for voice, name in VOICE_NAMES.items():
            f = SAMPLES / f"{voice}__{pid}.wav"
            if not f.is_file():
                continue
            c = checks.get((voice, pid))
            note = f"{c['key_hits']} of {c['key_total']} key words heard, {c['seconds']} s" if c else ""
            parts.append(f"<tr><td>{html.escape(name)}</td><td><audio controls preload=\"none\" "
                         f"src=\"{html.escape(f.name)}\"></audio></td><td class=\"n\">{html.escape(note)}</td></tr>")
        parts.append("</table>")
    parts.append("</body></html>")
    (SAMPLES / "index.html").write_text("\n".join(parts), encoding="utf-8")
    print(SAMPLES / "index.html")


if __name__ == "__main__":
    main()
