"""Run the fault-injection suite and print the results table.

    python scripts/fault_injection.py --trials 50 --reword 0.4
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from firedrill.harness import run_suite  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=50, help="trials per runtime and crash point")
    parser.add_argument("--reword", type=float, default=0.4,
                        help="probability that the retried call is reworded")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--json", type=Path, help="also write the rows to this file")
    args = parser.parse_args()

    rows = run_suite(args.trials, args.reword, args.seed)
    header = f"{'runtime':<10} {'crash point':<16} {'trials':>6} {'runs harmed':>12} " \
             f"{'duplicates':>10} {'missing':>8}"
    print(header)
    print("-" * len(header))
    for row in rows:
        print(f"{row['runtime']:<10} {row['crash_point']:<16} {row['trials']:>6} "
              f"{row['runs_with_harm']:>12} {row['duplicates']:>10} {row['missing']:>8}")
    if args.json:
        args.json.write_text(json.dumps(
            {"trials_per_cell": args.trials, "reword_probability": args.reword,
             "seed": args.seed, "rows": rows}, indent=2))


if __name__ == "__main__":
    main()
