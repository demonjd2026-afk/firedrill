# Firedrill

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Tests](https://img.shields.io/badge/tests-19%20passing-brightgreen.svg)
![Built on Moss Inference](https://img.shields.io/badge/built%20on-Moss%20Inference-6f42c1.svg)

**A long-horizon agent runtime that rehearses crash recovery before every irreversible action.**

An agent that is interrupted in the middle of a payment cannot tell whether the payment
happened. Most runtimes guess, and a wrong guess pays a vendor twice or not at all.
Firedrill does not let a write leave until the agent has shown, on a copy of the tool's
state, that it could recover from a crash at that exact step.

Entry for the Moss Inference Hackathon 2027 (Bengaluru), Long-Horizon Agents track.
Team: Clean Getaway.

## How it works

Every tool is a read or a write. Reads pass straight through. For each write:

1. **Effect ID.** The runtime derives an ID from the task and the tool's business key
   (for a payment: vendor and invoice). Rewording other arguments cannot change it. The ID
   is embedded in the action itself, for example as the payment reference.
2. **Recovery contract.** The model returns strict JSON: a *probe* (a read-only call that
   is true only if this effect landed) and an *inverse* (the call that undoes it, or none).
3. **Drill on a twin.** The runtime forks the service state and plays three worlds with no
   model call:

   | World | What happens | Must hold |
   | --- | --- | --- |
   | Never ran | Nothing is applied | Probe says absent |
   | Acknowledgement lost | The action is applied, its reply discarded | Probe says present |
   | Undone | The action, then the inverse | State equals the start, probe says absent |

4. **Admit or revise.** A contract that fails gets the reason back and may be revised
   twice. After that the write is not sent.
5. **Write ahead, then send.** The intent, the exact request, the contract and the drill
   result are stored before dispatch.
6. **Recover without the model.** After a crash, each unconfirmed entry is resolved by
   running its stored probe. Present: confirm. Absent: resend the stored request.
   Anything else goes to a person.

## Status

| Part | State |
| --- | --- |
| Sandboxed payment, email and calendar services | Working |
| Twin (fork of service state) and the three-world drill | Working |
| Write-ahead ledger and recovery executor | Working |
| Fault-injection harness with two baselines | Working |
| Moss Inference client with time-to-first-token measurement | Working |
| Recovery contracts written by `moss/fastlane-1` | Working, first measurements below |
| Agent loop, decision history in a Moss index, operator console | Not built yet |

## Run it

No dependencies beyond Python 3.10+ for the core. `pytest` is needed for the tests.

```bash
python -m pytest -q
python scripts/fault_injection.py --trials 50 --reword 0.4
```

The model-backed run needs a Moss project. Put `MOSS_PROJECT_ID` and `MOSS_PROJECT_KEY`
in a `.env` file at the repo root (it is git-ignored), then:

```bash
python scripts/contract_spike.py --invoices 12
```

## Measured on Moss Inference

One run of the full payout (23 writes) on 14 December 2026, with every recovery contract
written by `moss/fastlane-1` as strict JSON and then executed by the drill. Run from a
Linux VM on a laptop in India over one kept-alive HTTPS connection.

| Measure | Result |
| --- | --- |
| Contracts that passed the drill | 23 of 23, all on the first attempt |
| Time to first token | p50 97 ms, p90 104 ms, maximum 116 ms |
| Time to the complete contract | p50 549 ms, p90 794 ms |
| Drill on the twin | p50 30 ms |

This is a single run of 23 calls, not a benchmark. The prompt tells the model that an
effect ID is embedded in the write, which makes the email contract easier than it would be
unprompted. Time to first token is measured client-side from sending the request to the
first streamed text token, after one warm-up call.

## Fault-injection results

The harness runs a 12-invoice payout (23 writes), stops it at a random write, restarts from
the last checkpoint and counts duplicate and missing effects in the services' own records.
50 trials per cell, seed 7.

| Runtime | Crash point | Trials | Runs with harm | Duplicates | Missing |
| --- | --- | ---: | ---: | ---: | ---: |
| Plain retry | Before dispatch | 50 | 0 | 0 | 0 |
| Plain retry | After dispatch, reply lost | 50 | 50 | 50 | 0 |
| Plain retry | After reply, before checkpoint | 50 | 50 | 50 | 0 |
| Idempotency store keyed by argument hash | Before dispatch | 50 | 0 | 0 | 0 |
| Idempotency store keyed by argument hash | After dispatch, reply lost | 50 | 50 | 50 | 0 |
| Idempotency store keyed by argument hash | After reply, before checkpoint | 50 | 16 | 16 | 0 |
| Firedrill | Before dispatch | 50 | 0 | 0 | 0 |
| Firedrill | After dispatch, reply lost | 50 | 0 | 0 | 0 |
| Firedrill | After reply, before checkpoint | 50 | 0 | 0 | 0 |

**What these numbers are and are not.** This is a deterministic simulation of the
mechanism, and no model is called. A model's habit of rewording a retried call is
represented by one parameter: on the retry, the memo or body text changes with probability
0.4. That value is an assumption chosen to be near the 39.8% rate of semantically
equivalent re-proposals reported in [arXiv 2608.01710](https://arxiv.org/pdf/2608.01710).
The services are local SQLite files, so the twin matches the real state exactly, which a
third-party system would not guarantee.

In one full payout run the drill took a median of 1.9 ms per write on a cloud Linux
container (34 drills, maximum 9.1 ms).

## Layout

```
src/firedrill/
  services.py   payment, email and calendar services, each a forkable SQLite file
  contract.py   tool registry, effect IDs, recovery contract schema
  drill.py      the three-world drill
  ledger.py     write-ahead ledger
  gate.py       the gate and the recovery executor
  payout.py     the demo task and the reference contracts
  harness.py    fault injection and the two baseline runtimes
scripts/fault_injection.py
tests/test_firedrill.py
```

## Known limits

- A write that commits late, after the probe has run, can still be duplicated by a resend.
- The effect ID assumes one effect per business key within a task (one payment per invoice).
- The drill is only as good as the twin. For an external system the twin would be the
  provider's test mode, and the two can differ.

## Related work

Firedrill builds on published ideas: effect ledgers and reconciliation
([Idempotency Is Not Recovery](https://arxiv.org/pdf/2611.23353)), replay-or-fork after a
restore ([ACRFence](https://arxiv.org/html/2603.20625v1)), inverse lookup before a write
([POLAR](https://arxiv.org/pdf/2610.08082)) and retry evaluation across possible worlds
([RetryBench](https://arxiv.org/html/2610.15884)). What it adds is executing the probe and
the inverse across crash worlds, per action, before the action is committed. That
combination was not found in the prior work reviewed for this project.

## License

MIT. See [LICENSE](LICENSE).
