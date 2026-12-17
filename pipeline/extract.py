"""
Block 2 - extraction

Turns a messy free-text payment description (e.g. "TRF 00219 varios conceptos ver detalle")
into structured fields, using Claude with tool-use to force clean JSON output. Writes to the
extractions table. Low confidence on ambiguous inputs is intentional: it is the signal the
anomaly agent later uses to escalate to a human.

Design decisions worth defending:
  - Model: Haiku for extraction. It is high-volume, well-bounded work, so the cheap fast model
    is the right tool. The heavier reasoning is saved for the anomaly agent.
  - Tool-use (not free-text JSON): forcing a tool call guarantees a valid, typed structure and
    a self-reported confidence, instead of hoping the model returns clean JSON.
  - Only messy free-text sources go through the LLM. Already-structured feeds (the eCommerce
    payouts) are normalized by rule, not by an LLM. Use the model where there is real ambiguity.

Run:
  python -m pipeline.extract --mock           # no API calls, heuristic extractor, to test the flow
  python -m pipeline.extract --limit 5        # real Claude calls, only 5 rows (cheap first test)
  python -m pipeline.extract                  # real, all pending
"""

import json
import os
import re
import sys

from pipeline.db import get_conn

MODEL = "claude-haiku-4-5-20251001"   # swap/pin as needed

TOOL = {
    "name": "record_extraction",
    "description": "Return the structured fields extracted from a raw rental-payment description.",
    "input_schema": {
        "type": "object",
        "properties": {
            "counterparty": {"type": "string", "description": "who paid, as written (surname is fine)"},
            "amount": {"type": "number", "description": "amount paid"},
            "currency": {"type": "string", "description": "e.g. ARS"},
            "period_month": {"type": "string",
                             "description": "the rental month being paid as YYYY-MM if inferable, else empty string"},
            "reference": {"type": ["string", "null"], "description": "any reference/receipt code, else null"},
            "intent": {"type": "string", "enum": ["rent_payment", "expense", "refund", "other"]},
            "confidence": {"type": "number", "description": "0 to 1, how confident this extraction is"},
            "notes": {"type": "string", "description": "short note, e.g. why confidence is low"},
        },
        "required": ["counterparty", "amount", "currency", "intent", "confidence"],
    },
}

PROMPT = """You are extracting structured data from a rental-payment record from an Argentine
property-management business. Descriptions are messy Spanish free text from bank transfers or
cash receipts. Extract what you can and set a realistic confidence. If the description is vague
or does not clearly identify the payer or period, lower the confidence and explain in notes.

Known context for this record:
  amount on file: {amount} {currency}
  paid date: {paid_date}
  raw description: "{raw}"

Call record_extraction with your best structured reading."""


def pending(cur, limit=None):
    q = """
        SELECT ie.id, ie.raw_payload
        FROM ingest_events ie
        LEFT JOIN extractions e ON e.ingest_event_id = ie.id
        WHERE ie.source = 'rentals' AND ie.doc_type = 'payment' AND e.id IS NULL
        ORDER BY ie.id
    """
    if limit:
        q += f" LIMIT {int(limit)}"
    cur.execute(q)
    return cur.fetchall()


def heuristic(payload):
    """Mock extractor (no API): crude regex parse so the DB flow can be tested for free."""
    raw = payload.get("raw_description", "")
    amt_match = re.search(r"(\d{4,7})", raw.replace(".", "").replace(",", ""))
    amount = float(amt_match.group(1)) if amt_match else float(payload.get("amount") or 0)
    words = [w for w in re.findall(r"[A-Za-zÁÉÍÓÚáéíóúÑñ]{3,}", raw)
             if w.lower() not in {"transf", "transferencia", "pago", "alquiler", "alq", "recibida",
                                  "ref", "efectivo", "dto", "varios", "conceptos", "ver", "detalle", "trf"}]
    counterparty = words[0] if words else "UNKNOWN"
    vague = any(t in raw.lower() for t in ["varios", "ver detalle", "00219"])
    return {
        "counterparty": counterparty,
        "amount": amount,
        "currency": payload.get("currency", "ARS"),
        "period_month": "",
        "reference": payload.get("reference"),
        "intent": "rent_payment",
        "confidence": 0.35 if vague else 0.9,
        "notes": "heuristic mock; vague description" if vague else "heuristic mock",
        "raw_description": raw,
    }


def call_claude(client, payload):
    msg = PROMPT.format(
        amount=payload.get("amount"), currency=payload.get("currency", "ARS"),
        paid_date=payload.get("paid_date"), raw=payload.get("raw_description", ""),
    )
    resp = client.messages.create(
        model=MODEL, max_tokens=400,
        tools=[TOOL], tool_choice={"type": "tool", "name": "record_extraction"},
        messages=[{"role": "user", "content": msg}],
    )
    for block in resp.content:
        if block.type == "tool_use":
            # The tool schema has no raw_description, but categorization reads it from these
            # fields. Without it, payments were categorized from the counterparty name alone.
            return {**dict(block.input), "raw_description": payload.get("raw_description", "")}
    raise RuntimeError("No tool_use block returned")


def write_extraction(cur, ingest_id, fields, model):
    cur.execute(
        "INSERT INTO extractions (ingest_event_id, fields, confidence, model) VALUES (%s,%s,%s,%s)",
        (ingest_id, json.dumps(fields), fields.get("confidence"), model),
    )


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
            raise SystemExit("Run: pip install anthropic   (or use --mock)")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("Set ANTHROPIC_API_KEY (or use --mock).")
        client = anthropic.Anthropic()

    conn = get_conn()
    cur = conn.cursor()
    rows = pending(cur, limit)
    print(f"{len(rows)} record(s) to extract{' (mock)' if mock else ''}.")
    done = 0
    for ingest_id, payload in rows:
        payload = payload if isinstance(payload, dict) else json.loads(payload)
        fields = heuristic(payload) if mock else call_claude(client, payload)
        write_extraction(cur, ingest_id, fields, "mock" if mock else MODEL)
        conn.commit()
        done += 1
        flag = "  <-- low confidence" if (fields.get("confidence") or 0) < 0.5 else ""
        print(f"  #{ingest_id}: {fields.get('counterparty'):<10} {fields.get('amount'):>10} "
              f"conf={fields.get('confidence')}{flag}")
    print(f"\nDone. {done} extraction(s) written.")
    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
