"""Operator console server.

Serves the built React console and a small JSON API. The agent runs as a
separate operating-system process, so that killing it is a real kill and the
console keeps running to show what was left behind.

    python -m firedrill.server            # http://localhost:8787
    PORT=10000 python -m firedrill.server # as a hosted service

Uses only the standard library. The Moss key stays on the server.
"""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .harness import run_trial
from .history import (DecisionLog, MossHistory, drop_run_index, drop_stale_indexes,
                      run_index)
from .moss import MossClient, MossError, load_env
from .payout import INVOICES, seed_world, RED_TEAM_INVOICES
from .services import World

TASK = "payout-2026-12"
WEB_ROOT = Path(__file__).parent / "web"
MAX_RUNS = int(os.environ.get("FIREDRILL_MAX_RUNS", "40"))
RUN_TIMEOUT = int(os.environ.get("FIREDRILL_RUN_TIMEOUT", "300"))  # seconds per agent process
ASK_MIN_INTERVAL = 1.5
ASK_MAX_CHARS = 240


class Console:
    """State shared by all requests."""

    def __init__(self, state: Path):
        self.state = state
        self.events_path = state / "events.jsonl"
        self.kill_flag = state / "kill-request"
        self.lock = threading.Lock()
        self.worker: subprocess.Popen | None = None
        self.worker_status = "idle"      # idle | running | killed | finished | failed
        self.worker_error = ""
        self.runs_started = 0
        self.asks: list[dict] = []
        self.last_ask = 0.0
        self.baseline: dict | None = None
        self._client: MossClient | None = None
        self._ask_lock = threading.Lock()
        if not (state / "services").exists():
            self._seed()
        else:  # the server restarted over an earlier run: say how that run ended
            for event in reversed(_read_events(self.events_path)):
                if event["kind"] in ("killed", "run_finished"):
                    self.worker_status = "killed" if event["kind"] == "killed" else "finished"
                    break
        threading.Thread(target=self._compute_baseline, daemon=True).start()

    # -- state on disk -------------------------------------------------------

    def _seed(self, redteam: bool = False) -> None:
        self._drop_old_index()
        shutil.rmtree(self.state, ignore_errors=True)
        world = World(self.state / "services")
        seed_world(world, RED_TEAM_INVOICES if redteam else None)
        world.close()
        if redteam:
            (self.state / "redteam").write_text("red team\n")

    def _drop_old_index(self) -> None:
        """Remove the finished run's index in the background, so runs do not pile up
        indexes in the Moss project. The run ID is read before the state is wiped."""
        marker = self.state / "run_id"
        if not marker.exists():
            return
        scratch = Path(tempfile.mkdtemp(prefix="firedrill-old-run-"))
        shutil.copy(marker, scratch / "run_id")

        def drop() -> None:
            drop_run_index(scratch, TASK, os.environ.get("MOSS_PROJECT_ID", ""),
                           os.environ.get("MOSS_PROJECT_KEY", ""))
            shutil.rmtree(scratch, ignore_errors=True)

        threading.Thread(target=drop, daemon=True).start()

    @property
    def redteam(self) -> bool:
        return (self.state / "redteam").exists()

    def _compute_baseline(self) -> None:
        """The same kill against plain retry, simulated without a model."""
        outcome = run_trial("naive", 4, "after_dispatch", reworded=False)
        self.baseline = {"duplicates": outcome.duplicates, "missing": outcome.missing}

    # -- the agent process ---------------------------------------------------

    def start(self) -> dict:
        with self.lock:
            if self.worker is not None and self.worker.poll() is None:
                return {"ok": False, "error": "The agent is already running."}
            if self.runs_started >= MAX_RUNS:
                return {"ok": False, "error": "Run limit for this server reached."}
            if not os.environ.get("MOSS_PROJECT_ID") or not os.environ.get("MOSS_PROJECT_KEY"):
                return {"ok": False, "error": "MOSS_PROJECT_ID and MOSS_PROJECT_KEY are not set."}
            self.kill_flag.unlink(missing_ok=True)
            env = dict(os.environ)
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            self.worker = subprocess.Popen(
                [sys.executable, "-m", "firedrill", "--state", str(self.state), "--task", TASK,
                 "run", "--events", str(self.events_path), "--kill-flag", str(self.kill_flag)],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            self.worker_status, self.worker_error = "running", ""
            self.runs_started += 1
            threading.Thread(target=self._watch, args=(self.worker,), daemon=True).start()
            return {"ok": True}

    def _watch(self, worker: subprocess.Popen) -> None:
        timed_out = False
        try:
            _, stderr = worker.communicate(timeout=RUN_TIMEOUT)
        except subprocess.TimeoutExpired:
            # A run that hangs (a stalled upstream call, say) would leave the console
            # stuck on "running" with no way to reset it. Stop it and say so.
            timed_out = True
            worker.kill()
            _, stderr = worker.communicate()
        code = worker.returncode
        _log("run ended", code=code, timed_out=timed_out)
        with self.lock:
            if timed_out:
                self.worker_status = "failed"
                self.worker_error = f"the run was stopped after {RUN_TIMEOUT} seconds"
            elif code == 0:
                self.worker_status = "finished"
            elif code in (137, -9):
                self.worker_status = "killed"
            else:
                self.worker_status = "failed"
                lines = (stderr or "").strip().splitlines()
                self.worker_error = lines[-1][:300] if lines else f"exit code {code}"
        if code == 0 and not timed_out:
            self._warm_index()

    def arm_kill(self) -> dict:
        with self.lock:
            if self.worker is None or self.worker.poll() is not None:
                return {"ok": False, "error": "The agent is not running."}
            self.kill_flag.write_text("kill after the next payment is sent")
            return {"ok": True}

    def reset(self, redteam: bool = False) -> dict:
        with self.lock:
            if self.worker is not None and self.worker.poll() is None:
                return {"ok": False, "error": "Stop the agent before resetting."}
            self._seed(redteam)
            self.worker_status, self.worker_error, self.asks = "idle", "", []
            return {"ok": True}

    def restart(self, redteam: bool = False) -> dict:
        result = self.reset(redteam)
        return self.start() if result.get("ok") else result

    # -- questions -----------------------------------------------------------

    def _history(self) -> tuple[MossHistory, DecisionLog]:
        if self._client is None:
            self._client = MossClient()
        log = DecisionLog(self.state / "decisions.db")
        return MossHistory(log, TASK, self._client, self._client.project_id,
                           self._client.project_key,
                           index=run_index(self.state, TASK)), log

    def _warm_index(self) -> None:
        """A newly written index answers slowly once. Take that hit here."""
        with self._ask_lock:
            try:
                history, log = self._history()
                history.answer("Which invoices were handled?")
                log.close()
            except (MossError, OSError, sqlite3.Error):
                pass

    def ask(self, question: str) -> dict:
        question = " ".join(question.split())[:ASK_MAX_CHARS]
        if not question:
            return {"ok": False, "error": "Type a question first."}
        now = time.time()
        if now - self.last_ask < ASK_MIN_INTERVAL:
            return {"ok": False, "error": "One question at a time."}
        self.last_ask = now
        with self._ask_lock:
            try:
                history, log = self._history()
                if not log.all(TASK):
                    log.close()
                    return {"ok": False, "error": "No decisions yet. Start the agent first."}
                reply = history.answer(question)
                log.close()
            except MossError as exc:
                return {"ok": False, "error": f"Moss Inference: {exc}"}
        entry = {"question": question, "answer": reply.text.strip(),
                 "ttft_ms": reply.ttft_ms, "total_ms": reply.total_ms, "t": now}
        self.asks.append(entry)
        return {"ok": True, **entry}

    # -- snapshot ------------------------------------------------------------

    def snapshot(self) -> dict:
        events = _read_events(self.events_path)
        ttfts = [e["ttft_ms"] for e in events
                 if e["kind"] == "model_call" and e.get("ttft_ms") is not None]
        latency = None
        if ttfts:
            ordered = sorted(ttfts)
            latency = {"count": len(ttfts), "p50": statistics.median(ttfts),
                       "p90": ordered[int(0.9 * (len(ordered) - 1))], "max": ordered[-1],
                       "under_200": sum(1 for v in ttfts if v < 200)}
        with self.lock:
            status, error = self.worker_status, self.worker_error
        return {
            "task": TASK,
            "worker": {"status": status, "error": error,
                       "kill_armed": self.kill_flag.exists()},
            "redteam": self.redteam,
            "runs_left": max(MAX_RUNS - self.runs_started, 0),
            "invoices": [{"invoice": inv, "vendor": vendor, "amount_paise": amount}
                         for vendor, inv, amount, _contact, _decision
                         in (RED_TEAM_INVOICES if self.redteam else INVOICES)],
            "events": events,
            "ledger": _ledger(self.state / "ledger.db"),
            "counts": _counts(self.state / "services"),
            "latency": latency,
            "asks": self.asks[-6:],
            "baseline": self.baseline,
        }


def _log(what: str, **fields) -> None:
    """One line per operator action, to standard output, for the host's log viewer.
    No question text and no keys: only what happened and when."""
    print(json.dumps({"t": round(time.time(), 3), "event": what, **fields}), flush=True)


def _read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    events = []
    for line in path.read_text().splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line cut short by a kill
    return events


def _query(path: Path, sql: str) -> list[sqlite3.Row]:
    if not path.exists():
        return []
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return []


def _ledger(path: Path) -> list[dict]:
    rows = _query(path, "SELECT effect_id, tool, args, drill, state, resolution, created"
                        " FROM entries ORDER BY created")
    out = []
    for row in rows:
        args, drill = json.loads(row["args"]), json.loads(row["drill"])
        out.append({"effect_id": row["effect_id"], "tool": row["tool"], "state": row["state"],
                    "resolution": row["resolution"], "reversible": drill.get("reversible"),
                    "drill_ms": drill.get("millis"),
                    "subject": args.get("invoice") or args.get("recipient") or args.get("title")})
    return out


def _counts(services: Path) -> dict:
    payments = _query(services / "payments.db",
                      "SELECT invoice, COUNT(*) AS n FROM payments WHERE status = 'settled'"
                      " GROUP BY invoice")
    emails = _query(services / "email.db",
                    "SELECT COUNT(*) AS n FROM outbox WHERE effect_header != ''")
    events = _query(services / "calendar.db",
                    "SELECT COUNT(*) AS n FROM events WHERE status = 'active'")
    return {
        "payments": sum(r["n"] for r in payments),
        "paid_twice": sorted(r["invoice"] for r in payments if r["n"] > 1),
        "emails": emails[0]["n"] if emails else 0,
        "calendar_events": events[0]["n"] if events else 0,
    }


def make_handler(console: Console):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Firedrill"

        def log_message(self, *_args) -> None:
            pass

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                return self._json(console.snapshot())
            if path == "/healthz":
                return self._json({"ok": True})
            target = (WEB_ROOT / path.lstrip("/")).resolve()
            if path == "/" or not target.is_file() or WEB_ROOT.resolve() not in target.parents:
                target = WEB_ROOT / "index.html"
            if not target.is_file():
                return self._json({"error": "The console has not been built. Run "
                                            "'npm install && npm run build' in console/."}, 503)
            body = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type",
                             mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            if "/assets/" in path:
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.end_headers()
            self.wfile.write(body)

        def end_headers(self) -> None:
            # Sent with every response: no framing, no sniffing, nothing loaded from
            # anywhere but this server.
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            super().end_headers()

        def do_POST(self) -> None:
            # Another site's page can send a form or plain-text POST to this server
            # without asking. It cannot send JSON without a preflight this server never
            # grants. Requiring JSON keeps strangers' pages from starting paid runs.
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._json({"ok": False, "error": "Send JSON."}, 415)
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                data = {}
            actions = {
                "/api/start": console.start,
                "/api/kill": console.arm_kill,
                "/api/reset": console.reset,
                "/api/restart": lambda: console.restart(bool(data.get("redteam"))),
                "/api/ask": lambda: console.ask(str(data.get("question", ""))),
            }
            action = actions.get(self.path.split("?", 1)[0])
            if action is None:
                return self._json({"ok": False, "error": "Unknown action."}, 404)
            result = action()
            _log("action", path=self.path.split("?", 1)[0], ok=bool(result.get("ok")),
                 error=result.get("error", ""))
            self._json(result, 200 if result.get("ok") else 409)

    return Handler


def main() -> None:
    load_env(Path.cwd() / ".env")
    state = Path(os.environ.get("FIREDRILL_STATE", "state"))
    port = int(os.environ.get("PORT", "8787"))
    console = Console(state)
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(console))
    print(f"Firedrill console on http://localhost:{port}", flush=True)

    def tidy() -> None:
        if os.environ.get("FIREDRILL_NO_INDEX") != "1":
            gone = drop_stale_indexes(state, TASK, os.environ.get("MOSS_PROJECT_ID", ""),
                                      os.environ.get("MOSS_PROJECT_KEY", ""))
            _log("stale indexes removed", count=len(gone))

    threading.Thread(target=tidy, daemon=True).start()

    def stop(*_signal) -> None:
        # A host stops the service with SIGTERM on every deploy. Take the agent
        # process down with the server so none is left running without a console.
        worker = console.worker
        if worker is not None and worker.poll() is None:
            worker.kill()
        _log("server stopping")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop()


if __name__ == "__main__":
    main()
