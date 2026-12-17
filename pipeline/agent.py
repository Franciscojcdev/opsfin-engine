"""
Block 3 (part 2) - the anomaly agent

For cases the rules could not resolve (unmatched payments like #54 "TRF 00219 varios conceptos"),
an agent investigates with tools and PROPOSES a resolution. It never posts to the ledger on its
own: in an accounting context a human holds the commit. Triage by confidence:
  - confidence >= 0.95 and a single unambiguous candidate  -> recommendation "auto_approve"
    (a human approves in one click; with --apply that approval is simulated and the match posts)
  - otherwise                                              -> "needs_review" (full human review)
  - no plausible candidate                                 -> "no_match" (escalate)
The model's label is not trusted alone: triage() checks it against the unpaid schedules that
match by amount and month, so no_match with a candidate, or auto_approve that is not the single
candidate, is sent to needs_review.

Model: Sonnet, because this is the reasoning step. Extraction and categorization used Haiku.
The heavy model is spent only where judgment is needed.

Run:
  python -m pipeline.agent --mock          # deterministic investigator, no API, tests the loop + DB
  python -m pipeline.agent                 # real agent (Anthropic tool-use), proposes only
  python -m pipeline.agent --apply         # auto-post proposals that are auto_approve (>=0.95, one-click bulk)
  python -m pipeline.agent --approve 54    # explicit human approval of one case, regardless of threshold
"""

import json
import os
import sys
from collections import defaultdict

from pipeline import notify
from pipeline.db import get_conn

MODEL = "claude-sonnet-5"
AUTO_APPROVE_MIN = 0.95

# Language: the prompt and tool descriptions are in Spanish, like the payment records, and ask
# for an English rationale. Everything this module writes on its own (tags, suggested actions,
# the mock's rationale) is in English. The prompt was left as it is on purpose: rewriting it
# changes what the model sees, and that needs a real agent run to check, not a mock one.
SYSTEM = """Sos un agente de reconciliacion para una inmobiliaria. Recibis un pago que las reglas
no pudieron asignar a ningun contrato porque su descripcion es ambigua. Tu trabajo es investigar
con las herramientas disponibles y proponer si ese pago corresponde a alguna cuota de alquiler
impaga, o si no hay match claro.

Reglas de decision:
- Nunca decidas sin evidencia. Usa las herramientas para ver el pago, buscar cuotas impagas que
  coincidan por monto y periodo, y confirmar el contrato.
- Si hay UNA sola cuota impaga que coincide claramente por monto y mes, es un match fuerte.
- Si hay varias candidatas o la evidencia es debil, la confianza baja.
- No estas autorizado a escribir en los libros. Solo propones. Un humano aprueba.

Cuando tengas tu conclusion, llama a submit_resolution UNA vez con tu decision final.
Si propones un match (auto_approve o needs_review), incluí SIEMPRE matched_schedule_id y
matched_contract_id. Solo dejalos en null si la recomendacion es no_match.
Respond and write the rationale in English, since this system serves an English-speaking team."""

TASK = "Investiga el pago #{payment_id} y proponer una resolucion."

TOOLS = [
    {"name": "get_payment", "description": "Datos de un pago por id.",
     "input_schema": {"type": "object", "properties": {"payment_id": {"type": "integer"}},
                      "required": ["payment_id"]}},
    {"name": "list_unpaid_schedules",
     "description": "Cuotas de alquiler impagas (sin pago asignado), opcionalmente filtradas por monto y mes (YYYY-MM).",
     "input_schema": {"type": "object", "properties": {
         "amount": {"type": "number"}, "month": {"type": "string"}}}},
    {"name": "get_contract", "description": "Datos de un contrato por id (inquilino, alquiler, propiedad).",
     "input_schema": {"type": "object", "properties": {"contract_id": {"type": "integer"}},
                      "required": ["contract_id"]}},
    {"name": "submit_resolution", "description": "Tu decision final.",
     "input_schema": {"type": "object", "properties": {
         "matched_schedule_id": {"type": ["integer", "null"]},
         "matched_contract_id": {"type": ["integer", "null"]},
         "confidence": {"type": "number"},
         "recommendation": {"type": "string", "enum": ["auto_approve", "needs_review", "no_match"]},
         "rationale": {"type": "string"}},
         "required": ["confidence", "recommendation", "rationale"]}},
]


