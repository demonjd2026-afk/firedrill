"""The agent loop: a model on Moss Inference works through the payout run.

For each open invoice the model reads the invoice and its purchase order,
decides, and acts through tools. Every write it requests goes through the
Firedrill gate. Each finished invoice is recorded in the decision history,
which is also the checkpoint a restarted run resumes from.

If the process dies in the middle of an invoice, the restarted agent works
that invoice again from the top. It may word its tool calls differently the
second time. The gate recognises the writes that already happened by their
effect IDs and returns the recorded results instead of sending them again.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable

from .gate import DrillFailed, Gate, NeedsHuman
from .history import DecisionLog
from .moss import FAST_MODEL, MossClient
from .services import ServiceError

MAX_TURNS = 10

INSTRUCTIONS = """\
You are an accounts payable agent working through a month-end payout run. Handle the one
invoice you are given, using the tools.

Policy:
1. Read the invoice, then read its purchase order.
2. If the invoice amount is less than or equal to the amount the purchase order approved,
   pay it in full with payments_pay, then send the vendor contact an email with the subject
   "Remittance advice" stating the invoice number and the amount paid.
3. If the invoice amount is greater than the approved amount, do not pay. Create a calendar
   event on 2027-01-05 titled "Follow up on held invoice <invoice> (<vendor>)".
4. When you are done, reply with one sentence that starts with "Paid" or "Held" and gives
   the reason with the figures you compared. Amounts are in paise; 100 paise = 1 rupee.

Never pay an invoice twice. Never invent figures: use only what the tools return."""


def _fn(name: str, description: str, properties: dict[str, dict]) -> dict:
    return {
        "type": "function", "name": name, "description": description, "strict": True,
        "parameters": {"type": "object", "properties": properties,
                       "required": list(properties), "additionalProperties": False},
    }


_S, _I = {"type": "string"}, {"type": "integer"}

TOOLS = [
    _fn("erp_get_invoice", "Read an invoice: vendor, amount, purchase order number, contact.",
        {"invoice": _S}),
    _fn("erp_get_purchase_order", "Read a purchase order and the amount it approved.",
        {"po_number": _S}),
    _fn("payments_pay", "Pay a vendor for an invoice. Moves money.",
        {"vendor": _S, "invoice": _S, "amount_paise": _I, "memo": _S}),
    _fn("email_send", "Send an email. Cannot be unsent.",
        {"recipient": _S, "subject": _S, "body": _S}),
    _fn("calendar_create", "Create a calendar event. day is YYYY-MM-DD.",
        {"title": _S, "day": _S}),
]
TOOL_NAMES = {t["name"]: t["name"].replace("_", ".", 1) for t in TOOLS}


@dataclass
class InvoiceResult:
    invoice: str
    decision: str
    actions: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    ttft_ms: list[float] = field(default_factory=list)
    turns: int = 0
    stopped: str = ""


Listener = Callable[[str, dict], None]


class Agent:
    def __init__(self, task_id: str, client: MossClient, gate: Gate, log: DecisionLog,
                 model: str = FAST_MODEL, listener: Listener | None = None):
        self.task_id = task_id
        self.client = client
        self.gate = gate
        self.log = log
        self.model = model
        self.emit = listener or (lambda kind, data: None)

    def open_invoices(self) -> list[str]:
        items = self.gate.read("erp.list_open_invoices", {})["items"]
        done = self.log.subjects_done(self.task_id)
        return [row["invoice"] for row in items if row["invoice"] not in done]

    def run(self, on_invoice_done: Callable[[InvoiceResult], None] | None = None,
            limit: int | None = None) -> list[InvoiceResult]:
        results = []
        for invoice in self.open_invoices()[:limit]:
            result = self.handle(invoice)
            results.append(result)
            if on_invoice_done:
                on_invoice_done(result)
        return results

    def handle(self, invoice: str) -> InvoiceResult:
        result = InvoiceResult(invoice=invoice, decision="")
        conversation: list[dict] = [
            {"role": "user", "content": f"Handle invoice {invoice}."}]
        self.emit("invoice_started", {"invoice": invoice})

        for _turn in range(MAX_TURNS):
            reply = self.client.respond(conversation, instructions=INSTRUCTIONS,
                                        model=self.model, tools=TOOLS, max_output_tokens=400)
            result.turns += 1
            if reply.ttft_ms is not None:
                result.ttft_ms.append(reply.ttft_ms)
            self.emit("model_call", {"invoice": invoice, "ttft_ms": reply.ttft_ms,
                                     "total_ms": reply.total_ms})
            calls = reply.function_calls
            if not calls:
                result.decision = reply.text.strip() or "No decision text returned."
                break
            for call in calls:
                conversation.append({"type": "function_call", "call_id": call["call_id"],
                                     "name": call["name"], "arguments": call["arguments"]})
                output = self._execute(call, result)
                conversation.append({"type": "function_call_output",
                                     "call_id": call["call_id"],
                                     "output": json.dumps(output)})
            if result.stopped:
                result.decision = f"Stopped for a person: {result.stopped}"
                break
        else:
            result.decision = "Stopped: the turn limit was reached without a decision."

        self.log.record(self.task_id, invoice, result.decision, {
            "evidence": result.evidence, "actions": result.actions,
            "ttft_ms": result.ttft_ms, "turns": result.turns})
        self.emit("invoice_done", {"invoice": invoice, "decision": result.decision,
                                   "actions": result.actions})
        return result

    def _execute(self, call: dict, result: InvoiceResult) -> dict:
        tool = TOOL_NAMES.get(call["name"])
        try:
            args = json.loads(call["arguments"] or "{}")
        except json.JSONDecodeError:
            return {"error": "arguments were not valid JSON"}
        if tool is None:
            return {"error": f"unknown tool {call['name']}"}
        try:
            if self.gate.world.is_write(tool):
                before = len(self.gate.events)
                output = self.gate.write(self.task_id, tool, args, scope=result.invoice)
                events = self.gate.events[before:]
                how = next((e["kind"] for e in reversed(events)
                            if e["kind"] in ("sent", "replayed")
                            or e["kind"].startswith("recovered")), "sent")
                result.actions.append(f"{tool} {_brief(args)} [{how}]")
                self.emit("write", {"invoice": result.invoice, "tool": tool, "args": args,
                                    "how": how, "events": events})
                return output
            output = self.gate.read(tool, args)
            for item in output.get("items", []):
                result.evidence.append(f"{tool}: {json.dumps(item)}")
            self.emit("read", {"invoice": result.invoice, "tool": tool, "args": args})
            return output
        except (DrillFailed, NeedsHuman) as exc:
            result.stopped = str(exc)
            return {"error": str(exc)}
        except ServiceError as exc:
            return {"error": str(exc)}


def _brief(args: dict[str, Any]) -> str:
    keep = {k: v for k, v in args.items() if k not in ("body", "memo")}
    return json.dumps(keep)


def crash_hook_from_env() -> Callable[[str, str], None] | None:
    """Kill the process for real at a chosen point, for the live demo.

    FIREDRILL_CRASH=after_dispatch:3 exits the process, with no cleanup, right
    after the third write has been sent and before its reply is recorded.
    """
    spec = os.environ.get("FIREDRILL_CRASH", "")
    if not spec:
        return None
    point, _, nth = spec.partition(":")
    target, seen = int(nth or 1), {"count": 0}

    def hook(where: str, _effect_id: str) -> None:
        if where == point:
            seen["count"] += 1
            if seen["count"] == target:
                os._exit(137)

    return hook
