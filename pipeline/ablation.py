"""
Categorization ablation: does retrieval (RAG) beat putting every rule in the prompt?

Variants, all on identical inputs:
  A  rag        the production path: Pinecone retrieves k=5 of the 6 rules, Haiku chooses.
  B  all_rules  same prompt, tool and model, but all 6 rules in the prompt, no retrieval.
  C  majority   always predicts the dev-set majority class (INC-RENT). No model.

Sets:
  dev      data/gold_categories.csv (88 records from the generator). The only set that
           prompts or rules may be tuned on, and any tuning is logged.
  holdout  data/gold_holdout.csv (50 cases). Test only.

Inputs are frozen before any variant runs. Payment-type records go through the real
extractor once (cached in results/ablation/extractions.json); expenses get intent
"expense" by rule, as in production. A and B then read exactly the same inputs.

A and B call the production functions (categorize.categorize_claude and
extract.call_claude) through RecordingClient, which only adds the temperature and
records tokens and latency. The prompt, tool and max_tokens are the production ones.

Pre-registered hypotheses and the size of difference that counts as relevant are in
results/ablation/HYPOTHESES.md, committed before the first run and copied into REPORT.md.

Run:
  python -m pipeline.ablation --estimate   # counts calls and estimates cost, no API calls
  python -m pipeline.ablation              # 3 runs per variant, writes results/ablation/
  # before/after check of the raw_description fix, variant A on dev, one run each:
  python -m pipeline.ablation --variants A --sets dev --runs 1 --pre-fix --out results/ablation/fix_check/before
  python -m pipeline.ablation --variants A --sets dev --runs 1 --out results/ablation/fix_check/after
"""

import argparse
import csv
import hashlib
import json
import math
import platform
import random
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from pipeline import categorize as cat
from pipeline import extract as ex
from rag import store
from rag.rules import RULES

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "results" / "ablation"
EXTRACT_CACHE = OUT / "extractions.json"   # shared by every run, so all see the same inputs
HYPOTHESES = OUT / "HYPOTHESES.md"
RUN_NOTES = OUT / "RUN_NOTES.md"           # setup facts (index rebuild, client reuse), dated

SEED = 42
RUNS = 3
TEMPERATURE = 0.0
K = 5                      # same k as production (categorize.main)
MAJORITY = "INC-RENT"      # majority class of the dev set, never of the holdout
# USD per million tokens for claude-haiku-4-5, Anthropic first-party pricing (Nov 2026).
PRICE_IN, PRICE_OUT = 1.00, 5.00
# Expected extractor intent per gold class, for the intent check.
EXPECTED_INTENT = {"INC-RENT": "rent_payment", "INC-COMM": "other"}


# ------------------------------------------------------------------ inputs
def _read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_cases():
    """Both sets as a list of dicts with the same keys."""
    for name in ("payments.csv", "expenses.csv"):
        if not (DATA / name).exists():
            raise SystemExit(f"Missing data/{name}. Run: python scripts/generate_data.py")
    gold = {(r["source_type"], r["source_id"]): r["gold_code"]
            for r in _read(DATA / "gold_categories.csv")}
    cases = []
    for r in _read(DATA / "payments.csv"):
        cases.append({"set": "dev", "case_id": f"payment-{r['id']}", "doc_type": "payment",
                      "raw": r["raw_description"], "counterparty": None, "amount": float(r["amount"]),
                      "paid_date": r["paid_date"], "gold": gold[("payment", r["id"])]})
    for r in _read(DATA / "expenses.csv"):
        cases.append({"set": "dev", "case_id": f"expense-{r['id']}", "doc_type": "expense",
                      "raw": r["raw_description"], "counterparty": r["vendor"], "amount": float(r["amount"]),
                      "paid_date": None, "gold": gold[("expense", r["id"])]})
    for r in _read(DATA / "gold_holdout.csv"):
        cases.append({"set": "holdout", "case_id": r["case_id"], "doc_type": r["doc_type"],
                      "raw": r["raw_description"], "counterparty": r["counterparty"],
                      "amount": float(r["amount"]), "paid_date": None, "gold": r["gold_code"]})
    return cases


