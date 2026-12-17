"""The MCP server exposes exactly three read-only tools and nothing that writes.

Approving stays in the human channel on purpose: no tool may approve, post or change data.
"""

import asyncio
import re

from opsfin_mcp.server import mcp

EXPECTED = {"get_metrics", "list_anomalies", "get_proposal"}
WRITE_WORDS = re.compile(r"approve|post|write|update|insert|delete|drop|set|create|apply|resolve",
                         re.IGNORECASE)


def tools():
    return asyncio.run(mcp.list_tools())


def test_exposes_exactly_the_three_read_tools():
    assert {t.name for t in tools()} == EXPECTED


def test_no_tool_can_write():
    for t in tools():
        assert not WRITE_WORDS.search(t.name), t.name
        assert t.annotations.read_only_hint is True, t.name
        assert t.annotations.destructive_hint is False, t.name


def test_list_anomalies_schema_restricts_domain_and_limit():
    (t,) = [t for t in tools() if t.name == "list_anomalies"]
    props = t.input_schema["properties"]
    assert set(props) == {"domain", "limit"}
    assert "rentals" in str(props["domain"]) and "ecom" in str(props["domain"])
