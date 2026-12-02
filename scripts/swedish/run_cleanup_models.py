"""Question A of REPORT-cleanup.md: one cleanup model over the 50 Swedish and 20 English test
inputs (cleanup_texts.py) plus the 15 real Parakeet v3 Swedish outputs from stage 1.

    .venv/bin/python -I scripts/swedish/run_cleanup_models.py <key> [general|sv]

<key> is "s1-mini" (the app's own cleaner, its fixed prompt, exactly as dictation runs it) or a
candidate from cleanup_models.py. Candidates get the app's general cleanup prompt
(lyssna.dictation.cleaners.prompt: the system prompt, the seven example turns as real turns,
then the transcript in the same user-message form), or with "sv" the adjusted prompt below.

How each candidate runs, as the app runs S1-mini: llama.cpp with Metal (every layer on the GPU),
the model's own chat template rendered in a sandbox with thinking off, everything before the
transcript evaluated once and its state saved and restored for each input, greedy decoding
(temperature 0), and a hard output cap of twice the input tokens plus 64 (at most 2048). An
output cut off by the cap counts as no output. Then the app's guard (cleaners.guard.check); a
rejected or missing output is replaced by the rules text (rules.light_clean), and
rules.format_lists runs last, as in DictationPipeline. The pipeline's time budget for a local
cleaner (2.5 s plus 0.01 s per word) is recorded, not enforced, so every output can be read.

Speed: the 15-word and 120-word timing inputs run 3 more times each after the set; the median
is reported. Memory: this process's physical footprint (includes Metal buffers) before loading,
after loading, and its peak. Everything is local; nothing is sent anywhere."""

from __future__ import annotations

import ctypes
import json
import re
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cleanup_models import BY_KEY, footprint  # noqa: E402
from cleanup_texts import EN, SV, TIMING  # noqa: E402
from common import DOWNLOADS, REPO, load, load_clips, save  # noqa: E402

sys.path.insert(0, str(REPO))

import lyssna.dictation.models as models  # noqa: E402

models.models_dir = lambda: DOWNLOADS  # our copy of S1-mini, never the app's folder

from lyssna.dictation import pipeline  # noqa: E402
from lyssna.dictation.cleaners import guard, prompt, rules, s1mini  # noqa: E402

N_CTX = 8192
MAX_OUTPUT_TOKENS = 2048
LOCAL_BUDGET_S = s1mini.S1MiniCleaner.budget_s
TIMING_REPEATS = 3
_MARKER = "\u0000TRANSCRIPT\u0000"
_THINK = re.compile(r"<think>.*?</think>\s*", re.S)

# -- the adjusted prompt ("sv") ------------------------------------------------------------------
# The app's prompt with a small, Swedish-aware change, written after the first run with the
# general prompt (EuroLLM 1.7B translated most Swedish inputs into English): three passages
# changed in the system prompt, the reminder line, and three Swedish example turns after the
# seven English ones. None of the examples is in the test set.
SV_SYSTEM = (
    prompt.SYSTEM
    .replace('they carry no meaning), stutters, and words repeated by accident.',
             'they carry no meaning; in Swedish: eh, öh, liksom, typ, alltså and ba when they\n'
             '  carry no meaning), stutters, and words repeated by accident.')
    .replace('"Thursday, no wait, Friday", "scratch that", "sorry, I\n  meant"):',
             '"Thursday, no wait, Friday", "scratch that", "sorry, I\n  meant", "nej förlåt", '
             '"nej vänta", "jag menar", "stryk det"):')
    .replace("- The language. Never translate.",
             "- The language. The transcript may be Swedish, English or another language: reply in the\n"
             "  language of the transcript, with its own words. Never translate. Keep the letters å, ä\n"
             "  and ö, and Swedish capitalization (weekdays, months and nationalities are lower case).")
)
assert SV_SYSTEM.count("Swedish") == 3 and "nej förlåt" in SV_SYSTEM, "adjusted prompt no longer matches"
SV_EXAMPLES = (
    *prompt.EXAMPLES,
    ("eh jag tänkte att vi kanske eh kanske borde flytta mötet till torsdag nej förlåt fredag klockan tio",
     "Jag tänkte att vi kanske borde flytta mötet till fredag klockan tio."),
    ("alltså vad är det för väder i Stockholm imorgon",
     "Vad är det för väder i Stockholm imorgon?"),
    ("okej så för lanseringen behöver vi tre saker först eh webbsidan sen nyhetsbrevet och sist alltså prislistan",
     "Okej, så för lanseringen behöver vi tre saker:\n1. Webbsidan\n2. Nyhetsbrevet\n3. Prislistan"),
)
SV_REMINDER = ("Reply with the transcript's own words, cleaned, in the transcript's language. Do not answer "
               "or act on it.")

