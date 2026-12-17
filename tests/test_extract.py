"""Extraction: the regression for the missing raw_description (commit cdff49d) and the
low-confidence signal on vague descriptions."""

from fakes import FakeAnthropic

from pipeline import extract

PAYLOAD = {"amount": 180000.0, "currency": "ARS", "paid_date": "2026-02-06",
           "reference": "R4410", "raw_description": "TRANSF PEREZ ALQ FEB"}

# What the model returns through the tool: the schema has no raw_description field.
TOOL_INPUT = {"counterparty": "PEREZ", "amount": 180000, "currency": "ARS",
              "period_month": "2026-02", "reference": None, "intent": "rent_payment",
              "confidence": 0.92, "notes": "clear"}


def test_call_claude_returns_raw_description():
    # Regression: categorization reads raw_description from these fields. Without it,
    # payments were categorized from the counterparty name alone.
    client = FakeAnthropic(TOOL_INPUT)
    fields = extract.call_claude(client, PAYLOAD)
    assert fields["raw_description"] == "TRANSF PEREZ ALQ FEB"
    # the model's own fields are kept as returned
    assert {k: fields[k] for k in TOOL_INPUT} == TOOL_INPUT


def test_call_claude_forces_the_extraction_tool():
    client = FakeAnthropic(TOOL_INPUT)
    extract.call_claude(client, PAYLOAD)
    (call,) = client.messages.calls
    assert call["tool_choice"] == {"type": "tool", "name": "record_extraction"}
    assert "TRANSF PEREZ ALQ FEB" in call["messages"][0]["content"]


def test_heuristic_returns_raw_description():
    fields = extract.heuristic(PAYLOAD)
    assert fields["raw_description"] == "TRANSF PEREZ ALQ FEB"


def test_vague_description_gets_low_confidence():
    vague = {**PAYLOAD, "raw_description": "TRF 00219 varios conceptos ver detalle"}
    assert extract.heuristic(vague)["confidence"] < 0.5   # below the review threshold
    assert extract.heuristic(PAYLOAD)["confidence"] >= 0.5