def expense_fields(c):
    """Same structure categorize.ensure_expense_extractions builds in production."""
    return {"counterparty": c["counterparty"], "amount": c["amount"], "currency": "ARS",
            "intent": "expense", "reference": None, "raw_description": c["raw"],
            "confidence": 1.0, "notes": "structured expense (rule-based extraction)"}


def payload_for(c):
    return {"amount": c["amount"], "currency": "ARS",
            "paid_date": c["paid_date"] or "unknown", "raw_description": c["raw"]}


# ------------------------------------------------------------------ instrumented client
class RecordingClient:
    """Wraps anthropic.Anthropic so production functions can be called unchanged.
    Adds the fixed temperature and records usage and latency of the last call."""

    def __init__(self, client, temperature):
        self._client = client
        self.temperature = temperature
        self.messages = self      # so wrapper.messages.create(...) works
        self.last = None

    def create(self, **kwargs):
        kwargs["temperature"] = self.temperature
        t0 = time.perf_counter()
        resp = self._client.messages.create(**kwargs)
        self.last = {"seconds": time.perf_counter() - t0, "model": resp.model,
                     "input_tokens": resp.usage.input_tokens,
                     "output_tokens": resp.usage.output_tokens}
        return resp


# ------------------------------------------------------------------ metrics
def metrics(golds, preds, labels):
    """Accuracy, macro-F1 and per-class precision/recall/F1 over the gold classes of a set.
    A prediction outside those classes still counts as a miss for the gold class."""
    n = len(golds)
    acc = sum(g == p for g, p in zip(golds, preds)) / n if n else 0.0
    per = {}
    for lab in labels:
        tp = sum(g == lab and p == lab for g, p in zip(golds, preds))
        fp = sum(g != lab and p == lab for g, p in zip(golds, preds))
        fn = sum(g == lab and p != lab for g, p in zip(golds, preds))
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[lab] = {"precision": prec, "recall": rec, "f1": f1, "support": tp + fn}
    macro = sum(v["f1"] for v in per.values()) / len(per) if per else 0.0
    return {"accuracy": acc, "macro_f1": macro, "per_class": per}


def pct(values, q):
    """Nearest-rank percentile."""
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, round(q / 100 * len(s)) - 1))]


def wilson(k, n, z=1.96):
    """Wilson score 95% interval for k successes in n trials. Unlike the normal
    approximation it stays inside [0, 1] and is not zero-width at 0/n or n/n."""
    if n == 0:
        return [0.0, 0.0]
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [max(0.0, centre - half), min(1.0, centre + half)]


def per_case(vr):
    """One prediction per case: the most common label over its runs (ties go to the
    earliest run). Cases are the independent units; repeated runs of the same case are not."""
    by_case = defaultdict(list)
    for r in sorted(vr, key=lambda r: r["run"]):
        by_case[r["case_id"]].append(r["pred"])
    out = {}
    for cid, preds in by_case.items():
        counts = Counter(preds)
        top = max(counts.values())
        out[cid] = next(p for p in preds if counts[p] == top)
    return out


