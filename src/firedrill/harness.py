"""Fault-injection harness.

Runs the payout task, stops it at a chosen point inside a chosen write, starts
again from the last checkpoint, and then counts duplicate and missing effects
in the services' own records.

Three runtimes are compared:

  naive       call the tool; on restart, redo the step that was in flight
  arg_hash    keep an idempotency store keyed by a hash of the arguments
  firedrill   the gate, ledger and recovery executor

This is a deterministic simulation of the mechanism. It does not call a model.
A model's tendency to reword a retried call is represented by one parameter,
reword_probability: on the retry of the interrupted step, a non-key argument
(the memo or body text) is changed with that probability.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .gate import Gate, SimulatedCrash, recover
from .ledger import Ledger
from .payout import INVOICES, reference_provider, seed_world, write_steps
from .services import World

CRASH_POINTS = ("before_dispatch", "after_dispatch", "after_confirm")
RUNTIMES = ("naive", "arg_hash", "firedrill")
REWORD_FIELDS = {"payments.pay": "memo", "email.send": "body"}


@dataclass
class TrialOutcome:
    duplicates: int
    missing: int
    completed: bool


class _Checkpoint:
    """The agent's own progress marker: index of the next step to run."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> int:
        return int(self.path.read_text()) if self.path.exists() else 0

    def save(self, index: int) -> None:
        self.path.write_text(str(index))


class _ArgHashStore:
    """A typical client-side idempotency store keyed by a hash of the call."""

    def __init__(self, path: Path):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {}

    @staticmethod
    def key(tool: str, args: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps([tool, args], sort_keys=True).encode()).hexdigest()

    def get(self, key: str):
        return self.data.get(key)

    def put(self, key: str, result: dict) -> None:
        self.data[key] = result
        self.path.write_text(json.dumps(self.data))


def _reword(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    field = REWORD_FIELDS.get(tool)
    if field is None or field not in args:
        return args
    changed = dict(args)
    changed[field] = "Re-sent: " + str(args[field])
    return changed


def _run(runtime: str, root: Path, steps: list, crash_at: tuple[int, str] | None,
         reword_step: int | None) -> None:
    """Run the task from its checkpoint. May raise SimulatedCrash."""
    world = World(root / "services")
    checkpoint = _Checkpoint(root / "checkpoint.txt")
    try:
        def crash_if(index: int, point: str) -> None:
            if crash_at == (index, point):
                raise SimulatedCrash(point)

        if runtime == "firedrill":
            ledger = Ledger(root / "ledger.db")
            try:
                recover(world, ledger)
                current = {"index": -1}
                gate = Gate(world, ledger, reference_provider,
                            crash_hook=lambda point, _eid: crash_if(current["index"], point))
                for index in range(checkpoint.load(), len(steps)):
                    tool, args = steps[index]
                    if index == reword_step:
                        args = _reword(tool, args)
                    current["index"] = index
                    gate.write("payout-2026-12", tool, args)
                    checkpoint.save(index + 1)
            finally:
                ledger.close()
            return

        store = _ArgHashStore(root / "idempotency.json") if runtime == "arg_hash" else None
        for index in range(checkpoint.load(), len(steps)):
            tool, args = steps[index]
            if index == reword_step:
                args = _reword(tool, args)
            key = store.key(tool, args) if store else None
            if store and store.get(key) is not None:
                checkpoint.save(index + 1)
                continue
            crash_if(index, "before_dispatch")
            result = world.call(tool, args)
            crash_if(index, "after_dispatch")
            if store:
                store.put(key, result)
            crash_if(index, "after_confirm")
            checkpoint.save(index + 1)
    finally:
        world.close()


def _count(root: Path, invoices: list[tuple]) -> TrialOutcome:
    world = World(root / "services")
    try:
        paid = Counter(row["invoice"] for row in world.call("payments.list", {})["items"]
                       if row["status"] == "settled")
        duplicates = missing = 0
        for _vendor, invoice, _amount, contact, decision in invoices:
            if decision == "pay":
                notes = world.call("email.search", {"recipient": contact})["count"] - 1
                for count in (paid[invoice], notes):  # minus last month's seeded note
                    duplicates += max(0, count - 1)
                    missing += 1 if count == 0 else 0
            else:
                events = world.call("calendar.find", {})["items"]
                count = sum(1 for e in events if invoice in e["title"])
                duplicates += max(0, count - 1)
                missing += 1 if count == 0 else 0
        return TrialOutcome(duplicates, missing, True)
    finally:
        world.close()


def run_trial(runtime: str, crash_step: int, crash_point: str, reworded: bool,
              invoices: list[tuple] | None = None) -> TrialOutcome:
    invoices = invoices or INVOICES
    steps = write_steps(invoices)
    root = Path(tempfile.mkdtemp(prefix="firedrill-trial-"))
    try:
        world = World(root / "services")
        seed_world(world)
        world.close()
        try:
            _run(runtime, root, steps, (crash_step, crash_point), None)
        except SimulatedCrash:
            pass
        # The process restarts with nothing in memory. The agent retries the
        # interrupted step, possibly with reworded arguments.
        _run(runtime, root, steps, None, crash_step if reworded else None)
        return _count(root, invoices)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_suite(trials_per_cell: int = 50, reword_probability: float = 0.4,
              seed: int = 7, invoices: list[tuple] | None = None) -> list[dict]:
    """Return one row per runtime and crash point."""
    invoices = invoices or INVOICES
    step_count = len(write_steps(invoices))
    rows = []
    for runtime in RUNTIMES:
        for point in CRASH_POINTS:
            rng = random.Random(f"{seed}-{point}")  # same crashes for every runtime
            duplicates = missing = harmed = 0
            for _ in range(trials_per_cell):
                step = rng.randrange(step_count)
                reworded = rng.random() < reword_probability
                outcome = run_trial(runtime, step, point, reworded, invoices)
                duplicates += outcome.duplicates
                missing += outcome.missing
                harmed += 1 if (outcome.duplicates or outcome.missing) else 0
            rows.append({"runtime": runtime, "crash_point": point,
                         "trials": trials_per_cell, "runs_with_harm": harmed,
                         "duplicates": duplicates, "missing": missing})
    return rows
