"""
Block 2 - RAG categorization

For each record, retrieve the most relevant client rules from Pinecone and ask Claude to
choose a category grounded in them. Writes to categorizations (method='rag').

Two design points worth defending:
  - Expenses are already structured, so their "extraction" is a rule (just structure the
    fields), not an LLM call. The LLM effort goes where the real judgment is: choosing the
    account. Use the model where it earns its cost.
  - The category decision is grounded in retrieved rules, not the model's general knowledge.
    Change the playbook (rag/rules.py) and the behavior changes, with no code edits. That is
    what makes it maintainable by an ops person.

Run:
  python -m rag.store --build                 # build the Pinecone index once (real)
  python -m pipeline.categorize --mock        # no API, keyword retrieval, test the flow free
  python -m pipeline.categorize --limit 5     # real Pinecone + Claude, 5 records
  python -m pipeline.categorize               # real, all pending
"""

import json
import os
import sys

from pipeline.db import get_conn
from pipeline.enqueue import enqueue_expenses
from rag import store
from rag.rules import VALID_CODES

MODEL = "claude-haiku-4-5-20251001"

TOOL = {
    "name": "categorize_record",
    "description": "Choose the single best category for the record, grounded in the retrieved rules.",
    "input_schema": {
        "type": "object",
        "properties": {
            "category_code": {"type": "string", "enum": VALID_CODES},
            "confidence": {"type": "number", "description": "0 to 1"},
            "rationale": {"type": "string", "description": "one short sentence, in Spanish"},
        },
        "required": ["category_code", "confidence", "rationale"],
    },
}

# Language: this prompt and the tool schema are the ones measured in the ablation
# (results/ablation), and the schema asks for the rationale in Spanish. They were not changed:
# any wording change has to be measured again with pipeline/ablation.py on real API calls.
PROMPT = """Sos un asistente de categorizacion contable para una inmobiliaria.
Categoriza el siguiente registro en UNA sola categoria, usando estas reglas del cliente
que fueron recuperadas como las mas relevantes:

{rules}

Paso 1: decidi si el registro es un INGRESO o un GASTO.
El extractor ya lo identifico como intent = "{intent}". Un intent "rent_payment" es un ingreso
por alquiler y casi siempre corresponde a INC-RENT. Un intent "expense" es un gasto y corresponde
a alguna categoria EXP-*. Un intent "refund" u "other" evalualo con las reglas.

Paso 2: dentro de ingreso o gasto, elegi el category_code correcto segun las reglas.

Registro a categorizar:
  descripcion: "{desc}"
  proveedor/contraparte: {vendor}
  monto: {amount}

Elegi el category_code y explica brevemente por que, en una oracion."""


def ensure_expense_extractions(conn):
    """Expenses are structured, so their extraction is rule-based (no LLM). Create one per
    expense ingest_event that lacks it, so categorizations can reference an extraction."""
    cur = conn.cursor()
    cur.execute("""
        SELECT ie.id, ie.raw_payload
        FROM ingest_events ie
        LEFT JOIN extractions e ON e.ingest_event_id = ie.id
        WHERE ie.source='rentals' AND ie.doc_type='expense' AND e.id IS NULL
    """)
    rows = cur.fetchall()
    for ingest_id, payload in rows:
        p = payload if isinstance(payload, dict) else json.loads(payload)
        fields = {
            "counterparty": p.get("vendor"), "amount": p.get("amount"),
            "currency": "ARS", "intent": "expense",
            "reference": None, "raw_description": p.get("raw_description"),
            "confidence": 1.0, "notes": "structured expense (rule-based extraction)",
        }
        cur.execute(
            "INSERT INTO extractions (ingest_event_id, fields, confidence, model) VALUES (%s,%s,%s,%s)",
            (ingest_id, json.dumps(fields), 1.0, "rule"),
        )
    conn.commit()
    if rows:
        print(f"Structured {len(rows)} expense extraction(s) (rule-based).")


def pending(cur, limit=None):
    q = """
        SELECT e.id, e.fields
        FROM extractions e
        LEFT JOIN categorizations c ON c.extraction_id = e.id
        WHERE c.id IS NULL
        ORDER BY e.id
    """
    if limit:
        q += f" LIMIT {int(limit)}"
    cur.execute(q)
    return cur.fetchall()


def render_rules(hits):
    return "\n".join(f"  - {code}: {text}" for code, text, _ in hits)


def categorize_mock(fields, hits):
    intent = fields.get("intent")
    if intent == "rent_payment":
        return {"category_code": "INC-RENT", "confidence": 0.9, "rationale": "mock: intent rent_payment"}
    exp_hits = [c for c, _, _ in hits if c.startswith("EXP-")]
    top_code = exp_hits[0] if (intent == "expense" and exp_hits) else (hits[0][0] if hits else "EXP-SERV")
    return {"category_code": top_code, "confidence": 0.7,
            "rationale": f"mock: closest rule {top_code}"}


def categorize_claude(client, fields, hits):
    msg = PROMPT.format(
        rules=render_rules(hits),
        intent=fields.get("intent") or "unknown",
        desc=fields.get("raw_description") or fields.get("counterparty") or "",
        vendor=fields.get("counterparty"), amount=fields.get("amount"),
    )
    resp = client.messages.create(
        model=MODEL, max_tokens=300,
        tools=[TOOL], tool_choice={"type": "tool", "name": "categorize_record"},
        messages=[{"role": "user", "content": msg}],
    )
    for b in resp.content:
        if b.type == "tool_use":
            return dict(b.input)
    raise RuntimeError("No tool_use returned")


def main():
    args = sys.argv[1:]
    mock = "--mock" in args
    limit = None
    for i, a in enumerate(args):
        if a == "--limit" and i + 1 < len(args):
            limit = int(args[i + 1])

    client = None
    if not mock:
        try:
            import anthropic
        except ImportError:
            raise SystemExit("Run: pip install anthropic  (or use --mock)")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("Set ANTHROPIC_API_KEY (or use --mock).")
        client = anthropic.Anthropic()

    conn = get_conn()
    # make sure expenses are in the pipeline
    enqueue_expenses(conn)
    ensure_expense_extractions(conn)

    cur = conn.cursor()
    cur2 = conn.cursor()
    cur.execute("SELECT code, id FROM categories")
    code_to_id = dict(cur.fetchall())

    rows = pending(cur, limit)
    print(f"{len(rows)} record(s) to categorize{' (mock)' if mock else ''}.")
    searcher = store.search_mock if mock else store.search
    done = 0
    for ext_id, fields in rows:
        f = fields if isinstance(fields, dict) else json.loads(fields)
        query = (f.get("raw_description") or "") + " " + (str(f.get("counterparty") or ""))
        hits = searcher(query, k=5)
        result = categorize_mock(f, hits) if mock else categorize_claude(client, f, hits)
        code = result.get("category_code")
        cur2.execute(
            "INSERT INTO categorizations (extraction_id, category_id, confidence, method, rationale) "
            "VALUES (%s,%s,%s,%s,%s)",
            (ext_id, code_to_id.get(code), result.get("confidence"), "rag", result.get("rationale")),
        )
        conn.commit()
        done += 1
        print(f"  ext#{ext_id}: {code:<9} conf={result.get('confidence')}  <- retrieved {hits[0][0] if hits else '-'}")
    print(f"\nDone. {done} categorization(s) written.")
    cur.close(); cur2.close(); conn.close()


if __name__ == "__main__":
    main()
