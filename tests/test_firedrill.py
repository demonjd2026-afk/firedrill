import pytest

from firedrill import (DrillFailed, Gate, Ledger, NeedsHuman, SimulatedCrash, World,
                       mint_effect_id, parse_contract, recover, run_drill)
from firedrill.contract import WRITE_TOOLS, ContractError
from firedrill.harness import run_suite, run_trial
from firedrill.payout import INVOICES, reference_provider, seed_world, write_steps

TASK = "payout-test"
PAY = ("payments.pay", {"vendor": "Asha Textiles", "invoice": "INV-1", "amount_paise": 5000,
                        "memo": "first wording"})


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path / "services")
    yield w
    w.close()


@pytest.fixture
def ledger(tmp_path):
    led = Ledger(tmp_path / "ledger.db")
    yield led
    led.close()


def settled(world):
    return world.call("payments.find", {})["count"]


# --- effect IDs -----------------------------------------------------------

def test_effect_id_ignores_rewording_but_not_the_business_key():
    spec = WRITE_TOOLS["payments.pay"]
    base = mint_effect_id(TASK, spec, PAY[1])
    assert mint_effect_id(TASK, spec, {**PAY[1], "memo": "reworded"}) == base
    assert mint_effect_id(TASK, spec, {**PAY[1], "invoice": "INV-2"}) != base
    assert mint_effect_id("another-task", spec, PAY[1]) != base


def test_effect_id_needs_the_business_key():
    with pytest.raises(ContractError):
        mint_effect_id(TASK, WRITE_TOOLS["payments.pay"], {"vendor": "Asha Textiles"})


# --- the drill ------------------------------------------------------------

def drill(world, tool, args, contract_json):
    spec = WRITE_TOOLS[tool]
    effect_id = mint_effect_id(TASK, spec, args)
    request = {**args, spec.effect_field: effect_id}
    return run_drill(world, tool, request, parse_contract(contract_json), effect_id)


def test_drill_passes_a_sound_payment_contract_and_leaves_the_world_untouched(world):
    result = drill(world, *PAY, reference_provider(WRITE_TOOLS["payments.pay"], PAY[1], "", None, 1))
    assert result.passed and result.reversible
    assert result.worlds == {"never_ran": "absent", "ack_lost": "present", "undone": "restored"}
    assert settled(world) == 0


def test_drill_rejects_a_probe_that_cannot_tell_sent_from_unsent(world):
    seed_world(world)
    args = {"recipient": INVOICES[0][3], "subject": "Remittance advice", "body": "paid"}
    by_content = {"probe": {"tool": "email.search",
                            "args": {"recipient": args["recipient"], "subject": args["subject"]}}}
    result = drill(world, "email.send", args, by_content)
    assert not result.passed
    assert "cannot tell sent from unsent" in result.reason


def test_drill_rejects_a_probe_that_misses_the_effect(world):
    wrong = {"probe": {"tool": "payments.find", "args": {"reference": "something-else"}}}
    result = drill(world, *PAY, wrong)
    assert not result.passed and "cannot find the effect" in result.reason


def test_drill_rejects_an_inverse_that_does_not_undo(world):
    bad = {"probe": {"tool": "payments.find", "args": {"reference": "$effect_id"}},
           "inverse": {"tool": "payments.reverse", "args": {"reference": "not-this-one"}}}
    result = drill(world, *PAY, bad)
    assert not result.passed and "does not restore" in result.reason


def test_drill_rejects_a_probe_that_writes(world):
    bad = {"probe": {"tool": "payments.reverse", "args": {"reference": "$effect_id"}}}
    assert "read-only" in drill(world, *PAY, bad).reason


# --- the gate -------------------------------------------------------------

def test_gate_sends_once_and_replays_a_reworded_retry(world, ledger):
    gate = Gate(world, ledger, reference_provider)
    first = gate.write(TASK, *PAY)
    again = gate.write(TASK, PAY[0], {**PAY[1], "memo": "the model reworded this"})
    assert again == first
    assert settled(world) == 1
    assert [e["kind"] for e in gate.events if e["kind"] in ("sent", "replayed")] == ["sent", "replayed"]


