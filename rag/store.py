"""
Block 2 - the vector store (Pinecone) for the categorization RAG.

Uses Pinecone's integrated embedding: the index embeds text on upsert and on query, so we
do not need a separate embedding provider. Model: multilingual-e5-large (the rules and records
are Spanish). If Pinecone is not configured, a keyword mock lets the pipeline run offline so
you can test the DB flow for free.

Build the index once:   python -m rag.store --build
Then the categorizer queries it.
"""

import os
import re
import sys

from rag.rules import RULES

try:
    from pathlib import Path

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

INDEX_NAME = "opsfin-rules"
NAMESPACE = "rules"
EMBED_MODEL = "multilingual-e5-large"


# ------------------------------------------------------------------ real Pinecone
def _pc():
    from pinecone import Pinecone
    key = os.environ.get("PINECONE_API_KEY")
    if not key:
        raise SystemExit("Set PINECONE_API_KEY (or use --mock paths).")
    return Pinecone(api_key=key)


def build_index():
    pc = _pc()
    if not pc.has_index(INDEX_NAME):
        pc.create_index_for_model(
            name=INDEX_NAME,
            cloud="aws",
            region="us-east-1",
            embed={"model": EMBED_MODEL, "field_map": {"text": "text"}},
        )
        print(f"Created index '{INDEX_NAME}' with integrated model {EMBED_MODEL}.")
    idx = pc.Index(INDEX_NAME)
    records = [{"_id": r["id"], "text": r["text"], "code": r["code"]} for r in RULES]
    idx.upsert_records(namespace=NAMESPACE, records=records)
    print(f"Upserted {len(records)} rules into namespace '{NAMESPACE}'.")


_index = None


def _search_index():
    """Index handle created once per process and reused. Building a new client and index
    handle on every query added a connection setup to each search."""
    global _index
    if _index is None:
        _index = _pc().Index(INDEX_NAME)
    return _index


def search(query, k=3):
    idx = _search_index()
    res = idx.search(namespace=NAMESPACE, query={"top_k": k, "inputs": {"text": query}})
    hits = res["result"]["hits"]
    out = []
    for h in hits:
        fields = h.get("fields", h.get("metadata", {}))
        score = h.get("_score", h.get("score", 0.0))
        out.append((fields["code"], fields["text"], round(float(score), 3)))
    return out


# ------------------------------------------------------------------ mock (offline)
def search_mock(query, k=3):
    """Keyword overlap against the rule texts. No API, deterministic, for testing the flow."""
    q = set(re.findall(r"[a-záéíóúñ]{3,}", query.lower()))
    scored = []
    for r in RULES:
        words = set(re.findall(r"[a-záéíóúñ]{3,}", r["text"].lower()))
        overlap = len(q & words)
        scored.append((overlap, r["code"], r["text"]))
    scored.sort(reverse=True)
    return [(code, text, float(score)) for score, code, text in scored[:k]]


if __name__ == "__main__":
    if "--build" in sys.argv[1:]:
        build_index()
    elif "--test" in sys.argv[1:]:
        for code, text, score in search("reparacion de cania de cocina plomeria", k=3):
            print(f"  {score:>6}  {code}  {text[:60]}...")
    else:
        print("Usage: python -m rag.store --build   |   --test")
