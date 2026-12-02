"""Model files for dictation on this Mac: the speech model (Parakeet) and the cleanup model
(S1-mini), and the two speaker models meeting notes use. Same approach as the Kokoro voice (lyssna.providers.kokoro): nothing is bundled;
the first time a model is needed its files are fetched with pinned URLs, sizes and SHA-256
hashes (lyssna.download.fetch, which resumes a partial file and only puts a file in place
after its hash matched), into `STATE_DIR/dictation/models/<name>/`.

Each `ModelSet` also carries what its license asks the app to show: the model's name and
maker, the license and where to read it. S1-mini's license requires that it is always called
"S1-mini" by "Superwhisper", and its LICENSE and NOTICE files are downloaded next to it."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from .. import config
from ..download import DownloadError, fetch

log = logging.getLogger("lyssna.dictation.models")


def models_dir() -> Path:
    return config.STATE_DIR / "dictation" / "models"


class ModelFile(NamedTuple):
    name: str
    url: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ModelSet:
    """One model: the files it needs and what its license asks us to show."""

    name: str  # folder name under models_dir()
    label: str  # the model's own name, as its license wants it written
    maker: str  # who made it, for "<label> by <maker>"
    files: tuple[ModelFile, ...]
    license: str
    license_url: str
    source_url: str  # the model card

    @property
    def directory(self) -> Path:
        return models_dir() / self.name

    def path(self, filename: str) -> Path:
        return self.directory / filename

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    def present(self) -> bool:
        """True when every file is in place. Files only reach their final name after their hash
        was checked, so existence is enough."""
        return all(self.path(f.name).is_file() for f in self.files)

    def delete_files(self) -> int:
        """Delete the files this set lists (each with its partial `.part`), and nothing else, then
        its folder if that is left empty. Only inside models_dir(). Returns the bytes freed."""
        root = models_dir().resolve()
        directory = self.directory.resolve()
        if root not in directory.parents:
            log.warning("not deleting %s: outside %s", directory, root)
            return 0
        freed = 0
        for f in self.files:
            dest = directory / f.name
            for p in (dest, dest.with_name(dest.name + ".part")):
                try:
                    size = p.stat().st_size
                    p.unlink()
                    freed += size
                except FileNotFoundError:
                    pass
                except OSError as e:
                    log.warning("could not delete %s: %s", p.name, e)
        try:
            directory.rmdir()  # only when nothing else is left in it
        except OSError:
            pass
        log.info("deleted the %s files (%d bytes)", self.name, freed)
        return freed

    def credit(self) -> str:
        """The name to show in the UI and in notices, e.g. "S1-mini by Superwhisper"."""
        return f"{self.label} by {self.maker}"

    def download(self) -> ModelDownload:
        """The download for this set; one per set, shared, so starting it twice joins the run."""
        with _downloads_lock:
            if self.name not in DOWNLOADS:
                DOWNLOADS[self.name] = ModelDownload(self)
            return DOWNLOADS[self.name]


# -- the pinned files ------------------------------------------------------------------------

_PARAKEET_V2 = "https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx/resolve/0bbb45a3365852604aef28b538a8f066f4ccaa85"
_PARAKEET_V3 = "https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx/resolve/8f23f0c03c8761650bdb5b40aaf3e40d2c15f1ce"
_S1_MINI = "https://huggingface.co/superwhisper/s1-mini-GGUF/resolve/34add00a48a2e5d24e5a4ee5405a99620a3a240c"

PARAKEET_V2 = ModelSet(
    name="parakeet-tdt-0.6b-v2",
    label="Parakeet TDT 0.6B v2",
    maker="NVIDIA",
    files=(
        ModelFile("encoder-model.int8.onnx", f"{_PARAKEET_V2}/encoder-model.int8.onnx",
                  "3e0581fda6ab843888b51e56d7ee78b6d5bc3237ec113af1f732d1d5286aa155", 652_184_014),
        ModelFile("decoder_joint-model.int8.onnx", f"{_PARAKEET_V2}/decoder_joint-model.int8.onnx",
                  "a449f49acd68979d418651dd2dcb737cc0f1bf0225e009e29ee326354edbf7d3", 8_998_286),
        ModelFile("vocab.txt", f"{_PARAKEET_V2}/vocab.txt",
                  "ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d", 9_384),
        ModelFile("config.json", f"{_PARAKEET_V2}/config.json",
                  "666903c76b9798caf2c210afd4f6cd60b08a8dbf9800ec8d7a3bc0d2148ac466", 97),
    ),
    license="CC-BY-4.0",
    license_url="https://creativecommons.org/licenses/by/4.0/",
    source_url="https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2",
)

PARAKEET_V3 = ModelSet(
    name="parakeet-tdt-0.6b-v3",
    label="Parakeet TDT 0.6B v3",
    maker="NVIDIA",
    files=(
        ModelFile("encoder-model.int8.onnx", f"{_PARAKEET_V3}/encoder-model.int8.onnx",
                  "6139d2fa7e1b086097b277c7149725edbab89cc7c7ae64b23c741be4055aff09", 652_183_999),
        ModelFile("decoder_joint-model.int8.onnx", f"{_PARAKEET_V3}/decoder_joint-model.int8.onnx",
                  "eea7483ee3d1a30375daedc8ed83e3960c91b098812127a0d99d1c8977667a70", 18_202_004),
        ModelFile("vocab.txt", f"{_PARAKEET_V3}/vocab.txt",
                  "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d", 93_939),
        ModelFile("config.json", f"{_PARAKEET_V3}/config.json",
                  "666903c76b9798caf2c210afd4f6cd60b08a8dbf9800ec8d7a3bc0d2148ac466", 97),
    ),
    license="CC-BY-4.0",
    license_url="https://creativecommons.org/licenses/by/4.0/",
    source_url="https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3",
)

# Apache-2.0 plus an additional term: the model must always be identified as "S1-mini" by
# "Superwhisper", with that exact capitalization. LICENSE and NOTICE come with the weights.
S1_MINI = ModelSet(
    name="s1-mini",
    label="S1-mini",
    maker="Superwhisper",
    files=(
        ModelFile("s1-mini-q4_k_m.gguf", f"{_S1_MINI}/s1-mini-q4_k_m.gguf",
                  "3b41ebe2502cbd03e811d5d16b022f5ab551eda58d62597d152f89535003c634", 484_219_808),
        ModelFile("LICENSE", f"{_S1_MINI}/LICENSE",
                  "f715982df6ce767ae64864d74b95644e5d658aab54717dbceeb252eb3cbcb421", 12_033),
        ModelFile("NOTICE", f"{_S1_MINI}/NOTICE",
                  "6eb1e98a0d0046dd1b71da19d3b64ebccc12622e7d62e5efcad10298b4d66292", 507),
    ),
    license="Apache-2.0 with an additional naming term",
    license_url=f"{_S1_MINI.replace('/resolve/', '/blob/')}/LICENSE",
    source_url="https://huggingface.co/superwhisper/s1-mini-GGUF",
)

# Meeting notes: who spoke when (lyssna.meeting.speakers). pyannote's segmentation 3.0 finds
# speech and up to three speakers in each 10 s window; CAM++ turns a voice into an embedding so
# the windows' speakers can be matched up across the meeting. ONNX exports by the sherpa-onnx
# project (k2-fsa), mirrored on Hugging Face by its maintainer. Not part of dictation's setup.
_SEGMENTATION = "https://huggingface.co/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0/resolve/9403a6902bb58e3d5ae8c7e77c3422de279db2e0"
_EMBEDDING = "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/a8055d6daef723a6a4ecf4de233708575bf4994f"

SPEAKER_SEGMENTATION = ModelSet(
    name="pyannote-segmentation-3.0",
    label="segmentation-3.0",
    maker="pyannote",
    files=(
        ModelFile("model.onnx", f"{_SEGMENTATION}/model.onnx",
                  "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079", 5_992_913),
        ModelFile("LICENSE", f"{_SEGMENTATION}/LICENSE",
                  "14d7016ad68e7394d6e6b78d96cc2ae431c905287b89674cfdf021e79e62b8ba", 1_061),
    ),
    license="MIT",
    license_url="https://huggingface.co/pyannote/segmentation-3.0/blob/main/LICENSE",
    source_url="https://huggingface.co/pyannote/segmentation-3.0",
)

SPEAKER_EMBEDDING = ModelSet(
    name="campplus-sv-en-voxceleb-16k",
    label="CAM++ (speech_campplus_sv_en_voxceleb_16k)",
    maker="Alibaba's 3D-Speaker project",
    files=(
        ModelFile("model.onnx", f"{_EMBEDDING}/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
                  "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5", 29_596_979),
    ),
    license="Apache-2.0",
    license_url="https://github.com/modelscope/3D-Speaker/blob/main/LICENSE",
    source_url="https://www.modelscope.cn/models/iic/speech_campplus_sv_en_voxceleb_16k",
)

SPEAKERS: tuple[ModelSet, ...] = (SPEAKER_SEGMENTATION, SPEAKER_EMBEDDING)

# Swedish (lyssna.languages), only once the user adds it: KBLab's KB-Whisper small, Whisper
# fine-tuned on 50,000 hours of Swedish, as its own int8 ONNX export, run by onnx-asr like
# Parakeet; and Whisper tiny (OpenAI, MIT), int8 ONNX by onnx-community, used only to tell
# which language a recording is in before it goes to Parakeet or KB-Whisper.
_KB_WHISPER_SMALL = "https://huggingface.co/KBLab/kb-whisper-small/resolve/3564d61a42fc210ceaa55a22a96dd64478959c78"
_WHISPER_TINY = "https://huggingface.co/onnx-community/whisper-tiny/resolve/ff4177021cc41f7db950912b73ea4fdf7d01d8e7"

KB_WHISPER_SMALL = ModelSet(
    name="kb-whisper-small",
    label="KB-Whisper small",
    maker="KBLab (National Library of Sweden)",
    files=(
        ModelFile("encoder_model_int8.onnx", f"{_KB_WHISPER_SMALL}/onnx/encoder_model_int8.onnx",
                  "bb7931e5a37a93b1f924e11df63397721926011fb5091153222f49e040814280", 92_169_247),
        ModelFile("decoder_model_merged_int8.onnx", f"{_KB_WHISPER_SMALL}/onnx/decoder_model_merged_int8.onnx",
                  "d086c6efe30770ed137621c7999145cc757c171306a0e392cb7bb438ac4a08f0", 314_495_772),
        ModelFile("vocab.json", f"{_KB_WHISPER_SMALL}/vocab.json",
                  "8f680bba319e01a653d2e8a5dbc17a9157179e0576e6ce74ce0c06356c6e24f9", 835_550),
        ModelFile("added_tokens.json", f"{_KB_WHISPER_SMALL}/added_tokens.json",
                  "9715fd2243b6f06a5858b5e32950d2853f73dd5bc201aafcf76f5082a2d8acd1", 34_604),
        ModelFile("config.json", f"{_KB_WHISPER_SMALL}/config.json",
                  "140db3a6a718f234e0b6ddbd12841fde9180b97b8689840601d4f4acc8c1d4e1", 3_690),
    ),
    license="Apache-2.0",
    license_url="https://www.apache.org/licenses/LICENSE-2.0",
    source_url="https://huggingface.co/KBLab/kb-whisper-small",
)

WHISPER_TINY = ModelSet(
    name="whisper-tiny",
    label="Whisper tiny",
    maker="OpenAI",
    files=(
        ModelFile("encoder_model_int8.onnx", f"{_WHISPER_TINY}/onnx/encoder_model_int8.onnx",
                  "03ff3c99ce804f79a42afd6212c9492eb75e55625926de66f8fc192e9567d336", 10_124_977),
        ModelFile("decoder_model_merged_int8.onnx", f"{_WHISPER_TINY}/onnx/decoder_model_merged_int8.onnx",
                  "25e807a962b6349356d0ea5d0dfe530b7e5bf0e2a484aeca0359d03143faddd3", 30_719_241),
        ModelFile("vocab.json", f"{_WHISPER_TINY}/vocab.json",
                  "50d6a919f0a0601d56a04eb583c780d18553aa388254ba3158eb6a00f13e2c1a", 1_036_584),
        ModelFile("added_tokens.json", f"{_WHISPER_TINY}/added_tokens.json",
                  "9715fd2243b6f06a5858b5e32950d2853f73dd5bc201aafcf76f5082a2d8acd1", 34_604),
        ModelFile("config.json", f"{_WHISPER_TINY}/config.json",
                  "46aeea0a406afbeb563fc8e59ca10609203df4299af6a83f73752fef369efd2d", 2_243),
    ),
    license="MIT",
    license_url="https://github.com/openai/whisper/blob/main/LICENSE",
    source_url="https://huggingface.co/openai/whisper-tiny",
)

ALL: tuple[ModelSet, ...] = (PARAKEET_V2, PARAKEET_V3, S1_MINI, *SPEAKERS, KB_WHISPER_SMALL, WHISPER_TINY)


# -- downloads -------------------------------------------------------------------------------


class ModelDownload:
    """The one-time download of a model's files, on its own thread so the app can show progress
    and a waiting dictation can start as soon as it lands. Starting it twice joins the run in
    progress. Cancelling (on quit) keeps the partial file for next time."""

    def __init__(self, model: ModelSet):
        self.model = model
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._running = False  # flipped under the lock, so a late start() never misses its callback
        self._cancel = threading.Event()
        self._callbacks: list[Callable[[str], None]] = []
        self.done_bytes = 0
        self.total_bytes = model.total_bytes
        self.error = ""

    def active(self) -> bool:
        return self._running

    def progress(self) -> float | None:
        """Fraction done (0..1) while downloading, else None."""
        if not self.active():
            return None
        return min(1.0, self.done_bytes / self.total_bytes) if self.total_bytes else 0.0

    def start(self, on_done: Callable[[str], None] | None = None) -> None:
        """Begin downloading whatever is missing. on_done(error) runs on the download thread when
        it ends; error is "" on success. Reports success at once if the files are already here."""
        with self._lock:
            if not self._running:
                if self.model.present():
                    if on_done:
                        on_done("")
                    return
                self._cancel.clear()
                self.error = ""
                self.done_bytes = 0
                self._callbacks = []
                self._running = True
                self._thread = threading.Thread(target=self._run, daemon=True, name=f"lyssna-model-{self.model.name}")
                self._thread.start()
            if on_done:
                self._callbacks.append(on_done)

    def wait(self) -> str:
        """Block until the current download ends; returns its error ("" on success)."""
        t = self._thread
        if t is not None:
            t.join()
        return self.error

    def cancel(self) -> None:
        self._cancel.set()

    def _run(self) -> None:
        log.info("downloading %s into %s", self.model.name, self.model.directory)
        error = ""
        finished = 0
        try:
            for f in self.model.files:
                dest = self.model.path(f.name)
                if not dest.is_file():
                    fetch(f.url, dest, f.sha256, f.size, cancel=self._cancel, what="model",
                          on_progress=lambda n, base=finished: setattr(self, "done_bytes", base + n))
                finished += f.size
                self.done_bytes = finished
        except DownloadError as e:
            error = str(e)
        except Exception as e:  # never let the download thread die without telling anyone
            log.exception("model download crashed")
            error = f"Model download failed: {type(e).__name__}"
        if error:
            log.warning("%s download did not finish: %s", self.model.name, error)
        with self._lock:
            self.error = error
            self._running = False
            callbacks, self._callbacks = self._callbacks, []
        for cb in callbacks:
            try:
                cb(error)
            except Exception:
                log.exception("download callback failed")


DOWNLOADS: dict[str, ModelDownload] = {}
_downloads_lock = threading.Lock()


def ensure(model: ModelSet, on_progress: Callable[[float], None] | None = None) -> str:
    """Download a model if needed and wait for it (for the command line). Returns the error
    message, "" when the files are here."""
    if model.present():
        return ""
    download = model.download()
    download.start()
    if on_progress is not None:
        while download.active():
            on_progress(download.progress() or 0.0)
            threading.Event().wait(0.5)
    error = download.wait()
    if not model.present():
        return error or "The model is not downloaded yet. Try again."
    return ""
