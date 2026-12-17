"""
Block 4/5 - metrics computation for the dashboard.

Reads Postgres and returns two domains under one roof: rentals and ecom, both computed by the
same engine. The API serves this; the React dashboard shows it as two tabs.
"""

import json

from pipeline.db import get_conn

FEE_RATE = 0.029


def _payload(p):
    return p if isinstance(p, dict) else json.loads(p)


# Money the business stands to lose: rent not collected (in full or the unpaid part of an
# underpaid rent), duplicates to refund, charges that should not be paid. An unmatched payment is not in this list: it is cash already received,
# and it usually settles one of the missing rents, so adding it would count that money twice.
AT_RISK_TYPES = {"missing_rent", "underpaid_rent", "duplicate_payment", "zombie_expense"}
UNASSIGNED_TYPES = {"unmatched_payment"}

# How each count and amount is computed. The dashboard and the MCP server read the same
# functions, and the MCP server returns this text next to the numbers, so a client never has
# to guess what a figure includes. Unresolved means open or escalated: escalating hands a case
# to a human, it does not solve it.
DEFINITIONS = {
    "rentals": {
        "money_at_risk": ("Sum of amount_impact over unresolved (open or escalated) anomalies of "
                          "type missing_rent, underpaid_rent, duplicate_payment and zombie_expense. "
                          "Unmatched payments are not included: they are in unassigned_cash."),
        "unassigned_cash": ("Sum of amount_impact over unresolved unmatched_payment anomalies: "
                            "cash received that is not assigned to a contract yet."),
        "open_anomalies": "Number of anomalies with status open.",
        "escalated_anomalies": ("Number of anomalies with status escalated (the agent made a "
                                "proposal and a human has not decided yet)."),
        "unresolved_anomalies": "open_anomalies + escalated_anomalies.",
    },
    "ecom": {
        "money_at_risk": "Sum of amount_impact over unresolved (open or escalated) ecom anomalies.",
        "open_anomalies": "Number of ecom anomalies with status open.",
        "escalated_anomalies": "Number of ecom anomalies with status escalated.",
        "unresolved_anomalies": "open_anomalies + escalated_anomalies.",
    },
}


def status_counts(statuses):
    """Pure count of anomalies by status. Same rule for both domains."""
    statuses = list(statuses)
    opened = sum(1 for s in statuses if s == "open")
    escalated = sum(1 for s in statuses if s == "escalated")
    return {"open_anomalies": opened, "escalated_anomalies": escalated,
            "unresolved_anomalies": opened + escalated}


def risk_totals(anomalies):
    """Pure money-at-risk computation for the rentals KPIs. No database.

    anomalies: (type, status, amount_impact) tuples
    Everything not resolved counts, open or escalated: escalating hands a case to a human,
    it does not solve it. Returns:
      money_at_risk:        unpaid rent + underpaid shortfalls + duplicates to refund + zombie expenses
      unassigned_cash:      payments received with no contract, shown apart
      open_anomalies, escalated_anomalies, unresolved_anomalies: counts by status
    """
    anomalies = list(anomalies)
    unresolved = [(t, float(i or 0)) for t, s, i in anomalies if s in ("open", "escalated")]
    return {
        "money_at_risk": float(sum(i for t, i in unresolved if t in AT_RISK_TYPES)),
        "unassigned_cash": float(sum(i for t, i in unresolved if t in UNASSIGNED_TYPES)),
        **status_counts(s for _, s, _ in anomalies),
    }


