"""The MCP server end to end, against the local opsfin_test database.

The server is started as its own process and driven over stdio by the SDK's client, as Claude
Desktop or Claude Code would. Same barriers as every integration test (see conftest.pg_conn):
local host only, a *_test database, skipped when none is reachable.
"""

import asyncio
import json
import os
import sys

import psycopg2
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from pg import DEFAULT_TEST_DB_URL
from seed import seed_case_54

from opsfin_mcp import server

pytestmark = pytest.mark.integration

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_URL = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DB_URL)


async def call_over_stdio(calls):
    env = {**os.environ, "DATABASE_PUBLIC_URL": TEST_URL}
    env.pop("DATABASE_URL", None)
    params = StdioServerParameters(command=sys.executable, args=["-m", "opsfin_mcp.server"],
                                   env=env, cwd=ROOT)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        names = sorted(t.name for t in (await session.list_tools()).tools)
        results = []
        for name, args in calls:
            r = await session.call_tool(name, args)
            assert not r.is_error, r.content
            results.append(json.loads(r.content[0].text))
        return names, results


def test_tools_over_stdio_read_the_test_database(pg_conn):
    seed_case_54(pg_conn)
    names, (metrics, anomalies, proposal) = asyncio.run(call_over_stdio([
        ("get_metrics", {}),
        ("list_anomalies", {"domain": "rentals", "limit": 10}),
        ("get_proposal", {"payment_id": 54}),
    ]))
    assert names == ["get_metrics", "get_proposal", "list_anomalies"]
    assert metrics["rentals"]["money_at_risk"] == 180000.0       # the open missing rent
    assert metrics["rentals"]["unassigned_cash"] == 180000.0     # the escalated payment
    assert metrics["rentals"]["open_anomalies"] == 1
    assert metrics["rentals"]["escalated_anomalies"] == 1
    assert metrics["rentals"]["unresolved_anomalies"] == 2
    assert "unassigned_cash" in metrics["definitions"]["rentals"]["money_at_risk"]
    assert {a["type"] for a in anomalies["anomalies"]} == {"missing_rent", "unmatched_payment"}
    assert proposal["proposal"]["matched_schedule_id"] == 54
    assert proposal["payment"]["raw_description"] == "TRF 00219 varios conceptos ver detalle"
    assert proposal["approved"] is False


def test_mcp_and_dashboard_report_the_same_kpis(pg_conn, monkeypatch):
    # One definition: the MCP tool and the dashboard API read the same functions.
    from dashboard.metrics import compute
    seed_case_54(pg_conn)
    monkeypatch.setenv("DATABASE_PUBLIC_URL", TEST_URL)
    _, (metrics,) = asyncio.run(call_over_stdio([("get_metrics", {})]))
    dashboard = compute()
    assert metrics["rentals"] == dashboard["rentals"]["kpis"]
    assert metrics["ecom"] == dashboard["ecom"]["kpis"]


def test_server_connection_rejects_writes(pg_conn, monkeypatch):
    # Second layer: even a query that tried to write would be refused by Postgres.
    seed_case_54(pg_conn)
    monkeypatch.setenv("DATABASE_PUBLIC_URL", TEST_URL)
    conn = server.read_only_conn()
    try:
        with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
            conn.cursor().execute("UPDATE payments SET contract_id = 9 WHERE id = 54")
    finally:
        conn.close()
    cur = pg_conn.cursor()
    cur.execute("SELECT contract_id FROM payments WHERE id = 54")
    assert cur.fetchone() == (None,)
