"""Hot path: stop asking the model to write tool calls it has written before.

Moss Inference streams text from about 90 ms but returns a tool call whole,
400 to 550 ms after the request. A long task repeats the same tool sequence
many times, so after two matching runs of a unit of work the harness compiles
that sequence and, from then on:

  reads            run with no model call; arguments are bound to the unit ID
                   or to fields of earlier results. If two possible sources
                   for an argument ever disagree, the harness falls back
  every write      first passes a guard: the model is asked, in streamed text,
                   to name the tool it will call next. Only if it names the
                   compiled tool does the write go ahead (through the gate)
  free-text args   are written by the model as streamed text
  anything else    falls back: the transcript built so far is handed to the
                   ordinary loop, which carries on from there

In that ordinary loop, too, the model makes each tool call as streamed text
(it names the tool, then writes the arguments as JSON) and native tool calling
is kept for the case where that text does not fit the tool's schema.

The compiled steps are replayed into the conversation exactly as if the model
had made them, so falling back needs no restart. If a fallback or a crash does
repeat a write, the gate's effect IDs turn the repeat into a replay.

This is trace compilation with guards and deoptimisation, an idea with prior
work for agents (see README). What this module adds is specific to Firedrill:
the guard is the model naming its next write, and no write skips the drill.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .agent import Agent, InvoiceResult

MIN_TRACES = 2

GUARD_PROMPT = (
    "Do not call a tool in this reply. Reply with only the name of the tool you will "
    "call next (one of: {names}), or DONE if no tool call remains."
)
ARGS_PROMPT = (
    "Do not call a tool in this reply. You are about to call {tool}. Reply with only its "
    "arguments as one JSON object with exactly the keys {keys}. No other text."
)
FINAL_PROMPT = (
    "Do not call a tool in this reply. If every step for this invoice is finished, reply "
    "with your final one-sentence decision as the policy describes. If a tool call is "
    "still needed, reply with only that tool's name (one of: {names})."
)
SLOT_PROMPT = (
    "Do not call a tool in this reply. You are about to call {tool}. Reply with only the "
    "text for its '{arg}' argument, nothing else. Earlier values of this argument, for "
    "style only: {examples}"
)


@dataclass
class Step:
    tool: str                      # function name, e.g. payments_pay
    bindings: dict[str, tuple]     # arg -> ("src", [sources]) | ("const", v)
                                   #      | ("template", [parts]) | ("gen", [examples])


@dataclass
class Program:
    signature: tuple[str, ...]
    steps: list[Step]
    traces: int = 0


@dataclass
class HotPathStats:
    audits: int = 0
    audit_mismatches: int = 0
    compiled_units: int = 0
    fallbacks: int = 0
    steps_without_model: int = 0
    reasons: list[str] = field(default_factory=list)


class Fallback(Exception):
    pass


def _fields(output: Any) -> dict[str, Any]:
    """Scalar fields of a tool result that an argument may be bound to."""
    found: dict[str, Any] = {}
    if not isinstance(output, dict):
        return found
    for key, value in output.items():
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            found[key] = value
    items = output.get("items")
    if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict):
        for key, value in items[0].items():
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                found["items.0." + key] = value
    return found


def _sources(run: dict, upto: int) -> dict[tuple, Any]:
    """Everything an argument of step `upto` could have been copied from."""
    found: dict[tuple, Any] = {("unit",): run["unit"]}
    for j in range(upto):
        for key, value in _fields(run["steps"][j]["output"]).items():
            if key != "count":
                found[("result", j, key)] = value
    return found


def _same(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def _template(texts: list[str], sources: list[dict[tuple, Any]]) -> list | None:
    """A template that reproduces every text from its own run's sources, or None."""
    first, first_sources = texts[0], sources[0]
    groups: dict[str, list[tuple]] = {}
    for source, value in first_sources.items():
        shown = str(value)
        if len(shown) >= 4 and shown in first:
            groups.setdefault(shown, []).append(source)
    if not groups:
        return None
    parts: list = [first]
    for shown in sorted(groups, key=len, reverse=True):
        split: list = []
        for part in parts:
            if not isinstance(part, str):
                split.append(part)
                continue
            pieces = part.split(shown)
            for n, piece in enumerate(pieces):
                if n:
                    split.append(list(groups[shown]))
                if piece:
                    split.append(piece)
        parts = split
    for text, found in zip(texts[1:], sources[1:], strict=True):
        for part in parts:
            if isinstance(part, list):
                part[:] = [s for s in part if s in found
                           and str(found[s]) == str(found.get(part[0]))]
        rendered = "".join(p if isinstance(p, str) else str(found.get(p[0], "")) if p else ""
                           for p in parts)
        if rendered != text or any(isinstance(p, list) and not p for p in parts):
            return None
    return parts


