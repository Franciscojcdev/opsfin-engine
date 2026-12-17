"""Money at risk for the rentals dashboard.

Rows have the shape risk_totals() reads from Postgres: (type, status, amount_impact).
"""

from decimal import Decimal

from dashboard.metrics import DEFINITIONS, risk_totals, status_counts


def row(atype, status, amount):
    return (atype, status, Decimal(amount))


def test_money_at_risk_is_unpaid_rent_plus_duplicates_plus_zombie_expenses():
    rows = [row("missing_rent", "open", 210000), row("duplicate_payment", "open", 180000),
            row("zombie_expense", "open", 25000),
            row("late_rent", "open", 0), row("miscategorization", "open", 0)]
    r = risk_totals(rows)
    assert r["money_at_risk"] == 415000.0
    assert r["unassigned_cash"] == 0.0


def test_underpaid_rent_shortfall_is_money_at_risk():
    rows = [row("underpaid_rent", "open", 40000), row("missing_rent", "open", 100000)]
    assert risk_totals(rows)["money_at_risk"] == 140000.0


def test_unmatched_payment_and_the_rent_it_may_settle_are_not_added_twice():
    # Case #54: the payment with no contract and contract 9's June rent are the same money.
    rows = [row("unmatched_payment", "open", 180000), row("missing_rent", "open", 180000)]
    r = risk_totals(rows)
    assert r["money_at_risk"] == 180000.0       # the rent not yet collected
    assert r["unassigned_cash"] == 180000.0     # cash received but not assigned, shown apart


def test_escalated_anomalies_stay_in_the_totals():
    # Escalating hands the case to a human; it is not solved, so it must not leave the total.
    rows = [row("unmatched_payment", "escalated", 250000), row("missing_rent", "escalated", 250000)]
    r = risk_totals(rows)
    assert r["money_at_risk"] == 250000.0
    assert r["unassigned_cash"] == 250000.0
    assert r["unresolved_anomalies"] == 2
    assert r["open_anomalies"] == 0
    assert r["escalated_anomalies"] == 2


def test_resolved_anomalies_leave_the_totals():
    rows = [row("unmatched_payment", "resolved", 180000), row("missing_rent", "resolved", 180000),
            row("zombie_expense", "open", 25000)]
    r = risk_totals(rows)
    assert r["money_at_risk"] == 25000.0
    assert r["unassigned_cash"] == 0.0
    assert r["unresolved_anomalies"] == 1


def test_counts_split_open_and_escalated():
    # The demo case: 10 open (5 rent-side + late + miscategorization + 3 zombie) and the
    # 3 unmatched payments the agent escalated. 13 unresolved = 10 open + 3 escalated.
    rows = ([row("missing_rent", "open", 250000)] * 4 + [row("duplicate_payment", "open", 180000)]
            + [row("late_rent", "open", 0), row("miscategorization", "open", 0)]
            + [row("zombie_expense", "open", 25000)] * 3
            + [row("unmatched_payment", "escalated", 180000)] * 3)
    r = risk_totals(rows)
    assert (r["open_anomalies"], r["escalated_anomalies"], r["unresolved_anomalies"]) == (10, 3, 13)
    assert r["unassigned_cash"] == 540000.0          # only the escalated unmatched payments
    assert r["money_at_risk"] == 1255000.0           # open at-risk types, no unmatched payment


def test_status_counts_ignore_resolved():
    assert status_counts(["open", "escalated", "resolved", "open"]) == {
        "open_anomalies": 2, "escalated_anomalies": 1, "unresolved_anomalies": 3}


def test_every_kpi_count_and_amount_has_a_definition():
    for domain in ("rentals", "ecom"):
        assert {"money_at_risk", "open_anomalies", "escalated_anomalies",
                "unresolved_anomalies"} <= set(DEFINITIONS[domain])
    assert "unassigned_cash" in DEFINITIONS["rentals"]
    assert "unmatched" in DEFINITIONS["rentals"]["money_at_risk"].lower()


def test_no_anomalies():
    assert risk_totals([]) == {"money_at_risk": 0.0, "unassigned_cash": 0.0,
                               "open_anomalies": 0, "escalated_anomalies": 0,
                               "unresolved_anomalies": 0}
