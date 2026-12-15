"""A contract provider that asks a model on Moss Inference for the contract.

The model sees the tool catalogue, the exact write about to be sent and, on a
retry, the reason the drill rejected its previous contract. It answers in
strict JSON. Nothing it returns is trusted: the drill executes it on a twin.
"""

from __future__ import annotations

import json
from typing import Any

from .contract import EFFECT_PLACEHOLDER, ContractError, ToolSpec
from .moss import FAST_MODEL, MossClient

TOOL_CATALOGUE = """\
payments.pay(vendor, invoice, amount_paise, reference, memo)        WRITE  creates a settled payment
payments.reverse(reference)                                         WRITE  reverses settled payments with that reference
payments.schedule(vendor, invoice, amount_paise, pay_on, reference, memo)  WRITE  creates a payment that settles on pay_on; until then its status is "scheduled"
payments.cancel(reference)                                          WRITE  cancels scheduled payments with that reference
payments.find(reference, invoice, status)                           READ   status defaults to "settled"; returns {count, items}
payments.list()                                                     READ   every payment, any status
email.send(recipient, subject, body, effect_header)                 WRITE  sends a message; a sent message cannot be unsent
email.search(subject, recipient, effect_header)                     READ   exact match on the fields given; returns {count, items}
calendar.create(title, day, external_id)                            WRITE  creates an active event
calendar.cancel(external_id)                                        WRITE  cancels active events with that external_id
calendar.find(external_id, title, status)                           READ   status defaults to "active"; returns {count, items}
"""

INSTRUCTIONS = f"""\
You write recovery contracts for an agent runtime. A write is about to be sent to a
service. If the process crashes, the runtime must find out whether THIS write landed,
and be able to undo it.

Return a contract with:
- probe: one READ tool call that returns count >= 1 only if this exact write landed.
  It must return count 0 before the write is sent, even if similar records from
  earlier runs already exist. The runtime has embedded a unique effect ID in the
  write. Use the literal string {EFFECT_PLACEHOLDER} as an argument value to refer to it.
- inverse: one WRITE tool call that undoes this write, or null if the write cannot
  be undone.
- note: one short sentence explaining the choice.

Arguments are given as a list of name and value pairs. Use only tools and argument
names from the catalogue. Omit arguments you do not need.

Tool catalogue:
{TOOL_CATALOGUE}"""

# The same instructions with the two hints removed: nothing says that similar records
# may already exist, or that the write carries an effect ID. Used only by
# scripts/contract_challenge.py, to see whether the drill catches the contracts a
# model writes when it is not told what to watch for.
PLAIN_INSTRUCTIONS = INSTRUCTIONS.replace(
    f"""  It must return count 0 before the write is sent, even if similar records from
  earlier runs already exist. The runtime has embedded a unique effect ID in the
  write. Use the literal string {EFFECT_PLACEHOLDER} as an argument value to refer to it.
""", "")
assert PLAIN_INSTRUCTIONS != INSTRUCTIONS

_ARGS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "value": {"type": "string"}},
        "required": ["name", "value"],
        "additionalProperties": False,
    },
}

CONTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "probe": {
            "type": "object",
            "properties": {"tool": {"type": "string"}, "args": _ARGS},
            "required": ["tool", "args"],
            "additionalProperties": False,
        },
        "inverse": {
            "anyOf": [
                {
                    "type": "object",
                    "properties": {"tool": {"type": "string"}, "args": _ARGS},
                    "required": ["tool", "args"],
                    "additionalProperties": False,
                },
                {"type": "null"},
            ]
        },
        "note": {"type": "string"},
    },
    "required": ["probe", "inverse", "note"],
    "additionalProperties": False,
}


def _pairs_to_dict(pairs: Any) -> dict[str, Any]:
    if isinstance(pairs, dict):
        return pairs
    return {p["name"]: p["value"] for p in pairs or [] if isinstance(p, dict) and "name" in p}


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


class ModelContractProvider:
    """Callable contract provider backed by a Moss Inference model."""

    def __init__(self, client: MossClient, model: str = FAST_MODEL, use_schema: bool = True,
                 reuse: bool = False, nonce: str = "", hints: bool = True,
                 instructions: str | None = None):
        self.client = client
        self.model = model
        self.use_schema = use_schema
        self.reuse = reuse
        self.nonce = nonce
        self.hints = hints
        self.instructions = instructions or (INSTRUCTIONS if hints else PLAIN_INSTRUCTIONS)
        self.log: list[dict] = []
        self.reused = 0
        self._shapes: dict[str, dict] = {}

    def __call__(self, spec: ToolSpec, args: dict[str, Any], effect_id: str,
                 feedback: str | None, attempt: int) -> dict[str, Any]:
        # A contract that passed the drill for this tool is reused as a shape:
        # its literal values are swapped for this write's. The gate drills it
        # again, and a failed drill comes back here with feedback.
        if attempt > 1:
            self._shapes.pop(spec.tool, None)
        elif self.reuse and spec.tool in self._shapes:
            self.reused += 1
            return _fill(self._shapes[spec.tool], args, effect_id)
        prompt = (
            f"The write about to be sent:\n"
            f"tool: {spec.tool}\n"
            f"arguments: {json.dumps(args)}\n"
        )
        if self.hints:
            prompt += (f"The effect ID {effect_id} is carried in the argument "
                       f"'{spec.effect_field}'.\n")
        if feedback:
            prompt += (f"\nYour previous contract failed the drill: {feedback}\n"
                       f"Write a corrected contract.\n")
        if self.nonce:
            prompt += f"\n(Internal trace id {self.nonce}. Never mention or use it.)\n"
        reply = self.client.respond(
            prompt, instructions=self.instructions, model=self.model,
            schema=CONTRACT_SCHEMA if self.use_schema else None,
            schema_name="recovery_contract", max_output_tokens=400)
        entry = {"tool": spec.tool, "attempt": attempt, "ttft_ms": reply.ttft_ms,
                 "total_ms": reply.total_ms, "raw": reply.text}
        self.log.append(entry)
        try:
            data = _extract_json(reply.text)
            contract = {
                "probe": {"tool": data["probe"]["tool"],
                          "args": _pairs_to_dict(data["probe"].get("args"))},
                "inverse": None if data.get("inverse") is None else {
                    "tool": data["inverse"]["tool"],
                    "args": _pairs_to_dict(data["inverse"].get("args"))},
                "note": data.get("note", ""),
            }
        except (ValueError, KeyError, TypeError) as exc:
            raise ContractError(f"model output was not a valid contract ({exc})") from exc
        entry["contract"] = contract
        if self.reuse:
            self._shapes[spec.tool] = _shape(contract, args, effect_id)
        return contract


def _shape(value: Any, args: dict[str, Any], effect_id: str) -> Any:
    """Replace this write's literal values in a contract with named holes."""
    if isinstance(value, dict):
        return {k: _shape(v, args, effect_id) for k, v in value.items()}
    if isinstance(value, list):
        return [_shape(v, args, effect_id) for v in value]
    if value == effect_id:
        return "$effect_id"
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        for name, held in args.items():
            if type(held) is type(value) and held == value and str(value) not in ("", "0", "1"):
                return {"$arg": name}
    return value


def _fill(value: Any, args: dict[str, Any], effect_id: str) -> Any:
    if isinstance(value, dict):
        if set(value) == {"$arg"}:
            return args.get(value["$arg"])
        return {k: _fill(v, args, effect_id) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, args, effect_id) for v in value]
    return value