def compile_traces(runs: list[dict]) -> Program | None:
    """Compile runs that share one tool sequence into a program, or None.

    An argument is bound to a source only if every run agrees it could have
    come from there. Where several sources fit, all are kept, and at run time
    they must agree with each other.
    """
    base = runs[0]
    steps: list[Step] = []
    for i, step in enumerate(base["steps"]):
        if any(set(r["steps"][i]["args"]) != set(step["args"]) for r in runs):
            return None
        sources = [_sources(r, i) for r in runs]
        bindings: dict[str, tuple] = {}
        for arg in step["args"]:
            values = [r["steps"][i]["args"][arg] for r in runs]
            fits = [s for s, v in sources[0].items() if _same(v, values[0])
                    and all(s in other and _same(other[s], value)
                            for other, value in zip(sources[1:], values[1:], strict=True))]
            if fits:
                bindings[arg] = ("src", fits)
            elif all(_same(v, values[0]) for v in values):
                bindings[arg] = ("const", values[0])
            elif all(isinstance(v, str) for v in values):
                parts = _template(values, sources)
                bindings[arg] = ("template", parts) if parts else ("gen", values[-3:])
            else:
                return None
        steps.append(Step(step["tool"], bindings))
    return Program(tuple(s.tool for s in steps), steps, len(runs))


