"""Approving a proposal is idempotent: a payment that already has a contract is never posted
again, and a second approval writes nothing.

Integration tests: they run against the local opsfin_test database (see conftest.pg_conn).
"""

import os

import pytest
from pg import DEFAULT_TEST_DB_URL
from seed import seed_case_54

from dashboard.metrics import compute
from pipeline import agent

pytestmark = pytest.mark.integration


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


def test_approving_case_54_lowers_money_at_risk_on_the_dashboard(pg_conn, monkeypatch):
    # Approving the escalated proposal closes the missing rent it settles, so money at risk,
    # unassigned cash and the chart all drop by the payment's amount.
    monkeypatch.setenv("DATABASE_PUBLIC_URL", os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DB_URL))
    seed_case_54(pg_conn)
    before = compute()["rentals"]
    assert (before["kpis"]["money_at_risk"], before["kpis"]["unassigned_cash"]) == (180000.0, 180000.0)
    assert agent.approve_one(pg_conn, 54) is True
    after = compute()["rentals"]
    assert (after["kpis"]["money_at_risk"], after["kpis"]["unassigned_cash"]) == (0.0, 0.0)
    assert after["kpis"]["unresolved_anomalies"] == 0
    assert after["anomalies_by_type"] == []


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
