# Categorization ablation: RAG vs all rules in the prompt

Command: `python -m pipeline.ablation`. Commit `9a7ed1a`, tree clean. Report rebuilt from predictions.csv at commit `5ce5546`, no new API calls.

## Run notes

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

## Pre-registration (last changed in commit 839630f 2026-12-15T15:55:22-03:00, sha256 1be54902b817)

### Hypotheses, written before any ablation run

This file is committed before the first API call of the ablation. The script copies it
into every REPORT.md with the commit that last changed it, so anyone can check with
`git log` that it predates the results. It is not edited after the results are seen;
any later note goes in a new section marked as written after the results.

## What is compared

- **A, RAG**: Pinecone retrieves k=5 of the 6 rules, Haiku 4.5 chooses.
- **B, all rules**: the same prompt, tool and model with all 6 rules.
- **C, majority**: always INC-RENT, the majority class of the dev set.

Primary comparison: **A vs B on the holdout** (50 cases, 10 per class). The dev set (88
cases, 72 of them INC-RENT) is secondary: its majority baseline is already 81.8%, and
its expense classes are too small to read per class.

## Expected results

1. **Quality: B equal to or better than A, by a small margin.** With 6 rules and k=5,
   A always sees a subset of what B sees. Retrieval can only leave the right rule out;
   it can never add a rule B lacks. A should lose only the cases where the right rule
   ranks 6th. Most likely where rules are close: INC-COMM (payments that also mention
   rent) and EXP-TAX vs EXP-SERV.
2. **Both A and B above C.** On dev, both should beat the 81.8% majority baseline. On
   the holdout, C scores 0% by construction because INC-RENT is not in it.
3. **Cost: B slightly more expensive per call.** One extra rule adds about 6% to the
   prompt text, so about 5% more input tokens per call. Output should be the same.
4. **Latency: B faster per record.** It skips one Pinecone query; LLM time should be
   similar.
5. **The raw_description fix (commit cdff49d), A on dev, one run before and one after.**
   Small or no change on dev: before the fix, rent payments still reached the model
   with intent `rent_payment`, which already points to INC-RENT. Where the fix should
   matter is the 10 INC-COMM holdout cases, which do not reach the model without their
   text. This check does not cover them; the full run does.

## What counts as a relevant difference

- On the holdout, one case is 2 points of accuracy and 10 points of recall in its class.
  Any difference in a single class (n=10) is read as anecdotal.
- **Relevant**: a difference of at least 5 points of accuracy (3 of 50 cases) or 0.05
  of macro-F1, in the same direction in all 3 runs.
- **Evidence**: an exact McNemar test on the per-case majority over the 3 runs, with
  p < 0.05. With 50 cases that needs at least 6 discordant cases all in one direction,
  or something like 8 against 1.
- Below that, the report says "no difference detected with this sample", never "they
  are equal".

## Decision written in advance

- If B is not worse than A by the relevant margin, B is preferred **for this rule set**:
  fewer moving parts, no vector database, lower latency. RAG is worth reconsidering when
  the rules no longer fit comfortably in one prompt.
- If A beats B by the relevant margin, A stays.
- Per rule 2 of the experiment, no prompt or rule is changed after looking at holdout
  results. Any change is made on dev and logged.

Model `claude-haiku-4-5-20251001` (returned: claude-haiku-4-5-20251001), anthropic SDK 0.120.2, pinecone SDK 9.1.0, Python 3.12.0, temperature 0.0, seed 42, 3 runs, k=5, embedding `multilingual-e5-large`, run on 2026-12-15T20:26:27+00:00.

## Cases per class

Small classes: on a class with n cases, one error moves its recall by 1/n.

## How to read the intervals

Accuracy, macro-F1 and per-class metrics are computed on unique cases: each case counts once,
with the label it got in most of its runs. Intervals are Wilson 95% intervals over those cases.
The repeated runs are not used to narrow the interval: they send the same inputs to the same
model at temperature 0, so they measure run-to-run variation (the Unstable cases column), not
how the categorizer does on cases it has not seen. Counting 3 runs of 50 cases as 150 trials
would make the interval look narrower than the data supports. Per-run numbers are in
results.json. Macro-F1 has no interval here: it is not a single proportion.

