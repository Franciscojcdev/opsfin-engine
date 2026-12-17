"""
Block 2 - enqueue

The engine processes everything through one queue: ingest_events. The eCommerce feeds
were already queued in Block 1. This step pushes the rentals payments into the same
queue (source='rentals', doc_type='payment'), so extraction reads one uniform
inbox regardless of source. Idempotent: a payment already queued is skipped.

Run:  python -m pipeline.enqueue
"""

import json

from pipeline.db import get_conn


def enqueue_rentals(conn):
    cur = conn.cursor()
    # already-queued payment ids
    cur.execute("SELECT external_ref FROM ingest_events WHERE source='rentals' AND doc_type='payment'")
    done = {r[0] for r in cur.fetchall()}

    cur.execute("SELECT id, contract_id, paid_date, amount, method, reference, raw_description FROM payments")
    rows = cur.fetchall()
    new = []
    for pid, contract_id, paid_date, amount, method, reference, raw in rows:
        if str(pid) in done:
            continue
        payload = {
            "payment_id": pid,
            "contract_id": contract_id,
            "paid_date": paid_date.isoformat() if paid_date else None,
            "amount": float(amount),
            "method": method,
            "reference": reference,
            "raw_description": raw,
        }
        new.append(("rentals", "payment", str(pid), json.dumps(payload)))

    if new:
        cur.executemany(
            "INSERT INTO ingest_events (source, doc_type, external_ref, raw_payload) VALUES (%s,%s,%s,%s)",
            new,
        )
    conn.commit()
    print(f"Enqueued {len(new)} rentals payments (skipped {len(rows) - len(new)} already queued).")
    return len(new)


def enqueue_expenses(conn):
    cur = conn.cursor()
    cur.execute("SELECT external_ref FROM ingest_events WHERE source='rentals' AND doc_type='expense'")
    done = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT id, property_id, vendor, category_id, amount, expense_date, is_recurring, raw_description FROM expenses")
    rows = cur.fetchall()
    new = []
    for eid, prop, vendor, cat, amount, edate, recurring, raw in rows:
        if str(eid) in done:
            continue
        payload = {
            "expense_id": eid, "property_id": prop, "vendor": vendor,
            "stored_category_id": cat, "amount": float(amount),
            "expense_date": edate.isoformat() if edate else None,
            "is_recurring": recurring, "raw_description": raw,
        }
        new.append(("rentals", "expense", str(eid), json.dumps(payload)))
    if new:
        cur.executemany(
            "INSERT INTO ingest_events (source, doc_type, external_ref, raw_payload) VALUES (%s,%s,%s,%s)",
            new,
        )
    conn.commit()
    print(f"Enqueued {len(new)} expenses (skipped {len(rows) - len(new)} already queued).")
    return len(new)


if __name__ == "__main__":
    conn = get_conn()
    try:
        enqueue_rentals(conn)
        enqueue_expenses(conn)
    finally:
        conn.close()
