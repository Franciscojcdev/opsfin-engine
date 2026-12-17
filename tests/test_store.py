"""Retrieval: the hits Pinecone returns are turned into (code, text, score) tuples."""

from fakes import FakePineconeIndex

from rag import store


def test_search_parses_pinecone_hits(monkeypatch):
    hits = [{"_id": "r1", "_score": 0.81, "fields": {"code": "INC-RENT", "text": "rent rule"}},
            {"_id": "r2", "_score": 0.4, "fields": {"code": "EXP-MAINT", "text": "repair rule"}}]
    index = FakePineconeIndex(hits)
    monkeypatch.setattr(store, "_index", index)  # the cached handle, so no client is built

    out = store.search("TRANSF PEREZ ALQ FEB", k=1)

    assert out == [("INC-RENT", "rent rule", 0.81)]
    assert index.calls == [{"namespace": "rules",
                            "query": {"top_k": 1, "inputs": {"text": "TRANSF PEREZ ALQ FEB"}}}]
