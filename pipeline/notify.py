"""
Block 5 - Slack escalation

When the agent sends an anomaly to human review (or a high-value leak is detected), notify the
team's Slack channel. Works two ways: if SLACK_WEBHOOK_URL is set (in .env), it posts for real;
if not, it prints the exact message it would send (simulated mode), so the demo works with no
network or account.

"""

import json
import os
import urllib.request


def _money(n):
    try:
        return "$" + format(round(float(n)), ",")
    except (TypeError, ValueError):
        return str(n)


def build_message(anomaly):
    """anomaly: dict with type, severity, amount_impact, explanation, suggested_action."""
    icon = {"high": ":red_circle:", "medium": ":large_yellow_circle:", "low": ":large_blue_circle:"}
    sev = anomaly.get("severity", "medium")
    title = anomaly.get("type", "anomaly").replace("_", " ").title()
    lines = [
        f"{icon.get(sev, ':white_circle:')} *OpsFin · anomaly needs review: {title}*",
        f"> {anomaly.get('explanation', '')}",
    ]
    if anomaly.get("amount_impact"):
        lines.append(f"*Money at risk:* {_money(anomaly['amount_impact'])}   *Severity:* {sev}")
    if anomaly.get("suggested_action"):
        lines.append(f"*Suggested action:* {anomaly['suggested_action']}")
    return "\n".join(lines)


def send(anomaly):
    text = build_message(anomaly)
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        print("\n[Slack escalation - SIMULATED (no SLACK_WEBHOOK_URL set)]")
        print(text)
        print("[end of simulated Slack message]\n")
        return "simulated"
    try:
        req = urllib.request.Request(
            url, data=json.dumps({"text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10)
        print("  Slack: escalation sent to the channel.")
        return "sent"
    except Exception as e:  # noqa: BLE001 - a Slack failure must never stop the pipeline
        print(f"  Slack send failed ({e}); message that would have been sent:\n{text}")
        return "error"


if __name__ == "__main__":
    # quick manual test
    send({"type": "unmatched_payment", "severity": "medium", "amount_impact": 180000,
          "explanation": "Payment of 180000 with no contract assigned. Needs agent review.",
          "suggested_action": "Review and confirm the proposed match."})
