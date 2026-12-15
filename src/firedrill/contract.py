"""Tool registry, effect IDs and the recovery contract.

A recovery contract is what the model must supply before a write is sent:
a probe (how to tell whether this effect landed) and an inverse (how to undo
it, or None when no undo exists). Contracts are plain JSON so that a model can
return them as strict JSON output.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

EFFECT_PLACEHOLDER = "$effect_id"
OPERATORS = {
    "eq": lambda a, b: a == b,
    "gte": lambda a, b: a >= b,
}


class ContractError(Exception):
    """A contract is malformed."""


@dataclass(frozen=True)
class ToolSpec:
    """A write tool. business_key names the arguments that identify the effect.

    effect_field is the argument through which the runtime embeds the effect ID
    in the action itself, so that a probe can find it later.
    """

    tool: str
    business_key: tuple[str, ...]
    effect_field: str


WRITE_TOOLS: dict[str, ToolSpec] = {
    spec.tool: spec
    for spec in (
        ToolSpec("payments.pay", ("invoice",), "reference"),
        ToolSpec("payments.schedule", ("invoice", "pay_on"), "reference"),
        ToolSpec("email.send", ("recipient", "subject"), "effect_header"),
        ToolSpec("calendar.create", ("title", "day"), "external_id"),
    )
}


def mint_effect_id(task_id: str, spec: ToolSpec, args: dict[str, Any],
                   scope: str = "") -> str:
    """Derive the effect ID from the task, an optional scope and the business key.

    The scope is the unit of work the write belongs to (for the payout: the
    invoice being handled).

    Arguments outside the business key (a memo, a reworded body) do not change
    the ID, so a retry that rewords them is still recognised as the same effect.
    """
    missing = [k for k in spec.business_key if k not in args]
    if missing:
        raise ContractError(f"{spec.tool}: missing business key field(s) {missing}")
    key = json.dumps([task_id, scope, spec.tool, [str(args[k]) for k in spec.business_key]])
    return "fx_" + hashlib.sha256(key.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Probe:
    tool: str
    args: dict[str, Any]
    field: str = "count"
    op: str = "gte"
    value: Any = 1


@dataclass(frozen=True)
class Inverse:
    tool: str
    args: dict[str, Any]


@dataclass(frozen=True)
class Contract:
    probe: Probe
    inverse: Inverse | None = None
    note: str = ""

    def to_json(self) -> dict:
        return {
            "probe": {
                "tool": self.probe.tool, "args": self.probe.args,
                "field": self.probe.field, "op": self.probe.op, "value": self.probe.value,
            },
            "inverse": None if self.inverse is None else {
                "tool": self.inverse.tool, "args": self.inverse.args,
            },
            "note": self.note,
        }


def parse_contract(data: dict[str, Any]) -> Contract:
    """Validate a contract given as JSON (for example, model output)."""
    if not isinstance(data, dict) or "probe" not in data:
        raise ContractError("contract must be an object with a 'probe'")
    p = data["probe"]
    if not isinstance(p, dict) or not isinstance(p.get("tool"), str):
        raise ContractError("probe.tool is required")
    op = p.get("op", "gte")
    if op not in OPERATORS:
        raise ContractError(f"probe.op must be one of {sorted(OPERATORS)}")
    probe = Probe(p["tool"], dict(p.get("args", {})), p.get("field", "count"), op,
                  p.get("value", 1))
    inv = data.get("inverse")
    inverse = None
    if inv is not None:
        if not isinstance(inv, dict) or not isinstance(inv.get("tool"), str):
            raise ContractError("inverse.tool is required when an inverse is given")
        inverse = Inverse(inv["tool"], dict(inv.get("args", {})))
    return Contract(probe, inverse, str(data.get("note", "")))


def bind(args: dict[str, Any], effect_id: str) -> dict[str, Any]:
    """Replace the effect ID placeholder in contract arguments."""
    return {k: (effect_id if v == EFFECT_PLACEHOLDER else v) for k, v in args.items()}


def probe_says_present(probe: Probe, response: dict[str, Any]) -> bool:
    if probe.field not in response:
        raise ContractError(f"probe response has no field '{probe.field}'")
    return bool(OPERATORS[probe.op](response[probe.field], probe.value))


@dataclass
class DrillResult:
    passed: bool
    reason: str = ""
    worlds: dict[str, str] = field(default_factory=dict)
    reversible: bool = False
    millis: float = 0.0

    def to_json(self) -> dict:
        return {"passed": self.passed, "reason": self.reason, "worlds": self.worlds,
                "reversible": self.reversible, "millis": round(self.millis, 2)}
