#!/usr/bin/env python3
"""DLLM-LONG: long-output speed of Nemotron-Labs-Diffusion-3B (nf4) in dLM vs AR vs linear-spec mode.

Same prompt each time (a synthetic call transcript, summary request), max_new 256, greedy. Reports wall seconds,
new tokens, NFE, tokens/s per mode, 3 runs after one warm-up. Synthetic text only.
  /mnt/fourteen/ai/dllm/venv/bin/python tests/dllm_long.py
"""
import json, os, sys, time, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dllm_cat  # noqa: E402

TRANSCRIPT = """Agent: Thanks for calling Camelback Supply, this is Dana.
Caller: Hi, I ordered six interior slab doors last week, order 4471, and two of them arrived with a cracked stile.
Agent: I'm sorry about that. Can you tell me which sizes they are?
Caller: Two of the 30 by 80 hollow core ones. The other four are fine.
Agent: Understood. I can ship two replacements at no charge. They will leave Thursday and arrive Monday.
Caller: Monday is a problem, the installer is booked Friday. Can you do anything faster?
Agent: I can check whether the Tempe warehouse has two in stock for pickup tomorrow afternoon.
Caller: That works, my crew can pick them up. Please hold them under Marsh Builders.
Agent: Done, they are held until five tomorrow. I will also email a return label for the damaged pair.
Caller: Great. One more thing, can the invoice be split so the damaged doors are credited?
Agent: Yes, a credit memo for the two doors will post within two business days.
Caller: Thank you, that is everything.
Agent: Thanks for calling, have a good afternoon."""
PROMPT = ("Summarize this customer call for the account record: list the problem, what was agreed, who does what, "
          "and any deadline. Use short bullet points.\n\n" + TRANSCRIPT)


def main():
    import torch
    tok, model, load_s = dllm_cat.load("nemo", "nf4")
    ids = tok([tok.apply_chat_template([{"role": "user", "content": PROMPT}], tokenize=False,
                                       add_generation_prompt=True)], return_tensors="pt").input_ids.to("cuda:0")
    print("prompt tokens", ids.shape[1], flush=True)
    res = {}
    for mode in ("dlm", "ar", "spec"):
        runs = []
        for k in range(4):
            torch.cuda.synchronize(); t = time.time()
            with torch.no_grad():
                if mode == "ar":
                    out, nfe = model.ar_generate(ids, max_new_tokens=256, eos_token_id=tok.eos_token_id)
                elif mode == "spec":
                    out, nfe = model.linear_spec_generate(ids, max_new_tokens=256, block_length=32, eos_token_id=tok.eos_token_id)
                else:
                    out, nfe = model.generate(ids, max_new_tokens=256, block_length=32, threshold=0.9, eos_token_id=tok.eos_token_id)
            torch.cuda.synchronize(); s = time.time() - t
            n = int(out[0].shape[0] - ids.shape[1])
            if k:
                runs.append({"s": round(s, 2), "tokens": n, "nfe": nfe, "tok_s": round(n / s, 2)})
            if k == 3:
                txt = tok.decode(out[0][ids.shape[1]:], skip_special_tokens=True)
        res[mode] = {"runs": runs, "sample": txt[:300]}
        print(mode, json.dumps(runs), flush=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    p = os.path.join(dllm_cat.OUT, "DLLMLONG-nemo-nf4-%s.json" % stamp)
    json.dump({"test": "DLLM-LONG", "prompt_tokens": int(ids.shape[1]), "max_new": 256, "results": res,
               "peak_vram_mib": round(torch.cuda.max_memory_allocated() / 2**20)}, open(p, "w"), indent=1)
    print("wrote", p)


if __name__ == "__main__":
    main()
