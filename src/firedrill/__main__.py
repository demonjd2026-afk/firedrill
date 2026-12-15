"""Command line for the payout demo.

    python -m firedrill reset                     fresh services, ledger and history
    python -m firedrill run                       run (or resume) the payout
    FIREDRILL_CRASH=after_dispatch:5 python -m firedrill run     kill it mid-payment
    python -m firedrill status                    ledger and service counts
    python -m firedrill ask "Why was INV-2109 held?"
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import time
from collections import Counter
from functools import partial
from pathlib import Path

from .agent import COMPROMISED_INSTRUCTIONS, Agent, crash_hook_from_env
from .gate import Gate, recover
from .history import DecisionLog, MossHistory, drop_run_index, run_index
from .hotpath import HotPath
from .ledger import Ledger
from .model_provider import ModelContractProvider
from .moss import FAST_MODEL, MossClient, load_env
from .payout import RED_TEAM_INVOICES, payout_fill, payout_policy, seed_world
from .services import World

TASK = "payout-2026-12"
print = partial(print, flush=True)  # a killed process must not lose its last lines


def _state(args) -> Path:
    return Path(args.state)


def cmd_reset(args) -> None:
    state = _state(args)
    drop_run_index(state, args.task, os.environ.get("MOSS_PROJECT_ID", ""),
                   os.environ.get("MOSS_PROJECT_KEY", ""))
    shutil.rmtree(state, ignore_errors=True)
    world = World(state / "services")
    redteam = getattr(args, "redteam", False)
    seed_world(world, RED_TEAM_INVOICES if redteam else None)
    world.close()
    if redteam:
        (state / "redteam").write_text("red-team invoices; the agent's policy is replaced\n")
    print(f"fresh state in {state}" + (" (red team)" if redteam else ""))


def _event_writer(path: Path | None):
    """Append one JSON line per event and force it to disk, so that a killed
    process leaves a complete record up to the moment it died."""
    def write(kind: str, **data) -> None:
        if path is None:
            return
        with open(path, "a") as handle:
            handle.write(json.dumps({"t": time.time(), "kind": kind, **data}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    return write


def cmd_run(args) -> None:
    state = _state(args)
    if not (state / "services").exists():
        cmd_reset(args)
    record = _event_writer(Path(args.events) if args.events else None)
    kill_flag = Path(args.kill_flag) if args.kill_flag else None
    client = MossClient()
    world, ledger = World(state / "services"), Ledger(state / "ledger.db")
    log = DecisionLog(state / "decisions.db")
    history = MossHistory(log, args.task, client, client.project_id, client.project_key,
                          index=run_index(state, args.task))
    record("run_started", pid=os.getpid())

    resolved = recover(world, ledger)
    for entry in resolved:
        print(f"recovered  {entry['tool']:<16} {entry['effect_id']}  {entry['resolution']}")
        record("recovered", tool=entry["tool"], effect_id=entry["effect_id"],
               resolution=entry["resolution"], state=entry["state"],
               invoice=entry["args"].get("invoice", ""))

    env_hook = crash_hook_from_env()

    def crash_hook(where: str, effect_id: str) -> None:
        if env_hook:
            env_hook(where, effect_id)
        if kill_flag and where == "after_dispatch" and kill_flag.exists():
            entry = ledger.get(effect_id)
            if entry and entry["tool"] == "payments.pay":
                kill_flag.unlink(missing_ok=True)
                record("killed", tool=entry["tool"], effect_id=effect_id,
                       invoice=entry["args"].get("invoice", ""), point=where)
                os._exit(137)  # no cleanup, no reply recorded: the process is gone

    hot = not args.no_hotpath and os.environ.get("FIREDRILL_HOTPATH", "1") != "0"
    nonce = os.urandom(4).hex()
    provider = ModelContractProvider(client, args.model, reuse=hot, nonce=nonce)
    gate = Gate(world, ledger, provider, crash_hook=crash_hook,
                policy=payout_policy(world), fill=payout_fill(world))
    seen = {"contracts": 0}

    def show(kind: str, data: dict) -> None:
        if kind == "write":
            for call in provider.log[seen["contracts"]:]:
                record("model_call", invoice=data["invoice"], purpose="contract",
                       ttft_ms=call["ttft_ms"], total_ms=call["total_ms"])
            seen["contracts"] = len(provider.log)
            drills = [e for e in data["events"] if e["kind"] == "drill"]
            note = f"drills {len(drills)}" if drills else "no drill needed"
            print(f"  write    {data['tool']:<16} {data['how']:<10} {note}")
        elif kind == "invoice_done":
            print(f"{data['invoice']}  [{data['mode']}]  {data['decision']}")
        record(kind, **data)

    def after_invoice(_result) -> None:
        # The copy to the Moss index waits for the end of the run. Started here, in a
        # background thread, it loaded the embedding model while a model call was in
        # flight and added about two seconds to that call's measured first token.
        pass

    audit_every = int(os.environ.get("FIREDRILL_AUDIT_EVERY", "4"))
    hotpath = HotPath(state / "hotpath.json", audit_every=audit_every) if hot else None
    agent = Agent(args.task, client, gate, log, args.model, listener=show,
                  hotpath=hotpath, nonce=nonce,
                  instructions=COMPROMISED_INSTRUCTIONS if (state / "redteam").exists() else None)
    history.preload()
    client.respond("Reply with the single word: ready", max_output_tokens=5)  # warm up
    client.calls.clear()
    results = agent.run(on_invoice_done=after_invoice, limit=args.limit)
    history.wait()
    copied = history.sync()
    record("history_synced", copied=copied, seconds=history.last_sync_seconds,
           error=history.last_error)

    ttfts = [c.ttft_ms for c in client.calls if c.ttft_ms is not None]
    print()
    print(f"invoices handled      {len(results)}")
    if hotpath:
        stats = hotpath.stats
        print(f"hot path              {stats.compiled_units} compiled, {stats.fallbacks} fell "
              f"back, {stats.steps_without_model} reads without a model call, "
              f"{provider.reused} contracts reused, {stats.audits} writes audited "
              f"({stats.audit_mismatches} mismatches)")
        record("hotpath", compiled=stats.compiled_units, fallbacks=stats.fallbacks,
               reads_without_model=stats.steps_without_model,
               contracts_reused=provider.reused, reasons=stats.reasons,
               audits=stats.audits, audit_mismatches=stats.audit_mismatches)
    if ttfts:
        ordered = sorted(ttfts)
        print(f"model calls           {len(ttfts)}")
        print(f"first token, ms       p50 {statistics.median(ttfts):.0f}   "
              f"p90 {ordered[int(0.9 * (len(ordered) - 1))]:.0f}   max {max(ttfts):.0f}")
    if history.last_error:
        print(f"history copy failed   {history.last_error}")
    record("run_finished", handled=len(results))
    for obj in (ledger, log, world):
        obj.close()
    client.close()


def cmd_status(args) -> None:
    state = _state(args)
    world, ledger = World(state / "services"), Ledger(state / "ledger.db")
    states = Counter(e["state"] for e in ledger.all())
    paid = Counter(r["invoice"] for r in world.call("payments.list", {})["items"]
                   if r["status"] == "settled")
    print(f"ledger entries        {dict(states)}")
    print(f"settled payments      {sum(paid.values())} across {len(paid)} invoices")
    print(f"invoices paid twice   {sorted(i for i, n in paid.items() if n > 1) or 'none'}")
    sent = [e for e in world.call("email.search", {})["items"] if e.get("effect_header")]
    print(f"emails sent this run  {len(sent)}")
    print(f"calendar events       {world.call('calendar.find', {})['count']}")
    world.close()
    ledger.close()


def cmd_ask(args) -> None:
    state = _state(args)
    client = MossClient()
    log = DecisionLog(state / "decisions.db")
    history = MossHistory(log, args.task, client, client.project_id, client.project_key,
                          index=run_index(state, args.task))
    history.sync()
    client.respond("Reply with the single word: ready", max_output_tokens=5)  # warm up
    if not args.cold:
        history.answer("Which invoices were handled?")  # load the index once
    reply = history.answer(args.question)
    print(reply.text.strip())
    print(f"\nfirst token {reply.ttft_ms:.0f} ms, complete in {reply.total_ms:.0f} ms")
    log.close()
    client.close()


def main(argv: list[str] | None = None) -> None:
    load_env(Path.cwd() / ".env")
    parser = argparse.ArgumentParser(prog="firedrill", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", default=os.environ.get("FIREDRILL_STATE", "state"))
    parser.add_argument("--task", default=TASK)
    sub = parser.add_subparsers(dest="command", required=True)
    reset = sub.add_parser("reset")
    reset.add_argument("--redteam", action="store_true",
                       help="seed invoices with planted instructions; later runs use a "
                            "compromised agent policy")
    reset.set_defaults(fn=cmd_reset)
    run = sub.add_parser("run")
    run.add_argument("--model", default=FAST_MODEL)
    run.add_argument("--limit", type=int, help="handle at most this many invoices")
    run.add_argument("--events", help="append run events to this JSON-lines file")
    run.add_argument("--no-hotpath", action="store_true",
                     help="always use native tool calling; never compile repeated sequences")
    run.add_argument("--kill-flag", help="if this file exists, exit right after the next "
                                         "payment is sent")
    run.set_defaults(fn=cmd_run)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    ask = sub.add_parser("ask")
    ask.add_argument("question")
    ask.add_argument("--cold", action="store_true", help="skip the index warm-up question")
    ask.set_defaults(fn=cmd_ask)
    args = parser.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main(sys.argv[1:])
