# OpsFin

**An AI engine that finds the money nobody is checking for.**

Most finance tooling assumes the numbers arriving in it are already correct. Ledgers record, dashboards report, and both take the underlying data on faith. OpsFin sits one layer earlier: it reads messy operational data, detects the leaks and the anomalies, works out which ones are worth someone's attention, and routes them to a human who decides.

Rules detect. An agent reasons. A human approves. Nothing is posted automatically.

---

## What it does

Given payment records, contracts, expenses and transaction feeds, OpsFin:

- **Extracts** structure from free-text payment descriptions using an LLM with tool use, returning typed fields plus a confidence score.
- **Categorizes** each record against a rule set retrieved from a vector index, so classification is grounded in the organization's own rules rather than the model's recall.
- **Reconciles** payments against expected schedules with deterministic logic, flagging missing income, duplicates, late payments, dormant charges and miscategorized records.
- **Investigates** the ambiguous cases with an agent that queries the database through tools, proposes a resolution, and reports how confident it is.
- **Escalates** to Slack with the finding, the money at risk, and the exact command to approve it.
- **Records** every action in an audit log, so any number on the dashboard can be traced back to who accepted what and when.

The same core runs across two different domains, rentals and e-commerce, with only domain-specific rules swapped out. That separation is the point: the engine is not built around one business.

---

## Screenshots

### Operations dashboard

Collection rate, outstanding receivables, money at risk and open anomalies, with the largest exposures broken down by anomaly type.

![Operations dashboard](docs/images/dashboard-rentals.png)

### What the engine found

Deterministic rules catch the clear-cut cases: missing rent, a duplicate payment, recurring charges on a property that left management, an expense filed under the wrong category. The long entries are the agent's own reasoning on payments that matched no schedule, including the ones where it declined to guess. Two identical unpaid schedules for the same amount and period is not a match problem, it is a case for a human, and the agent says so rather than picking one.

![Detected anomalies with the agent's reasoning](docs/images/anomaly-detection.png)

### Who did what

Every proposal and every approval is recorded, with the actor distinguished. The agent proposes. The human posts.

![Audit trail](docs/images/audit-trail.png)

### One engine, two domains

The same detection machinery pointed at Shopify, Stripe and app-fee feeds: refund-driven margin erosion, a payout gap against net sales, and subscriptions still billing for an app that was uninstalled.

![E-commerce tab](docs/images/dashboard-ecommerce.png)

---

## Why the split between rules and the model

The decision that shapes the whole system is which part of the work the model is allowed to touch.

**Deterministic code owns every number.** Reconciliation, totals, variances and threshold checks are ordinary logic. They have to be exact, cheap, repeatable and auditable, and a language model is the wrong tool for all four. A margin that changes between two runs is worse than no margin.

**The agent owns the judgement.** When a payment matches no schedule, deciding whether it belongs to a contract requires weighing amount, date, tenant and history. That is genuinely ambiguous, and it is where a model with tools earns its cost.

**A human owns the decision.** The agent proposes and never posts. Proposals above a confidence threshold with a single unambiguous candidate are offered for one-click approval; everything else waits for explicit sign-off. Both paths write to the audit log.

This is what makes the output usable in a finance context. The model adds speed and explanation, not authority.

---

## Measuring it instead of trusting it

Classification quality is measured against a gold-labelled dataset rather than assessed by eye. The evals harness scores overall and per-class accuracy and lists the misses.

The first real run scored 63.6% overall: expense categories were perfect, but rent payments were being mislabelled because retrieval was not surfacing the right rule, so the model picked the least-bad option available to it. The fix followed from the evidence rather than from intuition: widen retrieval, strengthen the rule with explicit signals, and feed the extractor's inferred intent into the categorization prompt as a direction signal.

Changing a prompt without a number to check it against is guesswork. The harness is what turns it into engineering.

---

## Architecture

```
   ingestion            processing                  serving
   ─────────            ──────────                  ───────
   n8n feeds  ─┐
               ├─►  extract (LLM + tool use)
   manual form ┘         │
                         ▼
                    categorize (RAG over the rule set)
                         │
                         ▼
                    reconcile (deterministic rules)
                         │
                         ▼
                    anomaly agent (tool use, ambiguous cases only)
                         │
                         ▼
                     PostgreSQL  ──►  FastAPI  ──►  React dashboard
                         │
                         └──►  Slack escalation  +  audit log
```

---

## Stack

| Layer | Choice |
|---|---|
| Language | Python |
| LLM | Anthropic API (Haiku for extraction and categorization, Sonnet for the agent) |
| Retrieval | Pinecone with integrated embeddings |
| Database | PostgreSQL |
| API | FastAPI |
| Frontend | React (Vite) |
| Ingestion | n8n |
| Hosting | Railway |

---

## Repository layout

```
db/          schema.sql, the data model
scripts/     data generation and an idempotent loader
pipeline/    extract, categorize, reconcile, agent, evals, notify
rag/         rule definitions and the vector store client
dashboard/   metrics, FastAPI app, and the React frontend in web/
data/        gold labels and ground truth for the evals
```

---

## Running it locally

Requires Python 3.11+, Node 18+, and a PostgreSQL instance.

```bash
# 1. Configure
cp .env.example .env        # then fill in your own values

# 2. Install
pip install -r requirements.txt
cd dashboard/web && npm install && cd ../..

# 3. Load the data
python scripts/generate_data.py
python scripts/load_db.py

# 4. Run the pipeline
python -m pipeline.extract
python -m pipeline.categorize
python -m pipeline.evals          # scores categorization against the gold labels
python -m pipeline.reconcile
python -m pipeline.agent
python -m pipeline.reconcile_ecom

# 5. Serve
uvicorn dashboard.api:app --reload --port 8000
cd dashboard/web && npm run dev   # in a second terminal
```

Approving a proposal:

```bash
python -m pipeline.agent --apply            # posts high-confidence, single-candidate proposals
python -m pipeline.agent --approve 54       # explicit sign-off on one case
```

---

## A note on the data

The rentals dataset is fully anonymized and the e-commerce dataset is synthetic. The repository ships the generator, not the generated data. No real client record is included here.

Input records are in Spanish while all system output is in English, which is deliberate: the pipeline reads the data in whatever language the business writes it and reports in the language the reader needs.

---

## What I would build next

- Backfill handling, so a record arriving after a period closes triggers a restatement with an as-of trail rather than silently changing a reported figure.
- Threshold tuning driven by which alerts people actually act on, to keep the signal worth reading.
- A confidence calibration study: comparing the agent's stated confidence against how often it turns out to be right.

---

Built by [Francisco Castro](https://franciscojcdev.github.io/) · [LinkedIn](https://linkedin.com/in/francisco-castro-126122191)
