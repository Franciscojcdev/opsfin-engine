"""
Block 3 (part 1) - reconciliation + rule-based anomaly detection

Matches actual payments against the expected rent schedule (the AR ledger) and flags the
money leaks. This layer is deliberately rule-based, not an LLM: detecting a duplicate payment
or a missing rent is a job a rule does better, cheaper, and more reliably than a model. The
LLM agent (part 2) is reserved for the genuinely ambiguous cases this layer cannot resolve.

Detects: late_rent, missing_rent, underpaid_rent, duplicate_payment, unmatched_payment (hands off to the agent),
zombie_expense, miscategorization. Writes reconciliations and anomalies.

Run:
  python -m pipeline.reconcile           # detect and write
  python -m pipeline.reconcile --check    # also compare against data/ground_truth_anomalies.csv
"""

import sys
import csv
from collections import defaultdict
from pathlib import Path
from pipeline.db import get_conn

DATA = Path(__file__).resolve().parent.parent / "data"


def month(d):
    return (d.year, d.month) if d else None


def extraction_for_payment(cur):
    """payment id (as text) -> extraction id, so reconciliations can reference an extraction."""
    cur.execute("""
        SELECT ie.external_ref, e.id
        FROM ingest_events ie JOIN extractions e ON e.ingest_event_id = ie.id
        WHERE ie.source='rentals' AND ie.doc_type='payment'
    """)
    return {ref: eid for ref, eid in cur.fetchall()}


def add_anomaly(cur, source, entity_type, entity_ref, atype, severity, impact, explanation, action, status="open"):
    cur.execute(
        "INSERT INTO anomalies (source, entity_type, entity_ref, type, severity, amount_impact, "
        "explanation, suggested_action, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (source, entity_type, str(entity_ref), atype, severity, impact, explanation, action, status),
    )


def reconcile_rows(schedule, payments):
    """Pure matching of payments against the rent schedule. No database: it takes rows and
    returns what should be written, so it can be tested with a few hand-made rows.

    schedule: (schedule_id, contract_id, period, due_date, amount_due) tuples
    payments: (payment_id, contract_id, paid_date, amount) tuples; contract_id may be None

    Returns a dict with:
      anomalies:       dicts with entity_type, entity_ref, type, severity, amount_impact,
                       explanation, suggested_action, status
      reconciliations: dicts with payment_id, expected_ref, match_status, discrepancy
      counts:          matched (on time, in full), partial, late, missing, duplicate, unmatched
    """
    anomalies, recs = [], []

    def anomaly(entity_type, entity_ref, atype, severity, impact, explanation, action, status="open"):
        anomalies.append({"entity_type": entity_type, "entity_ref": entity_ref, "type": atype,
                          "severity": severity, "amount_impact": impact, "explanation": explanation,
                          "suggested_action": action, "status": status})

    def rec(payment_id, expected_ref, match_status, discrepancy):
        recs.append({"payment_id": payment_id, "expected_ref": expected_ref,
                     "match_status": match_status, "discrepancy": discrepancy})

    # index payments by (contract, month)
    pay_by = defaultdict(list)
    unmatched = []
    for pid, cid, paid, amt in payments:
        if cid is None:
            unmatched.append((pid, paid, amt))
        else:
            pay_by[(cid, month(paid))].append((pid, paid, amt))

    n_matched = n_partial = n_late = n_missing = n_dup = 0
    for sid, cid, period, due, amount_due in schedule:
        matches = pay_by.get((cid, month(period)), [])
        if not matches:
            n_missing += 1
            anomaly("rent_schedule", sid, "missing_rent", "high", amount_due,
                    f"Contract {cid}, period {period}: no payment recorded against an expected rent of {amount_due}.",
                    "Follow up on collection and contact the tenant.")
            continue
        # first match -> reconcile. Paying less than due and paying late are independent:
        # the amount sets the match status, the date decides the late_rent anomaly.
        pid, paid, amt = matches[0]
        status = "partial" if amt < amount_due else "matched"
        if status == "partial":
            n_partial += 1
            shortfall = float(amount_due) - float(amt)
            anomaly("rent_schedule", sid, "underpaid_rent", "medium", shortfall,
                    f"Contract {cid}, period {period}: paid {amt} of {amount_due}, {shortfall:.2f} still owed.",
                    "Collect the remaining balance from the tenant.")
        if paid > due:
            days = (paid - due).days
            n_late += 1
            anomaly("payment", pid, "late_rent", "medium", 0,
                    f"Payment for contract {cid} period {period} received {days} days after the due date ({due}).",
                    "Record the late payment; consider a late fee.")
        elif status == "matched":
            n_matched += 1
        disc = float(amount_due) - float(amt)
        rec(pid, f"rent_schedule:{sid}", status, disc)
        # extra matches -> duplicates
        for pid2, paid2, amt2 in matches[1:]:
            n_dup += 1
            anomaly("payment", pid2, "duplicate_payment", "high", amt2,
                    f"Second payment for contract {cid} period {period}: possible duplicate of {amt2}.",
                    "Review and, if confirmed, refund or credit the tenant.")
            rec(pid2, f"rent_schedule:{sid}", "duplicate", 0)

    # unmatched payments -> hand off to the agent (part 2)
    for pid, paid, amt in unmatched:
        anomaly("payment", pid, "unmatched_payment", "medium", amt,
                f"Payment of {amt} on {paid} with no contract assigned (ambiguous description). Needs agent review.",
                "Route to the agent to attempt a match or escalate to a human.", status="open")
        rec(pid, None, "unmatched", None)

    counts = {"matched": n_matched, "partial": n_partial, "late": n_late, "missing": n_missing,
              "duplicate": n_dup, "unmatched": len(unmatched)}
    return {"anomalies": anomalies, "reconciliations": recs, "counts": counts}


