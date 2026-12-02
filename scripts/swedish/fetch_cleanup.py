"""Download or delete ONE cleanup candidate (or a small language detector) at a time.

    python3 -I scripts/swedish/fetch_cleanup.py get <key>
    python3 -I scripts/swedish/fetch_cleanup.py delete <key>

Rules enforced here: a model file over 2.5 GB is refused, and so is a download that would put
more than about 3 GB of candidate model files on disk. The file's size and SHA-256 come from the
Hub's listing at the pinned commit and are checked after the download. Every download and
deletion is logged, in order, in downloads/manifest-cleanup.json.

Detectors (Question B): whisper-tiny (ggerganov/whisper.cpp ggml-tiny.bin, MIT) and
silero-lang95 (deepghs/silero-lang95-onnx, MIT, an ONNX copy of Silero's language classifier)."""

from __future__ import annotations

import datetime
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cleanup_models import BY_KEY, HF, MAX_FILE, MAX_ON_DISK, new_model_bytes  # noqa: E402
from common import DOWNLOADS  # noqa: E402

DETECTORS = {  # key: (repo, rev, [files], folder)
    "whisper-tiny": ("ggerganov/whisper.cpp", "5359861c739e955e79d9a303bcbc70fb988958b1", ["ggml-tiny.bin"],
                     "langid-whisper-tiny"),
    "silero-lang95": ("deepghs/silero-lang95-onnx", "bf21c4f59503dc182ab4d69328889b93c51bf70f",
                      ["lang_classifier_95.onnx", "lang_dict_95.json", "lang_group_dict_95.json", "README.md"],
                      "langid-silero-lang95"),
}
MANIFEST = DOWNLOADS / "manifest-cleanup.json"


def _log(entry: dict) -> None:
    rows = json.loads(MANIFEST.read_text()) if MANIFEST.is_file() else []
    rows.append({"at": datetime.datetime.now().isoformat(timespec="seconds"), **entry})
    MANIFEST.write_text(json.dumps(rows, indent=1), encoding="utf-8")


def _listing(repo: str, rev: str) -> dict[str, dict]:
    url = f"{HF}/api/models/{repo}/tree/{rev}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "measurement-script"}),
                                timeout=60) as r:
        return {f["path"]: f for f in json.load(r)}


def _download(url: str, dest: Path, size: int, sha: str | None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    got = 0
    req = urllib.request.Request(url, headers={"User-Agent": "measurement-script"})
    with urllib.request.urlopen(req, timeout=60) as r, part.open("wb") as out:
        for chunk in iter(lambda: r.read(1 << 20), b""):
            out.write(chunk)
            h.update(chunk)
            got += len(chunk)
    if got != size or (sha and h.hexdigest() != sha):
        part.unlink()
        raise SystemExit(f"{dest.name}: size or hash does not match the Hub listing")
    part.rename(dest)
    print(f"  {dest.relative_to(DOWNLOADS)}  {got / 1e9:.2f} GB  sha256 {h.hexdigest()[:12]}", flush=True)


def get(key: str) -> None:
    if key in DETECTORS:
        repo, rev, files, folder = DETECTORS[key]
        listing = _listing(repo, rev)
        for name in files:
            f = listing[name]
            dest = DOWNLOADS / folder / name
            if dest.is_file():
                continue
            lfs = f.get("lfs") or {}
            _download(f"{HF}/{repo}/resolve/{rev}/{name}", dest, lfs.get("size", f["size"]), lfs.get("oid"))
            _log({"action": "download", "key": key, "url": f"{HF}/{repo}/resolve/{rev}/{name}",
                  "size": dest.stat().st_size})
        return
    c = BY_KEY[key]
    if c.path.is_file():
        print(f"{key}: already on disk")
        return
    f = _listing(c.repo, c.rev)[c.file]
    lfs = f["lfs"]
    size = lfs["size"]
    if size > MAX_FILE:
        raise SystemExit(f"{key}: {size / 1e9:.2f} GB is over the 2.5 GB limit")
    # --allow-both: the speed test keeps Qwen3.5 4B next to the 2B (its draft model), agreed for that test.
    if new_model_bytes() + size > MAX_ON_DISK and "--allow-both" not in sys.argv:
        raise SystemExit(f"{key}: would put {(new_model_bytes() + size) / 1e9:.2f} GB of candidates on disk; "
                         "delete one first")
    print(f"downloading {key} ({size / 1e9:.2f} GB)", flush=True)
    _download(c.url, c.path, size, lfs["oid"])
    _log({"action": "download", "key": key, "url": c.url, "size": size, "sha256": lfs["oid"]})
    get_template(key)


def get_template(key: str) -> None:
    """The base model's tokenizer_config.json (a few KB), for a GGUF whose template is unusable."""
    c = BY_KEY[key]
    if not c.base_rev or c.template_path.is_file():
        return
    url = f"{HF}/{c.base}/resolve/{c.base_rev}/tokenizer_config.json"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "measurement-script"}),
                                timeout=60) as r:
        c.template_path.write_bytes(r.read())
    _log({"action": "download", "key": key, "url": url, "size": c.template_path.stat().st_size})


def delete(key: str) -> None:
    folder = DOWNLOADS / DETECTORS[key][3] if key in DETECTORS else BY_KEY[key].folder
    freed = 0
    for p in folder.glob("*"):
        if p.is_file():
            freed += p.stat().st_size
            p.unlink()
    if folder.is_dir():
        folder.rmdir()
    _log({"action": "delete", "key": key, "size": freed})
    print(f"deleted {key} ({freed / 1e9:.2f} GB)")


if __name__ == "__main__":
    action, key = sys.argv[1], sys.argv[2]
    {"get": get, "delete": delete, "template": get_template}[action](key)
