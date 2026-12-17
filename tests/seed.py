"""Hand-made rows for the integration tests: the planted case #54."""

import json

PROPOSAL = {"matched_schedule_id": 54, "matched_contract_id": 9, "confidence": 0.96,
            "recommendation": "auto_approve", "rationale": "single unpaid schedule"}


def seed_case_54(conn, payment_contract=None):
    """Contract 9 owes June rent (schedule 54); payment 54 arrived with no contract, the
    rules flagged it, and the agent proposed the match."""
    cur = conn.cursor()
    cur.execute("INSERT INTO owners (id, name) OVERRIDING SYSTEM VALUE VALUES (1, 'Owner-01')")
    cur.execute("INSERT INTO tenants (id, name) OVERRIDING SYSTEM VALUE VALUES (9, 'Rios-09'), (3, 'Luna-03')")
    cur.execute("""INSERT INTO properties (id, owner_id, label) OVERRIDING SYSTEM VALUE
                   VALUES (9, 1, 'Prop-009'), (3, 1, 'Prop-003')""")
    cur.execute("""INSERT INTO contracts (id, property_id, tenant_id, start_date, end_date, monthly_rent)
                   OVERRIDING SYSTEM VALUE VALUES
                   (9, 9, 9, '2025-08-01', '2027-07-31', 180000),
                   (3, 3, 3, '2025-08-01', '2027-07-31', 180000)""")
    cur.execute("""INSERT INTO rent_schedule (id, contract_id, period, due_date, amount_due)
                   OVERRIDING SYSTEM VALUE VALUES (54, 9, '2026-06-01', '2026-06-10', 180000)""")
    cur.execute("""INSERT INTO payments (id, contract_id, paid_date, amount, raw_description)
                   OVERRIDING SYSTEM VALUE
                   VALUES (54, %s, '2026-06-08', 180000, 'TRF 00219 varios conceptos ver detalle')""",
                (payment_contract,))
    cur.execute("""INSERT INTO anomalies (source, entity_type, entity_ref, type, severity, amount_impact, status)
                   VALUES ('rentals', 'payment', '54', 'unmatched_payment', 'medium', 180000, 'escalated'),
                          ('rentals', 'rent_schedule', '54', 'missing_rent', 'high', 180000, 'open')""")
    cur.execute("""INSERT INTO audit_log (actor, action, entity_type, entity_ref, detail)
                   VALUES ('agent', 'propose_resolution', 'payment', '54', %s)""",
                (json.dumps(PROPOSAL),))
    conn.commit()
    cur.close()
