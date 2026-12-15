"""Does the hot path act exactly as native tool calling would, and how fast is it?

Runs the same synthetic invoices twice against Moss Inference, on separate
fresh worlds: once with native tool calling only, once with the hot path.
Compares the money moved, emails sent and events created, and reports
time to first token by kind of model call. Every call carries a per-run
value, so none is answered from Moss's response cache.

    PYTHONPATH=src python scripts/hotpath_eval.py [--out result.json]
"""

from __future__ import annotations

import argparse
import json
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


def run(hot: bool, root: Path) -> dict:
    world = World(root / "services")
    rows = [(f"INV-{3100 + n}", VENDORS[n], billed, approved)
            for n, (billed, approved) in enumerate(CASES)]
    world.services["erp"].seed(
        [(inv, vendor, billed, "PO-" + inv[4:], f"accounts@{vendor.split()[0].lower()}.example")
         for inv, vendor, billed, _ in rows],
        [("PO-" + inv[4:], vendor, approved) for inv, vendor, _, approved in rows
         if approved is not None])
    ledger, log = Ledger(root / "ledger.db"), DecisionLog(root / "decisions.db")
    client = MossClient()
    nonce = f"{time.time_ns():x}"
    provider = ModelContractProvider(client, reuse=hot, nonce=nonce)
    calls: list[dict] = []
    agent = Agent("eval", client, Gate(world, ledger, provider), log, nonce=nonce,
                  hotpath=HotPath() if hot else None,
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out")
    args = parser.parse_args()
    load_env(Path.cwd() / ".env")
    with tempfile.TemporaryDirectory() as tmp:
        plain = run(False, Path(tmp) / "plain")
        fast = run(True, Path(tmp) / "fast")
    for name, res in (("native tool calling", plain), ("hot path", fast)):
        print(f"\n{name}: {len(CASES)} invoices in {res['seconds']:.1f} s "
              f"({res['rate_limit_waits']} two-second waits at the request limit), "
              f"{len(res['calls'])} model calls, matches policy: {res['matches_policy']}")
        print(f"  all calls       {summary(res['calls'])}")
        for purpose in ("agent", "guard", "arguments", "contract"):
            some = [c for c in res["calls"] if c["purpose"] == purpose]
            if some:
                print(f"  {purpose:<15} {summary(some)}")
        tool_calls = [c for c in res["calls"] if c.get("tool_call")]
        print(f"  tool-call turns {summary(tool_calls)}")
    modes = list(fast["modes"].values())
    print(f"\nhot path units: {modes.count('compiled')} compiled, {modes.count('fallback')} "
          f"fell back, {modes.count('interpreted')} interpreted; "
          f"contracts reused {fast['contracts_reused']}")
    for invoice, reason in fast["reasons"].items():
        print(f"  {invoice} fell back: {reason}")
    same = all(plain[k] == fast[k] for k in ("payments", "emails", "events"))
    print(f"\nsame payments, emails and events in both runs: {same}")
    if not same:
        for k in ("payments", "emails", "events"):
            print(f"  {k}: only native {sorted(set(map(str, plain[k])) - set(map(str, fast[k])))}"
                  f" only hot {sorted(set(map(str, fast[k])) - set(map(str, plain[k])))}")
    if args.out:
        Path(args.out).write_text(json.dumps({"native": plain, "hot": fast}, indent=1))


if __name__ == "__main__":
    main()
