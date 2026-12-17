"""Shared test setup.

Every test runs with no API keys and no outbound network, so a test that accidentally reaches
Anthropic, Pinecone or Slack fails loudly instead of spending money or posting a message.
"""

import os
import socket
from pathlib import Path

import pytest
from pg import DEFAULT_TEST_DB_URL, LOCAL_HOSTS, unsafe_reason

SCHEMA = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


@pytest.fixture
def pg_conn():
    """A connection to an empty local test database with the project schema.

    Refuses (the test errors) if TEST_DATABASE_URL points anywhere but a local *_test
    database, and skips if no such database is reachable (fails instead with REQUIRE_TEST_DB=1).
    """
    url = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DB_URL)
    reason = unsafe_reason(url)
    if reason:
        pytest.fail(f"refusing to run integration tests: {reason}")
    psycopg2 = pytest.importorskip("psycopg2")
    try:
        conn = psycopg2.connect(url, connect_timeout=3)
    except psycopg2.OperationalError as e:
        msg = f"no local test database ({str(e).strip().splitlines()[0]})"
        # CI sets REQUIRE_TEST_DB=1: there a missing database is an error, so integration
        # tests cannot be skipped silently while the run still shows green.
        if os.environ.get("REQUIRE_TEST_DB") == "1":
            pytest.fail(msg)
        pytest.skip(msg)
    cur = conn.cursor()
    cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    cur.execute(SCHEMA.read_text(encoding="utf-8"))
    conn.commit()
    cur.close()
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def no_keys_no_network(monkeypatch):
    # pipeline.db and rag.store load .env on import; drop the keys for the test's duration.
    for var in ("ANTHROPIC_API_KEY", "PINECONE_API_KEY", "SLACK_WEBHOOK_URL"):
        monkeypatch.delenv(var, raising=False)

    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in LOCAL_HOSTS:
            raise RuntimeError(f"tests must not use the network (tried to reach {host})")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
