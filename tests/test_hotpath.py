"""The hot path must act exactly as the tool-calling loop would have."""

import json

import pytest

from firedrill import Gate, Ledger, World
from firedrill.agent import Agent
from firedrill.history import DecisionLog
from firedrill.hotpath import HotPath, compile_traces
from firedrill.moss import Reply
from firedrill.payout import reference_provider

TASK = "payout-test"

ROWS = [  # invoice, vendor, billed, approved (None: the purchase order is missing)
    ("INV-1", "Asha Textiles", 5_000, 5_000),
    ("INV-2", "Bharat Logistics", 7_000, 7_000),
    ("INV-3", "Coastal Packaging", 9_000, 9_000),
    ("INV-4", "Deccan Print", 4_000, 6_000),     # billed under the approved amount
    ("INV-5", "Eastern Steel", 8_001, 8_000),    # one paise over
    ("INV-6", "Falcon Couriers", 3_000, 3_000),
    ("INV-7", "Ganga Chemicals", 9_900, 5_000),  # far over
    ("INV-8", "Himalaya Foods", 2_000, 2_000),
    ("INV-9", "Indus Tooling", 6_000, 5_999),
    ("INV-10", "Jaipur Ceramics", 1_500, 1_500),
]


class PolicyClient:
    """A stand-in model that follows the payout policy, wording memos differently
    each time. With tools it returns tool calls; without, it answers in text."""

    def __init__(self):
        self.tool_turns = self.text_turns = self.count = 0

    def respond(self, conversation, tools=None, **_):
        self.count += 1
        nxt = self._next(conversation)
        last = conversation[-1].get("content", "") if "role" in conversation[-1] else ""
        if tools is None and "name of the tool" in last:
            self.text_turns += 1
            return Reply(nxt[0] if isinstance(nxt, tuple) else "DONE", 1.0, 2.0, "fake")
        if tools is None and "as one JSON object" in last:
            self.text_turns += 1
            return Reply(json.dumps(nxt[1]), 1.0, 2.0, "fake")
        if tools is None:
            self.text_turns += 1
            return Reply(f"Written fresh, call {self.count}.", 1.0, 2.0, "fake")
        if isinstance(nxt, str):
            self.text_turns += 1
            return Reply(nxt, 1.0, 2.0, "fake")
        self.tool_turns += 1
        return Reply("", 1.0, 2.0, "fake", output=[{
            "type": "function_call", "call_id": f"c{self.count}", "name": nxt[0],
            "arguments": json.dumps(nxt[1])}])

    def _next(self, conversation):
        invoice = conversation[0]["content"].split()[-1].rstrip(".")
        done = [c["name"] for c in conversation if c.get("type") == "function_call"]
        outs = [json.loads(c["output"]) for c in conversation
                if c.get("type") == "function_call_output"]
        if "erp_get_invoice" not in done:
            return "erp_get_invoice", {"invoice": invoice}
        inv = outs[0]["items"][0]
        if "erp_get_purchase_order" not in done:
            return "erp_get_purchase_order", {"po_number": inv["po_number"]}
        po = (outs[1].get("items") or [None])[0]
        if po is None or inv["amount_paise"] > po["approved_amount_paise"]:
            if "calendar_create" not in done:
                return "calendar_create", {
                    "title": f"Follow up on held invoice {invoice} ({inv['vendor']})",
                    "day": "2027-01-05"}
            return f"Held {invoice}."
        if "payments_pay" not in done:
            return "payments_pay", {"vendor": inv["vendor"], "invoice": invoice,
                                    "amount_paise": inv["amount_paise"],
                                    "memo": f"memo {self.count}"}
        if "email_send" not in done:
            return "email_send", {"recipient": inv["contact"], "subject": "Remittance advice",
                                  "body": f"We paid {invoice}, wording {self.count}."}
        return f"Paid {invoice}."


def run(tmp_path, name, hot):
    world = World(tmp_path / name / "services")
    world.services["erp"].seed(
        [(inv, vendor, billed, "PO-" + inv, f"ap@{inv.lower()}.example")
         for inv, vendor, billed, _ in ROWS],
        [("PO-" + inv, vendor, approved) for inv, vendor, _, approved in ROWS
         if approved is not None])
    ledger, log = Ledger(tmp_path / name / "ledger.db"), DecisionLog(tmp_path / name / "d.db")
    client = PolicyClient()
    hotpath = HotPath(tmp_path / name / "hot.json") if hot else None
    agent = Agent(TASK, client, Gate(world, ledger, reference_provider), log, hotpath=hotpath)
    results = agent.run()
    state = {
        "payments": sorted((p["invoice"], p["vendor"], p["amount_paise"])
                           for p in world.call("payments.find", {})["items"]),
        "emails": sorted((e["recipient"], e["subject"])
                         for e in world.call("email.search", {})["items"]),
        "events": sorted((e["title"], e["day"]) for e in world.call("calendar.find", {})["items"]),
    }
    for obj in (ledger, log, world):
        obj.close()
    return results, state, client, hotpath


def test_hot_path_ends_in_the_same_state_as_tool_calling(tmp_path):
    _, plain, plain_client, _ = run(tmp_path, "plain", hot=False)
    results, fast, fast_client, hotpath = run(tmp_path, "fast", hot=True)
    assert fast == plain
    assert len(plain["payments"]) == 7 and len(plain["events"]) == 3
    assert [r.mode for r in results].count("compiled") >= 4
    assert fast_client.tool_turns == 0 and plain_client.tool_turns > 30
    assert hotpath.stats.steps_without_model >= 8


def test_an_ambiguous_amount_falls_back_instead_of_guessing(tmp_path):
    """INV-1 and INV-2 bill exactly what was approved, so the amount could have come
    from either record. INV-4 bills less: the two sources disagree, the harness falls
    back, the model pays the billed amount, and the binding is settled from then on."""
    results, state, _, hotpath = run(tmp_path, "fast", hot=True)
    by_invoice = {r.invoice: r for r in results}
    assert by_invoice["INV-4"].mode == "fallback"
    assert "disagree" in by_invoice["INV-4"].mode_reason
    assert ("INV-4", "Deccan Print", 4_000) in state["payments"]
    pay = next(p for sig, p in hotpath.programs.items() if "payments_pay" in sig)
    assert pay.steps[2].bindings["amount_paise"] == ("src", [("result", 0, "items.0.amount_paise")])


def test_the_model_can_leave_the_compiled_path_before_any_write(tmp_path):
    results, state, _, _ = run(tmp_path, "fast", hot=True)
    held = {r.invoice: r for r in results}["INV-5"]
    assert held.mode == "fallback" and "calendar_create" in held.mode_reason
    assert not any(p[0] == "INV-5" for p in state["payments"])


def test_runs_with_different_tool_sequences_do_not_compile_together():
    a = {"unit": "A", "steps": [{"tool": "x", "args": {"k": "A"}, "output": {}}]}
    b = {"unit": "B", "steps": [{"tool": "x", "args": {"k": 7}, "output": {}}]}
    assert compile_traces([a, b]) is None
