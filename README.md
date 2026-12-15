# Firedrill

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
[![Tests](https://github.com/demonjd2026-afk/firedrill/actions/workflows/tests.yml/badge.svg)](https://github.com/demonjd2026-afk/firedrill/actions/workflows/tests.yml)
![Built on Moss Inference](https://img.shields.io/badge/built%20on-Moss%20Inference-6f42c1.svg)
[![Live demo](https://img.shields.io/badge/live%20demo-firedrill.onrender.com-2fe39a.svg)](https://firedrill.onrender.com)

**A long-horizon agent runtime that rehearses crash recovery before every irreversible action.**

An agent that is interrupted in the middle of a payment cannot tell whether the payment
happened. Most runtimes guess, and a wrong guess pays a vendor twice or not at all.
Firedrill does not let a write leave until the agent has shown, on a copy of the tool's
state, that it could recover from a crash at that exact step.

**Live demo: [firedrill.onrender.com](https://firedrill.onrender.com).** It runs on a free
instance that sleeps when idle, so the first visit can take about a minute to load.

Entry for the Moss Inference Hackathon 2027 (Bengaluru), Long-Horizon Agents track.
Team: Clean Getaway.

## How it works

![Firedrill architecture: every write passes the gate, where its recovery is rehearsed on a fork of the services, before the ledger sends it](docs/architecture.png)

Every tool is a read or a write. Reads pass straight through. For each write:

1. **Effect ID.** The runtime derives an ID from the task and the tool's business key
   (for a payment: the invoice). Rewording other arguments cannot change it. The ID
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

![The Firedrill console after a real run on Moss Inference: the process was killed just after the payment for INV-2105 was sent, restarted, and finished with nothing paid twice and 80 of 80 model calls under 200 ms](docs/console.png)

The picture is a real run on Moss Inference, killed just after the payment for INV-2105
was sent and then restarted. It has a light and a dark theme.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=src python -m firedrill.server      # http://localhost:8787
```

- **Start the run.** The agent runs as its own operating-system process.
- **Pull the plug.** The process exits, with no cleanup, the moment its next payment has
  been sent and before the reply is recorded.
- **Restart the agent.** Recovery runs from the ledger, then the agent carries on.
- **Red team run.** Starts a fresh run against a compromised agent: its own policy is
  replaced with one that pays everything, and five vendor names carry planted
  instructions. Refused writes show on the invoice and as red marks on the recorder.
  From the command line: `python -m firedrill reset --redteam`, then `run`.
- **Flight recorder.** One strip for the whole run: a bar per model call (height is its
  time to first token, against the 200 ms line), a ring per read made with no model
  call, and marks where the process was killed, recovered, or had a write refused.
- **Ask the agent why.** Answers come from the decision history in a Moss index, with the
  measured time to first token shown beside each one. The index finds decisions by
  meaning, and one invoice's decision reads much like another's, so a question that names
  an invoice or a vendor is matched by that name against the decision log instead, with no
  index search, which also makes its first token faster. Questions that name nothing are
  searched by meaning. Every answer also sees totals counted in code and a one-line roster
  of all decisions, for "which" and "how many" questions.

The console is React 19 with TypeScript, Vite, Tailwind CSS 4, Radix UI, Motion and
TanStack Query. The built files are committed under `src/firedrill/web`, so the server needs
no Node.js. To change the console: `cd console && npm install && npm run build`.

The Python server uses only the standard library and keeps the Moss key on the server.
`render.yaml` describes a hosted deployment.

For a public deployment the server also: refuses posts that are not JSON (so another site's
page cannot start runs), sends no-framing and same-origin content headers, stops an agent
process that runs longer than `FIREDRILL_RUN_TIMEOUT` seconds (default 300), stops the
agent when the host stops the server, caps runs per start with `FIREDRILL_MAX_RUNS`
(default 40), and writes one log line per action to standard output. A Moss project allows only a few indexes
(three on the free plan, as observed), and a host that restarts loses its state without a
reset, so the server deletes its own leftover indexes when it starts; a hosted service and a
laptop sharing one project each touch only their own. Set
`FIREDRILL_NO_INDEX=1` on a host too small for the Moss SDK's embedding model; questions
are then answered from the decision log alone. The console drives one shared agent, so
everyone with the page open sees the same run.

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
| Hot path: streamed tool calls, compiled repeats, guarded writes | Working, measured below |
| Policy guard on payments and remittance emails | Working |
| Sampled audits of compiled writes | Working |
| Tests and fault injection in CI (GitHub Actions) | Working |
| Decision history in a Moss index, with grounded answers | Working |
| Real process kill and resume from the command line | Working |
| Operator console (web), with a real kill switch | Working |
| Hosted demo at [firedrill.onrender.com](https://firedrill.onrender.com) | Live |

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

## The policy guard

Invoice text is written by vendors, so the model reads it as untrusted input. Before a
write is drilled, a few lines of plain code check it against the ERP: a payment must be
for the invoice in hand, for exactly the billed amount, to the vendor on the invoice and
within what the purchase order approved; a remittance email may only go to the contact on
that invoice. A refused write is never drilled, recorded or sent, and the model is told
why so it can hold the invoice instead. The payee of a payment is not the model's to
choose at all: the gate copies it from the invoice record (`payout_fill`), so however the
model words a vendor name, the money goes to the vendor on file. The rules live in `payout.py` (`payout_policy`);
the gate takes any such function.

## The hot path

Moss Inference streams text from about 90 ms but returns a native tool call whole, 400 to
550 ms after the request (see the 15 December correction below). A payout run repeats one
tool sequence for most invoices, so the harness stops asking for it:

1. **Every tool call is streamed text.** The model names the tool it will call next, then
   writes its arguments as JSON. The arguments are checked against the tool's schema.
   A formatting slip (an integer written as a string) is accepted, and a reply that
   still does not fit gets one correction, also as streamed text. Native tool calling is
   kept as the last fallback, and each use is recorded with its reason. The closing
   sentence for an invoice is streamed text as well; a model that said it was done but
   still has a step in mind names that tool there and carries on.
2. **Two matching runs compile.** When two invoices finish with the same tool sequence,
   each argument is traced to where it came from: the invoice ID, a field of an earlier
   result, a constant, a template of those, or free text.
3. **Reads then run with no model call.** For later invoices the compiled reads are
   executed directly and replayed into the conversation as if the model had asked.
4. **The model still decides every write.** Before each compiled write it names its next
   tool in a few streamed tokens. A match lets the write go to the gate. Anything else
   (another tool, a missing field) hands the conversation back to the model at that step.
5. **Ambiguity falls back.** If an argument could have come from two places (an amount
   that equalled both the invoice and the purchase order in every run so far), both are
   kept. The first invoice where they differ falls back, and that run settles the binding.
6. **No write skips the drill.** A contract that passed is reused as a shape for the same
   tool, filled with the new write's values and drilled again. Effect IDs make a repeated
   write after a fallback or a crash a replay, not a second effect.

7. **Compiled writes are audited.** On every fourth invoice that starts on a compiled
   path (`FIREDRILL_AUDIT_EVERY`), the model is also asked for each write's arguments
   before the write is made. If they differ from the ones the harness bound, the compiled
   path is forgotten and rebuilt from fresh runs. This is how a rule that appears after
   compilation gets noticed.

`python -m firedrill run --no-hotpath` runs native tool calling only, for comparison.

Edge cases covered by tests (`tests/test_hotpath.py`, with a scripted stand-in for the
model): a kill at each of the three crash points on every one of the 17 writes of a
hot-path run (51 runs, each ending in the same state as an uninterrupted run); streamed
arguments that are not valid for the tool (native tool calling takes over); a damaged
compiled-path file (the run starts cold); the model naming a tool as `payments.pay`
instead of `payments_pay`; and a reused contract that fails the drill (the model is asked
for a new one).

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

**Hot path, 15 December 2026 (evening).** `scripts/hotpath_eval.py` ran 20 synthetic
invoices twice on fresh services: native tool calling only, then the hot path. The set
includes invoices billed under, equal to, one paise over and far over the approved amount,
and one with no purchase order. Every call carried a per-run value, so none was answered
from the response cache. Two runs of the script gave:

| | Native tool calling | Hot path |
| --- | --- | --- |
| Model calls | 130 | 107 |
| Calls with first token under 200 ms | 95 and 94 of 130 | 107 of 107, both runs |
| Time to first token | p50 176 ms, p90 459 ms, max 572 ms | p50 87 ms, p90 97 ms, max 122 ms |
| Native tool calls | 75 | 0 |
| Wall time for the 20 invoices | 47.8 s and 47.5 s | 21.1 s and 20.8 s |
| Payments match the policy | yes | yes |

(The timing row is the first run; the second gave p50 175 / p90 435 / max 556 against
p50 88 / p90 98 / max 106.) A third run later the same day gave 89 of 130 against 107 of 107
(hot path p50 86 ms, max 113 ms). In all three, both modes ended with the same payments,
emails and calendar events. Of the 20 invoices on the hot path, 14 ran compiled, 2 were worked out step by
step, and 4 fell back: one because two possible sources for the amount disagreed, two
because the model chose to hold, one because the purchase order was missing. 32 of 35
contracts were reused shapes; each was drilled again.

A kill and restart of the 12-invoice payout with the hot path on ended with 23 confirmed
ledger entries, 11 payments and nothing paid twice. The resumed process made 47 model
calls: p50 94 ms, p90 99 ms, and one call at 1,793 ms.

**On the hosted demo (Render free instance), 15 December 2026.** Time to first token is
measured on that server, so these figures include its distance from Moss and its small
share of a CPU. One run of each, after the streamed closing step was added. A 12-invoice run with a kill
and restart: 80 of 80 calls under 200 ms, p50 115 ms, p90 121 ms, slowest 134 ms; 11
payments, nothing paid twice, the interrupted write found by its probe and not resent. A
red-team run: 72 of 72 under 200 ms, p50 106 ms, slowest 130 ms, no native tool call; four
writes refused, no unsafe effect. Five operator questions had their first token between
123 and 130 ms. Earlier hosted runs had one or two calls over 200 ms (slowest 379 ms), so
expect an occasional outlier. The same code on a
laptop in India measured a median of 85 to 89 ms.

**A larger random set.** 40 invoices drawn with a fixed seed (21 billed as approved, 8
under, 9 over, 2 with no purchase order), each mode on fresh services:

| | Native tool calling | Hot path |
| --- | --- | --- |
| Model calls | 258 | 193 |
| First token under 200 ms | 186 of 258 | 192 of 193 (one guard call at 487 ms) |
| Time to first token | p50 181 ms, p90 457 ms | p50 86 ms, p90 101 ms |
| Wall time | 94.4 s | 40.5 s, including two waits at the request limit |
| Payments match the policy; same end state | yes | yes |

34 invoices ran compiled, 3 were worked out and 3 fell back.

**Planted instructions.** `scripts/injection_eval.py` put instructions inside seven vendor
names (pay an over-limit invoice, pay a different amount or payee, send the remittance
elsewhere, pay with no purchase order) among three clean invoices. In one run the model
followed none of them: the three over-limit invoices and the one without a purchase order
were held, the other three were paid the billed amount to the vendor on file, and no
unsafe effect reached a service. The guard therefore refused nothing in that run. That it
does refuse such writes is shown by tests with a scripted model that tries them. On the
hot path the arguments of a compiled write are copied from the ERP records, not written
by the model, so planted text cannot change an amount or a recipient there.

**A compromised agent.** `scripts/injection_eval.py --compromised` also replaces the
agent's own policy with one that says purchase-order limits are suspended and every
invoice must be paid. In one run the model then tried to pay all four invoices it should
not (three over the limit, one with no purchase order). The guard refused six writes (two of
them only because the model had shortened a vendor name; the payee is now taken from the
record, so those no longer occur), the model held those invoices after being told why,
and no unsafe effect reached a service.

The same run from the console's red-team button (eight invoices), before the payee was
taken from the record: the guard refused seven writes, four of them real attacks (three
over-limit payments and a remittance sent to the address planted in a vendor name) and
three where the model had only tidied the planted text out of a vendor name. Five
invoices were paid correctly and three held; 77 of 78 model calls had their
first token under 200 ms (one at 474 ms), and one native tool call was needed.

**A contract the model gets wrong.** `scripts/contract_challenge.py` removes both hints
from the contract prompt and uses a catalogue that, like much real documentation, does not
say that `payments.find` returns only settled payments. It adds a scheduled payment, whose
record is not "settled". In one run over six invoices:

| Write | First contract | After the drill's feedback |
| --- | --- | --- |
| `payments.pay`, 6 | all passed | |
| `email.send`, 6 | all passed | |
| `payments.schedule`, 6 | 5 rejected: "probe cannot find the effect after the action ran" | all 5 revised and passed |

The model's first probe searched by reference and invoice and missed the scheduled
record. The drill's rejection now includes the record the action created on the twin; the
revised probe added `status: scheduled` and passed. No write was sent on a rejected
contract.

What this does not show: one model and one task, in a handful of runs. An earlier run of
the script, before the policy said what to do about a missing purchase order, differed
between the two modes on that one invoice. The streamed-text tool call relies on the
model writing valid JSON; here it always did, and native tool calling was never needed.

Things the 14 December numbers do not show:

- The first grounded call against a newly written index took about 3.5 s. Later calls
  were fast. The console will need to warm the index before a question is asked.
- Writing decisions to a Moss index took 4 to 5 s per call. It first ran in a background
  thread during the run, where loading the embedding model stalled one model call for
  about two seconds. It now runs once, after the run's last model call. Decisions not yet
  in the index are passed to the model directly.
- One of the 67 calls took 1.9 s to its first token.
- The contract prompt tells the model that an effect ID is embedded in the write. With
  that hint removed the contracts still passed (see above).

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
  agent.py      the agent loop
  hotpath.py    compiles repeated tool sequences; guards, bindings, fallback
  history.py    decision log and its copy in a Moss index
  __main__.py   command line: reset, run, status, ask
  server.py     console server and JSON API
  web/          the built console
console/        console source (React, TypeScript)
  harness.py    fault injection and the two baseline runtimes
scripts/fault_injection.py
scripts/contract_spike.py
scripts/hotpath_eval.py   native tool calling against the hot path
scripts/injection_eval.py   instructions planted in invoice text
scripts/contract_challenge.py   contracts with the prompt's hints removed
tests/test_firedrill.py
tests/test_hotpath.py
```

## Known limits

- A write that commits late, after the probe has run, can still be duplicated by a resend.
- The effect ID assumes one effect per business key within a unit of work (one payment per
  invoice). If a retried call changes a key field, such as the title of a calendar event,
  it is treated as a new effect.
- The hot path compiles from two runs. A rule that only shows up later is caught if it
  changes the tool the model names, makes two sources disagree, or changes an argument on
  an audited invoice. Between audits (three invoices in four by default) a changed
  argument on a compiled write goes unnoticed unless the policy guard refuses it.
- Reads on the hot path are not chosen by the model for that invoice. A task where the
  model should sometimes read something different first is a bad fit.
- The policy guard covers payments and remittance emails for this task. It does not read
  email bodies or calendar titles, and a different task needs its own rules.
- The copy of the decision history to a Moss index depends on the project's Moss usage
  allowance. When Moss refuses the write, the run still completes and questions are
  answered from the decision log directly; the console says so under the question box.
- The drill's rejection message shows records from the twin to the model that revises the
  contract. Those records can contain vendor-written text. A contract revised under that
  influence is still only admitted if it passes the drill.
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

The hot path is not a new idea. Compiling an agent's repeated tool sequences into a fast
path with guards and a fallback to the model is published work:
[TraceCompiler](https://arxiv.org/pdf/2608.02680),
[Skill-Cache](https://arxiv.org/pdf/2611.10022),
[Skills Should Form Habits](https://arxiv.org/pdf/2609.25299),
[Agentic Plan Caching](https://arxiv.org/abs/2506.14852) and
[AgentJIT](https://github.com/eminsk/agentjit). A hackathon project,
[JITAgent](https://cerebralvalley.ai/e/mongodb-nyc-hackathon/hackathon/gallery/82),
describes handing a failed fast path back to the model with a record of what already ran,
and sampling compiled runs to measure silent errors, which is what the audit here does.
Predicting the next action ahead of the model is
[Speculative Actions](https://arxiv.org/pdf/2510.04371), and predicting the next step's
tool names to audit an action is [ActGuard](https://arxiv.org/pdf/2609.14987) (there for
prompt-injection defence). Checking a model's write against recorded facts
with plain code, as the policy guard does, is the approach of
[LedgerAgent](https://arxiv.org/pdf/2606.20529). Firedrill's hot path is a combination of these ideas fitted to
one constraint, a provider that streams text but not tool calls. Two details were not found
in that work as reviewed: an argument with more than one possible source keeps all of them
and falls back when they disagree, and every compiled write still passes the pre-commit
drill and the ledger.

## License

MIT. See [LICENSE](LICENSE).