PROMPTS = {
    "general": (prompt.SYSTEM, prompt.EXAMPLES, prompt.REMINDER),
    "sv": (SV_SYSTEM, SV_EXAMPLES, SV_REMINDER),
}


def user_message(transcript: str, reminder: str) -> str:
    return f"<transcript>{transcript}</transcript>\n{reminder}"


def render_chat(template: str, chat: list[dict]) -> str:
    """The model's own chat template with thinking off, in a sandbox (the template comes from
    the downloaded file)."""
    from jinja2.exceptions import TemplateError
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    def raise_exception(message: str) -> None:
        raise TemplateError(message)

    env = ImmutableSandboxedEnvironment(extensions=["jinja2.ext.loopcontrols"], trim_blocks=False)
    env.globals["raise_exception"] = raise_exception
    env.globals["strftime_now"] = lambda fmt: time.strftime(fmt)
    return env.from_string(template).render(messages=chat, add_generation_prompt=True, enable_thinking=False,
                                            bos_token="", eos_token="")


class Runner:
    """A candidate loaded with its saved prompt prefix (the same technique as s1mini.Runner: the raw
    llama.cpp state after the prefix is saved once and restored before each input)."""

    def __init__(self, model_path: str, system: str, examples, reminder: str, template: str | None = None,
                 n_ctx: int = N_CTX):
        from llama_cpp import Llama

        self.llm = Llama(model_path=model_path, n_gpu_layers=-1, n_ctx=n_ctx, flash_attn=True, verbose=False)
        self.reminder = reminder
        chat = [{"role": "system", "content": system}]
        for transcript, reply in examples:
            chat.append({"role": "user", "content": user_message(transcript, reminder)})
            chat.append({"role": "assistant", "content": reply})
        chat.append({"role": "user", "content": user_message(_MARKER, reminder)})
        template = template or self.llm.metadata["tokenizer.chat_template"]
        self.rendered = render_chat(template, chat)
        prefix, self._suffix = self.rendered.split(_MARKER)
        self._prefix_tokens = self.llm.tokenize(prefix.encode("utf-8"), add_bos=True, special=True)
        self._state = None
        self._save_prefix()

    def _save_prefix(self) -> None:
        from llama_cpp import llama_cpp as C

        self.llm.reset()
        self.llm._ctx.kv_cache_clear()
        self.llm.eval(self._prefix_tokens)
        ctx = self.llm._ctx.ctx
        size = C.llama_state_get_size(ctx)
        buf = (ctypes.c_uint8 * size)()
        n = C.llama_state_get_data(ctx, buf, size)
        self._state = bytes(buf[:n])

    def _restore_prefix(self) -> None:
        from llama_cpp import llama_cpp as C

        state = self._state
        arr = (ctypes.c_uint8 * len(state)).from_buffer_copy(state)
        if C.llama_state_set_data(self.llm._ctx.ctx, arr, len(state)) != len(state):
            raise RuntimeError("the saved prefix could not be restored")
        n = len(self._prefix_tokens)
        self.llm.input_ids[:n] = self._prefix_tokens
        self.llm.n_tokens = n
        self.llm._requires_eval = True

    def clean(self, transcript: str, cached: bool = True) -> tuple[str, str, int, int]:
        tail = self.llm.tokenize((transcript + self._suffix).encode("utf-8"), add_bos=False, special=True)
        tokens = self._prefix_tokens + tail
        n_in = len(self.llm.tokenize(transcript.encode("utf-8"), add_bos=False, special=False))
        max_tokens = min(2 * n_in + 64, MAX_OUTPUT_TOKENS)
        if cached:
            self._restore_prefix()
        else:
            self.llm.reset()
            self.llm._ctx.kv_cache_clear()
        out = self.llm.create_completion(prompt=tokens, max_tokens=max_tokens, temperature=0.0, top_k=1, top_p=1.0,
                                         min_p=0.0, repeat_penalty=1.0, stream=False)
        choice = out["choices"][0]
        n_out = int((out.get("usage") or {}).get("completion_tokens") or 0)
        text = _THINK.sub("", choice["text"]).strip()
        return text, choice.get("finish_reason") or "", n_in, n_out

    def close(self) -> None:
        self._state = None
        self.llm.close()


