#!/usr/bin/env python3
"""CAT-LP (synthetic): categorize payees by reading ONE token's probabilities instead of generating an answer.

Same fixture, categories, policy and scoring as tests/cat.py. The difference is the interface: each category
(and UNSURE) gets a letter, the model is asked for a single letter, and the server returns the top logprobs of
that first token (max_tokens=1). The answer is the most probable letter; its normalized probability is a
confidence. One forward pass, no JSON, no schema, no thinking, no parsing failures.

Why: a closed-set decision does not need free-form generation. This is the nearest local stand-in for a
"System 1" decision model, and the confidence lets abstention be a threshold (tau) instead of a prompt
instruction the model may ignore. The record keeps every row's letter probabilities, so the threshold sweep
printed at the end can be redone offline.

  python3 tests/cat_lp.py --selftest
  BASE_URL=http://localhost:8090 MODEL=... python3 tests/cat_lp.py [--limit N] [--tau 0.0] [--think off]

The record is written as a CAT record (extra fields: mode, tau, per_row probs), so tests/arena.py reads it.
Needs a server that returns `logprobs` on /v1/chat/completions (llama.cpp does).
"""
import argparse
import json
import math
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import cat  # noqa: E402

LETTERS = "ABCDEFGHIJKLMNO"          # 14 categories + UNSURE
CODES = dict(zip(LETTERS, list(cat.CATEGORIES) + [cat.UNSURE]))
SWEEP = (0.0, 0.5, 0.7, 0.8, 0.9, 0.95, 0.99)
MIN_MASS = 0.5                        # if the letters hold less than this of the top-k mass the reply is off-list


def system_prompt():
    cats = "\n".join("%s) %s%s" % (L, name, (": " + cat.CATEGORIES[name]) if name in cat.CATEGORIES else
                                   " (the text does not tell you what the business is)")
                     for L, name in CODES.items())
    return (
        "You assign one bank-statement payee to a budget category. Reply with ONE LETTER only, the letter of the "
        "category. Choose %s (UNSURE) when the text does not tell you what the business is. A wrong category is "
        "worse than UNSURE.\n\nCategories:\n%s\n\n"
        "Policy:\n"
        "- Classify by what the business is, which is its LAST business word: '%s Dental Software' is "
        "Software & Streaming, not Health & Pharmacy.\n"
        "- A name that lists two businesses joined by '&' takes the category of the business named first, except "
        "'Gas & Electric' and 'Natural Gas' (a utility), which are Utilities.\n"
        "- Abbreviated or cut-off words count if you can tell what they stand for.\n"
        "- A person's name, a bare brand with no business word, a check, or a payment-app handle is UNSURE."
        % (LETTERS[-1], cats, cat.POLICY_EXAMPLE_NAME))


def letter_probs(top_logprobs):
    """top_logprobs: [{'token': str, 'logprob': float}, ...] for the first generated token.
    -> ({letter: prob normalized over the letters seen}, mass of the letters in the raw top-k)."""
    raw = {}
    for t in top_logprobs or []:
        tok = (t.get("token") or "").strip().upper()
        lp = t.get("logprob")
        if len(tok) == 1 and tok in LETTERS and isinstance(lp, (int, float)):
            raw[tok] = raw.get(tok, 0.0) + math.exp(lp)        # " A" and "A" both count
    mass = sum(raw.values())
    if mass <= 0:
        return {}, 0.0
    return {k: v / mass for k, v in raw.items()}, mass


def decide(probs, mass, tau=0.0):
    """-> (answer, confidence). answer is a category, UNSURE, or None (off-list reply). Below tau -> UNSURE."""
    if not probs or mass < MIN_MASS:
        return None, 0.0
    top = max(probs, key=probs.get)
    conf = probs[top]
    if conf < tau:
        return cat.UNSURE, conf
    return CODES[top], conf


def sweep(rows, per_row, taus=SWEEP):
    """Re-score the stored probabilities at several thresholds -> {tau: summarize()['all'/'tail']}."""
    out = {}
    for tau in taus:
        answers = {}
        for r in rows:
            p = per_row.get(r["id"]) or {}
            if p.get("error"):
                answers[r["id"]] = (None, True)
            else:
                ans, _ = decide(p.get("probs") or {}, p.get("mass", 0.0), tau)
                answers[r["id"]] = (ans, False)
        out[tau] = cat.summarize(rows, answers)
    return out


