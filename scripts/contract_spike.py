"""Can the model write recovery contracts that pass the drill?

Runs the payout task through the gate with contracts written by a model on
Moss Inference, and reports pass rate, attempts and time to first token.

    python scripts/contract_spike.py --invoices 4
    python scripts/contract_spike.py --model anthropic/claude-haiku-5.5
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from firedrill import DrillFailed, Gate, Ledger, World  # noqa: E402
from firedrill.model_provider import ModelContractProvider  # noqa: E402
from firedrill.moss import FAST_MODEL, MossClient, MossError, load_env  # noqa: E402
from firedrill.payout import INVOICES, seed_world, write_steps  # noqa: E402


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=FAST_MODEL)
    parser.add_argument("--invoices", type=int, default=4,
                        help="how many invoices to run; the held one is always included")
    parser.add_argument("--no-schema", action="store_true",
                        help="ask for JSON in plain text instead of a strict schema")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()

    load_env(ROOT / ".env")
    client = MossClient()
    provider = ModelContractProvider(client, args.model, use_schema=not args.no_schema)

    held = [inv for inv in INVOICES if inv[4] == "hold"]
    chosen = INVOICES[:args.invoices]
    invoices = chosen + [inv for inv in held if inv not in chosen]
    steps = write_steps(invoices)

    root = Path(tempfile.mkdtemp(prefix="firedrill-spike-"))
    world, ledger = World(root / "services"), Ledger(root / "ledger.db")
    seed_world(world)
    gate = Gate(world, ledger, provider)
    outcomes = []
    try:
        client.respond("Reply with the single word: ready", max_output_tokens=5)  # warm up
        client.calls.clear()
        for tool, call_args in steps:
            before = len(provider.log)
            try:
                gate.write("spike", tool, call_args)
                status = "passed"
            except DrillFailed as failure:
                status = "failed: " + failure.reasons[-1]
            except (MossError, KeyError, ValueError, TypeError) as exc:
                status = f"error: {type(exc).__name__}: {exc}"
            attempts = provider.log[before:]
            outcomes.append({"tool": tool, "status": status, "attempts": len(attempts),
                             "final": attempts[-1].get("contract") if attempts else None})
            print(f"{tool:<16} attempts={len(attempts)}  {status}")
    finally:
        ledger.close()
        world.close()
        client.close()
        shutil.rmtree(root, ignore_errors=True)

    passed = sum(1 for o in outcomes if o["status"] == "passed")
    first_try = sum(1 for o in outcomes if o["status"] == "passed" and o["attempts"] == 1)
    ttfts = [c["ttft_ms"] for c in provider.log if c["ttft_ms"] is not None]
    totals = [c["total_ms"] for c in provider.log]
    drills = [e["drill_ms"] for e in gate.events if e["kind"] == "drill"]
    print()
    print(f"model                 {args.model}")
    print(f"writes                {len(outcomes)}")
    print(f"passed the drill      {passed}  (first attempt: {first_try})")
    print(f"model calls           {len(provider.log)}")
    if ttfts:
        print(f"first token, ms       p50 {statistics.median(ttfts):.0f}   "
              f"p90 {pct(ttfts, 0.9):.0f}   max {max(ttfts):.0f}")
    if totals:
        print(f"full contract, ms     p50 {statistics.median(totals):.0f}   "
              f"p90 {pct(totals, 0.9):.0f}")
    if drills:
        print(f"drill, ms             p50 {statistics.median(drills):.1f}")
    if args.json:
        args.json.write_text(json.dumps(
            {"model": args.model, "outcomes": outcomes, "calls": provider.log}, indent=2))


if __name__ == "__main__":
    main()