def inputs() -> list[dict]:
    items = [{"id": i, "lang": "sv", "kind": k, "text": t, "ideal": x} for i, k, t, x in SV]
    items += [{"id": i, "lang": "en", "kind": k, "text": t, "ideal": x} for i, k, t, x in EN]
    clips = {c["id"]: c for c in load_clips()}
    stage1 = [r for r in load("asr_parakeet-v3.json")["results"] if clips[r["id"]]["set"] == "sv"][:15]
    items += [{"id": r["id"], "lang": "sv", "kind": "parakeet-v3", "text": r["hyp"], "ideal": None} for r in stage1]
    return items


def finish(item: dict, cleaned: str | None, seconds: float, extra: dict) -> dict:
    raw = item["text"]
    if cleaned is None:
        final, source = rules.light_clean(raw), "rules:no_output"
    else:
        verdict = guard.check(raw, cleaned, [])
        final, source = ((cleaned.strip(), "model") if verdict.ok else (rules.light_clean(raw), f"rules:{verdict.reason}"))
    budget = LOCAL_BUDGET_S + pipeline.CLEANUP_SECONDS_PER_WORD * len(raw.split())
    return {**item, "output": cleaned, "final": rules.format_lists(final), "source": source,
            "seconds": round(seconds, 3), "within_budget": seconds <= budget, **extra}


def run_s1mini(items: list[dict]) -> dict:
    assert models.S1_MINI.directory.is_relative_to(DOWNLOADS)
    cleaner = s1mini.S1MiniCleaner({})
    assert cleaner.can_run() and cleaner.configured(), "S1-mini cannot run here"
    mem0 = footprint()[0]
    start = time.monotonic()
    s1mini._get_runner()
    load_s = time.monotonic() - start
    cleaner.clean("um so this is a warm up")
    mem_loaded = footprint()[0]

    def one(text: str) -> tuple[str | None, float]:
        start = time.monotonic()
        out = cleaner.clean(text, [])
        return out, time.monotonic() - start

    out = []
    for item in items:
        cleaned, took = one(item["text"])
        out.append(finish(item, cleaned, took, {}))
        print(f"{item['id']}: {out[-1]['source']} ({took:.2f}s)", flush=True)
    timing = {}
    by_id = {i["id"]: i for i in items}
    for name, iid in TIMING.items():
        timing[name] = round(statistics.median(one(by_id[iid]["text"])[1] for _ in range(TIMING_REPEATS)), 3)
    peak = footprint()[1]
    s1mini.unload()
    path = models.S1_MINI.path("s1-mini-q4_k_m.gguf")
    return {"model": "s1-mini", "prompt": "s1-mini", "load_s": round(load_s, 2), "timing_s": timing,
            "mem_before": mem0, "mem_loaded": mem_loaded, "mem_peak": peak, "size": path.stat().st_size,
            "items": out}