def ask(a, row, sysmsg):
    body = {"model": a.model or "local", "stream": False, "max_tokens": 1, "temperature": 0.0,
            "logprobs": True, "top_logprobs": a.top_k,
            "messages": [{"role": "system", "content": sysmsg}, {"role": "user", "content": cat.user_prompt(row)}]}
    if a.think != "auto":
        body["chat_template_kwargs"] = {"enable_thinking": a.think == "on"}
    r = common.post_json(a.base_url, "chat/completions", body, api_key=a.api_key, timeout=a.timeout)
    if "error" in r:
        return {"error": r["error"], "s": r["s"]}
    d = r["data"]
    try:
        content = d["choices"][0]["logprobs"]["content"]
        top = content[0]["top_logprobs"]
    except (KeyError, IndexError, TypeError):
        return {"error": "no logprobs in reply (server does not return them?)", "s": r["s"]}
    probs, mass = letter_probs(top)
    u = d.get("usage") or {}
    return {"probs": probs, "mass": mass, "s": r["s"], "prompt_tokens": u.get("prompt_tokens"),
            "cached": (d.get("timings") or {}).get("cache_n")}


# ---------------------------------------------------------------- selftest (pure functions + a fake server)
class _Fake(BaseHTTPRequestHandler):
    """Answers 'B' (Dining Out) with p=0.9 for payees containing CAFE, else 'O' (UNSURE) with p=0.6 / 'A' 0.4."""
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["max_tokens"] == 1 and body["logprobs"] is True
        cafe = "CAFE" in body["messages"][-1]["content"]
        top = ([{"token": "B", "logprob": math.log(0.9)}, {"token": " A", "logprob": math.log(0.05)},
                {"token": "the", "logprob": math.log(0.01)}] if cafe else
               [{"token": "O", "logprob": math.log(0.6)}, {"token": "A", "logprob": math.log(0.4)}])
        out = {"choices": [{"logprobs": {"content": [{"token": top[0]["token"], "top_logprobs": top}]}}],
               "usage": {"prompt_tokens": 500}}
        raw = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def selftest():
    c = common.Checks()
    c("fifteen letters map to 14 categories plus UNSURE",
      len(CODES) == 15 and CODES["O"] == cat.UNSURE and list(CODES.values())[:-1] == list(cat.CATEGORIES))
    sp = system_prompt()
    c("prompt lists every letter and the abstain letter", all(("%s) " % L) in sp for L in LETTERS) and "Choose O" in sp)
    p, m = letter_probs([{"token": "B", "logprob": math.log(0.9)}, {"token": " a", "logprob": math.log(0.05)},
                         {"token": "Hello", "logprob": math.log(0.04)}])
    c("letter_probs normalizes over letters and merges space/case variants",
      abs(p["B"] - 0.9 / 0.95) < 1e-9 and abs(p["A"] - 0.05 / 0.95) < 1e-9 and abs(m - 0.95) < 1e-9)
    c("decide: argmax", decide(p, m)[0] == "Dining Out")
    c("decide: below tau becomes UNSURE", decide(p, m, 0.99)[0] == cat.UNSURE)
    c("decide: letter O is UNSURE", decide({"O": 0.8, "A": 0.2}, 1.0)[0] == cat.UNSURE)
    c("decide: off-list mass is None", decide(*letter_probs([{"token": "Sure", "logprob": -0.1}]))[0] is None)
    c("decide: low letter mass is None", decide({"A": 1.0}, 0.2)[0] is None)
    fx = cat.generate()
    rows = fx["rows"]
    per = {r["id"]: {"probs": {"A": 0.6, "O": 0.4}, "mass": 1.0} for r in rows}
    s = sweep(rows, per, taus=(0.0, 0.7))
    c("sweep tau 0 answers every row, tau 0.7 abstains on every row",
      s[0.0]["all"]["blank"] == 0 and s[0.7]["all"]["right"] + s[0.7]["all"]["wrong"] == 0)
    c("errored row is an error, not an abstention",
      sweep(rows[:1], {rows[0]["id"]: {"error": "x"}}, taus=(0.0,))[0.0]["all"]["error"] == 1)
    srv = HTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ns = argparse.Namespace(base_url="http://127.0.0.1:%d" % srv.server_port, model="fake", api_key="", timeout=10,
                            think="off", top_k=20)
    hit = ask(ns, {"payee": "VELTRAN CAFE", "direction": "out"}, sp)
    miss = ask(ns, {"payee": "VELTRAN", "direction": "out"}, sp)
    srv.shutdown()
    c("end to end: fake server, cafe row", decide(hit["probs"], hit["mass"])[0] == "Dining Out" and hit["prompt_tokens"] == 500)
    c("end to end: fake server, unknown row picks UNSURE", decide(miss["probs"], miss["mass"])[0] == cat.UNSURE)
    dead = ask(argparse.Namespace(base_url="http://127.0.0.1:1", model="x", api_key="", timeout=2, think="auto", top_k=5),
               {"payee": "X", "direction": "out"}, sp)
    c("dead server is an error row, never a raise", "error" in dead)
    return c.finish()