# ------------------------------------------------------------------ estimate (no API)
def estimate(cases, runs=RUNS, n_llm_variants=2, n_rag=1):
    """Upper-bound token estimate from the real prompt text (about 3.5 characters per token,
    plus ~350 tokens of tool-use overhead per call). No API calls."""
    overhead = 350
    tool_chars = len(json.dumps(cat.TOOL)) + len(json.dumps(ex.TOOL))
    all_hits = [(r["code"], r["text"], 1.0) for r in RULES]
    cat_in = ext_in = 0
    n_pay = 0
    for c in cases:
        f = expense_fields(c) if c["doc_type"] == "expense" else {"intent": "other", "raw_description": c["raw"],
                                                                   "counterparty": c["raw"][:12], "amount": c["amount"]}
        prompt = cat.PROMPT.format(rules=cat.render_rules(all_hits), intent=f["intent"],
                                   desc=f["raw_description"], vendor=f["counterparty"], amount=f["amount"])
        cat_in += (len(prompt) + len(json.dumps(cat.TOOL))) / 3.5 + overhead
        if c["doc_type"] == "payment":
            n_pay += 1
            p = payload_for(c)
            ext_in += (len(ex.PROMPT.format(amount=p["amount"], currency="ARS", paid_date=p["paid_date"],
                                            raw=p["raw_description"])) + len(json.dumps(ex.TOOL))) / 3.5 + overhead
    n_cat_calls = runs * n_llm_variants * len(cases)
    in_tok = runs * n_llm_variants * cat_in + ext_in
    out_typ = n_cat_calls * 80 + n_pay * 120
    out_max = n_cat_calls * 300 + n_pay * 400
    by_set = Counter(c["set"] for c in cases)
    print(f"Cases: {dict(by_set)}  ({n_pay} payment-type records go through the extractor once)")
    print(f"Calls: {n_pay} extraction + {n_cat_calls} categorization "
          f"({runs} runs x {n_llm_variants} variants x {len(cases)}) = {n_pay + n_cat_calls} model calls")
    print(f"Pinecone queries (variant A only): {runs * n_rag * len(cases)}")
    print(f"Input tokens (upper bound, B's prompt used for A too): ~{in_tok:,.0f}")
    print(f"Output tokens: ~{out_typ:,.0f} typical, {out_max:,.0f} if every call hit max_tokens")
    lo = in_tok / 1e6 * PRICE_IN + out_typ / 1e6 * PRICE_OUT
    hi = in_tok / 1e6 * PRICE_IN + out_max / 1e6 * PRICE_OUT
    print(f"Estimated cost at ${PRICE_IN}/${PRICE_OUT} per M tokens: ~${lo:.2f} typical, ${hi:.2f} worst case")
    print(f"(tool definitions alone: ~{tool_chars / 3.5:,.0f} tokens; Pinecone usage not priced here)")


# ------------------------------------------------------------------ run
def freeze_inputs(cases, rc):
    """Extract payment-type records once and cache, so every variant and run sees the same input."""
    path = EXTRACT_CACHE
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for c in cases:
        key = f"{c['set']}:{c['case_id']}"
        if c["doc_type"] == "expense":
            cache[key] = {"fields": expense_fields(c), "usage": None}
        elif key not in cache:
            fields = ex.call_claude(rc, payload_for(c))
            cache[key] = {"fields": fields, "usage": rc.last}
            print(f"  extracted {key}: intent={fields.get('intent')}")
        if not cache[key]["fields"].get("raw_description"):
            raise SystemExit(f"{key}: extraction without raw_description (pre-fix extractor or stale cache)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return cache


def as_before_fix(fields):
    """What categorization received before commit cdff49d: the extractor output without
    raw_description. The extraction call is the same, so dropping the key reproduces it."""
    return {k: v for k, v in fields.items() if k != "raw_description"}


def run_one(variant, fields, rc):
    """Returns (prediction, confidence, retrieved codes, retrieval seconds, usage)."""
    query = (fields.get("raw_description") or "") + " " + str(fields.get("counterparty") or "")
    t_ret = 0.0
    if variant == "A":
        t0 = time.perf_counter()
        hits = store.search(query, k=K)
        t_ret = time.perf_counter() - t0
    else:
        hits = [(r["code"], r["text"], 1.0) for r in RULES]
    try:
        out = cat.categorize_claude(rc, fields, hits)
        return out.get("category_code"), out.get("confidence"), [h[0] for h in hits], t_ret, rc.last
    except Exception as e:  # noqa: BLE001 - any failure is recorded, counted as a miss, reported
        return f"ERROR:{type(e).__name__}", None, [h[0] for h in hits], t_ret, None


def git_state():
    """Commit hash and whether the tree was clean when the run started. Paths under results/
    are ignored, because earlier runs write there; anything else uncommitted makes it dirty."""
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    dirty = [ln for ln in git("status", "--porcelain").splitlines() if not ln[3:].startswith("results/")]
    return {"commit": git("rev-parse", "HEAD").strip(), "tree_clean": not dirty, "uncommitted": dirty}


def mcnemar(cases, rows, set_name):
    """Paired A vs B on the same cases. Each case counts as correct for a variant if the
    majority of its runs were correct. Exact two-sided binomial test on the discordant cases."""
    votes = defaultdict(list)
    for r in rows:
        if r["set"] == set_name and r["variant"] in ("A", "B"):
            votes[(r["case_id"], r["variant"])].append(r["pred"] == r["gold"])
    ids = [c["case_id"] for c in cases if c["set"] == set_name]
    ok = {(i, v): sum(votes[(i, v)]) * 2 > len(votes[(i, v)]) for i in ids for v in ("A", "B")}
    a_only = [i for i in ids if ok[(i, "A")] and not ok[(i, "B")]]
    b_only = [i for i in ids if ok[(i, "B")] and not ok[(i, "A")]]
    n, lo = len(a_only) + len(b_only), min(len(a_only), len(b_only))
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(lo + 1)) / 2 ** n) if n else 1.0
    return {"a_right_b_wrong": a_only, "b_right_a_wrong": b_only, "p_value_exact": p}


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--estimate", action="store_true", help="count calls and estimate cost, no API calls")
    ap.add_argument("--variants", default="A,B,C", help="comma list of A, B, C")
    ap.add_argument("--sets", default="dev,holdout", help="comma list of dev, holdout")
    ap.add_argument("--runs", type=int, default=RUNS)
    ap.add_argument("--pre-fix", action="store_true",
                    help="categorize payments without raw_description, as before commit cdff49d")
    ap.add_argument("--report-only", action="store_true",
                    help="rebuild results.json and REPORT.md from the predictions.csv in --out, no API calls")
    ap.add_argument("--out", default=str(OUT), help="output folder (extractions are always cached in results/ablation)")
    return ap.parse_args()