# ------------------------------------------------------------------ tool implementations
def unpaid_schedules(cur, amount=None, month=None):
    cur.execute("SELECT id, contract_id, paid_date FROM payments WHERE contract_id IS NOT NULL")
    paid = defaultdict(set)
    for _, cid, pd in cur.fetchall():
        if pd:
            paid[cid].add((pd.year, pd.month))
    cur.execute("SELECT id, contract_id, period, due_date, amount_due FROM rent_schedule ORDER BY id")
    out = []
    for sid, cid, period, due, amt in cur.fetchall():
        if (period.year, period.month) in paid.get(cid, set()):
            continue  # already has a payment that month
        if amount is not None and abs(float(amt) - float(amount)) > 0.5:
            continue
        if month is not None and period.strftime("%Y-%m") != month:
            continue
        out.append({"schedule_id": sid, "contract_id": cid, "period": period.isoformat(),
                    "due_date": due.isoformat(), "amount_due": float(amt)})
    return out


def dispatch(cur, name, args):
    if name == "get_payment":
        cur.execute("SELECT id, contract_id, paid_date, amount, raw_description FROM payments WHERE id=%s",
                    (args["payment_id"],))
        r = cur.fetchone()
        if not r:
            return {"error": "not found"}
        return {"payment_id": r[0], "contract_id": r[1], "paid_date": r[2].isoformat(),
                "amount": float(r[3]), "raw_description": r[4]}
    if name == "list_unpaid_schedules":
        return {"unpaid": unpaid_schedules(cur, args.get("amount"), args.get("month"))}
    if name == "get_contract":
        cur.execute("""SELECT c.id, c.monthly_rent, t.name, pr.label
                       FROM contracts c JOIN tenants t ON t.id=c.tenant_id
                       JOIN properties pr ON pr.id=c.property_id WHERE c.id=%s""", (args["contract_id"],))
        r = cur.fetchone()
        if not r:
            return {"error": "not found"}
        return {"contract_id": r[0], "monthly_rent": float(r[1]), "tenant": r[2], "property": r[3]}
    return {"error": f"unknown tool {name}"}


# ------------------------------------------------------------------ triage
def triage(proposal, candidates):
    """Pure routing of an agent proposal. No database, no model.

    candidates: the unpaid schedules that match the payment by amount and month
    (unpaid_schedules). The model reasons, but these two rules are checked in code:
      - if at least one candidate exists, the result is never no_match: a human looks.
      - auto_approve stands only with exactly one candidate, the one the agent proposed,
        and confidence >= AUTO_APPROVE_MIN. Otherwise it drops to needs_review.
    A rule never promotes: needs_review never becomes auto_approve.

    Returns a copy of the proposal with the final recommendation. When a rule overrides the
    agent, agent_recommendation keeps what the agent said and triage_note says why.
    """
    out = dict(proposal)
    rec = proposal.get("recommendation")
    n = len(candidates)
    note = None
    if rec == "no_match" and n >= 1:
        note = f"{n} unpaid schedule(s) match this payment by amount and month; a human must decide."
    elif rec == "auto_approve":
        proposed = proposal.get("matched_schedule_id")
        if n != 1:
            note = f"auto-approve needs exactly one matching unpaid schedule; found {n}."
        elif candidates[0]["schedule_id"] != proposed:
            note = (f"the only matching unpaid schedule is {candidates[0]['schedule_id']}, "
                    f"not the proposed {proposed}.")
        elif (proposal.get("confidence") or 0) < AUTO_APPROVE_MIN:
            note = f"confidence below {AUTO_APPROVE_MIN} for auto-approve."
    if note:
        out["agent_recommendation"] = rec
        out["recommendation"] = "needs_review"
        out["triage_note"] = note
    return out


def candidates_for(cur, payment_id):
    """The payment and the unpaid schedules that match it by amount and payment month."""
    pay = dispatch(cur, "get_payment", {"payment_id": payment_id})
    return pay, unpaid_schedules(cur, amount=pay["amount"], month=pay["paid_date"][:7])


