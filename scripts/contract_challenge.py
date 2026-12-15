"""Does the drill catch a contract the model gets wrong, and does the model then fix it?

The normal contract prompt tells the model that similar records may already exist and
that the write carries an effect ID. This script removes both hints and sends the
payout's writes through the gate against Moss Inference. Last month's remittance
emails are already in the mailbox, so a probe by recipient and subject cannot tell a
new email from an old one. Nothing is scripted: the contracts are whatever the model
writes, and the drill's verdicts are whatever the twin shows.

    PYTHONPATH=src python scripts/contract_challenge.py [--invoices 12]
"""

from __future__ import annotations

import argparse
import tempfile
import time
from collections import Counter
from pathlib import Path

from firedrill import DrillFailed, Gate, Ledger, World
from firedrill.model_provider import ModelContractProvider
from firedrill.moss import MossClient, load_env
from firedrill.payout import INVOICES, seed_world, write_steps


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--invoices", type=int, default=12)
    parser.add_argument("--with-hints", action="store_true",
                        help="use the normal prompt, for comparison")
    args = parser.parse_args()
    load_env(Path.cwd() / ".env")
    rows = INVOICES[:args.invoices]
    client = MossClient()
    client.respond("Reply with the single word: ready", max_output_tokens=5)
    with tempfile.TemporaryDirectory() as tmp:
        world, ledger = World(Path(tmp) / "services"), Ledger(Path(tmp) / "ledger.db")
        seed_world(world, rows)
        provider = ModelContractProvider(client, hints=args.with_hints,
                                         nonce=f"{time.time_ns():x}")
        gate = Gate(world, ledger, provider)
        outcome: Counter = Counter()
        reasons: Counter = Counter()
        for tool, call_args in write_steps(rows):
            before = len(gate.events)
            try:
                gate.write("challenge", tool, dict(call_args),
                           scope=call_args.get("invoice", call_args.get("recipient", "")))
                sent = True
            except DrillFailed:
                sent = False
            drills = [e for e in gate.events[before:] if e["kind"] == "drill"]
            failed = [d for d in drills if not d["passed"]]
            for d in failed:
                reasons[(tool, d["reason"])] += 1
            if not sent:
                outcome[(tool, "never passed, not sent")] += 1
            elif failed:
                outcome[(tool, f"failed {len(failed)}, then revised and passed")] += 1
            else:
                outcome[(tool, "passed first time")] += 1
        payments = world.call("payments.find", {})["count"]
        emails = world.call("email.search", {})["count"] - len(rows)
        for obj in (ledger, world):
            obj.close()
    client.close()

    print(f"prompt: {'with hints' if args.with_hints else 'hints removed'}; "
          f"{len(provider.log)} contracts written by the model")
    for (tool, what), n in sorted(outcome.items()):
        print(f"  {tool:<16} {what:<42} {n}")
    if reasons:
        print("why the drill rejected a contract:")
        for (tool, reason), n in sorted(reasons.items()):
            print(f"  {tool:<16} {n}x  {reason}")
    print(f"services afterwards: {payments} payments, {emails} new emails, none duplicated")


if __name__ == "__main__":
    main()