class HotPath:
    def __init__(self, store: Path | None = None, audit_every: int = 0):
        self.store = Path(store) if store else None
        # Every audit_every-th unit that starts on a compiled path is audited: before
        # each compiled write the model is also asked for that write's arguments, and
        # they must equal the ones the harness bound. 0 turns audits off.
        self.audit_every = audit_every
        self._started = 0
        self.traces: dict[str, list[dict]] = {}
        self.programs: dict[tuple[str, ...], Program] = {}
        self.stats = HotPathStats()
        if self.store and self.store.exists():
            try:
                loaded = json.loads(self.store.read_text())
                self.traces = loaded if isinstance(loaded, dict) else {}
                self._compile_all()
            except (ValueError, KeyError, TypeError, IndexError):
                # An unreadable store only costs speed: start with nothing compiled.
                self.traces, self.programs = {}, {}

    # -- learning ------------------------------------------------------------

    def learn(self, unit: str, steps: list[dict]) -> bool:
        """Record one finished, error-free run. True if a program was (re)compiled."""
        if not steps or any("error" in (s["output"] or {}) for s in steps):
            return False
        key = "|".join(s["tool"] for s in steps)
        runs = self.traces.setdefault(key, [])
        if any(r["unit"] == unit for r in runs):
            return False
        runs.append({"unit": unit, "steps": steps})
        self._save()
        self._compile_all()
        return len(runs) >= MIN_TRACES

    def forget(self, signature: tuple[str, ...]) -> None:
        self.traces.pop("|".join(signature), None)
        self.programs.pop(signature, None)
        self._save()

    def _save(self) -> None:
        if self.store:
            # Write beside the store, then swap: a kill mid-write leaves the old file.
            scratch = self.store.with_suffix(".tmp")
            scratch.write_text(json.dumps(self.traces))
            os.replace(scratch, self.store)

    def _compile_all(self) -> None:
        self.programs = {}
        for runs in self.traces.values():
            if len(runs) >= MIN_TRACES:
                program = compile_traces(runs)
                if program is not None:
                    self.programs[program.signature] = program

    # -- running -------------------------------------------------------------

    def run(self, agent: "Agent", unit: str, conversation: list[dict],
            result: "InvoiceResult", trace: list[dict]) -> tuple[str, str]:
        """Run compiled steps for one unit. Returns (mode, reason).

        mode is "interpreted" (nothing compiled yet), "compiled" (every compiled
        step ran) or "fallback" (handed back to the tool-calling loop part-way).
        """
        candidates = list(self.programs.values())
        if not candidates:
            return "interpreted", "nothing compiled yet"
        run = {"unit": unit, "steps": trace}
        self._started += 1
        audited = bool(self.audit_every) and self._started % self.audit_every == 0
        index = 0
        while True:
            live = [p for p in candidates if len(p.steps) > index]
            if not live:
                self.stats.compiled_units += 1
                return "compiled", ""
            next_tools = {p.steps[index].tool for p in live}
            guarded = any(agent.is_write(tool) for tool in next_tools) or len(next_tools) > 1
            if guarded:
                named = agent.name_next_tool(conversation, result)
                live = [p for p in live if p.steps[index].tool == named]
                if not live:
                    result.named = named
                    return self._fallback(f"the model chose {named or 'nothing'}, "
                                          f"which is not on a compiled path")
            candidates = live
            step = live[0].steps[index]
            try:
                args = {arg: self._resolve(binding, _sources(run, index), agent, conversation,
                                           result, step.tool, arg)
                        for arg, binding in step.bindings.items()}
            except Fallback as why:
                return self._fallback(str(why))
            if audited and agent.is_write(step.tool):
                self.stats.audits += 1
                theirs, _problem = agent.streamed_arguments(step.tool, conversation, result)
                differs = [arg for arg, binding in step.bindings.items()
                           if binding[0] in ("src", "const")
                           and (theirs is None or not _same(theirs.get(arg), args[arg]))]
                if differs:
                    # The compiled path no longer matches what the model would do.
                    # Forget it; it is rebuilt only from fresh runs.
                    self.stats.audit_mismatches += 1
                    self.forget(live[0].signature)
                    result.named = step.tool
                    return self._fallback(f"audit: the model's {step.tool}.{differs[0]} "
                                          f"differs from the compiled value")
            output = agent.replay_step(step.tool, args, conversation, result, trace)
            if "error" in output or result.stopped:
                return self._fallback(f"{step.tool} returned an error")
            if not guarded:
                self.stats.steps_without_model += 1
            index += 1

    def _fallback(self, reason: str) -> tuple[str, str]:
        self.stats.fallbacks += 1
        self.stats.reasons.append(reason)
        return "fallback", reason

    @staticmethod
    def _resolve(binding: tuple, found: dict[tuple, Any], agent: "Agent",
                 conversation: list[dict], result: "InvoiceResult", tool: str, arg: str) -> Any:
        kind, value = binding

        def one(sources: list) -> Any:
            sources = [tuple(s) for s in sources]
            if any(s not in found for s in sources):
                raise Fallback(f"an earlier result lacks a field that {tool}.{arg} needs")
            values = [found[s] for s in sources]
            if any(not _same(v, values[0]) for v in values):
                raise Fallback(f"two possible sources for {tool}.{arg} disagree")
            return values[0]

        if kind == "const":
            return value
        if kind == "src":
            return one(value)
        if kind == "template":
            return "".join(p if isinstance(p, str) else str(one(p)) for p in value)
        return agent.write_argument(conversation, result, tool, arg, value)