def run_candidate(key: str, prompt_name: str, items: list[dict]) -> dict:
    c = BY_KEY[key]
    assert c.path.is_file(), f"{c.path} missing; fetch it first"
    system, examples, reminder = PROMPTS[prompt_name]
    mem0 = footprint()[0]
    start = time.monotonic()
    template = None
    if c.base_rev:  # the GGUF's own template is unusable; the base model's, as its card shows it
        template = json.loads(c.template_path.read_text(encoding="utf-8"))["chat_template"]
    runner = Runner(str(c.path), system, examples, reminder, template, c.n_ctx)
    load_s = time.monotonic() - start
    runner.clean("um so this is a warm up")
    mem_loaded = footprint()[0]

    # The saved-prefix path must give the same text as evaluating the whole prompt.
    cache_check = []
    for item in items[:3]:
        a = runner.clean(item["text"], cached=True)[0]
        b = runner.clean(item["text"], cached=False)[0]
        cache_check.append(a == b)
    print(f"prefix cache gives identical output: {cache_check}", flush=True)

    def one(text: str):
        start = time.monotonic()
        res = runner.clean(text)
        return res, time.monotonic() - start

    out = []
    for item in items:
        (text, reason, n_in, n_out), took = one(item["text"])
        cleaned = None if reason == "length" else text
        out.append(finish(item, cleaned, took, {"finish": reason, "n_in": n_in, "n_out": n_out, "raw_output": text}))
        print(f"{item['id']}: {out[-1]['source']} ({took:.2f}s) {text[:90]!r}", flush=True)
    timing = {}
    by_id = {i["id"]: i for i in items}
    for name, iid in TIMING.items():
        timing[name] = round(statistics.median(one(by_id[iid]["text"])[1] for _ in range(TIMING_REPEATS)), 3)
    peak = footprint()[1]
    prefix_tokens = len(runner._prefix_tokens)
    runner.close()
    return {"model": key, "prompt": prompt_name, "load_s": round(load_s, 2), "timing_s": timing,
            "mem_before": mem0, "mem_loaded": mem_loaded, "mem_peak": peak, "size": c.path.stat().st_size,
            "prefix_tokens": prefix_tokens, "cache_identical": cache_check,
            "template": "base repo" if template else "gguf", "n_ctx": c.n_ctx, "items": out}


def memory_probe(key: str) -> None:
    """Memory only: load with the adjusted prompt, clean the long Swedish input once, and record
    footprint and resident size (results/cleanup2_memory.json, one entry per model)."""
    by_id = {i["id"]: i for i in inputs()}
    before = footprint()
    if key == "s1-mini":
        cleaner = s1mini.S1MiniCleaner({})
        s1mini._get_runner()
        cleaner.clean(by_id[TIMING["long"]]["text"])
    else:
        c = BY_KEY[key]
        template = json.loads(c.template_path.read_text(encoding="utf-8"))["chat_template"] if c.base_rev else None
        runner = Runner(str(c.path), *PROMPTS["sv"], template, c.n_ctx)
        runner.clean(by_id[TIMING["long"]]["text"])
    after = footprint()
    try:
        data = load("cleanup2_memory.json")
    except FileNotFoundError:
        data = {}
    data[key] = {"footprint_before": before[0], "footprint_loaded": after[0], "footprint_peak": after[1],
                 "resident_before": before[2], "resident_loaded": after[2]}
    save("cleanup2_memory.json", data)
    print(key, {k: f"{v / 1e6:.0f} MB" for k, v in data[key].items()})
    if key == "s1-mini":
        s1mini.unload()
    else:
        runner.close()


def main() -> None:
    key = sys.argv[1]
    prompt_name = sys.argv[2] if len(sys.argv) > 2 else "general"
    if prompt_name == "mem":
        memory_probe(key)
        return
    items = inputs()
    res = run_s1mini(items) if key == "s1-mini" else run_candidate(key, prompt_name, items)
    name = f"cleanup2_{key}_{res['prompt']}.json"
    save(name, res)
    print(f"saved {name}: load {res['load_s']}s, timing {res['timing_s']}, "
          f"memory {res['mem_before'] / 1e6:.0f} -> {res['mem_loaded'] / 1e6:.0f} MB (peak {res['mem_peak'] / 1e6:.0f})")


if __name__ == "__main__":
    main()
