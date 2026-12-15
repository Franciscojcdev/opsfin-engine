# Run notes

Facts about the setup of the runs, written before the full ablation run. Unlike
HYPOTHESES.md, this file may grow: each note is dated.

- **2026-12-15, Pinecone index rebuilt before any run.** The index `opsfin-rules` already
  existed with the 6 rules, but its `INC-RENT` text was an older version than the one in
  `rag/rules.py`; the other 5 matched. It was re-upserted with `python -m rag.store --build`
  and all 6 texts were checked against `rag/rules.py`. Every run in `results/ablation/`
  (fix_check included) used the rebuilt index.
- **2026-12-15, latency of A measured with a reused Pinecone client.** Since commit 9fbc489,
  `store.search` creates the Pinecone client and index handle once per process and reuses
  them. The full ablation measures A's latency with that code. The fix_check runs
  (commit 839630f) still created a new client on every query, so their retrieval latency
  (3.7 to 5.5 s median) is not comparable with the full run.
- **First query includes the connection setup.** The first Pinecone query of a process
  takes several seconds longer than the rest; it is one of 414 A calls and affects p95
  little and p50 not at all.
