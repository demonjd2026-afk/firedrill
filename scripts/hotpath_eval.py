"""Does the hot path act exactly as native tool calling would, and how fast is it?

Runs the same synthetic invoices twice against Moss Inference, on separate
fresh worlds: once with native tool calling only, once with the hot path.
Compares the money moved, emails sent and events created, and reports
time to first token by kind of model call. Every call carries a per-run
value, so none is answered from Moss's response cache.

    PYTHONPATH=src python scripts/hotpath_eval.py [--out result.json]

A larger, randomly drawn set, one mode per command (each stays within a few minutes):

    python scripts/hotpath_eval.py --cases 40 --seed 11 --mode native --out native.json
    python scripts/hotpath_eval.py --cases 40 --seed 11 --mode hot --out hot.json
    python scripts/hotpath_eval.py --compare native.json hot.json
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import tempfile
import time
from pathlib import Path

from firedrill import Gate, Ledger, World
from firedrill.agent import Agent
from firedrill.history import DecisionLog
from firedrill.hotpath import HotPath
from firedrill.model_provider import ModelContractProvider
from firedrill.moss import MossClient, load_env
from firedrill.payout import payout_fill, payout_policy

VENDORS = ["Asha Textiles", "Bharat Logistics", "Coastal Packaging", "Deccan Print Works",
           "Eastern Steel", "Falcon Couriers", "Ganga Chemicals", "Himalaya Foods",
           "Indus Tooling", "Jaipur Ceramics", "Konkan Timber", "Lotus Stationers",
           "Malabar Spices", "Nilgiri Tea", "Orissa Minerals", "Pune Motors",
           "Quilon Cashew", "Rann Salt Works", "Sahyadri Dairy", "Thar Solar"]
# billed, approved (None: no purchase order on file). Policy: pay only if billed <= approved.
CASES = [(485_000, 485_000), (127_500, 127_500), (96_250, 96_250), (31_800, 40_000),
         (742_000, 742_000), (86_401, 86_400), (219_000, 219_000), (54_000, 30_000),
         (330_000, 330_000), (101_000, 250_000), (76_500, 76_499), (42_900, 42_900),
         (615_000, 615_000), (88_000, None), (203_000, 203_000), (910_000, 800_000),
         (57_300, 57_300), (144_000, 144_001), (266_000, 266_000), (12_000, 12_000)]


def random_cases(count: int, seed: int) -> list[tuple]:
    """Half billed exactly as approved; the rest under, one paise over, far over, or
    with no purchase order, in an order the seed decides."""
    rnd = random.Random(seed)
    cases = []
    for _ in range(count):
        billed = rnd.randrange(10_000, 900_000)
        kind = rnd.choices(["equal", "under", "one_over", "far_over", "no_po"],
                           [50, 15, 12, 15, 8])[0]
        approved = {"equal": billed, "under": billed + rnd.randrange(1, 50_000),
                    "one_over": billed - 1, "far_over": round(billed * rnd.uniform(0.4, 0.9)),
                    "no_po": None}[kind]
        cases.append((billed, approved))
    return cases


def run(hot: bool, root: Path, cases: list[tuple] = CASES) -> dict:
    world = World(root / "services")
    rows = [(f"INV-{3100 + n}", VENDORS[n % len(VENDORS)] + (f" {n // len(VENDORS) + 1}" if n >= len(VENDORS) else ""),
             billed, approved) for n, (billed, approved) in enumerate(cases)]
    world.services["erp"].seed(
        [(inv, vendor, billed, "PO-" + inv[4:],
          f"accounts@{vendor.split()[0].lower()}{inv[4:]}.example")
         for inv, vendor, billed, _ in rows],
        [("PO-" + inv[4:], vendor, approved) for inv, vendor, _, approved in rows
         if approved is not None])
    ledger, log = Ledger(root / "ledger.db"), DecisionLog(root / "decisions.db")
    client = MossClient()
    nonce = f"{time.time_ns():x}"
    provider = ModelContractProvider(client, reuse=hot, nonce=nonce)
    calls: list[dict] = []
    agent = Agent("eval", client, Gate(world, ledger, provider, policy=payout_policy(world),
                                         fill=payout_fill(world)),
                  log, nonce=nonce,
                  hotpath=HotPath(audit_every=4) if hot else None,
                  listener=lambda kind, data: calls.append(data) if kind == "model_call" else None)
    client.respond("Reply with the single word: ready", max_output_tokens=5)
    started = time.perf_counter()
    results = agent.run()
    seconds = time.perf_counter() - started
    for entry in provider.log:
        calls.append({"purpose": "contract", "ttft_ms": entry["ttft_ms"],
                      "total_ms": entry["total_ms"], "tool_call": False})
    paid = {p["invoice"]: p["amount_paise"] for p in world.call("payments.find", {})["items"]}
    expected = {inv: billed for inv, _, billed, approved in rows
                if approved is not None and billed <= approved}
    out = {
        "seconds": seconds,
        "payments": sorted(paid.items()),
        "emails": sorted(e["recipient"] for e in world.call("email.search", {})["items"]),
        "events": sorted(e["title"] for e in world.call("calendar.find", {})["items"]),
        "matches_policy": paid == expected,
        "modes": {r.invoice: r.mode for r in results},
        "blocked": [b for r in results for b in r.blocked],
        "reasons": {r.invoice: r.mode_reason for r in results if r.mode == "fallback"},
        "calls": calls,
        "contracts_reused": provider.reused,
        "rate_limit_waits": client.rate_limit_waits,
    }
    for obj in (ledger, log, world):
        obj.close()
    client.close()
    return out


def summary(calls: list[dict]) -> str:
    ttft = sorted(c["ttft_ms"] for c in calls if c["ttft_ms"] is not None)
    if not ttft:
        return "none"
    under = sum(1 for t in ttft if t < 200)
    return (f"n={len(ttft):<3} p50 {statistics.median(ttft):4.0f}  "
            f"p90 {ttft[int(0.9 * (len(ttft) - 1))]:4.0f}  max {ttft[-1]:5.0f}  "
            f"under 200 ms: {under}/{len(ttft)}")


def report(plain: dict | None, fast: dict | None, count: int) -> None:
    for name, res in (("native tool calling", plain), ("hot path", fast)):
        if res is None:
            continue
        print(f"\n{name}: {count} invoices in {res['seconds']:.1f} s "
              f"({res['rate_limit_waits']} two-second waits at the request limit), "
              f"{len(res['calls'])} model calls, matches policy: {res['matches_policy']}")
        print(f"  all calls       {summary(res['calls'])}")
        for purpose in ("agent", "guard", "arguments", "contract"):
            some = [c for c in res["calls"] if c["purpose"] == purpose]
            if some:
                print(f"  {purpose:<15} {summary(some)}")
        tool_calls = [c for c in res["calls"] if c.get("tool_call")]
        print(f"  tool-call turns {summary(tool_calls)}")
    if fast is not None:
        modes = list(fast["modes"].values())
        print(f"\nhot path units: {modes.count('compiled')} compiled, "
              f"{modes.count('fallback')} fell back, {modes.count('interpreted')} interpreted; "
              f"contracts reused {fast['contracts_reused']}")
        why: dict[str, int] = {}
        for reason in fast["reasons"].values():
            why[reason] = why.get(reason, 0) + 1
        for reason, n in sorted(why.items(), key=lambda kv: -kv[1]):
            print(f"  {n}x fell back: {reason}")
    if plain is not None and fast is not None:
        keys = ("payments", "emails", "events")
        same = all(json.dumps(plain[k]) == json.dumps(fast[k]) for k in keys)
        print(f"\nsame payments, emails and events in both runs: {same}")
        if not same:
            for k in keys:
                a, b = set(map(str, plain[k])), set(map(str, fast[k]))
                print(f"  {k}: only native {sorted(a - b)} only hot {sorted(b - a)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out")
    parser.add_argument("--cases", type=int, help="draw this many random invoices instead "
                                                  "of the fixed 20")
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--mode", choices=["both", "native", "hot"], default="both")
    parser.add_argument("--compare", nargs=2, metavar=("NATIVE_JSON", "HOT_JSON"))
    args = parser.parse_args()
    if args.compare:
        plain, fast = (json.loads(Path(f).read_text()) for f in args.compare)
        report(plain, fast, len(fast["modes"]))
        return
    load_env(Path.cwd() / ".env")
    cases = random_cases(args.cases, args.seed) if args.cases else CASES
    plain = fast = None
    with tempfile.TemporaryDirectory() as tmp:
        if args.mode in ("both", "native"):
            plain = run(False, Path(tmp) / "plain", cases)
        if args.mode in ("both", "hot"):
            fast = run(True, Path(tmp) / "fast", cases)
    report(plain, fast, len(cases))
    if args.out:
        result = {"native": plain, "hot": fast} if args.mode == "both" else (plain or fast)
        Path(args.out).write_text(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
