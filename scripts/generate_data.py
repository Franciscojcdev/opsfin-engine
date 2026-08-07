"""
OpsFin Engine - data generator (Block 1)

Produces two datasets with anomalies deliberately planted so the engine has real
leaks to catch in the demo:

  Rentals (anonymized, ARS):
    owners, tenants, properties, contracts, rent_schedule (expected AR),
    payments (messy raw_description), expenses
  eCommerce (synthetic, USD):
    shopify_orders, stripe_payouts, amazon_settlements, app_fees

Also writes ground_truth_anomalies.csv: the list of planted leaks, so later we can
measure detection precision/recall in the evals step.

Deterministic (fixed seed) so the demo is reproducible.
"""

import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

random.seed(42)
OUT = Path(__file__).resolve().parent.parent / "data"
OUT.mkdir(exist_ok=True)

MONTHS = [date(2026, m, 1) for m in range(1, 7)]  # Jan..Jun 2026
truth = []  # ground-truth anomalies


def write_csv(name, rows, header):
    with open(OUT / name, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        w.writeheader()
        w.writerows(rows)
    print(f"  {name}: {len(rows)} rows")


# ---------------------------------------------------------------- rentals
FIRST = ["Perez", "Gomez", "Rossi", "Luna", "Sosa", "Diaz", "Vega", "Mota",
         "Rios", "Bravo", "Cano", "Ortiz", "Real", "Salas"]

owners, tenants, properties, contracts = [], [], [], []
for i in range(1, 7):
    owners.append({"id": i, "name": f"Owner-{i:02d}", "tax_id": f"30-{10000000+i}-1",
                   "email": f"owner{i}@example.com"})

n = 12  # contracts
for i in range(1, n + 1):
    tenants.append({"id": i, "name": f"{random.choice(FIRST)}-{i:02d}",
                    "tax_id": f"20-{20000000+i}-4", "email": f"tenant{i}@example.com",
                    "phone": f"351-555-{1000+i}"})
    owner_id = random.randint(1, 6)
    under_mgmt = True
    mgmt_end = ""
    # property 11 leaves management mid-period -> zombie expense later
    if i == 11:
        under_mgmt = False
        mgmt_end = "2026-03-31"
    properties.append({"id": i, "owner_id": owner_id, "label": f"Prop-{i:03d} Dto {random.choice('AB')}{random.randint(1,9)}",
                       "kind": "apartment", "under_mgmt": under_mgmt, "mgmt_end_date": mgmt_end})
    rent = random.choice([180000, 210000, 250000, 300000, 340000, 420000])
    contracts.append({"id": i, "property_id": i, "tenant_id": i,
                      "start_date": "2025-08-01", "end_date": "2027-07-31",
                      "monthly_rent": rent, "currency": "ARS", "adjustment_index": "ICL",
                      "adjustment_freq_m": 3, "commission_pct": 8.00, "status": "active"})

# Force two contracts to share a rent and both go unpaid in March, so a single payment of that
# amount matches TWO unpaid schedules -> the agent must escalate (ambiguous, needs human review).
contracts[9]["monthly_rent"] = 250000   # contract id 10
contracts[11]["monthly_rent"] = 250000  # contract id 12

# rent schedule (expected AR)
schedule = []
sid = 0
for c in contracts:
    for m in MONTHS:
        sid += 1
        due = m + timedelta(days=9)  # due on the 10th
        schedule.append({"id": sid, "contract_id": c["id"], "period": m.isoformat(),
                         "due_date": due.isoformat(), "amount_due": c["monthly_rent"],
                         "status": "pending"})

# payments (mostly clean, with planted anomalies)
payments = []
pid = 0


def add_payment(contract_id, sched, paid_date, amount, method, raw):
    global pid
    pid += 1
    payments.append({"id": pid, "contract_id": contract_id or "",
                     "rent_schedule_id": sched or "", "paid_date": paid_date,
                     "amount": amount, "method": method, "reference": f"R{4400+pid}",
                     "raw_description": raw})
    return pid


sched_by = {(s["contract_id"], s["period"]): s for s in schedule}
for c in contracts:
    tname = tenants[c["id"] - 1]["name"].split("-")[0].upper()
    for m in MONTHS:
        s = sched_by[(c["id"], m.isoformat())]
        rent = c["monthly_rent"]
        # PLANTED: contracts 10 and 12 (same rent) both miss March -> two candidates for the
        # ambiguous payment below, which the agent must escalate.
        if c["id"] in (10, 12) and m.month == 3:
            truth.append({"type": "missing_rent", "entity": f"rent_schedule:{s['id']}",
                          "detail": f"contract {c['id']} period {m.isoformat()} never paid",
                          "amount_impact": rent})
            continue
        # PLANTED: contract 4 misses April entirely (missing rent)
        if c["id"] == 4 and m.month == 4:
            truth.append({"type": "missing_rent", "entity": f"rent_schedule:{s['id']}",
                          "detail": f"contract 4 period {m.isoformat()} never paid",
                          "amount_impact": rent})
            continue
        # PLANTED: contract 7 pays May 12 days late (late rent)
        if c["id"] == 7 and m.month == 5:
            paid = (m + timedelta(days=21)).isoformat()
            add_payment(c["id"], s["id"], paid, rent, "transfer",
                        f"TRANSF {tname} ALQ MAYO DTO")
            truth.append({"type": "late_rent", "entity": f"rent_schedule:{s['id']}",
                          "detail": "paid 12 days after due date", "amount_impact": 0})
            continue
        # PLANTED: contract 2 has a duplicate payment in Feb
        if c["id"] == 2 and m.month == 2:
            paid = (m + timedelta(days=6)).isoformat()
            add_payment(c["id"], s["id"], paid, rent, "transfer", f"TRANSF {tname} ALQ FEB")
            add_payment(c["id"], s["id"], (m + timedelta(days=8)).isoformat(), rent,
                        "transfer", f"transferencia {tname.lower()} alquiler febrero")
            truth.append({"type": "duplicate_payment", "entity": f"contract:2 period:{m.isoformat()}",
                          "detail": "same rent paid twice within 3 days", "amount_impact": rent})
            continue
        # PLANTED: contract 9 June payment has a messy, hard-to-match description
        if c["id"] == 9 and m.month == 6:
            paid = (m + timedelta(days=7)).isoformat()
            add_payment(None, None, paid, rent, "transfer", "TRF 00219 varios conceptos ver detalle")
            truth.append({"type": "hard_match", "entity": f"payment (contract 9 June)",
                          "detail": "ambiguous description, requires agent to match/escalate",
                          "amount_impact": rent})
            continue
        # normal payment, varied messy phrasing
        offset = random.randint(1, 8)
        paid = (m + timedelta(days=offset)).isoformat()
        variants = [
            f"TRANSF {tname} ALQ {m.strftime('%b').upper()} DTO",
            f"PAGO ALQUILER {m.strftime('%B').upper()} {tname}",
            f"transferencia recibida {rent} ref {random.randint(1000,9999)}",
            f"efectivo alq {m.strftime('%B').lower()} {tname.lower()}",
        ]
        add_payment(c["id"], s["id"], paid, rent, random.choice(["transfer", "cash"]),
                    random.choice(variants))

# PLANTED: ambiguous payment. Amount 250000 in March matches TWO unpaid schedules (contracts
# 10 and 12). The agent cannot decide which and should escalate to human review.
add_payment(None, None, "2026-03-06", 250000, "transfer", "TRANSF 250000 s/ref pago alquiler")
truth.append({"type": "hard_match", "entity": "payment (ambiguous 250000 March)",
              "detail": "amount matches two unpaid schedules; agent should escalate (needs review)",
              "amount_impact": 250000})

# PLANTED: no-match payment. Amount 95000 matches no expected rent. The agent should conclude
# there is no confident match and escalate for a human to investigate.
add_payment(None, None, "2026-04-18", 95000, "transfer", "TRANSF INQUILINO ALQ AJUSTE s/detalle")
truth.append({"type": "hard_match", "entity": "payment (no-match 95000)",
              "detail": "amount matches no unpaid schedule; agent escalates (no match)",
              "amount_impact": 95000})

# expenses (with a zombie expense and a miscategorization)
CATS = {"EXP-MAINT": 1, "EXP-UTIL": 2, "EXP-SERV": 3, "EXP-TAX": 4}
expenses = []
eid = 0


def add_expense(prop_id, vendor, cat_code, amount, edate, recurring, raw):
    global eid
    eid += 1
    expenses.append({"id": eid, "property_id": prop_id or "", "vendor": vendor,
                     "category_code": cat_code, "amount": amount, "expense_date": edate,
                     "is_recurring": recurring, "raw_description": raw})
    return eid


for m in MONTHS:
    add_expense(1, "Aguas Cordobesas", "EXP-UTIL", 18000, (m + timedelta(days=5)).isoformat(),
                True, "servicio agua edificio")
    add_expense(3, "Ascensores SRL", "EXP-MAINT", 42000, (m + timedelta(days=12)).isoformat(),
                True, "mantenimiento mensual ascensor")
    # PLANTED: property 11 left management on 2026-03-31 but a monthly cleaning fee keeps charging
    if m.month in (4, 5, 6):
        e = add_expense(11, "Limpieza Total", "EXP-SERV", 25000, (m + timedelta(days=3)).isoformat(),
                        True, "abono mensual limpieza")
        truth.append({"type": "zombie_expense", "entity": f"expense:{e}",
                      "detail": "recurring cleaning fee charged after property left management on 2026-03-31",
                      "amount_impact": 25000})
# PLANTED: a maintenance invoice miscategorized as a tax
mc = add_expense(5, "Plomeria Rapida", "EXP-TAX", 60000, "2026-05-14", False,
                 "reparacion cania cocina urgente")
truth.append({"type": "miscategorization", "entity": f"expense:{mc}",
              "detail": "plumbing repair filed under EXP-TAX, should be EXP-MAINT",
              "amount_impact": 0})

# ---------------------------------------------------------------- ecommerce (synthetic, USD)
shopify, stripe, amazon, appfees = [], [], [], []
oid = 0
payout_orders = {}  # stripe payout batch -> list of order amounts
for d in range(1, 61):
    oid += 1
    day = date(2026, 5, 1) + timedelta(days=d // 3)
    gross = round(random.uniform(40, 220), 2)
    refunded = 0.0
    # PLANTED: a refund spike cluster mid-month (margin leak)
    if 30 <= oid <= 40 and random.random() < 0.6:
        refunded = round(gross * random.uniform(0.5, 1.0), 2)
    shopify.append({"order_id": f"SH-{1000+oid}", "date": day.isoformat(),
                    "gross": gross, "refunded": refunded,
                    "net": round(gross - refunded, 2), "channel": "shopify"})
    batch = f"po_{day.strftime('%Y%m%d')}"
    payout_orders.setdefault(batch, []).append(round(gross - refunded, 2) * 0.971)  # minus ~2.9% fee

# stripe payouts (aggregate) - PLANTED: one payout does not tie out (recon gap)
for i, (batch, amounts) in enumerate(sorted(payout_orders.items())):
    total = round(sum(amounts), 2)
    if i == 3:
        total = round(total - 137.50, 2)  # planted reconciliation gap
        truth.append({"type": "recon_gap", "entity": f"stripe_payout:{batch}",
                      "detail": "payout is 137.50 short of the orders it should cover",
                      "amount_impact": 137.50})
    stripe.append({"payout_id": batch, "date": batch.split("_")[1], "amount": total,
                   "fee_pct": 2.9, "channel": "stripe"})

# amazon settlements (simple)
for m in [date(2026, 5, 1), date(2026, 6, 1)]:
    amazon.append({"settlement_id": f"AMZ-{m.strftime('%Y%m')}", "period": m.isoformat(),
                   "sales": round(random.uniform(8000, 12000), 2),
                   "fees": round(random.uniform(2200, 3200), 2),
                   "net": 0})
for a in amazon:
    a["net"] = round(a["sales"] - a["fees"], 2)

# app subscription fees - PLANTED: zombie subscription after uninstall
apps = [("Klaviyo", 150.0, True), ("A2X", 79.0, True), ("Recharge", 99.0, True),
        ("OldReviewApp", 49.0, False)]  # uninstalled but still billing
for m in [date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)]:
    for name, fee, active in apps:
        appfees.append({"app": name, "period": m.isoformat(), "amount": fee,
                        "still_installed": active})
        if name == "OldReviewApp":
            truth.append({"type": "zombie_subscription", "entity": f"app_fee:{name}:{m.isoformat()}",
                          "detail": "app uninstalled but still billing 49.00/mo",
                          "amount_impact": 49.0})

# ---------------------------------------------------------------- gold labels
# The correct category for each record, to score the categorizer against.
# All rent payments are INC-RENT. Expenses use the category they were created with,
# EXCEPT the plumbing expense (id `mc`), whose stored EXP-TAX is the planted error,
# so its gold is the correct EXP-MAINT.
gold = []
for p in payments:
    gold.append({"source_type": "payment", "source_id": p["id"], "gold_code": "INC-RENT"})
CORRECTION = {mc: "EXP-MAINT"}
for e in expenses:
    gold.append({"source_type": "expense", "source_id": e["id"],
                 "gold_code": CORRECTION.get(e["id"], e["category_code"])})

# ---------------------------------------------------------------- write
print("Rentals:")
write_csv("owners.csv", owners, ["id", "name", "tax_id", "email"])
write_csv("tenants.csv", tenants, ["id", "name", "tax_id", "email", "phone"])
write_csv("properties.csv", properties, ["id", "owner_id", "label", "kind", "under_mgmt", "mgmt_end_date"])
write_csv("contracts.csv", contracts, ["id", "property_id", "tenant_id", "start_date", "end_date",
                                       "monthly_rent", "currency", "adjustment_index",
                                       "adjustment_freq_m", "commission_pct", "status"])
write_csv("rent_schedule.csv", schedule, ["id", "contract_id", "period", "due_date", "amount_due", "status"])
write_csv("payments.csv", payments, ["id", "contract_id", "rent_schedule_id", "paid_date",
                                     "amount", "method", "reference", "raw_description"])
write_csv("expenses.csv", expenses, ["id", "property_id", "vendor", "category_code", "amount",
                                     "expense_date", "is_recurring", "raw_description"])
print("eCommerce:")
write_csv("ecom_shopify_orders.csv", shopify, ["order_id", "date", "gross", "refunded", "net", "channel"])
write_csv("ecom_stripe_payouts.csv", stripe, ["payout_id", "date", "amount", "fee_pct", "channel"])
write_csv("ecom_amazon_settlements.csv", amazon, ["settlement_id", "period", "sales", "fees", "net"])
write_csv("ecom_app_fees.csv", appfees, ["app", "period", "amount", "still_installed"])
print("Ground truth:")
for i, t in enumerate(truth, 1):
    t["id"] = i
write_csv("ground_truth_anomalies.csv", truth, ["id", "type", "entity", "detail", "amount_impact"])
write_csv("gold_categories.csv", gold, ["source_type", "source_id", "gold_code"])

print(f"\nTotal planted anomalies: {len(truth)}")
by_type = {}
for t in truth:
    by_type[t["type"]] = by_type.get(t["type"], 0) + 1
for k, v in sorted(by_type.items()):
    print(f"  {k}: {v}")
