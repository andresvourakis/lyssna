"""Speed test for Qwen3.5 4B cleanup (REPORT-cleanup.md, "Speed"): which settings make it faster
without changing its output?

    .venv/bin/python -I scripts/swedish/speed_cleanup.py <variant>     # one variant per process
    .venv/bin/python -I scripts/swedish/speed_cleanup.py s1mini-<variant>
    .venv/bin/python -I scripts/swedish/speed_cleanup.py summary

Every run: Qwen3.5 4B IQ4_XS on Metal (all layers on the GPU), a 4096-token context, the adjusted
Swedish prompt (run_cleanup_models.PROMPTS["sv"]), the model's chat template with thinking off,
greedy decoding, the same output cap as before (twice the input tokens plus 64). Outputs are
streamed so the time to the first token and the generation speed can be told apart.

For each variant:
- identity: all 50 Swedish and 20 English test inputs, compared word for word with the
  baseline's output (both at temperature 0);
- timing: Swedish inputs of 15, 58, 121 and 271 words and English inputs of 16 and 120 words,
  3 runs each, median; time to first token, total time, output tokens per second;
- memory: this process's resident size and physical footprint with the model loaded.

Variants (VARIANTS below): the baseline as in the earlier runs (the fixed prompt evaluated once,
its llama.cpp state saved and restored for each dictation), the same without that cache, prompt
lookup decoding with several settings, speculative decoding with Qwen3.5 2B as the draft (a
LlamaDraftModel subclass, no library change), and settings that should not change the output
(batch size, flash attention off, 8-bit KV cache).

"s1mini-<variant>" runs S1-mini with its own fixed prompt and settings (as lyssna.dictation.
cleaners.s1mini does) with that variant's draft, against S1-mini without one."""

from __future__ import annotations

import ctypes
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cleanup_texts as texts  # noqa: E402
import numpy as np  # noqa: E402
import run_cleanup_models as rcm  # noqa: E402
from cleanup_models import BY_KEY, footprint  # noqa: E402
from common import RESULTS, load, save  # noqa: E402

from lyssna.dictation.cleaners import s1mini  # noqa: E402

N_CTX = 4096
REPEATS = 3
GGML_TYPE_Q8_0 = 8

VARIANTS: dict[str, dict] = {
    "baseline": {},
    "no-prefix-cache": {"cached": False},
    "pld-n2-k4": {"pld": (2, 4)},
    "pld-n2-k10": {"pld": (2, 10)},
    "pld-n3-k10": {"pld": (3, 10)},
    "pld-n3-k20": {"pld": (3, 20)},
    "draft-2b-k4": {"draft2b": 4},
    "own-pld-n2-k8": {"own_pld": (2, 8)},
    "own-pld-n3-k16": {"own_pld": (3, 16)},
    "own-pld-n4-k32": {"own_pld": (4, 32)},
    "own-pld-n3-k16-partial": {"own_pld": (3, 16), "partial": True},
    "own-pld-n2-k8-partial": {"own_pld": (2, 8), "partial": True},
    "own-pld-n2-k4-partial": {"own_pld": (2, 4), "partial": True},
    "own-pld-n2-k3-partial": {"own_pld": (2, 3), "partial": True},
    "own-pld-n2-k2-partial": {"own_pld": (2, 2), "partial": True},
    "own-pld-n1-k4-partial": {"own_pld": (1, 4), "partial": True},
    "batch-2048": {"llama": {"n_batch": 2048, "n_ubatch": 2048}},
    "flash-off": {"llama": {"flash_attn": False}},
    "kv-q8": {"llama": {"type_k": GGML_TYPE_Q8_0, "type_v": GGML_TYPE_Q8_0}},
}


def timing_inputs() -> dict[str, str]:
    by_id = {i: t for i, _, t, _ in texts.SV + texts.EN}
    return {"sv15": by_id[texts.TIMING["short"]], "sv58": texts.SPEED_SV60, "sv121": by_id[texts.TIMING["long"]],
            "sv271": texts.SPEED_SV250, "en16": by_id[texts.TIMING["short_en"]], "en120": by_id[texts.TIMING["long_en"]]}


