"""
Block 2 - evals harness

Scores the engine against known-correct answers, so quality is a number, not a vibe.
This is the piece that speaks to a CPA: "categorization accuracy is X%, here are the exact
misses and why." It is also the termometer for tuning prompts: change a prompt, re-run this,
watch the number move. Optimize on evidence, not intuition.

Measures:
  1) Categorization accuracy vs data/gold_categories.csv (overall + per-class + the misses).
  2) Extraction sanity: did the LLM read the right amount, and how is confidence distributed.
  3) Optional LLM-as-judge (--judge): a second model grades a sample of extractions 1-5.

Run:
  python -m pipeline.evals
  python -m pipeline.evals --judge      # adds the LLM-as-judge pass (uses Anthropic, costs tokens)
"""

import csv
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

from pipeline.db import get_conn

DATA = Path(__file__).resolve().parent.parent / "data"
MODEL = "claude-haiku-4-5-20251001"


def load_gold():
    gold = {}
    with open(DATA / "gold_categories.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            gold[(r["source_type"], str(r["source_id"]))] = r["gold_code"]
    return gold


def fetch_predictions(cur):
    """Each categorization -> (source_type, source_id, predicted_code, confidence, raw_description)."""
    cur.execute("""
        SELECT ie.doc_type, ie.external_ref, cat.code, c.confidence,
               ie.raw_payload->>'raw_description' AS raw
        FROM categorizations c
        JOIN extractions e   ON e.id = c.extraction_id
        JOIN ingest_events ie ON ie.id = e.ingest_event_id
        LEFT JOIN categories cat ON cat.id = c.category_id
    """)
    return cur.fetchall()


def score(preds, gold):
    """Pure scoring of predictions against gold labels. No database, no printing.

    preds: (doc_type, external_ref, predicted_code, confidence, raw_description) tuples
    gold:  {(source_type, source_id as str): gold_code}

    Predictions without a gold label are skipped. Returns total, hits, accuracy (percent,
    0 when there is nothing to score), per_class {gold_code: [correct, total]} and misses.
    """
    total = hits = 0
    misses = []
    per_class = defaultdict(lambda: [0, 0])  # gold_code -> [correct, total]
    for doc_type, ext_ref, pred, conf, raw in preds:
        key = (doc_type, str(ext_ref))
        if key not in gold:
            continue
        g = gold[key]
        total += 1
        per_class[g][1] += 1
        if pred == g:
            hits += 1
            per_class[g][0] += 1
        else:
            misses.append((doc_type, ext_ref, g, pred, conf, (raw or "")[:40]))
    acc = (hits / total * 100) if total else 0
    return {"total": total, "hits": hits, "accuracy": acc,
            "per_class": dict(per_class), "misses": misses}


def categorization_report(cur, gold):
    s = score(fetch_predictions(cur), gold)
    total, hits, acc = s["total"], s["hits"], s["accuracy"]
    per_class, misses = s["per_class"], s["misses"]

    print("=" * 64)
    print("CATEGORIZATION ACCURACY")
    print("=" * 64)
    print(f"  Overall: {hits}/{total} = {acc:.1f}%\n")
    print("  Per category (correct/total):")
    for code in sorted(per_class):
        c, t = per_class[code]
        print(f"    {code:<10} {c}/{t}  ({(c/t*100 if t else 0):.0f}%)")
    if misses:
        print(f"\n  Misses ({len(misses)}) - gold vs predicted:")
        for doc_type, ref, g, pred, conf, raw in misses:
            print(f"    {doc_type} #{ref}: gold={g} pred={pred} conf={conf}  \"{raw}\"")
    else:
        print("\n  No misses.")
    return acc, misses


def extraction_report(cur):
    print("\n" + "=" * 64)
    print("EXTRACTION SANITY (payments)")
    print("=" * 64)
    cur.execute("""
        SELECT e.fields, e.confidence, ie.raw_payload
        FROM extractions e JOIN ingest_events ie ON ie.id = e.ingest_event_id
        WHERE ie.source='rentals' AND ie.doc_type='payment' AND e.model <> 'rule'
    """)
    rows = cur.fetchall()
    amount_ok = 0
    confs = []
    low = 0
    for fields, conf, payload in rows:
        f = fields if isinstance(fields, dict) else json.loads(fields)
        p = payload if isinstance(payload, dict) else json.loads(payload)
        try:
            if abs(float(f.get("amount") or 0) - float(p.get("amount") or 0)) < 1.0:
                amount_ok += 1
        except (TypeError, ValueError):
            pass
        if conf is not None:
            confs.append(float(conf))
            if float(conf) < 0.5:
                low += 1
    n = len(rows)
    avg = sum(confs) / len(confs) if confs else 0
    print(f"  Payments extracted: {n}")
    print(f"  Amount matches source: {amount_ok}/{n} ({(amount_ok/n*100 if n else 0):.0f}%)")
    print(f"  Avg confidence: {avg:.2f}")
    print(f"  Low-confidence (<0.5, flagged for review): {low}")


def llm_judge(cur, sample=8):
    print("\n" + "=" * 64)
    print(f"LLM-AS-JUDGE (sample of {sample} extractions)")
    print("=" * 64)
    try:
        import anthropic
    except ImportError:
        print("  anthropic not installed; skipping.")
        return
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("  ANTHROPIC_API_KEY not set; skipping.")
        return
    client = anthropic.Anthropic()
    cur.execute("""
        SELECT ie.raw_payload->>'raw_description', e.fields
        FROM extractions e JOIN ingest_events ie ON ie.id=e.ingest_event_id
        WHERE ie.doc_type='payment' AND e.model <> 'rule'
        ORDER BY random() LIMIT %s
    """, (sample,))
    scores = []
    for raw, fields in cur.fetchall():
        f = fields if isinstance(fields, dict) else json.loads(fields)
        prompt = (
            "Score from 1 to 5 how well this extraction captures the payment described. "
            "Reply with ONLY the number.\n\n"
            f"Raw: \"{raw}\"\nExtraction: {json.dumps(f, ensure_ascii=False)}"
        )
        resp = client.messages.create(model=MODEL, max_tokens=5,
                                      messages=[{"role": "user", "content": prompt}])
        txt = "".join(b.text for b in resp.content if b.type == "text").strip()
        try:
            scores.append(int(txt[0]))
        except (ValueError, IndexError):
            pass
    if scores:
        print(f"  Judged {len(scores)} extractions. Avg score: {sum(scores)/len(scores):.2f}/5")


def main():
    conn = get_conn()
    cur = conn.cursor()
    gold = load_gold()
    categorization_report(cur, gold)
    extraction_report(cur)
    if "--judge" in sys.argv[1:]:
        llm_judge(cur)
    print()
    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