def test_gate_revises_the_email_contract_after_a_failed_drill(world, ledger):
    seed_world(world)
    gate = Gate(world, ledger, reference_provider)
    tool, args = write_steps()[1]
    gate.write(TASK, tool, args)
    drills = [e for e in gate.events if e["kind"] == "drill"]
    assert [d["passed"] for d in drills] == [False, True]
    entry = ledger.all()[0]
    assert entry["contract"]["probe"]["args"] == {"effect_header": "$effect_id"}
    assert entry["drill"]["reversible"] is False


def test_gate_does_not_send_when_no_contract_passes(world, ledger):
    def hopeless(spec, args, effect_id, feedback, attempt):
        return {"probe": {"tool": "payments.find", "args": {"reference": "never-matches"}}}

    gate = Gate(world, ledger, hopeless)
    with pytest.raises(DrillFailed) as failure:
        gate.write(TASK, *PAY)
    assert len(failure.value.reasons) == 3
    assert settled(world) == 0 and ledger.all() == []


def test_gate_holds_irreversible_writes_when_policy_forbids_them(world, ledger):
    gate = Gate(world, ledger, reference_provider, allow_irreversible=False)
    with pytest.raises(NeedsHuman):
        gate.write(TASK, "email.send", {"recipient": "a@b.example", "subject": "Hello", "body": "x"})
    assert world.call("email.search", {})["count"] == 0


# --- crash and recovery ---------------------------------------------------

def crash_at(point):
    def hook(where, _effect_id):
        if where == point:
            raise SimulatedCrash(point)
    return hook


@pytest.mark.parametrize("point, resolution", [
    ("before_dispatch", "probe found nothing; resent"),
    ("after_dispatch", "probe found the effect; not resent"),
])
def test_recovery_resolves_an_interrupted_payment_exactly_once(world, ledger, point, resolution):
    gate = Gate(world, ledger, reference_provider, crash_hook=crash_at(point))
    with pytest.raises(SimulatedCrash):
        gate.write(TASK, *PAY)
    assert len(ledger.pending()) == 1

    resolved = recover(world, ledger)
    assert resolved[0]["state"] == "CONFIRMED" and resolved[0]["resolution"] == resolution
    assert settled(world) == 1
    assert ledger.pending() == []

    # The restarted agent retries with new wording and gets the recorded result.
    Gate(world, ledger, reference_provider).write(TASK, PAY[0], {**PAY[1], "memo": "retry"})
    assert settled(world) == 1


def test_a_retry_that_arrives_before_recovery_ran_resolves_the_entry_itself(world, ledger):
    gate = Gate(world, ledger, reference_provider, crash_hook=crash_at("after_dispatch"))
    with pytest.raises(SimulatedCrash):
        gate.write(TASK, *PAY)
    Gate(world, ledger, reference_provider).write(TASK, *PAY)
    assert settled(world) == 1


# --- the fault-injection harness -----------------------------------------

SMALL = INVOICES[:3]


def test_naive_retry_duplicates_after_a_lost_acknowledgement():
    assert run_trial("naive", 0, "after_dispatch", False, SMALL).duplicates == 1


def test_arg_hash_store_is_defeated_by_a_reworded_retry():
    assert run_trial("arg_hash", 0, "after_confirm", False, SMALL).duplicates == 0
    assert run_trial("arg_hash", 0, "after_confirm", True, SMALL).duplicates == 1


def test_firedrill_has_no_duplicates_and_no_losses_at_any_crash_point():
    rows = [r for r in run_suite(trials_per_cell=6, invoices=SMALL) if r["runtime"] == "firedrill"]
    assert len(rows) == 3
    assert all(r["duplicates"] == 0 and r["missing"] == 0 for r in rows)


# --- contracts written by a model ----------------------------------------

class FakeReply:
    def __init__(self, text):
        self.text, self.ttft_ms, self.total_ms = text, 1.0, 2.0


class FakeClient:
    def __init__(self, text):
        self.text = text

    def respond(self, prompt, **kwargs):
        return FakeReply(self.text)