def main():
    args = parse_args()
    variants = [v for v in args.variants.split(",") if v]
    sets = [s for s in args.sets.split(",") if s]
    cases = [c for c in load_cases() if c["set"] in sets]
    if args.estimate:
        llm = [v for v in ("A", "B") if v in variants]
        estimate(cases, args.runs, len(llm), int("A" in variants))
        return
    out_dir = Path(args.out).resolve()
    git = git_state()       # before writing anything
    if args.report_only:
        report_only(cases, out_dir, git)
        return

    import anthropic
    import pinecone
    rc = RecordingClient(anthropic.Anthropic(), TEMPERATURE)
    rng = random.Random(SEED)
    out_dir.mkdir(parents=True, exist_ok=True)

    print("Freezing inputs (extractor runs once per payment-type record)...")
    frozen = freeze_inputs(cases, rc)

    rows = []
    llm_variants = [v for v in ("A", "B") if v in variants]
    for run in range(1, args.runs + 1):
        order = cases[:]
        rng.shuffle(order)                      # case order varies per run, seeded
        print(f"Run {run}/{args.runs}...")
        for c in order:
            fields = frozen[f"{c['set']}:{c['case_id']}"]["fields"]
            if args.pre_fix and c["doc_type"] == "payment":
                fields = as_before_fix(fields)
            order_v = llm_variants[:]
            rng.shuffle(order_v)                # A and B interleaved per case, seeded order
            for v in order_v:
                pred, conf, retrieved, t_ret, usage = run_one(v, fields, rc)
                rows.append({"set": c["set"], "case_id": c["case_id"], "gold": c["gold"], "variant": v,
                             "run": run, "pred": pred, "confidence": conf,
                             "retrieved": "|".join(retrieved) if v == "A" else "",
                             "retrieval_s": round(t_ret, 4),
                             "llm_s": round(usage["seconds"], 4) if usage else None,
                             "input_tokens": usage["input_tokens"] if usage else None,
                             "output_tokens": usage["output_tokens"] if usage else None,
                             "model": usage["model"] if usage else None})
    for c in (cases if "C" in variants else []):   # C is deterministic: one run is enough
        rows.append({"set": c["set"], "case_id": c["case_id"], "gold": c["gold"], "variant": "C",
                     "run": 1, "pred": MAJORITY, "confidence": None, "retrieved": "", "retrieval_s": 0,
                     "llm_s": None, "input_tokens": None, "output_tokens": None, "model": None})

    with open(out_dir / "predictions.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    results = summarize(cases, rows, frozen, sets, variants)
    if "A" in variants and "B" in variants:
        results["paired_a_vs_b"] = {s: mcnemar(cases, rows, s) for s in sets}
    results["metadata"] = {
        "git_commit": git["commit"], "git_tree_clean": git["tree_clean"],
        "git_uncommitted": git["uncommitted"], "command": " ".join(["python -m pipeline.ablation", *sys.argv[1:]]),
        "variants": variants, "sets": sets, "pre_fix": args.pre_fix,
        "date_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "model_requested": cat.MODEL, "extract_model_requested": ex.MODEL,
        "models_returned": sorted({r["model"] for r in rows if r["model"]}),
        "anthropic_sdk": anthropic.__version__, "pinecone_sdk": pinecone.__version__,
        "python": platform.python_version(), "temperature": TEMPERATURE, "seed": SEED,
        "runs": args.runs, "k": K, "embedding_model": store.EMBED_MODEL,
        "price_usd_per_mtok": {"input": PRICE_IN, "output": PRICE_OUT},
    }
    (out_dir / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    write_report(results, out_dir)
    print(f"\nWrote {out_dir}: predictions.csv, results.json, REPORT.md (extractions in {EXTRACT_CACHE})")
    if not git["tree_clean"]:
        print("WARNING: the tree was not clean; results.json lists the uncommitted files.")


def report_only(cases, out_dir, git):
    """Recompute metrics from saved predictions. The run's metadata is kept as it was;
    the regeneration is recorded next to it."""
    old = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    md = old["metadata"]
    rows = []
    with open(out_dir / "predictions.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for k in ("confidence", "retrieval_s", "llm_s"):
                r[k] = float(r[k]) if r[k] != "" else None
            for k in ("input_tokens", "output_tokens", "run"):
                r[k] = int(r[k]) if r[k] != "" else None
            r["retrieval_s"] = r["retrieval_s"] or 0.0
            r["model"] = r["model"] or None
            rows.append(r)
    cases = [c for c in cases if c["set"] in md["sets"]]
    frozen = json.loads(EXTRACT_CACHE.read_text(encoding="utf-8"))
    results = summarize(cases, rows, frozen, md["sets"], md["variants"])
    if "A" in md["variants"] and "B" in md["variants"]:
        results["paired_a_vs_b"] = {s: mcnemar(cases, rows, s) for s in md["sets"]}
    md["report_regenerated"] = {"date_utc": datetime.now(UTC).isoformat(timespec="seconds"),
                                "git_commit": git["commit"], "git_tree_clean": git["tree_clean"],
                                "git_uncommitted": git["uncommitted"]}
    results["metadata"] = md
    (out_dir / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    write_report(results, out_dir)
    print(f"Rebuilt {out_dir / 'results.json'} and REPORT.md from predictions.csv (no API calls).")


def summarize(cases, rows, frozen, sets, variants):
    out = {"class_counts": {}, "sets": {}, "intent_check": {}}
    for s in sets:
        set_cases = [c for c in cases if c["set"] == s]
        labels = sorted({c["gold"] for c in set_cases})
        out["class_counts"][s] = dict(Counter(c["gold"] for c in set_cases))
        out["sets"][s] = {}
        for v in variants:
            vr = [r for r in rows if r["set"] == s and r["variant"] == v]
            runs = sorted({r["run"] for r in vr})
            per_run = []
            for run in runs:
                rr = [r for r in vr if r["run"] == run]
                per_run.append(metrics([r["gold"] for r in rr], [r["pred"] for r in rr], labels))
            preds_by_case = defaultdict(set)
            for r in vr:
                preds_by_case[r["case_id"]].add(r["pred"])
            in_tok = sum(r["input_tokens"] or 0 for r in vr)
            out_tok = sum(r["output_tokens"] or 0 for r in vr)
            cost = in_tok / 1e6 * PRICE_IN + out_tok / 1e6 * PRICE_OUT
            n_calls = sum(1 for r in vr if r["input_tokens"] is not None)
            total_s = [r["retrieval_s"] + (r["llm_s"] or 0) for r in vr if r["llm_s"] is not None]
            maj = per_case(vr)
            gold_of = {c["case_id"]: c["gold"] for c in set_cases}
            ids = [c["case_id"] for c in set_cases if c["case_id"] in maj]
            cm = metrics([gold_of[i] for i in ids], [maj[i] for i in ids], labels)
            n_ok = sum(gold_of[i] == maj[i] for i in ids)
            for d in cm["per_class"].values():
                tp = round(d["recall"] * d["support"])
                d["recall_wilson95"] = wilson(tp, d["support"])
            out["sets"][s][v] = {
                "case_level": {"n_cases": len(ids), "correct": n_ok, "accuracy": cm["accuracy"],
                               "accuracy_wilson95": wilson(n_ok, len(ids)),
                               "macro_f1": cm["macro_f1"], "per_class": cm["per_class"]},
                "runs": len(runs),
                "accuracy": [m["accuracy"] for m in per_run],
                "macro_f1": [m["macro_f1"] for m in per_run],
                "per_class_mean": {lab: {k: sum(m["per_class"][lab][k] for m in per_run) / len(per_run)
                                         for k in ("precision", "recall", "f1")}
                                   | {"support": per_run[0]["per_class"][lab]["support"]}
                                   for lab in labels},
                "errors": sum(1 for r in vr if str(r["pred"]).startswith("ERROR")),
                "unstable_cases": sum(1 for p in preds_by_case.values() if len(p) > 1),
                "cost_usd": cost,
                "cost_usd_per_1000_records": cost / n_calls * 1000 if n_calls else 0.0,
                "latency_s": {
                    "retrieval_p50": pct([r["retrieval_s"] for r in vr if r["llm_s"] is not None], 50),
                    "retrieval_p95": pct([r["retrieval_s"] for r in vr if r["llm_s"] is not None], 95),
                    "llm_p50": pct([r["llm_s"] for r in vr if r["llm_s"] is not None], 50),
                    "llm_p95": pct([r["llm_s"] for r in vr if r["llm_s"] is not None], 95),
                    "total_p50": pct(total_s, 50), "total_p95": pct(total_s, 95),
                },
            }
    for c in cases:
        exp = EXPECTED_INTENT.get(c["gold"])
        if c["doc_type"] != "payment" or not exp:
            continue
        got = frozen[f"{c['set']}:{c['case_id']}"]["fields"].get("intent")
        key = f"{c['set']}:{c['gold']} (expected '{exp}')"
        d = out["intent_check"].setdefault(key, {"n": 0, "correct": 0, "got": Counter()})
        d["n"] += 1
        d["correct"] += got == exp
        d["got"][got] += 1
    for d in out["intent_check"].values():
        d["got"] = dict(d["got"])
    return out


def hypotheses_block():
    """The pre-registration, with the commit that last changed it, so the reader can check
    with git that it was written before the results."""
    if not HYPOTHESES.exists():
        return ["_No pre-registration file found._", ""]
    text = HYPOTHESES.read_text(encoding="utf-8")
    commit = subprocess.run(["git", "log", "-1", "--format=%h %cI", "--", str(HYPOTHESES)], cwd=ROOT,
                            capture_output=True, text=True, check=False).stdout.strip() or "not committed"
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    body = [ln.replace("# ", "### ", 1) if ln.startswith("# ") else ln for ln in text.splitlines()]
    return [f"## Pre-registration (last changed in commit {commit}, sha256 {sha})", ""] + body + [""]


def run_notes_block():
    if not RUN_NOTES.exists():
        return []
    lines = RUN_NOTES.read_text(encoding="utf-8").splitlines()
    return [ln.replace("# ", "## ", 1) if ln.startswith("# ") else ln for ln in lines] + [""]


def write_report(res, out_dir):
    md = res["metadata"]
    L = ["# Categorization ablation: RAG vs all rules in the prompt", "",
         (f"Command: `{md['command']}`. Commit `{md['git_commit'][:7]}`, tree "
          f"{'clean' if md['git_tree_clean'] else 'NOT clean (see results.json)'}."
          + (f" Report rebuilt from predictions.csv at commit `{md['report_regenerated']['git_commit'][:7]}`, no new API calls."
             if md.get("report_regenerated") else "")
          + (" **Payments categorized without raw_description (pre-fix simulation).**" if md["pre_fix"] else "")), "",
         (f"Model `{md['model_requested']}` (returned: {', '.join(md['models_returned'])}), "
          f"anthropic SDK {md['anthropic_sdk']}, pinecone SDK {md['pinecone_sdk']}, Python {md['python']}, "
          f"temperature {md['temperature']}, seed {md['seed']}, {md['runs']} runs, k={md['k']}, "
          f"embedding `{md['embedding_model']}`, run on {md['date_utc']}."), "",
         "## Cases per class", "",
         "Small classes: on a class with n cases, one error moves its recall by 1/n.", "",
         "## How to read the intervals", "",
         "Accuracy, macro-F1 and per-class metrics are computed on unique cases: each case counts once,",
         "with the label it got in most of its runs. Intervals are Wilson 95% intervals over those cases.",
         "The repeated runs are not used to narrow the interval: they send the same inputs to the same",
         "model at temperature 0, so they measure run-to-run variation (the Unstable cases column), not",
         "how the categorizer does on cases it has not seen. Counting 3 runs of 50 cases as 150 trials",
         "would make the interval look narrower than the data supports. Per-run numbers are in",
         "results.json. Macro-F1 has no interval here: it is not a single proportion.", ""]
    L = L[:4] + run_notes_block() + hypotheses_block() + L[4:]
    for s, counts in res["class_counts"].items():
        L.append(f"- **{s}** ({sum(counts.values())}): " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for s, variants in res["sets"].items():
        L += ["", f"## {s}", "",
              "| Variant | Accuracy, cases correct (Wilson 95%) | Macro-F1 | Unstable cases | Errors | Cost USD | USD / 1000 | Latency p50 / p95 s |",
              "|---|---|---|---|---|---|---|---|"]
        for v, d in variants.items():
            cl = d["case_level"]
            lo, hi = cl["accuracy_wilson95"]
            lat = d["latency_s"]
            lat_s = f"{lat['total_p50']:.2f} / {lat['total_p95']:.2f}" if lat["total_p50"] is not None else "-"
            L.append(f"| {v} | {cl['accuracy']:.3f}, {cl['correct']}/{cl['n_cases']} ({lo:.3f}-{hi:.3f}) | "
                     f"{cl['macro_f1']:.3f} | {d['unstable_cases']} | {d['errors']} | {d['cost_usd']:.4f} | "
                     f"{d['cost_usd_per_1000_records']:.3f} | {lat_s} |")
        L += ["", "| Class | n | " + " | ".join(f"{v} P / R / F1, recall Wilson 95%" for v in variants) + " |",
              "|---|---|" + "---|" * len(variants)]
        first = next(iter(variants.values()))["case_level"]["per_class"]
        for lab in sorted(first):
            cells = []
            for v, d in variants.items():
                p = d["case_level"]["per_class"][lab]
                lo, hi = p["recall_wilson95"]
                cells.append(f"{p['precision']:.2f} / {p['recall']:.2f} / {p['f1']:.2f}, {lo:.2f}-{hi:.2f}")
            L.append(f"| {lab} | {first[lab]['support']} | " + " | ".join(cells) + " |")
    for s, d in res.get("paired_a_vs_b", {}).items():
        L += ["", f"## Paired A vs B on {s} (majority of runs per case, exact McNemar)", "",
              f"- A right, B wrong: {len(d['a_right_b_wrong'])} {d['a_right_b_wrong']}",
              f"- B right, A wrong: {len(d['b_right_a_wrong'])} {d['b_right_a_wrong']}",
              f"- two-sided p = {d['p_value_exact']:.3f}"]
    L += ["", "## Extractor intent check", ""]
    for k, d in res["intent_check"].items():
        L.append(f"- {k}: {d['correct']}/{d['n']} correct; got {d['got']}")
    (out_dir / "REPORT.md").write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
