"""Part 3 voices that run in the app's own environment (kokoro-onnx, onnxruntime, espeak-ng from
espeakng-loader):

- kokoro-af_heart: the English reference, through the app's KokoroProvider
  (lyssna.providers.kokoro), pointed at our own folder. The app downloads its fp16 model from
  GitHub; that file is not on Hugging Face, so this uses the Kokoro-82M v1.0 fp16 ONNX export
  from onnx-community on Hugging Face (same weights, a different fp16 export) with af_heart.
- swedish-kokoro: Joakim/swedish-kokoro (now Joakim/kokoro-sv-g2p) with its sv_female voice.
  The app's provider cannot load it as is (its ONNX takes input_ids + ref_s and has no speed
  input; the provider always phonemizes as English), so this mirrors the model card: espeak-ng
  Swedish phonemes through kokoro-onnx's own tokenizer, the model's vocabulary, ref_s =
  voice[len(ids) - 1], one sentence at a time, end-of-speech tail trimmed with pred_dur.

Run: .venv/bin/python -I scripts/swedish/tts_app.py"""

from __future__ import annotations

import io
import json
import re
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import DOWNLOADS, REPO, RESULTS, SAMPLES, save  # noqa: E402
from texts import PASSAGES  # noqa: E402

sys.path.insert(0, str(REPO))

import numpy as np  # noqa: E402

SV_DIR = DOWNLOADS / "swedish-kokoro"
KOKORO_DIR = DOWNLOADS / "kokoro-82m"
APP_LAYOUT = KOKORO_DIR / "app-layout"  # the two file names the app's provider expects
SAMPLES_PER_FRAME = 600  # Kokoro: one pred_dur unit is 600 samples at 24 kHz
RATE = 24_000


def write_wav(path: Path, pcm: np.ndarray, rate: int) -> None:
    from lyssna.providers.kokoro import _wav

    path.write_bytes(_wav(pcm, rate))


# -- the app's provider, English reference ---------------------------------------------------


def app_layout() -> None:
    APP_LAYOUT.mkdir(parents=True, exist_ok=True)
    model = APP_LAYOUT / "kokoro-v1.0.fp16.onnx"
    if not model.exists():
        model.symlink_to(KOKORO_DIR / "onnx" / "model_fp16.onnx")
    voices = APP_LAYOUT / "voices-v1.0.bin"
    if not voices.exists():
        heart = np.fromfile(KOKORO_DIR / "voices" / "af_heart.bin", dtype=np.float32).reshape(510, 1, 256)
        buf = io.BytesIO()
        np.savez(buf, af_heart=heart)
        voices.write_bytes(buf.getvalue())


def kokoro_heart(results: dict) -> None:
    from lyssna.providers import kokoro

    app_layout()
    kokoro.DATA_DIR = APP_LAYOUT  # never the app's data folder
    provider = kokoro.KokoroProvider({"voice": "af_heart"})
    start = time.monotonic()
    provider.synthesize("Hello.")  # loads the model
    load_s = time.monotonic() - start
    entry = results.setdefault("kokoro-af_heart", {"load_s": round(load_s, 2), "passages": {}})
    _lang, text, _ = PASSAGES["e-english"]
    start = time.monotonic()
    audio = provider.synthesize(text)
    entry["passages"]["e-english"] = round(time.monotonic() - start, 3)
    (SAMPLES / "kokoro-af_heart__e-english.wav").write_bytes(audio.data)
    print("kokoro-af_heart", entry, flush=True)


# -- Swedish Kokoro --------------------------------------------------------------------------


def sv_voice() -> np.ndarray:
    """sv_female.pt is a torch zip; its one tensor storage is the raw [510, 1, 256] float32 pack."""
    with zipfile.ZipFile(SV_DIR / "sv_female.pt") as z:
        name = max(z.namelist(), key=lambda n: z.getinfo(n).file_size)
        raw = z.read(name)
    if len(raw) != 510 * 256 * 4:
        raise SystemExit(f"unexpected voice pack size {len(raw)}")
    return np.frombuffer(raw, dtype="<f4").reshape(510, 1, 256)


class SwedishKokoro:
    def __init__(self):
        import onnxruntime as rt
        from kokoro_onnx import EspeakConfig
        from kokoro_onnx.tokenizer import Tokenizer

        from lyssna.providers.kokoro import espeak_paths

        lib, data = espeak_paths()
        self.tokenizer = Tokenizer(EspeakConfig(lib_path=lib, data_path=data))
        self.vocab = json.loads((SV_DIR / "config.json").read_text("utf-8"))["vocab"]
        options = rt.SessionOptions()
        options.intra_op_num_threads = 4
        self.sess = rt.InferenceSession(str(SV_DIR / "kokoro_sv.onnx"), options, providers=["CPUExecutionProvider"])
        self.voice = sv_voice()
        self.dropped: set[str] = set()

    def sentence(self, text: str, lang: str) -> np.ndarray:
        ipa = self.tokenizer.phonemize(text, "sv" if lang == "sv" else "en-us")
        ids = [self.vocab[p] for p in ipa if p in self.vocab]
        self.dropped |= {p for p in ipa if p not in self.vocab}
        ids = ids[:510]
        audio, dur = self.sess.run(None, {"input_ids": np.array([[0, *ids, 0]], np.int64),
                                          "ref_s": self.voice[len(ids) - 1]})
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        dur = np.asarray(dur).reshape(-1)
        keep = int(dur[:-1].sum()) * SAMPLES_PER_FRAME  # drop the end token's frames
        if 0 < keep <= len(audio):
            audio = audio[:keep]
        return audio

    def create(self, text: str, lang: str) -> np.ndarray:
        parts = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
        gap = np.zeros(int(0.15 * RATE), dtype=np.float32)
        out = []
        for s in parts:
            out += [self.sentence(s, lang), gap]
        return np.concatenate(out[:-1])


def swedish_kokoro(results: dict) -> None:
    start = time.monotonic()
    tts = SwedishKokoro()
    tts.create("Hej.", "sv")
    load_s = time.monotonic() - start
    entry = results.setdefault("swedish-kokoro", {"load_s": round(load_s, 2), "passages": {}})
    for pid, (lang, text, _) in PASSAGES.items():
        if lang != "sv":
            continue
        start = time.monotonic()
        audio = tts.create(text, lang)
        entry["passages"][pid] = round(time.monotonic() - start, 3)
        write_wav(SAMPLES / f"swedish-kokoro__{pid}.wav", audio, RATE)
    entry["phonemes_not_in_vocab"] = sorted(tts.dropped)
    print("swedish-kokoro", entry, flush=True)


def main() -> None:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "tts_timings_app.json"
    results: dict = {}
    for name in sys.argv[1:] or ["kokoro_heart", "swedish_kokoro"]:
        globals()[name](results)
    old = json.loads(path.read_text("utf-8")) if path.is_file() else {}
    save(path.name, {**old, **results})


if __name__ == "__main__":
    main()