def identity_inputs() -> list[tuple[str, str]]:
    return [(i, t) for i, _, t, _ in texts.SV + texts.EN]


class ModelDraft:
    """Speculative decoding with a second, smaller model: it continues the text greedily for
    `k` tokens and the main model checks them. Used through llama-cpp-python's draft_model hook
    (any callable taking the token ids so far and returning draft ids)."""

    def __init__(self, path: str, k: int):
        from llama_cpp import Llama, llama_cpp

        self.llm = Llama(model_path=path, n_gpu_layers=-1, n_ctx=N_CTX, flash_attn=True, verbose=False)
        self.k = k
        self._eog = lambda t: llama_cpp.llama_vocab_is_eog(self.llm._model.vocab, t)

    def __call__(self, input_ids, **kwargs):
        out: list[int] = []
        for tok in self.llm.generate(input_ids.tolist(), top_k=1, top_p=1.0, min_p=0.0, temp=0.0,
                                     repeat_penalty=1.0, reset=True):
            if self._eog(tok):
                break
            out.append(tok)
            if len(out) >= self.k:
                break
        return np.array(out, dtype=np.intc)


class SpeedRunner:
    """rcm.Runner with extra llama.cpp settings and a streamed, timed clean()."""

    def __init__(self, model_path: str, chat_prefix_suffix: tuple[str, str] | None, settings: dict,
                 prompt_parts=None, stop: list[str] | None = None, n_ctx: int = N_CTX):
        from llama_cpp import Llama
        from llama_cpp.llama_speculative import LlamaPromptLookupDecoding

        kwargs = {"n_gpu_layers": -1, "n_ctx": n_ctx, "flash_attn": True, "verbose": False,
                  **settings.get("llama", {})}
        if "pld" in settings:
            n, k = settings["pld"]
            kwargs["draft_model"] = LlamaPromptLookupDecoding(max_ngram_size=n, num_pred_tokens=k)
        if "draft2b" in settings:
            kwargs["draft_model"] = ModelDraft(str(BY_KEY["qwen3.5-2b"].path), settings["draft2b"])
        if "draft_model" in kwargs:
            # llama-cpp-python turns logits_all on for a draft model but sizes its logits buffer
            # from the argument, so it has to be passed too.
            kwargs["logits_all"] = True
        self.llm = Llama(model_path=model_path, **kwargs)
        self.cached = settings.get("cached", True)
        self.settings = settings
        self.stop = stop or []
        if chat_prefix_suffix is None:
            system, examples, reminder = prompt_parts
            chat = [{"role": "system", "content": system}]
            for transcript, reply in examples:
                chat.append({"role": "user", "content": rcm.user_message(transcript, reminder)})
                chat.append({"role": "assistant", "content": reply})
            chat.append({"role": "user", "content": rcm.user_message(rcm._MARKER, reminder)})
            rendered = rcm.render_chat(self.llm.metadata["tokenizer.chat_template"], chat)
            prefix, self._suffix = rendered.split(rcm._MARKER)
        else:
            prefix, self._suffix = chat_prefix_suffix
        self._prefix_tokens = self.llm.tokenize(prefix.encode("utf-8"), add_bos=True, special=True)
        self._state = None
        if self.cached:
            self._save_prefix()

    _save_prefix = rcm.Runner._save_prefix
    _restore_prefix = rcm.Runner._restore_prefix

    def clean(self, transcript: str) -> dict:
        if "own_pld" in self.settings:
            return self._clean_own(transcript)
        tail = self.llm.tokenize((transcript + self._suffix).encode("utf-8"), add_bos=False, special=True)
        tokens = self._prefix_tokens + tail
        n_in = len(self.llm.tokenize(transcript.encode("utf-8"), add_bos=False, special=False))
        max_tokens = min(2 * n_in + 64, rcm.MAX_OUTPUT_TOKENS)
        if self.cached:
            self._restore_prefix()
        else:
            self.llm.reset()
            self.llm._ctx.kv_cache_clear()
        start = time.monotonic()
        first = None
        parts, finish = [], ""
        for chunk in self.llm.create_completion(prompt=tokens, max_tokens=max_tokens, temperature=0.0, top_k=1,
                                                top_p=1.0, min_p=0.0, repeat_penalty=1.0, stop=self.stop,
                                                stream=True):
            if first is None:
                first = time.monotonic()
            parts.append(chunk["choices"][0]["text"])
            finish = chunk["choices"][0].get("finish_reason") or finish
        end = time.monotonic()
        raw = "".join(parts)
        n_out = len(self.llm.tokenize(raw.encode("utf-8"), add_bos=False, special=False))
        gen = end - (first or end)
        return {"text": rcm._THINK.sub("", raw).strip(), "finish": finish, "n_out": n_out,
                "ttft": round((first or end) - start, 4), "total": round(end - start, 4),
                "tok_s": round((n_out - 1) / gen, 1) if gen > 0 and n_out > 1 else None}

    # -- copy ahead with our own loop ------------------------------------------------------------
    # llama-cpp-python's draft_model path rolls a wrong guess back by deleting cache entries,
    # which llama.cpp cannot do for the recurrent layers of a hybrid model like Qwen3.5 (decode
    # then fails). This loop does the same greedy copy-ahead with the low-level API instead: it
    # saves the sequence's state before checking a guess and restores it when a guess is wrong.
    # No change to the library.

    def _own_init(self) -> None:
        from llama_cpp import llama_cpp as C

        self._C = C
        self._ctx = self.llm._ctx.ctx
        self._n_vocab = self.llm.n_vocab()
        self._batch = C.llama_batch_init(512, 0, 1)
        self._vocab = self.llm._model.vocab

    def _decode(self, tokens: list[int], pos0: int, all_logits: bool) -> None:
        C, b = self._C, self._batch
        for start in range(0, len(tokens), 512):
            chunk = tokens[start:start + 512]
            b.n_tokens = len(chunk)
            last = start + len(chunk) == len(tokens)
            for i, t in enumerate(chunk):
                b.token[i] = t
                b.pos[i] = pos0 + start + i
                b.n_seq_id[i] = 1
                b.seq_id[i][0] = 0
                b.logits[i] = all_logits or (last and i == len(chunk) - 1)
            if C.llama_decode(self._ctx, b) != 0:
                raise RuntimeError("llama_decode failed")

    def _argmax(self, i: int) -> int:
        ptr = self._C.llama_get_logits_ith(self._ctx, i)
        return int(np.ctypeslib.as_array(ptr, shape=(self._n_vocab,)).argmax())

    def _seq_save(self) -> tuple:
        """The sequence's state before a check. "partial": only the recurrent layers' state
        (llama.cpp's LLAMA_STATE_SEQ_FLAGS_PARTIAL_ONLY, small); otherwise the whole sequence."""
        C = self._C
        flags = C.LLAMA_STATE_SEQ_FLAGS_PARTIAL_ONLY if self.settings.get("partial") else 0
        size = C.llama_state_seq_get_size_ext(self._ctx, 0, flags)
        buf = (ctypes.c_uint8 * size)()
        n = C.llama_state_seq_get_data_ext(self._ctx, buf, size, 0, flags)
        return buf, n, flags

    def _seq_restore(self, saved, pos: int) -> None:
        """Back to the state saved at `pos` (the position of the next token to decode). After a
        partial restore the recurrent state ends before `pos`, so the attention cache can then
        be cut back to `pos` as well."""
        C = self._C
        buf, n, flags = saved
        if C.llama_state_seq_set_data_ext(self._ctx, buf, n, 0, flags) != n:
            raise RuntimeError("could not restore the sequence state")
        if flags and not C.llama_memory_seq_rm(C.llama_get_memory(self._ctx), 0, pos, -1):
            raise RuntimeError("could not cut the attention cache back")

    def _clean_own(self, transcript: str) -> dict:
        from llama_cpp.llama_speculative import LlamaPromptLookupDecoding

        if not hasattr(self, "_C"):
            self._own_init()
        n_gram, k = self.settings["own_pld"]
        C = self._C
        tail = self.llm.tokenize((transcript + self._suffix).encode("utf-8"), add_bos=False, special=True)
        n_in = len(self.llm.tokenize(transcript.encode("utf-8"), add_bos=False, special=False))
        max_tokens = min(2 * n_in + 64, rcm.MAX_OUTPUT_TOKENS)
        self._restore_prefix()
        start = time.monotonic()
        pos = len(self._prefix_tokens)
        self._decode(tail, pos, all_logits=False)
        pos += len(tail)
        ids = list(self._prefix_tokens) + tail
        gen: list[int] = []
        nxt = self._argmax(-1)
        first = time.monotonic()
        steps = accepted_total = 0
        finish = "length"
        while True:
            if C.llama_vocab_is_eog(self._vocab, nxt):
                finish = "stop"
                break
            gen.append(nxt)
            ids.append(nxt)
            if len(gen) >= max_tokens:
                break
            draft = LlamaPromptLookupDecoding.find_candidate_pred_tokens(
                np.array(ids, dtype=np.intc), n_gram, k).tolist()
            draft = draft[: max(0, max_tokens - len(gen))]
            steps += 1
            if not draft:
                self._decode([nxt], pos, all_logits=False)
                pos += 1
                nxt = self._argmax(-1)
                continue
            saved = self._seq_save()
            self._decode([nxt, *draft], pos, all_logits=True)
            preds = [self._argmax(i) for i in range(len(draft) + 1)]
            m = 0
            while m < len(draft) and preds[m] == draft[m]:
                m += 1
            accepted = draft[:m]
            # Accepted guesses, stopping at an end-of-turn token or the cap.
            stop_at = None
            for j, t in enumerate(accepted):
                if C.llama_vocab_is_eog(self._vocab, t) or len(gen) + j >= max_tokens:
                    stop_at = j
                    break
            if stop_at is not None:
                accepted = accepted[:stop_at]
            gen.extend(accepted)
            ids.extend(accepted)
            accepted_total += len(accepted)
            if stop_at is not None:
                finish = "stop" if len(gen) < max_tokens else "length"
                break
            if m == len(draft):
                pos += len(draft) + 1
                nxt = preds[m]
            else:
                # A wrong guess: back to the state before the check, then decode only what was right.
                self._seq_restore(saved, pos)
                self._decode([nxt, *accepted], pos, all_logits=False)
                pos += len(accepted) + 1
                nxt = preds[m]
        end = time.monotonic()
        raw = self.llm.detokenize(gen).decode("utf-8", errors="ignore")
        n_out = len(gen)
        gen_s = end - first
        return {"text": rcm._THINK.sub("", raw).strip(), "finish": finish, "n_out": n_out,
                "ttft": round(first - start, 4), "total": round(end - start, 4),
                "tok_s": round((n_out - 1) / gen_s, 1) if gen_s > 0 and n_out > 1 else None,
                "steps": steps, "accepted": accepted_total}

    def close(self) -> None:
        self._state = None
        self.llm.close()


