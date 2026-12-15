# Firedrill

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Tests](https://img.shields.io/badge/tests-22%20passing-brightgreen.svg)
![Built on Moss Inference](https://img.shields.io/badge/built%20on-Moss%20Inference-6f42c1.svg)

**A long-horizon agent runtime that rehearses crash recovery before every irreversible action.**

An agent that is interrupted in the middle of a payment cannot tell whether the payment
happened. Most runtimes guess, and a wrong guess pays a vendor twice or not at all.
Firedrill does not let a write leave until the agent has shown, on a copy of the tool's
state, that it could recover from a crash at that exact step.

Entry for the Moss Inference Hackathon 2027 (Bengaluru), Long-Horizon Agents track.
Team: Clean Getaway.

## How it works

![Firedrill architecture: every write passes the gate, where its recovery is rehearsed on a fork of the services, before the ledger sends it](docs/architecture.png)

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

## The console

A web console runs the payout, lets you kill the agent mid-payment and shows what the
services recorded afterwards.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=src python -m firedrill.server      # http://localhost:8787
```

- **Start the run.** The agent runs as its own operating-system process.
- **Pull the plug.** The process exits, with no cleanup, the moment its next payment has
  been sent and before the reply is recorded.
- **Restart the agent.** Recovery runs from the ledger, then the agent carries on.
- **Ask the agent why.** Answers come from the decision history in a Moss index, with the
  measured time to first token shown beside each one.

The console is React 19 with TypeScript, Vite, Tailwind CSS 4, Radix UI, Motion and
TanStack Query. The built files are committed under `src/firedrill/web`, so the server needs
no Node.js. To change the console: `cd console && npm install && npm run build`.

The Python server uses only the standard library and keeps the Moss key on the server.
`render.yaml` describes a hosted deployment.

## Status

| Part | State |
| --- | --- |
| Sandboxed payment, email and calendar services | Working |
| Twin (fork of service state) and the three-world drill | Working |
| Write-ahead ledger and recovery executor | Working |
| Fault-injection harness with two baselines | Working |
| Moss Inference client with time-to-first-token measurement | Working |
| Recovery contracts written by `moss/fastlane-1` | Working, first measurements below |
| Agent loop: the model reads, decides and acts through tools | Working |
| Decision history in a Moss index, with grounded answers | Working |
| Real process kill and resume from the command line | Working |
| Operator console (web), with a real kill switch | Working |
| Hosted demo link | Not deployed yet |

## Run it

No dependencies beyond Python 3.10+ for the core. `pytest` is needed for the tests.

```bash
python -m pytest -q
python scripts/fault_injection.py --trials 50 --reword 0.4
```

The model-backed runs need a Moss project. Put `MOSS_PROJECT_ID` and `MOSS_PROJECT_KEY`
in a `.env` file at the repo root (it is git-ignored). The decision history also needs the
Moss SDK: `pip install "moss>=1.22.0"`.

```bash
export PYTHONPATH=src
python -m firedrill reset
FIREDRILL_CRASH=after_dispatch:5 python -m firedrill run   # killed just after the 5th write is sent
python -m firedrill status                                 # one ledger entry is left pending
python -m firedrill run                                    # recovers, then finishes the run
python -m firedrill ask "Why was invoice INV-2109 held?"
python scripts/contract_spike.py --invoices 12             # contracts only, no agent loop
```

## Measured on Moss Inference

All figures are from single runs on 14 December 2026, from a Linux VM on a laptop in India
over one kept-alive HTTPS connection, with `moss/fastlane-1` for every model call. Time to
first token is measured client-side, from sending the request to the first streamed token
of text or of a tool call, after one warm-up call. These are observations, not a benchmark.

**Kill and resume.** The 12-invoice payout was started and the process was killed with
`os._exit` right after the third payment was sent and before its reply was recorded. The
restarted run:

- found the payment with the stored probe and did not resend it,
- had the agent work that invoice again, and returned the recorded result when the agent
  asked to pay it a second time,
- finished with 11 payments, 11 remittance emails and 1 follow-up event, none duplicated
  and none missing (invoice INV-2109 was correctly held: it bills more than its purchase
  order approved).

| Measure | Result |
| --- | --- |
| Model calls in the resumed run (agent turns plus contracts) | 67 |
| Time to first token across those calls | p50 147 ms, p90 180 ms, maximum 1,866 ms |
| The same kill and restart driven through the console: model calls | 84, of which 82 under 200 ms |
| Time to first token in that console run | p50 147 ms, p90 176 ms, maximum 1,970 ms |
| Operator questions answered from the Moss index (3 asked) | first token at 116, 119 and 121 ms |
| Recovery contracts in a contracts-only run | 23 of 23 passed the drill on the first attempt |
| Time to first token, contract calls | p50 97 ms, p90 104 ms, maximum 116 ms |
| Time to a complete contract | p50 549 ms, p90 794 ms |
| Drill on the twin | p50 30 ms |

**Correction, 15 December 2026.** A fresh run from macOS the next day was slower, and
explained why:

| Kind of model call | Time to first token |
| --- | --- |
| Recovery contracts (streamed JSON), 22 calls | p50 90 ms, p90 94 ms |
| Final decision sentence per invoice (streamed text), 11 calls | p50 89 ms, p90 94 ms |
| Agent turns that end in a tool call, 51 calls | p50 between 185 and 469 ms depending on the call |
| All 84 calls together | p50 185 ms, 50 under 200 ms, maximum 3,879 ms |

- Moss Inference returned every tool call whole instead of streaming it. In direct tests
  nothing arrived until the call was complete, 400 to 550 ms for a payment call. For those
  turns "time to first token" is really the time to the complete call.
- An identical request repeated a few seconds later came back complete in about 40 ms,
  which points to a response cache. The 14 December agent runs repeated identical requests
  across runs, so their agent-turn figures probably benefited from it. Read the 147 ms
  median above as a best case, not as typical.
- Streamed text and the streamed contracts were consistently fast on both days.

Things the numbers above do not show:

- The first grounded call against a newly written index took about 3.5 s. Later calls
  were fast. The console will need to warm the index before a question is asked.
- Writing decisions to a Moss index took 4 to 5 s per call, so it runs in the background.
  Decisions not yet in the index are passed to the model directly.
- One of the 67 calls took 1.9 s to its first token.
- The contract prompt tells the model that an effect ID is embedded in the write, which
  makes the email contract easier than it would be unprompted.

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
  moss.py       Moss Inference client with time-to-first-token measurement
  model_provider.py   recovery contracts written by a model
  agent.py      the tool-calling agent loop
  history.py    decision log and its copy in a Moss index
  __main__.py   command line: reset, run, status, ask
  server.py     console server and JSON API
  web/          the built console
console/        console source (React, TypeScript)
  harness.py    fault injection and the two baseline runtimes
scripts/fault_injection.py
scripts/contract_spike.py
tests/test_firedrill.py
```

## Known limits

- A write that commits late, after the probe has run, can still be duplicated by a resend.
- The effect ID assumes one effect per business key within a unit of work (one payment per
  invoice). If a retried call changes a key field, such as the title of a calendar event,
  it is treated as a new effect.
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
