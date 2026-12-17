"""
Block 5 - eCommerce leak detection

Runs the same detection idea on the synthetic eCommerce feeds already sitting in ingest_events
(Shopify orders, Stripe payouts, app fees). This is the generalization proof: one engine, two
domains. 
  - recon_gap: Stripe payouts do not tie out to the net sales they should cover.
  - zombie_subscription: an app keeps billing after it was uninstalled.
  - margin_leak: a refund spike eroding contribution margin.

Writes anomalies with source='ecom' (kept separate from rentals). No LLM: these are rule checks,
same posture as the rentals reconciliation.

Run:  python -m pipeline.reconcile_ecom
"""

import json

from pipeline.db import get_conn
from pipeline.reconcile import add_anomaly

FEE_RATE = 0.029  # ~2.9% processor fee (net payout ~= 0.971 of net sales)


def _payload(p):
    return p if isinstance(p, dict) else json.loads(p)


def reconcile_ecom(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM anomalies WHERE source='ecom'")

    # --- zombie subscriptions: app fees still billing after uninstall
    n_zombie = 0
    cur.execute("SELECT external_ref, raw_payload FROM ingest_events WHERE source='app_fees'")
    for ref, p in cur.fetchall():
        p = _payload(p)
        if str(p.get("still_installed")).lower() in ("false", "0", "no"):
            n_zombie += 1
            amt = float(p["amount"])
            add_anomaly(cur, "ecom", "app_fee", f"{p['app']}:{p['period']}", "zombie_subscription",
                        "high", amt,
                        f"App '{p['app']}' still billing ${amt:.2f} for {p['period']} after it was uninstalled.",
                        "Cancel the subscription; it is no longer in use.")

    # --- reconciliation gap: Stripe payouts vs net sales they should cover
    cur.execute("SELECT raw_payload FROM ingest_events WHERE source='shopify'")
    net_sales = sum(float(_payload(r[0])["net"]) for r in cur.fetchall())
    expected_payout = net_sales * (1 - FEE_RATE)
    cur.execute("SELECT raw_payload FROM ingest_events WHERE source='stripe'")
    actual_payout = sum(float(_payload(r[0])["amount"]) for r in cur.fetchall())
    gap = round(expected_payout - actual_payout, 2)
    if gap > 50:
        add_anomaly(cur, "ecom", "stripe_payouts", "period", "recon_gap", "high", gap,
                    f"Stripe payouts are ${gap:.2f} short of the net sales they should cover for the period.",
                    "Investigate the payout discrepancy with the processor.")

    # --- margin leak: refund spike
    cur.execute("SELECT raw_payload FROM ingest_events WHERE source='shopify'")
    rows = [_payload(r[0]) for r in cur.fetchall()]
    gross = sum(float(r["gross"]) for r in rows)
    refunded = sum(float(r["refunded"]) for r in rows)
    rate = refunded / gross if gross else 0
    if rate > 0.08:
        add_anomaly(cur, "ecom", "shopify_orders", "period", "margin_leak", "high", round(refunded, 2),
                    f"Refunds reached ${refunded:.2f} ({rate*100:.0f}% of gross sales), eroding contribution margin.",
                    "Investigate the refund spike (product, quality, or fraud).")

    conn.commit()
    print("eCommerce reconciliation done.")
    print(f"  zombie_subscription: {n_zombie}")
    print(f"  recon_gap:           {'1' if gap > 50 else '0'} (gap ${gap:.2f})")
    print(f"  margin_leak:         {'1' if rate > 0.08 else '0'} (refunds {rate*100:.0f}% of gross)")
    cur.close()


if __name__ == "__main__":
    conn = get_conn()
    reconcile_ecom(conn)
    conn.close()
