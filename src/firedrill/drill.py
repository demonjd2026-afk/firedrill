"""The recovery drill: run a contract's probe and inverse on a twin.

Three worlds are played on forks of the real services, with no model call:

  never_ran    the action is not applied          -> probe must say absent
  ack_lost     the action is applied, reply lost  -> probe must say present
  undone       action, then inverse               -> state restored, probe absent

A write is admitted only if the probe tells never_ran from ack_lost. If an
inverse is given it must also restore the state; if none is given the write is
marked irreversible and the caller's policy decides.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from .contract import Contract, ContractError, DrillResult, bind, probe_says_present
from .services import ServiceError, World


def run_drill(world: World, tool: str, args: dict[str, Any], contract: Contract,
              effect_id: str) -> DrillResult:
    started = time.perf_counter()
    scratch = Path(tempfile.mkdtemp(prefix="firedrill-twin-"))
    result = DrillResult(passed=False)
    twins: list[World] = []
    try:
        if world.is_write(contract.probe.tool):
            return _fail(result, "probe must be a read-only call", started)
        probe_args = bind(contract.probe.args, effect_id)

        def probe(twin: World) -> bool:
            return probe_says_present(contract.probe, twin.call(contract.probe.tool, probe_args))

        baseline = world.effective_state()
        before = _snapshot(world, tool)

        never_ran = world.fork(scratch / "never_ran")
        twins.append(never_ran)
        if probe(never_ran):
            result.worlds["never_ran"] = "probe said present"
            return _fail(result, "probe reports the effect as present before the action "
                                 "has run, so it cannot tell sent from unsent", started)
        result.worlds["never_ran"] = "absent"

        ack_lost = world.fork(scratch / "ack_lost")
        twins.append(ack_lost)
        ack_lost.call(tool, args)  # response deliberately discarded
        if not probe(ack_lost):
            result.worlds["ack_lost"] = "probe said absent"
            return _fail(result, "probe cannot find the effect after the action ran."
                         + _evidence("The action created or changed on the twin",
                                     before, _snapshot(ack_lost, tool)), started)
        result.worlds["ack_lost"] = "present"

        if contract.inverse is None:
            result.worlds["undone"] = "no inverse declared"
            result.reversible = False
        else:
            if not world.is_write(contract.inverse.tool):
                return _fail(result, "inverse must be a write call", started)
            undone = world.fork(scratch / "undone")
            twins.append(undone)
            undone.call(tool, args)
            undone.call(contract.inverse.tool, bind(contract.inverse.args, effect_id))
            if undone.effective_state() != baseline:
                result.worlds["undone"] = "state differs from start"
                return _fail(result, "inverse does not restore the starting state."
                             + _evidence("After the action and the inverse, the twin still "
                                         "differs from the start in",
                                         before, _snapshot(undone, tool)), started)
            if probe(undone):
                result.worlds["undone"] = "probe still said present"
                return _fail(result, "probe still reports the effect after it was undone",
                             started)
            result.worlds["undone"] = "restored"
            result.reversible = True

        result.passed = True
        result.millis = (time.perf_counter() - started) * 1000
        return result
    except (ServiceError, ContractError) as exc:
        return _fail(result, f"drill could not run: {exc}", started)
    finally:
        for twin in twins:
            twin.close()
        shutil.rmtree(scratch, ignore_errors=True)


def _fail(result: DrillResult, reason: str, started: float) -> DrillResult:
    result.passed = False
    result.reason = reason
    result.millis = (time.perf_counter() - started) * 1000
    return result


def _snapshot(world: World, tool: str) -> dict[str, dict]:
    service = world.services.get(tool.split(".", 1)[0])
    return service.snapshot() if service is not None else {}


def _evidence(label: str, before: dict[str, dict], after: dict[str, dict]) -> str:
    """What the twin shows, for the model that has to revise the contract. Records only:
    the drill observed them, nothing here is guessed."""
    changed = [row for key, row in after.items() if before.get(key) != row][:3]
    if not changed:
        return ""
    import json
    return f" {label}: {json.dumps(changed)[:600]}"