def measure(runner: SpeedRunner) -> dict:
    runner.clean("um so this is a warm up")
    loaded = footprint()
    outputs = {}
    for iid, text in identity_inputs():
        outputs[iid] = runner.clean(text)["text"]
    timing = {}
    for name, text in timing_inputs().items():
        runs = [runner.clean(text) for _ in range(REPEATS)]
        timing[name] = {k: statistics.median(r[k] for r in runs if r[k] is not None) if any(
            r[k] is not None for r in runs) else None for k in ("ttft", "total", "tok_s", "n_out")}
        timing[name]["same_each_run"] = len({r["text"] for r in runs}) == 1
        print(f"  {name}: {timing[name]}", flush=True)
    return {"outputs": outputs, "timing": timing, "footprint_loaded": loaded[0], "resident_loaded": loaded[2],
            "footprint_peak": footprint()[1]}


def run_qwen(variant: str) -> None:
    settings = VARIANTS[variant]
    c = BY_KEY["qwen3.5-4b"]
    start = time.monotonic()
    runner = SpeedRunner(str(c.path), None, settings, prompt_parts=rcm.PROMPTS["sv"])
    load_s = time.monotonic() - start
    print(f"{variant}: loaded in {load_s:.1f}s, hybrid={runner.llm._is_hybrid}, "
          f"prefix {len(runner._prefix_tokens)} tokens", flush=True)
    res = measure(runner)
    runner.close()
    save(f"speed_qwen4b_{variant}.json", {"variant": variant, "settings": {k: str(v) for k, v in settings.items()},
                                          "load_s": round(load_s, 2), "prefix_tokens": len(runner._prefix_tokens),
                                          **res})


