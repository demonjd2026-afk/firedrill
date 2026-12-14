"""Command line for the payout demo.

    python -m firedrill reset                     fresh services, ledger and history
    python -m firedrill run                       run (or resume) the payout
    FIREDRILL_CRASH=after_dispatch:5 python -m firedrill run     kill it mid-payment
    python -m firedrill status                    ledger and service counts
    python -m firedrill ask "Why was INV-2109 held?"
"""

from __future__ import annotations

import argparse
import os
import shutil
import statistics
import sys
from collections import Counter
from functools import partial
from pathlib import Path

from .agent import Agent, crash_hook_from_env
from .gate import Gate, recover
from .history import DecisionLog, MossHistory
from .ledger import Ledger
from .model_provider import ModelContractProvider
from .moss import FAST_MODEL, MossClient, load_env
from .payout import seed_world
from .services import World

TASK = "payout-2026-12"
print = partial(print, flush=True)  # a killed process must not lose its last lines


def _state(args) -> Path:
    return Path(args.state)


def cmd_reset(args) -> None:
    state = _state(args)
    shutil.rmtree(state, ignore_errors=True)
    world = World(state / "services")
    seed_world(world)
    world.close()
    print(f"fresh state in {state}")


def cmd_run(args) -> None:
    state = _state(args)
    if not (state / "services").exists():
        cmd_reset(args)
    client = MossClient()
    world, ledger = World(state / "services"), Ledger(state / "ledger.db")
    log = DecisionLog(state / "decisions.db")
    history = MossHistory(log, args.task, client, client.project_id, client.project_key)

    resolved = recover(world, ledger)
    for entry in resolved:
        print(f"recovered  {entry['tool']:<16} {entry['effect_id']}  {entry['resolution']}")

    gate = Gate(world, ledger, ModelContractProvider(client, args.model),
                crash_hook=crash_hook_from_env())

    def show(kind: str, data: dict) -> None:
        if kind == "write":
            drills = [e for e in data["events"] if e["kind"] == "drill"]
            note = f"drills {len(drills)}" if drills else "no drill needed"
            print(f"  write    {data['tool']:<16} {data['how']:<10} {note}")
        elif kind == "invoice_done":
            print(f"{data['invoice']}  {data['decision']}")

    agent = Agent(args.task, client, gate, log, args.model, listener=show)
    client.respond("Reply with the single word: ready", max_output_tokens=5)  # warm up
    client.calls.clear()
    results = agent.run(on_invoice_done=lambda _r: history.sync_in_background(),
                        limit=args.limit)
    history.wait()
    history.sync()

    ttfts = [c.ttft_ms for c in client.calls if c.ttft_ms is not None]
    print()
    print(f"invoices handled      {len(results)}")
    if ttfts:
        ordered = sorted(ttfts)
        print(f"model calls           {len(ttfts)}")
        print(f"first token, ms       p50 {statistics.median(ttfts):.0f}   "
              f"p90 {ordered[int(0.9 * (len(ordered) - 1))]:.0f}   max {max(ttfts):.0f}")
    if history.last_error:
        print(f"history copy failed   {history.last_error}")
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
    print(f"emails sent this run  {world.call('email.search', {})['count'] - 12}")
    print(f"calendar events       {world.call('calendar.find', {})['count']}")
    world.close()
    ledger.close()


def cmd_ask(args) -> None:
    state = _state(args)
    client = MossClient()
    log = DecisionLog(state / "decisions.db")
    history = MossHistory(log, args.task, client, client.project_id, client.project_key)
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
    sub.add_parser("reset").set_defaults(fn=cmd_reset)
    run = sub.add_parser("run")
    run.add_argument("--model", default=FAST_MODEL)
    run.add_argument("--limit", type=int, help="handle at most this many invoices")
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