def reconcile(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM reconciliations")
    cur.execute("DELETE FROM anomalies WHERE source='rentals'")

    ext_of = extraction_for_payment(cur)

    # schedule and payments
    cur.execute("SELECT id, contract_id, period, due_date, amount_due FROM rent_schedule")
    schedule = cur.fetchall()
    cur.execute("SELECT id, contract_id, paid_date, amount FROM payments")
    payments = cur.fetchall()

    result = reconcile_rows(schedule, payments)
    for a in result["anomalies"]:
        add_anomaly(cur, "rentals", a["entity_type"], a["entity_ref"], a["type"], a["severity"],
                    a["amount_impact"], a["explanation"], a["suggested_action"], status=a["status"])
    for r in result["reconciliations"]:
        cur.execute(
            "INSERT INTO reconciliations (extraction_id, expected_ref, match_status, discrepancy) VALUES (%s,%s,%s,%s)",
            (ext_of.get(str(r["payment_id"])), r["expected_ref"], r["match_status"], r["discrepancy"]),
        )
    c = result["counts"]

    # zombie expenses: recurring charge on a property after it left management
    cur.execute("""
        SELECT e.id, e.amount, e.expense_date, e.raw_description, pr.mgmt_end_date
        FROM expenses e JOIN properties pr ON pr.id = e.property_id
        WHERE pr.under_mgmt = false AND pr.mgmt_end_date IS NOT NULL AND e.expense_date > pr.mgmt_end_date
    """)
    n_zombie = 0
    for eid, amt, edate, raw, mgmt_end in cur.fetchall():
        n_zombie += 1
        add_anomaly(cur, "rentals", "expense", eid, "zombie_expense", "high", amt,
                    f"Recurring charge '{raw}' of {amt} on {edate}, after the property left management ({mgmt_end}).",
                    "Cancel the recurring charge; the service no longer applies.")

    # miscategorization: stored category != RAG categorization
    cur.execute("""
        SELECT ie.external_ref, stored.code, ragcat.code, ie.raw_payload->>'raw_description'
        FROM ingest_events ie
        JOIN extractions e ON e.ingest_event_id = ie.id
        JOIN categorizations c ON c.extraction_id = e.id
        JOIN categories ragcat ON ragcat.id = c.category_id
        LEFT JOIN categories stored ON stored.id = (ie.raw_payload->>'stored_category_id')::int
        WHERE ie.doc_type='expense' AND stored.code IS NOT NULL AND stored.code <> ragcat.code
    """)
    n_miscat = 0
    for ext_ref, stored_code, rag_code, raw in cur.fetchall():
        n_miscat += 1
        add_anomaly(cur, "rentals", "expense", ext_ref, "miscategorization", "medium", 0,
                    f"Expense '{raw}' booked as {stored_code} but should be {rag_code} per the rules.",
                    f"Recategorize from {stored_code} to {rag_code}.")

    conn.commit()
    print(f"Reconciliation done.")
    print(f"  matched (on time): {c['matched']}")
    print(f"  partial:           {c['partial']}")
    print(f"  late_rent:         {c['late']}")
    print(f"  missing_rent:      {c['missing']}")
    print(f"  duplicate_payment: {c['duplicate']}")
    print(f"  unmatched_payment: {c['unmatched']}")
    print(f"  zombie_expense:    {n_zombie}")
    print(f"  miscategorization: {n_miscat}")
    cur.close()


def check_against_truth(conn):
    cur = conn.cursor()
    cur.execute("SELECT type, count(*) FROM anomalies WHERE source='rentals' GROUP BY type")
    detected = dict(cur.fetchall())
    truth = defaultdict(int)
    with open(DATA / "ground_truth_anomalies.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            truth[r["type"]] += 1
    # rentals-domain truth only (exclude ecommerce types)
    rentals_types = {"missing_rent", "late_rent", "underpaid_rent", "duplicate_payment",
                     "zombie_expense", "miscategorization", "hard_match"}
    print("\n" + "=" * 56)
    print("DETECTION vs GROUND TRUTH (rentals)")
    print("=" * 56)
    print(f"  {'type':<20}{'planted':>8}{'detected':>10}")
    for t in sorted(rentals_types):
        planted = truth.get(t, 0)
        # hard_match is detected as unmatched_payment by the rule layer
        det = detected.get("unmatched_payment", 0) if t == "hard_match" else detected.get(t, 0)
        print(f"  {t:<20}{planted:>8}{det:>10}")
    if detected.get("unmatched_payment", 0) > 0:
        print("\n  Note: missing_rent shows one extra vs planted, because the unmatched payment #54")
        print("  leaves its contract's period looking unpaid. Run the agent to reconcile it.")
    cur.close()


def main():
    conn = get_conn()
    reconcile(conn)
    if "--check" in sys.argv[1:]:
        check_against_truth(conn)
    conn.close()


if __name__ == "__main__":
    main()
