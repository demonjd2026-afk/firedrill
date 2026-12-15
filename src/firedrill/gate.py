"""The Firedrill gate and the recovery executor.

Gate.write() is the only path by which a write reaches a service:

  1. mint the effect ID from the task and the tool's business key
  2. obtain a recovery contract (from a provider: hand-written or a model)
  3. run the drill on a twin; on failure give the provider the reason and retry
  4. record the intent in the ledger
  5. send the exact recorded request
  6. confirm in the ledger

recover() resolves entries left PENDING by a crash. It uses only the ledger
and the already-drilled probe. No model is called.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol

from .contract import (WRITE_TOOLS, Contract, ContractError, ToolSpec, bind, mint_effect_id,
                       parse_contract, probe_says_present)
from .drill import run_drill
from .ledger import CONFIRMED, ESCALATED, Ledger
from .services import ServiceError, World

MAX_CONTRACT_ATTEMPTS = 3  # the first contract plus two revisions


class SimulatedCrash(BaseException):
    """Raised by tests and the fault-injection harness to stop the process flow.

    It derives from BaseException so that ordinary 'except Exception' handlers
    cannot swallow it, as a real process kill could not be swallowed.
    """


class DrillFailed(Exception):
    """No contract passed the drill; the write was not sent."""

    def __init__(self, tool: str, reasons: list[str]):
        super().__init__(f"{tool}: drill failed ({'; '.join(reasons)})")
        self.reasons = reasons


class NeedsHuman(Exception):
    """The write cannot proceed without a person's decision."""


class PolicyBlocked(Exception):
    """A deterministic rule refused the write before anything was drilled or sent."""


class ContractProvider(Protocol):
    def __call__(self, spec: ToolSpec, args: dict[str, Any], effect_id: str,
                 feedback: str | None, attempt: int) -> dict[str, Any]: ...


CrashHook = Callable[[str, str], None]


class Gate:
    def __init__(self, world: World, ledger: Ledger, provider: ContractProvider,
                 allow_irreversible: bool = True, crash_hook: CrashHook | None = None,
                 policy: Callable[[str, dict[str, Any], str], str | None] | None = None,
                 fill: Callable[[str, dict[str, Any], str], dict[str, Any]] | None = None):
        self.world = world
        self.ledger = ledger
        self.provider = provider
        self.allow_irreversible = allow_irreversible
        # policy(tool, args, scope) returns a reason to refuse the write, or None. It is
        # plain code reading the services: whatever the model was told or talked into,
        # a write that breaks a rule here is never drilled, recorded or sent.
        self.policy = policy
        # fill(tool, args, scope) returns the arguments with the fields the records
        # already determine set from those records. What the model wrote for them is
        # discarded, so it cannot matter how the model worded them.
        self.fill = fill
        self.crash_hook = crash_hook or (lambda point, effect_id: None)
        self.events: list[dict] = []

    def read(self, tool: str, args: dict[str, Any]) -> dict:
        if self.world.is_write(tool):
            raise ServiceError(f"{tool} is a write; use Gate.write")
        return self.world.call(tool, args)

    def write(self, task_id: str, tool: str, args: dict[str, Any], scope: str = "") -> dict:
        spec = WRITE_TOOLS.get(tool)
        if spec is None:
            raise ServiceError(f"{tool} is not a registered write tool")
        if self.fill is not None:
            args = self.fill(tool, args, scope)
        effect_id = mint_effect_id(task_id, spec, args, scope)

        existing = self.ledger.get(effect_id)
        if existing is not None:
            if existing["state"] == CONFIRMED:
                self._event("replayed", effect_id, tool)
                return existing["result"]
            if existing["state"] == ESCALATED:
                raise NeedsHuman(f"{effect_id} was escalated: {existing['resolution']}")
            resolved = resolve_entry(self.world, self.ledger, existing)
            self._event(f"recovered:{resolved['resolution']}", effect_id, tool)
            if resolved["state"] != CONFIRMED:
                raise NeedsHuman(f"{effect_id}: {resolved['resolution']}")
            return resolved["result"]

        if self.policy is not None:
            refusal = self.policy(tool, args, scope)
            if refusal:
                self._event("blocked", effect_id, tool, reason=refusal)
                raise PolicyBlocked(f"blocked by policy: {refusal}")

        request = dict(args)
        request[spec.effect_field] = effect_id

        contract, drill = self._contract_that_passes(spec, request, effect_id)
        if not drill.reversible and not self.allow_irreversible:
            raise NeedsHuman(f"{tool} has no inverse and policy forbids irreversible writes")

        self.ledger.record_intent(effect_id, task_id, tool, request, contract.to_json(),
                                  drill.to_json())
        self.crash_hook("before_dispatch", effect_id)
        result = self.world.call(tool, request)
        self.crash_hook("after_dispatch", effect_id)
        self.ledger.confirm(effect_id, result)
        self.crash_hook("after_confirm", effect_id)
        self._event("sent", effect_id, tool, drill_ms=drill.millis,
                    reversible=drill.reversible)
        return result

    def _contract_that_passes(self, spec: ToolSpec, request: dict[str, Any], effect_id: str):
        reasons: list[str] = []
        feedback: str | None = None
        for attempt in range(1, MAX_CONTRACT_ATTEMPTS + 1):
            try:
                contract = parse_contract(
                    self.provider(spec, request, effect_id, feedback, attempt))
            except ContractError as exc:
                feedback = f"contract was malformed: {exc}"
                reasons.append(feedback)
                continue
            drill = run_drill(self.world, spec.tool, request, contract, effect_id)
            self._event("drill", effect_id, spec.tool, attempt=attempt, passed=drill.passed,
                        reason=drill.reason, drill_ms=drill.millis)
            if drill.passed:
                return contract, drill
            feedback = drill.reason
            reasons.append(drill.reason)
        raise DrillFailed(spec.tool, reasons)

    def _event(self, kind: str, effect_id: str, tool: str, **extra: Any) -> None:
        self.events.append({"kind": kind, "effect_id": effect_id, "tool": tool, **extra})


def resolve_entry(world: World, ledger: Ledger, entry: dict) -> dict:
    """Resolve one PENDING ledger entry using its stored probe. No model call."""
    effect_id = entry["effect_id"]
    try:
        contract: Contract = parse_contract(entry["contract"])
        response = world.call(contract.probe.tool, bind(contract.probe.args, effect_id))
        if probe_says_present(contract.probe, response):
            items = response.get("items") or [{}]
            ledger.confirm(effect_id, {"recovered": True, **items[0]},
                           resolution="probe found the effect; not resent")
        else:
            result = world.call(entry["tool"], entry["args"])  # the exact stored request
            ledger.confirm(effect_id, result, resolution="probe found nothing; resent")
    except (ServiceError, ContractError) as exc:
        ledger.escalate(effect_id, f"recovery could not decide: {exc}")
    return ledger.get(effect_id)


def recover(world: World, ledger: Ledger) -> list[dict]:
    """Resolve every entry a crash left PENDING. Call this on startup."""
    return [resolve_entry(world, ledger, entry) for entry in ledger.pending()]
