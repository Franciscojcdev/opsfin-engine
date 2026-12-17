"""
OpsFin Engine - database loader (Block 1)

Runs the schema and loads the generated CSVs into Postgres in one command.

Usage:
  1) pip install -r requirements.txt
  2) Point DATABASE_PUBLIC_URL at the local database, in .env (see .env.example) or the shell:
       PowerShell:  $env:DATABASE_PUBLIC_URL = "postgresql://opsfin:opsfin@localhost:5432/opsfin"
       bash:        export DATABASE_PUBLIC_URL=postgresql://opsfin:opsfin@localhost:5432/opsfin
  3) python scripts/load_db.py

Flags:
  --dry-run    Validate CSV parsing and the category mapping WITHOUT connecting to any DB.
  --no-reset   Do not drop existing tables first (default is to drop and recreate for a clean load).

The connection string is read from the environment, never hard-coded. Do not paste it into
chat or commit it.
"""

import csv
import json
import os
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SCHEMA = ROOT / "db" / "schema.sql"

# Category seed (codes referenced by expenses.category_code + income used later)
CATEGORIES = [
    ("INC-RENT", "Rental income", "income", None),
    ("INC-COMM", "Commission income", "income", None),
    ("EXP-MAINT", "Maintenance & repairs", "expense", None),
    ("EXP-UTIL", "Utilities", "expense", None),
    ("EXP-SERV", "Services", "expense", None),
    ("EXP-TAX", "Taxes & fees", "expense", None),
]

TABLES_IN_ORDER = [
    "categories", "owners", "tenants", "properties", "contracts",
    "rent_schedule", "payments", "invoices", "expenses",
    "ingest_events", "extractions", "categorizations",
    "reconciliations", "anomalies", "audit_log",
]


def as_bool(v):
    return str(v).strip().lower() in ("true", "1", "yes", "t")


def n(v):
    """Empty string -> None."""
    return None if v is None or str(v).strip() == "" else v


def read_csv(name):
    with open(DATA / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_all(cur):
    # 1) categories
    cur.executemany(
        "INSERT INTO categories (code, name, kind) VALUES (%s, %s, %s)",
        [(c[0], c[1], c[2]) for c in CATEGORIES],
    )
    cur.execute("SELECT code, id FROM categories")
    cat_id = dict(cur.fetchall())

    # 2) owners
    cur.executemany(
        "INSERT INTO owners (id, name, tax_id, email) OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s)",
        [(r["id"], r["name"], n(r["tax_id"]), n(r["email"])) for r in read_csv("owners.csv")],
    )
    # 3) tenants
    cur.executemany(
        "INSERT INTO tenants (id, name, tax_id, email, phone) OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s,%s)",
        [(r["id"], r["name"], n(r["tax_id"]), n(r["email"]), n(r["phone"])) for r in read_csv("tenants.csv")],
    )
    # 4) properties
    cur.executemany(
        "INSERT INTO properties (id, owner_id, label, kind, under_mgmt, mgmt_end_date) "
        "OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s,%s,%s)",
        [(r["id"], r["owner_id"], r["label"], r["kind"], as_bool(r["under_mgmt"]), n(r["mgmt_end_date"]))
         for r in read_csv("properties.csv")],
    )
    # 5) contracts
    cur.executemany(
        "INSERT INTO contracts (id, property_id, tenant_id, start_date, end_date, monthly_rent, currency, "
        "adjustment_index, adjustment_freq_m, commission_pct, status) OVERRIDING SYSTEM VALUE "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        [(r["id"], r["property_id"], r["tenant_id"], r["start_date"], r["end_date"], r["monthly_rent"],
          r["currency"], r["adjustment_index"], r["adjustment_freq_m"], r["commission_pct"], r["status"])
         for r in read_csv("contracts.csv")],
    )
    # 6) rent_schedule
    cur.executemany(
        "INSERT INTO rent_schedule (id, contract_id, period, due_date, amount_due, status) "
        "OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s,%s,%s)",
        [(r["id"], r["contract_id"], r["period"], r["due_date"], r["amount_due"], r["status"])
         for r in read_csv("rent_schedule.csv")],
    )
    # 7) payments (contract_id / rent_schedule_id may be empty)
    cur.executemany(
        "INSERT INTO payments (id, contract_id, rent_schedule_id, paid_date, amount, method, reference, raw_description) "
        "OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        [(r["id"], n(r["contract_id"]), n(r["rent_schedule_id"]), r["paid_date"], r["amount"],
          n(r["method"]), n(r["reference"]), r["raw_description"]) for r in read_csv("payments.csv")],
    )
    # 8) expenses (map category_code -> category_id)
    exp_rows = []
    for r in read_csv("expenses.csv"):
        exp_rows.append((r["id"], n(r["property_id"]), r["vendor"], cat_id.get(r["category_code"]),
                         r["amount"], r["expense_date"], as_bool(r["is_recurring"]), r["raw_description"]))
    cur.executemany(
        "INSERT INTO expenses (id, property_id, vendor, category_id, amount, expense_date, is_recurring, raw_description) "
        "OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        exp_rows,
    )

    # 9) ecommerce feeds -> ingest_events (raw payloads, ready for the engine in Block 2)
    ecom = {
        "ecom_shopify_orders.csv": ("shopify", "order"),
        "ecom_stripe_payouts.csv": ("stripe", "payout"),
        "ecom_amazon_settlements.csv": ("amazon", "settlement"),
        "ecom_app_fees.csv": ("app_fees", "app_fee"),
    }
    ingest_rows = []
    for fname, (source, doc_type) in ecom.items():
        for r in read_csv(fname):
            ref = r.get("order_id") or r.get("payout_id") or r.get("settlement_id") or r.get("app")
            ingest_rows.append((source, doc_type, ref, json.dumps(r)))
    cur.executemany(
        "INSERT INTO ingest_events (source, doc_type, external_ref, raw_payload) VALUES (%s,%s,%s,%s)",
        ingest_rows,
    )
    return len(ingest_rows)


