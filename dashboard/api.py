"""
Block 4/5/6 - FastAPI backend for the dashboard.

Serves metrics (GET /api/metrics) and accepts manual payment ingestion (POST /api/payments),
which is the live, in-stack ingestion path: a payment comes in, the engine extracts it with AI,
and a comprobante (receipt) is issued. n8n remains the automated ingestion path in production.

Run:  uvicorn dashboard.api:app --reload --port 8000
"""

import json
import os
from datetime import date

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from dashboard.metrics import compute
from pipeline import enqueue as enq
from pipeline import extract as ex
from pipeline.db import get_conn

app = FastAPI(title="OpsFin Metrics API")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/metrics")
def metrics():
    return compute()


class NewPayment(BaseModel):
    paid_date: str
    amount: float
    method: str | None = "transfer"
    reference: str | None = None
    raw_description: str


@app.post("/api/payments")
def ingest_payment(p: NewPayment):
    """Manual ingestion: insert the payment, run it through extraction (AI), issue a comprobante.
    Uses real Claude extraction if ANTHROPIC_API_KEY is set, otherwise a heuristic fallback."""
    conn = get_conn()
    cur = conn.cursor()

    # 1) land the raw payment
    cur.execute(
        "INSERT INTO payments (paid_date, amount, method, reference, raw_description) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING id",
        (p.paid_date, p.amount, p.method, p.reference, p.raw_description),
    )
    pid = cur.fetchone()[0]
    conn.commit()

    # 2) enqueue into the pipeline (same queue n8n would drop into)
    enq.enqueue_rentals(conn)
    cur.execute(
        "SELECT id, raw_payload FROM ingest_events "
        "WHERE source='rentals' AND doc_type='payment' AND external_ref=%s",
        (str(pid),),
    )
    ie_id, payload = cur.fetchone()
    payload = payload if isinstance(payload, dict) else json.loads(payload)

    # 3) extract with AI (real if key present, else heuristic)
    model = "heuristic"
    fields = None
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            import anthropic
            fields = ex.call_claude(anthropic.Anthropic(), payload)
            model = ex.MODEL
        except Exception:  # noqa: BLE001 - any API failure falls back to the heuristic below
            fields = None
    if fields is None:
        fields = ex.heuristic(payload)
    ex.write_extraction(cur, ie_id, fields, model)
    conn.commit()

    # 4) issue a comprobante (finally uses the invoices table)
    cur.execute("SELECT count(*) FROM invoices")
    seq = cur.fetchone()[0] + 1
    number = f"REC-{date.today().year}-{seq:04d}"
    cur.execute(
        "INSERT INTO invoices (kind, number, issue_date, amount, status) "
        "VALUES ('rent_invoice',%s,%s,%s,'issued')",
        (number, date.today().isoformat(), p.amount),
    )
    conn.commit()
    cur.close()
    conn.close()

    return {
        "payment_id": pid,
        "model": model,
        "extraction": fields,
        "comprobante": {
            "number": number, "date": date.today().isoformat(),
            "amount": p.amount, "counterparty": fields.get("counterparty"),
            "description": p.raw_description,
        },
    }
