"""Reconciliation rules on small hand-made data.

Rows have the same shape reconcile() reads from Postgres:
  schedule: (schedule_id, contract_id, period, due_date, amount_due)
  payments: (payment_id, contract_id, paid_date, amount)
Rent is due on the 10th of each month, as in the generated data.
"""

from datetime import date
from decimal import Decimal

from pipeline.reconcile import reconcile_rows


def sched(sid, contract, year, month, amount):
    return (sid, contract, date(year, month, 1), date(year, month, 10), Decimal(amount))


def pay(pid, contract, year, month, day, amount):
    return (pid, contract, date(year, month, day), Decimal(amount))


def types(result):
    return sorted(a["type"] for a in result["anomalies"])


def test_on_time_payment_is_matched_with_no_anomaly():
    r = reconcile_rows([sched(1, 1, 2026, 1, 100000)], [pay(1, 1, 2026, 1, 5, 100000)])
    assert r["anomalies"] == []
    assert r["reconciliations"] == [{"payment_id": 1, "expected_ref": "rent_schedule:1",
                                     "match_status": "matched", "discrepancy": 0.0}]


def test_late_payment_is_matched_and_flagged_late():
    r = reconcile_rows([sched(1, 1, 2026, 5, 100000)], [pay(1, 1, 2026, 5, 22, 100000)])
    (late,) = r["anomalies"]
    assert late["type"] == "late_rent" and late["entity_ref"] == 1
    assert late["amount_impact"] == 0            # being late does not put the rent at risk
    assert "12 days" in late["explanation"]
    assert r["reconciliations"][0]["match_status"] == "matched"


def test_underpaid_on_time_is_partial_and_the_shortfall_is_an_anomaly():
    r = reconcile_rows([sched(1, 1, 2026, 1, 100000)], [pay(1, 1, 2026, 1, 5, 60000)])
    (under,) = r["anomalies"]
    assert under["type"] == "underpaid_rent" and under["entity_ref"] == 1
    assert under["amount_impact"] == 40000.0      # amount due minus amount paid
    (rec,) = r["reconciliations"]
    assert rec["match_status"] == "partial"
    assert rec["discrepancy"] == 40000.0          # what is still owed
    assert r["counts"]["partial"] == 1 and r["counts"]["matched"] == 0


def test_underpaid_late_is_partial_and_late_stays_a_separate_anomaly():
    r = reconcile_rows([sched(1, 1, 2026, 1, 100000)], [pay(1, 1, 2026, 1, 20, 60000)])
    assert types(r) == ["late_rent", "underpaid_rent"]
    assert r["reconciliations"][0]["match_status"] == "partial"
    assert r["counts"]["late"] == 1 and r["counts"]["partial"] == 1


def test_full_or_over_payment_has_no_shortfall():
    r = reconcile_rows([sched(1, 1, 2026, 1, 100000)], [pay(1, 1, 2026, 1, 5, 120000)])
    assert r["anomalies"] == []
    assert r["reconciliations"][0]["match_status"] == "matched"


def test_schedule_without_payment_is_missing_rent():
    r = reconcile_rows([sched(22, 4, 2026, 4, 210000)], [])
    (missing,) = r["anomalies"]
    assert missing["type"] == "missing_rent" and missing["entity_ref"] == 22
    assert missing["amount_impact"] == Decimal(210000)
    assert r["reconciliations"] == []


def test_second_payment_same_month_is_a_duplicate():
    r = reconcile_rows([sched(8, 2, 2026, 2, 180000)],
                       [pay(3, 2, 2026, 2, 7, 180000), pay(4, 2, 2026, 2, 9, 180000)])
    (dup,) = r["anomalies"]
    assert dup["type"] == "duplicate_payment" and dup["entity_ref"] == 4
    assert dup["amount_impact"] == Decimal(180000)
    assert [x["match_status"] for x in r["reconciliations"]] == ["matched", "duplicate"]


def test_payment_without_contract_is_unmatched():
    r = reconcile_rows([], [pay(72, None, 2026, 4, 18, 95000)])
    (un,) = r["anomalies"]
    assert un["type"] == "unmatched_payment" and un["entity_ref"] == 72
    assert r["reconciliations"] == [{"payment_id": 72, "expected_ref": None,
                                     "match_status": "unmatched", "discrepancy": None}]


# --- the three planted hard cases --------------------------------------------------------

def test_case_54_unmatched_payment_leaves_its_rent_looking_missing():
    # Contract 9's June rent arrives with a vague description and no contract assigned.
    # Until the agent matches it, the rules see an unmatched payment AND a missing rent.
    r = reconcile_rows([sched(54, 9, 2026, 6, 180000)], [pay(54, None, 2026, 6, 8, 180000)])
    assert types(r) == ["missing_rent", "unmatched_payment"]
    assert {a["entity_ref"] for a in r["anomalies"]} == {54}


def test_case_71_one_payment_two_missing_rents_with_the_same_amount():
    # Contracts 10 and 12 both pay 250000 and both miss March; one 250000 payment arrives.
    schedule = [sched(57, 10, 2026, 3, 250000), sched(69, 12, 2026, 3, 250000)]
    r = reconcile_rows(schedule, [pay(71, None, 2026, 3, 6, 250000)])
    assert types(r) == ["missing_rent", "missing_rent", "unmatched_payment"]


def test_case_72_payment_matching_no_rent():
    # 95000 matches no expected rent; the April rent on file is already paid.
    schedule = [sched(4, 1, 2026, 4, 180000)]
    payments = [pay(4, 1, 2026, 4, 3, 180000), pay(72, None, 2026, 4, 18, 95000)]
    r = reconcile_rows(schedule, payments)
    assert types(r) == ["unmatched_payment"]