- **dev** (88): EXP-MAINT 7, EXP-SERV 3, EXP-UTIL 6, INC-RENT 72
- **holdout** (50): EXP-MAINT 10, EXP-SERV 10, EXP-TAX 10, EXP-UTIL 10, INC-COMM 10

## dev

| Variant | Accuracy, cases correct (Wilson 95%) | Macro-F1 | Unstable cases | Errors | Cost USD | USD / 1000 | Latency p50 / p95 s |
|---|---|---|---|---|---|---|---|
| A | 1.000, 88/88 (0.958-1.000) | 1.000 | 0 | 0 | 0.5338 | 2.022 | 1.88 / 2.36 |
| B | 1.000, 88/88 (0.958-1.000) | 1.000 | 0 | 0 | 0.5508 | 2.086 | 1.58 / 1.84 |
| C | 0.818, 72/88 (0.725-0.885) | 0.225 | 0 | 0 | 0.0000 | 0.000 | - |

| Class | n | A P / R / F1, recall Wilson 95% | B P / R / F1, recall Wilson 95% | C P / R / F1, recall Wilson 95% |
|---|---|---|---|---|
| EXP-MAINT | 7 | 1.00 / 1.00 / 1.00, 0.65-1.00 | 1.00 / 1.00 / 1.00, 0.65-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.35 |
| EXP-SERV | 3 | 1.00 / 1.00 / 1.00, 0.44-1.00 | 1.00 / 1.00 / 1.00, 0.44-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.56 |
| EXP-UTIL | 6 | 1.00 / 1.00 / 1.00, 0.61-1.00 | 1.00 / 1.00 / 1.00, 0.61-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.39 |
| INC-RENT | 72 | 1.00 / 1.00 / 1.00, 0.95-1.00 | 1.00 / 1.00 / 1.00, 0.95-1.00 | 0.82 / 1.00 / 0.90, 0.95-1.00 |

## holdout

| Variant | Accuracy, cases correct (Wilson 95%) | Macro-F1 | Unstable cases | Errors | Cost USD | USD / 1000 | Latency p50 / p95 s |
|---|---|---|---|---|---|---|---|
| A | 1.000, 50/50 (0.929-1.000) | 1.000 | 0 | 0 | 0.2931 | 1.954 | 1.75 / 2.03 |
| B | 1.000, 50/50 (0.929-1.000) | 1.000 | 0 | 0 | 0.3027 | 2.018 | 1.44 / 1.57 |
| C | 0.000, 0/50 (0.000-0.071) | 0.000 | 0 | 0 | 0.0000 | 0.000 | - |

| Class | n | A P / R / F1, recall Wilson 95% | B P / R / F1, recall Wilson 95% | C P / R / F1, recall Wilson 95% |
|---|---|---|---|---|
| EXP-MAINT | 10 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.28 |
| EXP-SERV | 10 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.28 |
| EXP-TAX | 10 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.28 |
| EXP-UTIL | 10 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.28 |
| INC-COMM | 10 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 1.00 / 1.00 / 1.00, 0.72-1.00 | 0.00 / 0.00 / 0.00, 0.00-0.28 |

## Paired A vs B on dev (majority of runs per case, exact McNemar)

- A right, B wrong: 0 []
- B right, A wrong: 0 []
- two-sided p = 1.000

## Paired A vs B on holdout (majority of runs per case, exact McNemar)

- A right, B wrong: 0 []
- B right, A wrong: 0 []
- two-sided p = 1.000

## Extractor intent check

- dev:INC-RENT (expected 'rent_payment'): 72/72 correct; got {'rent_payment': 72}
- holdout:INC-COMM (expected 'other'): 0/10 correct; got {'expense': 10}
