"""Fetch everything the Swedish measurements need into OUT/downloads, one subfolder per source.

Only huggingface.co, pinned to a commit. Each file is written to a .part name, hashed while it
streams, and renamed when complete. A manifest (downloads/manifest.json) records URL, size and
SHA-256 of every file, so the report can state exactly what was measured.

Parakeet v2/v3 and S1-mini are not fetched again when a hash-identical copy of the app's pinned
file already exists on this Mac outside the app's own data folder (the dictation bake-off
folder): the copy is checked against the app's pinned SHA-256 before use.

FLEURS: only the first clips of each test archive are read (the archive is streamed and the
connection closed once enough distinct sentences have arrived), plus the transcript table.

Runs in the app's environment (it reads the app's pinned hashes), from the repo root:
    .venv/bin/python -I scripts/swedish/fetch.py
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import DOWNLOADS, REPO  # noqa: E402

HF = "https://huggingface.co"
REVS = {
    "KBLab/kb-whisper-small": "3564d61a42fc210ceaa55a22a96dd64478959c78",
    "KBLab/kb-whisper-medium": "0abe10b9d7f75d0902656e5c06c5c4d549604dc5",
    "rhasspy/piper-voices": "670c4b326e8dfbdbbe6c14a9c5f56d4bb93dcd05",
    "Joakim/kokoro-sv-g2p": "a5aac876ccb2bf7480a129774c7e89cf3bbeac01",  # was Joakim/swedish-kokoro
    "Supertone/supertonic-3": "3cadd1ee6394adea1bd021217a0e650ede09a323",
    "onnx-community/Kokoro-82M-v1.0-ONNX": "1939ad2a8e416c0acfeecc08a694d14ef25f2231",
}
FLEURS_REV = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"

PIPER_VOICES = ("nst", "lisa", "alma")
SUPERTONIC_FILES = ["LICENSE", "README.md", "onnx/duration_predictor.onnx", "onnx/text_encoder.onnx", "onnx/tts.json",
                    "onnx/unicode_indexer.json", "onnx/vector_estimator.onnx", "onnx/vocoder.onnx",
                    *[f"voice_styles/{v}.json" for v in ("F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5")]]

FILES: list[tuple[str, str, str]] = [  # (repo, path in repo, subfolder)
    ("KBLab/kb-whisper-small", "ggml-model-q5_0.bin", "kb-whisper-small"),
    ("KBLab/kb-whisper-small", "README.md", "kb-whisper-small"),
    ("KBLab/kb-whisper-medium", "ggml-model-q5_0.bin", "kb-whisper-medium"),
    *[("rhasspy/piper-voices", f"sv/sv_SE/{v}/medium/{n}", f"piper-sv_SE-{v}-medium")
      for v in PIPER_VOICES for n in (f"sv_SE-{v}-medium.onnx", f"sv_SE-{v}-medium.onnx.json", "MODEL_CARD")],
    ("Joakim/kokoro-sv-g2p", "kokoro_sv.onnx", "swedish-kokoro"),
    ("Joakim/kokoro-sv-g2p", "sv_female.pt", "swedish-kokoro"),
    ("Joakim/kokoro-sv-g2p", "config.json", "swedish-kokoro"),
    ("Joakim/kokoro-sv-g2p", "README.md", "swedish-kokoro"),
    *[("Supertone/supertonic-3", p, "supertonic-3") for p in SUPERTONIC_FILES],
    ("onnx-community/Kokoro-82M-v1.0-ONNX", "onnx/model_fp16.onnx", "kokoro-82m"),
    ("onnx-community/Kokoro-82M-v1.0-ONNX", "voices/af_heart.bin", "kokoro-82m"),
]

BAKEOFF = REPO.parent / "lyssna-dictation-bakeoff"
LOCAL_COPIES = {  # app ModelSet name -> folder holding hash-identical files
    "parakeet-tdt-0.6b-v2": BAKEOFF / "stt/models/onnx-asr-parakeet-v2",
    "parakeet-tdt-0.6b-v3": BAKEOFF / "stt/models/onnx-asr-parakeet-v3",
    "s1-mini": BAKEOFF / "cleanup/models",
}
LOCAL_NAMES = {"LICENSE": "s1-mini-GGUF_LICENSE", "NOTICE": "s1-mini-GGUF_NOTICE"}

FLEURS_WANT = 50  # distinct sentences per language: 40 for the main set, 10 for the mixed clips
FLEURS_MAX_MEMBERS = 400


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url: str, dest: Path) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        return {"url": url, "path": str(dest.relative_to(DOWNLOADS)), "size": dest.stat().st_size, "sha256": _sha256(dest)}
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    size = 0
    req = urllib.request.Request(url, headers={"User-Agent": "measurement-script"})
    with urllib.request.urlopen(req, timeout=60) as r, part.open("wb") as out:
        for chunk in iter(lambda: r.read(1 << 20), b""):
            out.write(chunk)
            h.update(chunk)
            size += len(chunk)
    part.rename(dest)
    print(f"  {dest.relative_to(DOWNLOADS)}  {size / 1e6:.1f} MB", flush=True)
    return {"url": url, "path": str(dest.relative_to(DOWNLOADS)), "size": size, "sha256": h.hexdigest()}


def copy_app_models(manifest: list[dict]) -> None:
    sys.path.insert(0, str(REPO))
    from lyssna.dictation.models import PARAKEET_V2, PARAKEET_V3, S1_MINI

    for model in (PARAKEET_V2, PARAKEET_V3, S1_MINI):
        target = DOWNLOADS / model.name
        target.mkdir(parents=True, exist_ok=True)
        for f in model.files:
            dest = target / f.name
            if not dest.is_file():
                src = LOCAL_COPIES[model.name] / LOCAL_NAMES.get(f.name, f.name)
                if src.is_file() and src.stat().st_size == f.size and _sha256(src) == f.sha256:
                    shutil.copyfile(src, dest)
                    print(f"  copied {model.name}/{f.name} (hash matches the app's pin)", flush=True)
                else:
                    fetch(f.url, dest)
            got = _sha256(dest)
            if got != f.sha256:
                raise SystemExit(f"hash mismatch for {dest}")
            manifest.append({"url": f.url, "path": f"{model.name}/{f.name}", "size": f.size, "sha256": got,
                             "network": False})


def fleurs(lang: str, manifest: list[dict]) -> None:
    folder = DOWNLOADS / "fleurs" / lang
    folder.mkdir(parents=True, exist_ok=True)
    base = f"{HF}/datasets/google/fleurs/resolve/{FLEURS_REV}/data/{lang}"
    manifest.append(fetch(f"{base}/test.tsv", folder / "test.tsv"))
    rows = {}
    with (folder / "test.tsv").open(encoding="utf-8") as f:
        for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            rows[row[1]] = row  # file_name -> row (id, file, raw, normalized, ...)
    chosen_path = folder / "chosen.json"
    if chosen_path.is_file():
        return
    seen_ids: set[str] = set()
    chosen = []
    url = f"{base}/audio/test.tar.gz"
    req = urllib.request.Request(url, headers={"User-Agent": "measurement-script"})
    read = 0
    with urllib.request.urlopen(req, timeout=60) as r:
        counter = _Counting(r)
        with tarfile.open(fileobj=counter, mode="r|gz") as tar:
            for i, member in enumerate(tar):
                if i >= FLEURS_MAX_MEMBERS or len(chosen) >= FLEURS_WANT:
                    break
                if not member.isfile():
                    continue
                name = Path(member.name).name
                if not name.endswith(".wav") or name not in rows or "/" in name or name.startswith("."):
                    continue
                row = rows[name]
                data = tar.extractfile(member).read()
                if row[0] in seen_ids:
                    continue
                seen_ids.add(row[0])
                (folder / name).write_bytes(data)
                chosen.append({"file": name, "id": row[0], "raw": row[2], "norm": row[3]})
        read = counter.n
    chosen_path.write_text(json.dumps(chosen, ensure_ascii=False, indent=1), encoding="utf-8")
    manifest.append({"url": url, "path": f"fleurs/{lang}/*.wav", "size": read, "sha256": "partial stream",
                     "files": len(chosen)})
    print(f"  fleurs {lang}: {len(chosen)} clips, {read / 1e6:.1f} MB read from the archive", flush=True)


class _Counting(io.RawIOBase):
    def __init__(self, raw):
        self.raw, self.n = raw, 0

    def readable(self):
        return True

    def readinto(self, b):
        data = self.raw.read(len(b))
        self.n += len(data)
        b[: len(data)] = data
        return len(data)


def main() -> None:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    manifest_path = DOWNLOADS / "manifest.json"
    manifest: list[dict] = []
    print("app models (Parakeet v2, v3, S1-mini)", flush=True)
    copy_app_models(manifest)
    print("FLEURS", flush=True)
    for lang in ("sv_se", "en_us"):
        fleurs(lang, manifest)
    old = {m["path"]: m for m in json.loads(manifest_path.read_text())} if manifest_path.is_file() else {}
    for m in manifest:
        if m["path"] in old and "files" not in m:
            m.update({k: v for k, v in old[m["path"]].items() if k in ("network",)})
    for lang in ("sv_se", "en_us"):
        p = f"fleurs/{lang}/*.wav"
        if p in old and not any(m["path"] == p for m in manifest):
            manifest.append(old[p])
    only = set(sys.argv[1:])
    print("models", flush=True)
    for repo, path, sub in FILES:
        if only and sub not in only:
            continue
        url = f"{HF}/{repo}/resolve/{REVS[repo]}/{path}"
        manifest.append(fetch(url, DOWNLOADS / sub / path))
    seen = {}
    for m in [*old.values(), *manifest]:
        seen[m["path"]] = {**seen.get(m["path"], {}), **m}
    manifest_path.write_text(json.dumps(list(seen.values()), indent=1), encoding="utf-8")
    net = sum(m["size"] for m in seen.values() if m.get("network", True))
    print(f"downloaded over the network: {net / 1e6:.0f} MB", flush=True)


if __name__ == "__main__":
    main()
