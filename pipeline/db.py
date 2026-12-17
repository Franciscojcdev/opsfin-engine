"""Shared Postgres connection helper. Reads the connection string from the
environment (DATABASE_PUBLIC_URL preferred, DATABASE_URL fallback). If a .env file
exists in the project root, it is loaded automatically so you do not have to re-set
the variables in every PowerShell window. """

import os

# Load .env if python-dotenv is installed and a .env file is present. Safe no-op otherwise.
try:
    from pathlib import Path

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass


def get_conn():
    try:
        import psycopg2
    except ImportError:
        raise SystemExit("Run: pip install psycopg2-binary")
    url = os.environ.get("DATABASE_PUBLIC_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit(
            "Set DATABASE_PUBLIC_URL first (in .env or the environment).\n"
            '  .env line:  DATABASE_PUBLIC_URL=postgresql://postgres:PASS@HOST.proxy.rlwy.net:PORT/railway'
        )
    return psycopg2.connect(url)
