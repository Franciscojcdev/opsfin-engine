"""Triage: the deterministic barrier between the agent's proposal and what gets recorded.

candidates are the unpaid schedules that match the payment by amount and month, as
agent.unpaid_schedules() returns them. The agent's recommendation is never trusted alone.
"""

from pipeline.agent import triage


def cand(schedule_id, contract_id):
    return {"schedule_id": schedule_id, "contract_id": contract_id}


def proposal(rec, sched=None, contract=None, conf=0.9):
    return {"recommendation": rec, "matched_schedule_id": sched, "matched_contract_id": contract,
            "confidence": conf, "rationale": "..."}


def test_case_71_no_match_with_two_candidates_goes_to_review():
    # The real agent once labelled the ambiguous 250000 payment no_match, although two
    # unpaid March rents (contracts 10 and 12) match it. That needs a human, not a dead end.
    out = triage(proposal("no_match", conf=0.3), [cand(57, 10), cand(69, 12)])
    assert out["recommendation"] == "needs_review"
    assert out["agent_recommendation"] == "no_match"   # what the agent said is kept
    assert "2 unpaid" in out["triage_note"]


def test_no_match_with_one_candidate_goes_to_review():
    out = triage(proposal("no_match"), [cand(54, 9)])
    assert out["recommendation"] == "needs_review"


def test_no_match_without_candidates_stays_no_match():
    out = triage(proposal("no_match", conf=0.2), [])
    assert out["recommendation"] == "no_match"
    assert "triage_note" not in out


def test_auto_approve_with_the_single_candidate_it_proposed_stays():
    out = triage(proposal("auto_approve", 54, 9, conf=0.96), [cand(54, 9)])
    assert out["recommendation"] == "auto_approve"
    assert "triage_note" not in out


def test_auto_approve_with_several_candidates_goes_to_review():
    out = triage(proposal("auto_approve", 57, 10, conf=0.97), [cand(57, 10), cand(69, 12)])
    assert out["recommendation"] == "needs_review"
    assert out["agent_recommendation"] == "auto_approve"


def test_auto_approve_of_a_schedule_that_is_not_the_candidate_goes_to_review():
    out = triage(proposal("auto_approve", 69, 12, conf=0.97), [cand(57, 10)])
    assert out["recommendation"] == "needs_review"


def test_auto_approve_with_no_candidates_goes_to_review():
    out = triage(proposal("auto_approve", 57, 10, conf=0.97), [])
    assert out["recommendation"] == "needs_review"


def test_auto_approve_below_the_confidence_threshold_goes_to_review():
    out = triage(proposal("auto_approve", 54, 9, conf=0.8), [cand(54, 9)])
    assert out["recommendation"] == "needs_review"


def test_needs_review_is_never_promoted():
    out = triage(proposal("needs_review", 54, 9, conf=0.99), [cand(54, 9)])
    assert out["recommendation"] == "needs_review"


def test_the_agent_proposal_is_not_modified():
    p = proposal("no_match")
    triage(p, [cand(54, 9)])
    assert p["recommendation"] == "no_match"