def counts(cur):
    print("\nRow counts:")
    for t in TABLES_IN_ORDER:
        cur.execute(f"SELECT count(*) FROM {t}")
        print(f"  {t:16} {cur.fetchone()[0]}")


def dry_run():
    print("DRY RUN - validating CSV parsing and category mapping (no DB).\n")
    cat_id = {c[0]: i + 1 for i, c in enumerate(CATEGORIES)}
    total = 0
    for name in ["owners.csv", "tenants.csv", "properties.csv", "contracts.csv",
                 "rent_schedule.csv", "payments.csv", "expenses.csv"]:
        rows = read_csv(name)
        total += len(rows)
        print(f"  {name:22} {len(rows)} rows OK")
    # verify every expense category_code maps
    unmapped = {r["category_code"] for r in read_csv("expenses.csv") if r["category_code"] not in cat_id}
    print(f"\n  expense category codes all mapped: {not unmapped}"
          + (f"  (UNMAPPED: {unmapped})" if unmapped else ""))
    # verify payments with empty contract_id are handled
    empties = sum(1 for r in read_csv("payments.csv") if not r["contract_id"].strip())
    print(f"  payments with empty contract_id (nullable, expected >=1): {empties}")
    ecom_total = sum(len(read_csv(f)) for f in
                     ["ecom_shopify_orders.csv", "ecom_stripe_payouts.csv",
                      "ecom_amazon_settlements.csv", "ecom_app_fees.csv"])
    print(f"  ecommerce feed rows -> ingest_events: {ecom_total}")
    print(f"\n  Domain rows total: {total}. Parsing logic OK.")


def main():
    args = sys.argv[1:]
    if "--dry-run" in args:
        dry_run()
        return

    url = os.environ.get("DATABASE_PUBLIC_URL") or os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("ERROR: set DATABASE_PUBLIC_URL (or DATABASE_URL) in your environment first. "
                 "See the header of this file for the exact command.")

    try:
        import psycopg2
    except ImportError:
        sys.exit("ERROR: run  pip install psycopg2-binary  first.")

    conn = psycopg2.connect(url)
    conn.autocommit = False
    cur = conn.cursor()
    try:
        if "--no-reset" not in args:
            print("Resetting: dropping existing tables (CASCADE)...")
            for t in reversed(TABLES_IN_ORDER):
                cur.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
        print("Creating schema...")
        cur.execute(SCHEMA.read_text(encoding="utf-8"))
        print("Loading data...")
        ingested = load_all(cur)
        conn.commit()
        # Explicit-id inserts do not advance identity sequences, so new rows (e.g. a payment
        # ingested from the app) would collide. Realign each sequence to max(id).
        for tbl in ["owners", "tenants", "properties", "contracts", "rent_schedule",
                    "payments", "expenses"]:
            cur.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}','id'), "
                        f"(SELECT COALESCE(MAX(id),1) FROM {tbl}))")
        conn.commit()
        print(f"Committed. {ingested} ecommerce rows queued in ingest_events.")
        counts(cur)
        print("\nDone. Block 1 loaded.")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
