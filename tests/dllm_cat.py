#!/usr/bin/env python3
"""DLLM-CAT: the synthetic CAT fixture (tests/cat.py, generative arm) on diffusion LLMs run in-process.

Not a server test: loads a model with transformers (venv /mnt/fourteen/ai/dllm/venv) and answers each row with the
same system/user prompts and scorer as tests/cat.py. One process per model; each --mode runs the whole fixture.

  /mnt/fourteen/ai/dllm/venv/bin/python tests/dllm_cat.py fast fp16 --modes dlm [--limit N]
  /mnt/fourteen/ai/dllm/venv/bin/python tests/dllm_cat.py nemo nf4 --modes dlm,ar

Records: results/raw/DLLMCAT-<model>-<quant>-<mode>-<stamp>.json (answers, summary, wall, tokens, NFE, VRAM).
Needs the GPU lease; the router's resting seat must be off.
"""
import argparse, datetime, json, os, sys, time, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cat  # noqa: E402

BASE = "/mnt/fourteen/ai/dllm/models/"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "results", "raw")


def load(which, quant):
    import torch
    from transformers import AutoModel, AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    path = BASE + ("Fast_dLLM_v2_1.5B" if which == "fast" else "Nemotron-Labs-Diffusion-3B")
    tok = AutoTokenizer.from_pretrained(path, trust_remote_code=True)
    kw = dict(trust_remote_code=True, device_map={"": 0}, torch_dtype=torch.float16)
    if quant == "nf4":
        kw["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                                       bnb_4bit_compute_dtype=torch.float16)
    t0 = time.time()
    cls = AutoModelForCausalLM if which == "fast" else AutoModel
    model = cls.from_pretrained(path, **kw).eval()
    return tok, model, round(time.time() - t0, 1)


def run(which, quant, mode, tok, model, rows, max_new, block, thr, load_s):
    import torch
    sysmsg = cat.system_prompt()
    answers, detail = {}, []
    wall, ntok, nfes = 0.0, 0, 0
    torch.cuda.reset_peak_memory_stats()
    # warm-up (not scored): the first call carries CUDA init
    for i, row in enumerate([rows[0]] + rows):
        msgs = [{"role": "system", "content": sysmsg}, {"role": "user", "content": cat.user_prompt(row)}]
        text = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
        ids = tok([text], return_tensors="pt").input_ids.to("cuda:0")
        err, nfe = None, None
        torch.cuda.synchronize()
        t = time.time()
        try:
            with torch.no_grad():
                if which == "fast":
                    out = model.generate(ids, tokenizer=tok, max_new_tokens=max_new, small_block_size=block,
                                         threshold=thr)
                elif mode == "ar":
                    out, nfe = model.ar_generate(ids, max_new_tokens=max_new, eos_token_id=tok.eos_token_id)
                else:
                    out, nfe = model.generate(ids, max_new_tokens=max_new, block_length=block, threshold=thr,
                                              eos_token_id=tok.eos_token_id)
            torch.cuda.synchronize()
            seq = out[0] if hasattr(out, "__getitem__") else out
            reply = tok.decode(seq[ids.shape[1]:], skip_special_tokens=True)
            n = int(len(seq) - ids.shape[1])
        except Exception as e:  # noqa: BLE001
            torch.cuda.synchronize()
            err, reply, n = type(e).__name__ + ": " + str(e)[:200], "", 0
            torch.cuda.empty_cache()
        s = time.time() - t
        if i == 0:
            continue
        wall += s
        ntok += n
        nfes += nfe if isinstance(nfe, (int, float)) else 0
        ans = cat.parse_reply(reply)
        answers[row["id"]] = (ans, bool(err))
        detail.append({"id": row["id"], "answer": ans, "reply": reply[:60].strip(), "outcome": cat.outcome(ans, row["gold"], bool(err)),
                       "error": err, "s": round(s, 2), "new_tokens": n, "nfe": nfe if isinstance(nfe, (int, float)) else None})
        if i % 50 == 0:
            print("  %s/%s %d/%d rows, %.0fs" % (which, mode, i, len(rows), wall), flush=True)
    s = cat.summarize(rows, answers)
    for name in ("all", "tail"):
        x = s[name]
        print("%-4s right %d wrong %d blank %d | abstained %d false fill %d | errors %d" %
              (name, x["right"], x["wrong"], x["blank"], x["abstain_ok"], x["false_fill"], x["error"]))
    print("by tier: " + "  ".join("%s %d/%d" % (k, v[0], v[1]) for k, v in s["by_tier"].items()))
    peak = round(torch.cuda.max_memory_allocated() / 2**20)
    print("wall %.1fs (%.3f s/row), %d new tokens, NFE total %d, peak VRAM %d MiB" % (wall, wall / len(rows), ntok, nfes, peak))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "DLLMCAT-%s-%s-%s-%s.json" % (which, quant, mode, stamp))
    json.dump({"test": "DLLM-CAT", "model": which, "quant": quant, "mode": mode, "date": stamp, "synthetic": True,
               "block": block, "threshold": thr, "max_new": max_new, "load_s": load_s, "n_rows": len(rows),
               "summary": s, "wall_s": round(wall, 1), "s_per_row": round(wall / len(rows), 3), "new_tokens": ntok,
               "nfe_total": nfes, "peak_vram_mib": peak, "answers": detail}, open(path, "w"), indent=1)
    print("wrote", path, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("which", choices=["fast", "nemo"])
    ap.add_argument("quant", choices=["fp16", "nf4"])
    ap.add_argument("--modes", default="dlm")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-new", type=int, default=32)
    ap.add_argument("--block", type=int, default=0)
    ap.add_argument("--threshold", type=float, default=0.9)
    a = ap.parse_args()
    fx = cat.load_fixture()
    rows = fx["rows"][:a.limit] if a.limit else fx["rows"]
    block = a.block or (8 if a.which == "fast" else 32)
    try:
        tok, model, load_s = load(a.which, a.quant)
        import torch
        print("loaded %s %s in %.1fs, %d MiB" % (a.which, a.quant, load_s, torch.cuda.memory_allocated() / 2**20), flush=True)
        for mode in a.modes.split(","):
            run(a.which, a.quant, mode, tok, model, rows, a.max_new, block, a.threshold, load_s)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