def test_model_provider_turns_name_value_pairs_into_a_contract(world, ledger):
    from firedrill.model_provider import ModelContractProvider
    text = ('{"probe": {"tool": "payments.find", "args": [{"name": "reference", '
            '"value": "$effect_id"}]}, "inverse": {"tool": "payments.reverse", "args": '
            '[{"name": "reference", "value": "$effect_id"}]}, "note": "by reference"}')
    gate = Gate(world, ledger, ModelContractProvider(FakeClient(text)))
    gate.write(TASK, *PAY)
    assert settled(world) == 1
    assert ledger.all()[0]["drill"]["reversible"] is True


def test_malformed_model_output_never_reaches_a_service(world, ledger):
    from firedrill.model_provider import ModelContractProvider
    gate = Gate(world, ledger, ModelContractProvider(FakeClient("I cannot help with that")))
    with pytest.raises(DrillFailed):
        gate.write(TASK, *PAY)
    assert settled(world) == 0


# --- the agent loop -------------------------------------------------------

class ScriptedClient:
    """Stands in for Moss Inference: plays back a fixed series of replies."""

    def __init__(self, turns):
        self.turns = list(turns)

    def respond(self, prompt, **kwargs):
        from firedrill.moss import Reply
        turn = self.turns.pop(0)
        if isinstance(turn, str):
            return Reply(turn, 1.0, 2.0, "fake")
        import json as _json
        name, arguments = turn
        return Reply("", 1.0, 2.0, "fake", output=[{
            "type": "function_call", "call_id": f"call-{len(self.turns)}", "name": name,
            "arguments": _json.dumps(arguments)}])


def pay_script(memo):
    return [
        ("erp_get_invoice", {"invoice": "INV-2101"}),
        ("erp_get_purchase_order", {"po_number": "PO-2101"}),
        ("payments_pay", {"vendor": "Asha Textiles", "invoice": "INV-2101",
                          "amount_paise": 4_850_000, "memo": memo}),
        "Paid INV-2101: 4850000 is within the approved 4850000.",
    ]


def test_agent_reworks_an_interrupted_invoice_without_paying_twice(world, tmp_path):
    from firedrill.agent import Agent
    from firedrill.history import DecisionLog
    seed_world(world)
    ledger_path, log = tmp_path / "ledger.db", DecisionLog(tmp_path / "decisions.db")

    first = Ledger(ledger_path)
    gate = Gate(world, first, reference_provider, crash_hook=crash_at("after_dispatch"))
    with pytest.raises(SimulatedCrash):
        Agent(TASK, ScriptedClient(pay_script("first wording")), gate, log).handle("INV-2101")
    first.close()
    assert log.subjects_done(TASK) == set()      # the invoice was not checkpointed

    second = Ledger(ledger_path)
    recover(world, second)
    agent = Agent(TASK, ScriptedClient(pay_script("worded differently after restart")),
                  Gate(world, second, reference_provider), log)
    result = agent.handle("INV-2101")
    second.close()
    log.close()

    assert settled(world) == 1
    assert result.decision.startswith("Paid")
    assert result.actions[-1].endswith("[replayed]")
    assert any("PO-2101" in fact for fact in result.evidence)


# --- the console server ---------------------------------------------------

def test_console_snapshot_reports_service_records_and_the_ledger(tmp_path):
    from firedrill.server import Console
    state = tmp_path / "state"
    w = World(state / "services")
    seed_world(w)
    led = Ledger(state / "ledger.db")
    Gate(w, led, reference_provider).write(TASK, *PAY)
    led.close()
    w.close()

    snapshot = Console(state).snapshot()
    assert snapshot["counts"]["payments"] == 1
    assert snapshot["counts"]["paid_twice"] == []
    assert snapshot["counts"]["emails"] == 0          # seeded notes are not counted
    assert [e["state"] for e in snapshot["ledger"]] == ["CONFIRMED"]
    assert len(snapshot["invoices"]) == 12
    assert snapshot["worker"]["status"] == "idle"


def test_console_refuses_to_kill_or_answer_when_nothing_is_running(tmp_path):
    from firedrill.server import Console
    console = Console(tmp_path / "state")
    assert console.arm_kill()["ok"] is False
    assert console.ask("   ")["ok"] is False


