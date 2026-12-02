"""The candidate cleanup models for REPORT-cleanup.md, chosen from their model cards before any
download (at most 4 besides S1-mini, each file at most 2.5 GB, all GGUF around Q4, pinned
Hugging Face commits), and a few helpers shared by the fetcher and the runner. Standard library
only."""

from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass

from common import DOWNLOADS

HF = "https://huggingface.co"


@dataclass(frozen=True)
class Candidate:
    key: str
    label: str
    repo: str
    rev: str
    file: str
    size: int  # bytes, from the Hub's file listing
    sha256: str  # from the Hub's LFS pointer
    licence: str
    base: str  # the original model's repo, whose card states languages and licence
    languages: str
    base_rev: str = ""  # set when the GGUF's own chat template is unusable: the base repo's
    # tokenizer_config.json at this commit supplies the template instead
    n_ctx: int = 8192  # llama.cpp context size used for the test

    @property
    def folder(self):
        return DOWNLOADS / f"cleanup-{self.key}"

    @property
    def path(self):
        return self.folder / self.file

    @property
    def template_path(self):
        return self.folder / "base_tokenizer_config.json"

    @property
    def url(self) -> str:
        return f"{HF}/{self.repo}/resolve/{self.rev}/{self.file}"


# Smallest first: the order of download.
CANDIDATES: list[Candidate] = [
    Candidate("eurollm-1.7b", "EuroLLM 1.7B Instruct", "mradermacher/EuroLLM-1.7B-Instruct-GGUF",
              "2951f08f66429c934c8b01a94347161362430808", "EuroLLM-1.7B-Instruct.Q4_K_M.gguf", 0, "",
              "Apache-2.0", "utter-project/EuroLLM-1.7B-Instruct", "35 languages incl. Swedish (card list)",
              "a25c7fa65fc2a644e6270b8940dbe295b51da681"),
    Candidate("euromoe-2.6b", "EuroMoE 2.6B-A0.6B Instruct 2512", "mradermacher/EuroMoE-2.6B-A0.6B-Instruct-2512-GGUF",
              "11be4a9e68eb5aba18e4c3b341cbef2d018b2da0", "EuroMoE-2.6B-A0.6B-Instruct-2512.Q4_K_M.gguf", 0, "",
              "Apache-2.0", "utter-project/EuroMoE-2.6B-A0.6B-Instruct-2512", "35 languages incl. Swedish (card list)"),
    Candidate("qwen3.5-4b", "Qwen3.5 4B", "unsloth/Qwen3.5-4B-GGUF",
              "e87f176479d0855a907a41277aca2f8ee7a09523", "Qwen3.5-4B-IQ4_XS.gguf", 0, "",
              "Apache-2.0", "Qwen/Qwen3.5-4B", "201 languages and dialects (card)"),
    Candidate("gemma-3-4b", "Gemma 3 4B it", "ggml-org/gemma-3-4b-it-GGUF",
              "d0976223747697cb51e056d85c532013931fe52e", "gemma-3-4b-it-Q4_K_M.gguf", 0, "",
              "Gemma Terms of Use (use restrictions)", "google/gemma-3-4b-it", "over 140 languages (card)"),
]
# Follow-up (one model): the smaller sibling of the pick, with the app's S1-mini context size.
CANDIDATES.append(
    Candidate("qwen3.5-2b", "Qwen3.5 2B", "unsloth/Qwen3.5-2B-GGUF",
              "f6d5376be1edb4d416d56da11e5397a961aca8ae", "Qwen3.5-2B-Q4_K_M.gguf", 0, "",
              "Apache-2.0", "Qwen/Qwen3.5-2B", "201 languages and dialects (card; Swedish not named)",
              n_ctx=4096))
BY_KEY = {c.key: c for c in CANDIDATES}

MAX_FILE = 2_500_000_000
MAX_ON_DISK = 3_100_000_000  # "about 3 GB" of new model files at any moment


def new_model_bytes() -> int:
    """Bytes of candidate model files now on disk (complete or partial)."""
    total = 0
    for p in DOWNLOADS.glob("cleanup-*/*"):
        if p.is_file():
            total += p.stat().st_size
    return total


# -- memory -------------------------------------------------------------------------------------

_libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
_RUSAGE_INFO_V4 = 4


def footprint() -> tuple[int, int, int]:
    """(current, lifetime peak) physical footprint of this process in bytes, as Activity Monitor
    shows "Memory" (Metal buffers included, but not the model file's memory-mapped pages), and
    the resident size, which also counts the mapped model weights in memory."""
    buf = (ctypes.c_uint64 * 64)()
    if _libproc.proc_pid_rusage(os.getpid(), _RUSAGE_INFO_V4, ctypes.byref(buf)) != 0:
        return 0, 0, 0
    words = list(buf)[2:]  # skip the 16-byte uuid
    return int(words[7]), int(words[28]), int(words[6])
