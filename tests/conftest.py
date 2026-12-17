"""Shared test setup.

Every test runs with no API keys and no outbound network, so a test that accidentally reaches
Anthropic, Pinecone or Slack fails loudly instead of spending money or posting a message.
"""

import socket

import pytest

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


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