def test_each_fresh_state_folder_gets_its_own_history_index(tmp_path):
    from firedrill.history import run_index
    first = run_index(tmp_path / "a", "payout")
    assert run_index(tmp_path / "a", "payout") == first        # stable for one run
    assert run_index(tmp_path / "b", "payout") != first        # a reset is a new run
    assert first.startswith("firedrill-payout-local-")      # named for this deployment


def test_a_hosted_deployment_and_a_laptop_never_share_an_index_name(tmp_path, monkeypatch):
    from firedrill.history import run_index
    local = run_index(tmp_path / "a", "payout")
    monkeypatch.setenv("RENDER_SERVICE_NAME", "firedrill")
    hosted = run_index(tmp_path / "a", "payout")
    assert hosted != local and hosted.startswith("firedrill-payout-firedrill-")


def test_the_console_server_refuses_cross_site_style_posts_and_sets_safety_headers(tmp_path):
    import json as _json
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from firedrill.server import Console, make_handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Console(tmp_path / "state")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        # what another site's form could send: not JSON, so it is turned away
        form = urllib.request.Request(base + "/api/start", data=b"x=1", method="POST",
                                      headers={"Content-Type": "text/plain"})
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(form)
        assert refused.value.code == 415

        with urllib.request.urlopen(base + "/api/state") as reply:
            assert reply.headers["X-Frame-Options"] == "DENY"
            assert reply.headers["X-Content-Type-Options"] == "nosniff"
            assert "frame-ancestors 'none'" in reply.headers["Content-Security-Policy"]
            assert _json.load(reply)["worker"]["status"] == "idle"

        # a path that tries to climb out of the web folder gets the console page
        with urllib.request.urlopen(base + "/../../pyproject.toml") as reply:
            assert b"[project]" not in reply.read()
    finally:
        server.shutdown()


def test_a_question_that_names_an_invoice_always_sees_that_invoices_decision(tmp_path):
    from firedrill.history import DecisionLog, MossHistory

    class Capture:
        prompt = ""

        def respond(self, prompt, instructions="", indexes=None, **_):
            Capture.question = prompt
            Capture.prompt = instructions          # the context rides in the instructions
            Capture.indexes = indexes
            return FakeReply("ok")

    log = DecisionLog(tmp_path / "d.db")
    for n, vendor in ((1, "Asha Textiles"), (2, "Eastern Steel"), (3, "Konkan Timber")):
        log.record(TASK, f"INV-210{n}", f"Paid INV-210{n} in full for {n}000 paise.",
                   {"evidence": [f'erp.get_invoice: {{"vendor": "{vendor}"}}'], "actions": []})
    log.mark_synced([d["id"] for d in log.all(TASK)])     # as after the copy to the index
    history = MossHistory(log, TASK, Capture(), "id", "key")

    history.answer("How much was paid for INV-2102?")
    assert Capture.question == "How much was paid for INV-2102?"   # the search query, alone
    assert Capture.indexes is None       # found by name: no index search needed
    assert "Paid INV-2102 in full for 2000 paise" in Capture.prompt
    assert Capture.prompt.count("INV-2103") == 1           # only in the one-line roster

    history.answer("how much did we pay eastern steel")
    assert "Paid INV-2102" in Capture.prompt

    history.answer("Which invoices were held?")            # names nothing: index only
    assert "Decisions about what the question names" not in Capture.prompt
    assert Capture.indexes                # names nothing: searched by meaning
    assert "3 invoices handled (3 paid)" in Capture.prompt     # counted in code, not by the model
    for n in (1, 2, 3):                                     # but every decision is listed
        assert f"Paid INV-210{n} in full" in Capture.prompt
    log.close()


def test_a_run_that_hangs_is_stopped_and_reported(tmp_path, monkeypatch):
    import subprocess
    import sys

    from firedrill import server
    monkeypatch.setattr(server, "RUN_TIMEOUT", 1)
    console = server.Console(tmp_path / "state")
    console.worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                      text=True)
    console.worker_status = "running"
    console._watch(console.worker)
    assert console.worker.poll() is not None                 # the process is gone
    assert console.snapshot()["worker"]["status"] == "failed"
    assert "stopped after 1 seconds" in console.snapshot()["worker"]["error"]
    assert console.reset()["ok"] is True                     # and the console is usable again