def main():
    ap = common.add_common_args(argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0]))
    ap.add_argument("--limit", type=int, default=0, help="score only the first N rows of the fixture")
    ap.add_argument("--tau", type=float, default=0.0, help="abstain (UNSURE) when top-letter probability is below this; "
                    "the record's answers use it, the printed sweep covers several")
    ap.add_argument("--top-k", type=int, default=20, help="top_logprobs requested")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.think == "auto":
        a.think = "off"                     # a thinking model would spend the one token on its trace
    fx = cat.load_fixture()
    rows = fx["rows"][:a.limit] if a.limit else fx["rows"]
    sysmsg = system_prompt()
    per_row, wall = {}, 0.0
    t0 = time.time()
    for i, row in enumerate(rows):
        r = ask(a, row, sysmsg)
        per_row[row["id"]] = r
        wall += r["s"]
        if (i + 1) % 25 == 0:
            common.say("  %d/%d rows, %.0fs" % (i + 1, len(rows), wall))
    answers, detail = {}, []
    for row in rows:
        p = per_row[row["id"]]
        err = "error" in p
        ans, conf = (None, 0.0) if err else decide(p["probs"], p["mass"], a.tau)
        answers[row["id"]] = (ans, err)
        detail.append({"id": row["id"], "answer": ans, "outcome": cat.outcome(ans, row["gold"], err), "conf": round(conf, 4),
                       "error": p.get("error"), "s": p["s"]})
    sw = sweep(rows, per_row)
    for tau, s in sw.items():
        for name in ("all", "tail"):
            x = s[name]
            common.say("tau %.2f %-4s right %3d wrong %3d blank %3d | abstained %2d false fill %2d | errors %d | wrong share %s"
                       % (tau, name, x["right"], x["wrong"], x["blank"], x["abstain_ok"], x["false_fill"], x["error"], x["wrong_share"]))
    errs = sum("error" in p for p in per_row.values())
    n = max(len(rows), 1)
    common.say("wall %.0fs (%.2fs/row), %d errors, mean prompt tokens %s" % (
        wall, wall / n, errs, round(sum(p.get("prompt_tokens") or 0 for p in per_row.values()) / n)))
    s0 = cat.summarize(rows, answers)
    common.save_results(a, "CAT", {
        "mode": "logprob-letter", "tau": a.tau, "fixture_seed": fx["seed"], "synthetic": True, "n_rows": len(rows),
        "summary": s0, "sweep": {str(k): {"all": v["all"], "tail": v["tail"]} for k, v in sw.items()},
        "wall_s": round(wall, 1), "answers": detail,
        "per_row": {k: {"probs": {l: round(p, 4) for l, p in (v.get("probs") or {}).items()}, "mass": round(v.get("mass", 0), 4),
                        "prompt_tokens": v.get("prompt_tokens"), "cached": v.get("cached"), "error": v.get("error")}
                    for k, v in per_row.items()},
        "invalid": errs > len(rows) // 4})
    return 1 if errs > len(rows) // 4 else 0


if __name__ == "__main__":
    sys.exit(main())