def _rentals(cur):
    m = {}
    cur.execute("SELECT COALESCE(SUM(amount_due),0) FROM rent_schedule")
    due = float(cur.fetchone()[0])
    cur.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE contract_id IS NOT NULL")
    collected = float(cur.fetchone()[0])
    cur.execute("SELECT type, status, amount_impact FROM anomalies WHERE source='rentals'")
    risk = risk_totals(cur.fetchall())
    m["kpis"] = {
        "total_due": due, "total_collected": collected,
        "collection_rate": round(collected / due * 100, 1) if due else 0,
        "outstanding_ar": round(due - collected, 2),
        "money_at_risk": risk["money_at_risk"], "unassigned_cash": risk["unassigned_cash"],
        "open_anomalies": risk["open_anomalies"],
        "escalated_anomalies": risk["escalated_anomalies"],
        "unresolved_anomalies": risk["unresolved_anomalies"],
    }
    # Same status rule as the KPIs, so a resolved case leaves the chart when it leaves the total.
    cur.execute("""SELECT type, count(*), COALESCE(SUM(amount_impact),0), MAX(severity)
                   FROM anomalies WHERE source='rentals' AND status IN ('open','escalated')
                   GROUP BY type ORDER BY SUM(amount_impact) DESC NULLS LAST""")
    m["anomalies_by_type"] = [{"type": t, "count": c, "impact": float(i or 0), "severity": s}
                              for t, c, i, s in cur.fetchall()]
    cur.execute("""SELECT type, severity, amount_impact, explanation, status
                   FROM anomalies WHERE source='rentals'
                   ORDER BY amount_impact DESC NULLS LAST, id""")
    m["anomalies"] = [{"type": t, "severity": s, "impact": float(i or 0), "explanation": e, "status": st}
                      for t, s, i, e, st in cur.fetchall()]
    cur.execute("""SELECT t.name, c.id, to_char(rs.period,'YYYY-MM'), rs.amount_due
                   FROM rent_schedule rs JOIN contracts c ON c.id=rs.contract_id
                   JOIN tenants t ON t.id=c.tenant_id
                   WHERE NOT EXISTS (SELECT 1 FROM payments p WHERE p.contract_id=rs.contract_id
                       AND date_trunc('month',p.paid_date)=date_trunc('month',rs.period))
                   ORDER BY rs.amount_due DESC""")
    m["overdue_receivables"] = [{"tenant": n, "contract": cid, "period": per, "amount": float(a)}
                                for n, cid, per, a in cur.fetchall()]
    cur.execute("SELECT actor, action, entity_type, entity_ref FROM audit_log ORDER BY id DESC LIMIT 12")
    m["activity"] = [{"actor": a, "action": ac, "entity": f"{et} #{r}" if et else r}
                     for a, ac, et, r in cur.fetchall()]
    return m


def _ecom(cur):
    m = {}
    cur.execute("SELECT raw_payload FROM ingest_events WHERE source='shopify'")
    orders = [_payload(r[0]) for r in cur.fetchall()]
    gross = sum(float(o["gross"]) for o in orders)
    net = sum(float(o["net"]) for o in orders)
    refunded = sum(float(o["refunded"]) for o in orders)
    cur.execute("SELECT raw_payload FROM ingest_events WHERE source='stripe'")
    payouts = sum(float(_payload(r[0])["amount"]) for r in cur.fetchall())
    gap = round(net * (1 - FEE_RATE) - payouts, 2)
    cur.execute("SELECT status, amount_impact FROM anomalies WHERE source='ecom'")
    rows = cur.fetchall()
    at_risk = sum(float(i or 0) for s, i in rows if s in ("open", "escalated"))
    m["kpis"] = {
        "gross_sales": round(gross, 2), "net_sales": round(net, 2),
        "refund_rate": round(refunded / gross * 100, 1) if gross else 0,
        "payout_gap": gap, "money_at_risk": round(at_risk, 2),
        **status_counts(s for s, _ in rows),
    }
    cur.execute("""SELECT type, severity, amount_impact, explanation, status
                   FROM anomalies WHERE source='ecom' ORDER BY amount_impact DESC NULLS LAST, id""")
    m["anomalies"] = [{"type": t, "severity": s, "impact": float(i or 0), "explanation": e, "status": st}
                      for t, s, i, e, st in cur.fetchall()]
    return m


def compute():
    conn = get_conn()
    cur = conn.cursor()
    out = {"rentals": _rentals(cur), "ecom": _ecom(cur)}
    cur.close()
    conn.close()
    return out


if __name__ == "__main__":
    print(json.dumps(compute(), indent=2, ensure_ascii=False))
