"""Approving a proposal is idempotent: a payment that already has a contract is never posted
again, and a second approval writes nothing.

Integration tests: they run against the local opsfin_test database (see conftest.pg_conn).
"""

import json

import pytest

from pipeline import agent

pytestmark = pytest.mark.integration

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


def query(conn, sql):
    cur = conn.cursor()
    cur.execute(sql)
    rows = cur.fetchall()
    cur.close()
    return rows


def approvals(conn):
    return query(conn, "SELECT count(*) FROM audit_log WHERE action='approve_and_post'")[0][0]


def test_first_approval_posts_the_match(pg_conn):
    seed_case_54(pg_conn)
    assert agent.approve_one(pg_conn, 54) is True
    assert query(pg_conn, "SELECT contract_id, rent_schedule_id FROM payments WHERE id=54") == [(9, 54)]
    assert query(pg_conn, "SELECT type, status FROM anomalies ORDER BY type") == [
        ("missing_rent", "resolved"), ("unmatched_payment", "resolved")]
    assert approvals(pg_conn) == 1


def test_case_54_second_approval_writes_nothing(pg_conn, capsys):
    # The screenshots show #54 approved twice: once by --apply, again by --approve 54.
    seed_case_54(pg_conn)
    assert agent.approve_one(pg_conn, 54) is True
    assert agent.approve_one(pg_conn, 54) is False
    assert approvals(pg_conn) == 1
    assert "already assigned to contract 9" in capsys.readouterr().out


def test_payment_that_already_has_a_contract_is_not_reposted(pg_conn):
    # The payment was matched to contract 3 by some other path; a stale proposal must not move it.
    seed_case_54(pg_conn, payment_contract=3)
    assert agent.approve_one(pg_conn, 54) is False
    assert query(pg_conn, "SELECT contract_id, rent_schedule_id FROM payments WHERE id=54") == [(3, None)]
    assert approvals(pg_conn) == 0


def test_apply_path_is_guarded_too(pg_conn):
    # --apply calls apply_proposal directly; the guard lives there, so both paths share it.
    seed_case_54(pg_conn)
    assert agent.apply_proposal(pg_conn, 54, 54, 9) is True
    assert agent.apply_proposal(pg_conn, 54, 54, 9) is False
    assert approvals(pg_conn) == 1