# ------------------------------------------------------------------ recording + applying
def record_proposal(conn, payment_id, res):
    cur = conn.cursor()
    rec = res.get("recommendation")
    conf = res.get("confidence")
    sched = res.get("matched_schedule_id")
    contract = res.get("matched_contract_id")
    status = "escalated"  # a human still has to confirm; nothing hits the books here
    tag = {"auto_approve": "ONE-CLICK APPROVAL", "needs_review": "HUMAN REVIEW",
           "no_match": "NO MATCH - ESCALATED"}.get(rec, rec)
    explanation = (f"[{tag}] confidence {conf}. {res.get('rationale')}"
                   + (f" Proposal: assign to contract {contract}, schedule {sched}." if sched else "")
                   + (f" Triage: {res['triage_note']}" if res.get("triage_note") else ""))
    cur.execute("""UPDATE anomalies SET status=%s, explanation=%s,
                   suggested_action=%s
                   WHERE source='rentals' AND type='unmatched_payment' AND entity_ref=%s""",
                (status, explanation,
                 (f"Approve the agent's proposal: python -m pipeline.agent --approve {payment_id}"
                  if rec == "auto_approve" else "Review and decide manually."),
                 str(payment_id)))
    cur.execute("INSERT INTO audit_log (actor, action, entity_type, entity_ref, detail) VALUES (%s,%s,%s,%s,%s)",
                ("agent", "propose_resolution", "payment", str(payment_id), json.dumps(res)))
    conn.commit()
    cur.close()
    return rec, conf, sched, contract


def apply_proposal(conn, payment_id, sched, contract):
    """Simulates a human approving an auto_approve proposal: posts the match and clears the
    false missing. In production this runs only after a real human clicks approve.

    Idempotent: a payment that already has a contract is not posted again and nothing is
    written. Returns True if it posted, False if not. The payment row is locked (FOR UPDATE)
    so two approvals arriving at the same time cannot both see it unassigned."""
    cur = conn.cursor()
    cur.execute("SELECT contract_id FROM payments WHERE id=%s FOR UPDATE", (payment_id,))
    row = cur.fetchone()
    if row is None or row[0] is not None:
        conn.rollback()  # writes nothing and releases the lock
        cur.close()
        if row is None:
            print(f"  payment #{payment_id} not found; nothing posted.")
        else:
            print(f"  payment #{payment_id} is already assigned to contract {row[0]}; "
                  f"not posted again.")
        return False
    cur.execute("UPDATE payments SET contract_id=%s, rent_schedule_id=%s WHERE id=%s",
                (contract, sched, payment_id))
    cur.execute("""UPDATE reconciliations SET match_status='matched', expected_ref=%s
                   WHERE extraction_id = (SELECT e.id FROM extractions e
                       JOIN ingest_events ie ON ie.id=e.ingest_event_id
                       WHERE ie.doc_type='payment' AND ie.external_ref=%s)""",
                (f"rent_schedule:{sched}", str(payment_id)))
    cur.execute("""UPDATE anomalies SET status='resolved'
                   WHERE source='rentals' AND type='unmatched_payment' AND entity_ref=%s""",
                (str(payment_id),))
    cur.execute("""UPDATE anomalies SET status='resolved'
                   WHERE source='rentals' AND type='missing_rent' AND entity_ref=%s""",
                (str(sched),))
    cur.execute("INSERT INTO audit_log (actor, action, entity_type, entity_ref, detail) VALUES (%s,%s,%s,%s,%s)",
                ("human", "approve_and_post", "payment", str(payment_id),
                 json.dumps({"matched_schedule": sched, "contract": contract})))
    conn.commit()
    cur.close()
    return True


# ------------------------------------------------------------------ the agent loop
def open_unmatched(cur):
    cur.execute("""SELECT entity_ref FROM anomalies
                   WHERE source='rentals' AND type='unmatched_payment' AND status='open'""")
    return [int(r[0]) for r in cur.fetchall()]


def run_real(conn, payment_id):
    import anthropic
    client = anthropic.Anthropic()
    cur = conn.cursor()
    messages = [{"role": "user", "content": TASK.format(payment_id=payment_id)}]
    final = None
    for _ in range(8):  # safety cap on tool-use turns
        resp = client.messages.create(model=MODEL, max_tokens=1200, system=SYSTEM,
                                       tools=TOOLS, messages=messages)
        messages.append({"role": "assistant", "content": resp.content})
        calls = [b for b in resp.content if b.type == "tool_use"]
        if not calls:
            break
        results = []
        for tc in calls:
            if tc.name == "submit_resolution":
                final = dict(tc.input)
                results.append({"type": "tool_result", "tool_use_id": tc.id, "content": "ok, recorded"})
            else:
                out = dispatch(cur, tc.name, tc.input)
                print(f"  agent -> {tc.name}({tc.input}) -> {json.dumps(out)[:80]}")
                results.append({"type": "tool_result", "tool_use_id": tc.id, "content": json.dumps(out)})
        messages.append({"role": "user", "content": results})
        if final:
            break
    cur.close()
    return final