def run_s1mini(variant: str) -> None:
    """S1-mini with its own prompt and settings as the app runs it (s1mini.Runner: control line,
    rendered template, N_CTX 4096, stop at <|im_end|>, same cap), plus the variant's draft."""
    from llama_cpp import Llama

    import lyssna.dictation.models as models

    path = str(models.S1_MINI.path("s1-mini-q4_k_m.gguf"))
    probe = Llama(model_path=path, n_gpu_layers=-1, n_ctx=512, verbose=False)
    template = probe.metadata["tokenizer.chat_template"]
    probe.close()
    prefix, suffix = s1mini.render_chat(template, s1mini.messages(rcm._MARKER)).split(rcm._MARKER)
    settings = VARIANTS[variant]
    runner = SpeedRunner(path, (prefix, suffix), settings, stop=["<|im_end|>"], n_ctx=s1mini.N_CTX)
    res = measure(runner)
    runner.close()
    save(f"speed_s1mini_{variant}.json", {"variant": variant, **res})


def summary() -> None:
    rows = []
    for model in ("qwen4b", "s1mini"):
        base_path = RESULTS / f"speed_{model}_baseline.json"
        if not base_path.is_file():
            continue
        base = load(base_path.name)
        for path in sorted(RESULTS.glob(f"speed_{model}_*.json")):
            r = load(path.name)
            diff = [i for i, t in r["outputs"].items() if t != base["outputs"][i]]
            rows.append({"model": model, "variant": r["variant"], "differ": diff,
                         "timing": r["timing"], "resident_gb": round(r["resident_loaded"] / 1e9, 2),
                         "footprint_gb": round(r["footprint_loaded"] / 1e9, 2)})
            t = r["timing"]
            print(f"{model:7s} {r['variant']:16s} differ {len(diff):2d} "
                  + " ".join(f"{k} {v['total']:.2f}" for k, v in t.items())
                  + f" | ttft sv121 {t['sv121']['ttft']:.2f} tok/s sv121 {t['sv121']['tok_s']} | {rows[-1]['resident_gb']} GB")
    # Against the earlier 8192-context run of the same model and prompt.
    try:
        earlier = {i["id"]: (i.get("raw_output") or "") for i in load("cleanup2_qwen3.5-4b_sv.json")["items"]}
        base = load("speed_qwen4b_baseline.json")["outputs"]
        print("baseline (4096) vs earlier run (8192): differ",
              [i for i in base if i in earlier and base[i] != earlier[i]])
    except FileNotFoundError:
        pass
    save("speed_summary.json", rows)


def main() -> None:
    arg = sys.argv[1]
    if arg == "summary":
        summary()
    elif arg.startswith("s1mini-"):
        run_s1mini(arg.removeprefix("s1mini-"))
    else:
        run_qwen(arg)


if __name__ == "__main__":
    main()