def run_mock(conn, payment_id):
    """Deterministic investigator: same steps, no LLM, to validate the loop and DB writes.
    Its confidence values are fixed (0.96, 0.5, 0.2) and it does not read the description, so
    they say nothing about how sure a model would be."""
    cur = conn.cursor()
    pay, cands = candidates_for(cur, payment_id)
    month = pay["paid_date"][:7]
    cur.close()
    if len(cands) == 1:
        c = cands[0]
        return {"matched_schedule_id": c["schedule_id"], "matched_contract_id": c["contract_id"],
                "confidence": 0.96, "recommendation": "auto_approve",
                "rationale": f"Only unpaid schedule matching by amount ({pay['amount']}) and month "
                             f"({month}): contract {c['contract_id']}, schedule {c['schedule_id']}."}
    if len(cands) > 1:
        return {"matched_schedule_id": None, "matched_contract_id": None, "confidence": 0.5,
                "recommendation": "needs_review",
                "rationale": f"{len(cands)} unpaid schedules match by amount; cannot pick one alone."}
    return {"matched_schedule_id": None, "matched_contract_id": None, "confidence": 0.2,
            "recommendation": "no_match", "rationale": "No unpaid schedule matches."}


def approve_one(conn, payment_id):
    """Explicit human approval of a single proposed match, regardless of the auto threshold.
    Reads the agent's last proposal from audit_log and posts it. Returns True if it posted."""
    cur = conn.cursor()
    cur.execute("""SELECT detail FROM audit_log
                   WHERE actor='agent' AND action='propose_resolution' AND entity_ref=%s
                   ORDER BY id DESC LIMIT 1""", (str(payment_id),))
    row = cur.fetchone()
    cur.close()
    if not row:
        print(f"  no agent proposal on record for payment #{payment_id}. Run the agent first.")
        return False
    res = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    sched = res.get("matched_schedule_id")
    contract = res.get("matched_contract_id")
    if not sched:
        print(f"  the proposal for #{payment_id} has no match to approve (recommendation was "
              f"'{res.get('recommendation')}').")
        return False
    if not apply_proposal(conn, payment_id, sched, contract):
        return False
    print(f"  human-approved: payment #{payment_id} -> schedule {sched} (contract {contract}). Posted.")
    return True


def main():
    args = sys.argv[1:]
    mock = "--mock" in args
    apply = "--apply" in args
    # --approve <id>: explicit human approval of one case, then exit.
    if "--approve" in args:
        i = args.index("--approve")
        if i + 1 >= len(args):
            raise SystemExit("Usage: python -m pipeline.agent --approve <payment_id>")
        conn = get_conn()
        approve_one(conn, int(args[i + 1]))
        conn.close()
        return

    if not mock:
        if "anthropic" not in sys.modules:
            try:
                import anthropic  # noqa
            except ImportError:
                raise SystemExit("Run: pip install anthropic  (or use --mock)")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("Set ANTHROPIC_API_KEY (or use --mock).")

    conn = get_conn()
    cur = conn.cursor()
    targets = open_unmatched(cur)
    cur.close()
    print(f"{len(targets)} unmatched payment(s) to investigate{' (mock)' if mock else ''}.\n")
    for pid in targets:
        print(f"Investigating payment #{pid}:")
        res = run_mock(conn, pid) if mock else run_real(conn, pid)
        if not res:
            print("  no resolution produced."); continue
        c = conn.cursor()
        _, cands = candidates_for(c, pid)
        c.close()
        res = triage(res, cands)
        rec, conf, sched, contract = record_proposal(conn, pid, res)
        print(f"  -> {rec} (conf {conf}) rationale: {res.get('rationale')}")
        if res.get("triage_note"):
            print(f"  -> triage changed the agent's '{res['agent_recommendation']}': {res['triage_note']}")
        if rec in ("needs_review", "auto_approve"):
            c = conn.cursor()
            c.execute("SELECT amount FROM payments WHERE id=%s", (pid,))
            amt = c.fetchone()[0]
            c.close()
            notify.send({
                "type": "unmatched_payment", "severity": "medium", "amount_impact": float(amt),
                "explanation": res.get("rationale")
                               + (f" Triage: {res['triage_note']}" if res.get("triage_note") else ""),
                "suggested_action": f"Review the agent's proposed match and approve with: "
                                    f"python -m pipeline.agent --approve {pid}",
            })
        if apply and rec == "auto_approve" and (conf or 0) >= AUTO_APPROVE_MIN and sched:  # noqa: SIM102
            if apply_proposal(conn, pid, sched, contract):
                print(f"  -> approved & posted: payment #{pid} -> schedule {sched} (human sign-off simulated).")
    conn.close()


if __name__ == "__main__":
    main()
