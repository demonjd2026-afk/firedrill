"""Decision history: what the agent decided, why, and on what evidence.

Decisions are written to a local log first, because the local log is what a
crashed run resumes from. They are then copied to a Moss index so that an
operator's question can be answered by one grounded Moss Inference call.

Writing to a Moss index takes seconds, so the copy runs in the background and
never blocks the agent. A question asked before the copy finishes still gets
the newest decisions: any not yet in the index are added to the prompt.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from .moss import MossClient, Reply


class DecisionLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                subject TEXT NOT NULL,
                decision TEXT NOT NULL,
                detail TEXT NOT NULL,
                synced INTEGER NOT NULL DEFAULT 0,
                created REAL NOT NULL,
                UNIQUE (task_id, subject)
            )
            """
        )

    def record(self, task_id: str, subject: str, decision: str, detail: dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO decisions (task_id, subject, decision, detail, synced,"
                " created) VALUES (?, ?, ?, ?, 0, ?)",
                (task_id, subject, decision, json.dumps(detail), time.time()),
            )

    def subjects_done(self, task_id: str) -> set[str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT subject FROM decisions WHERE task_id = ?", (task_id,)).fetchall()
        return {r["subject"] for r in rows}

    def all(self, task_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM decisions WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def unsynced(self, task_id: str) -> list[dict]:
        return [d for d in self.all(task_id) if not d["synced"]]

    def mark_synced(self, ids: list[int]) -> None:
        with self._lock:
            self._db.executemany("UPDATE decisions SET synced = 1 WHERE id = ?",
                                 [(i,) for i in ids])

    def close(self) -> None:
        self._db.close()


def as_document(decision: dict) -> str:
    """One decision as the text stored in the Moss index."""
    detail = decision["detail"]
    lines = [f"Decision {decision['id']} about {decision['subject']}: {decision['decision']}"]
    for fact in detail.get("evidence", []):
        lines.append(f"Evidence: {fact}")
    for action in detail.get("actions", []):
        lines.append(f"Action taken: {action}")
    return "\n".join(lines)


def _names(question: str, decision: dict) -> bool:
    """True if the question mentions this decision's invoice or its vendor by name."""
    asked = question.lower()
    if decision["subject"].lower() in asked:
        return True
    vendors = re.findall(r'"vendor": "([^"]+)"', as_document(decision))
    return any(len(v) > 3 and v.lower() in asked for v in vendors)


def index_name(task_id: str) -> str:
    return "firedrill-" + re.sub(r"[^a-z0-9-]+", "-", task_id.lower()).strip("-")


def run_index(state: Path, task_id: str) -> str:
    """The index for the run kept in this state folder.

    A reset starts a new run with the same task name and the same decision numbers.
    Sharing one index would leave the previous run's decisions in it, and answers
    would come from the wrong run. Each fresh state folder therefore gets its own
    index, named by a random ID stored beside the services.
    """
    marker = Path(state) / "run_id"
    if not marker.exists():
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(secrets.token_hex(4))
    return index_name(f"{task_id}-{instance_name()}-{marker.read_text().strip()}")


def instance_name() -> str:
    """Which deployment this is: a hosted service and a laptop can share one Moss
    project, and each must only ever clean up its own indexes."""
    return (os.environ.get("FIREDRILL_INSTANCE") or os.environ.get("RENDER_SERVICE_NAME")
            or "local")


def drop_stale_indexes(state: Path, task_id: str, project_id: str, project_key: str) -> list[str]:
    """Delete this deployment's indexes from runs that no longer exist.

    A host that restarts or sleeps loses its state folder without a reset, and the run's
    index is left behind. A Moss project allows only a few indexes (three, on the free
    plan, as observed), so a handful of restarts would stop every later copy. Called
    once when the console server starts. Returns the names it deleted.
    """
    if not project_id or not project_key:
        return []
    marker = Path(state) / "run_id"
    keep = run_index(state, task_id) if marker.exists() else ""
    prefix = index_name(f"{task_id}-{instance_name()}-")
    try:
        from moss import MossClient as MossContext  # optional dependency

        async def drop() -> list[str]:
            client = MossContext(project_id, project_key)
            stale = [info.name for info in await client.list_indexes()
                     if info.name.startswith(prefix) and info.name != keep]
            for name in stale:
                await client.delete_index(name)
            return stale

        return asyncio.run(drop())
    except Exception:
        return []


def drop_run_index(state: Path, task_id: str, project_id: str, project_key: str) -> bool:
    """Delete the index of the run in this state folder, if it ever made one.

    Called when a run is reset, so a hosted console does not leave one index behind per
    run. Best effort: the index is a copy, and a failure here must not block a reset.
    """
    marker = Path(state) / "run_id"
    if not marker.exists() or not project_id or not project_key:
        return False
    name = run_index(state, task_id)
    try:
        from moss import MossClient as MossContext  # optional dependency

        async def drop() -> bool:
            client = MossContext(project_id, project_key)
            if name not in {info.name for info in await client.list_indexes()}:
                return False
            return bool(await client.delete_index(name))

        return asyncio.run(drop())
    except Exception:
        return False


class MossHistory:
    """Copies the decision log to a Moss index and answers questions from it."""

    def __init__(self, log: DecisionLog, task_id: str, inference: MossClient,
                 project_id: str, project_key: str, index: str | None = None):
        self.log = log
        self.task_id = task_id
        self.inference = inference
        self.index = index or index_name(task_id)
        self._credentials = (project_id, project_key)
        self._thread: threading.Thread | None = None
        self._sync_lock = threading.Lock()
        self.last_sync_seconds: float | None = None
        self.last_error: str | None = None

    # -- copying to the index ----------------------------------------------

    def preload(self) -> None:
        """Import the Moss SDK now. Its first import takes a couple of seconds and
        holds the interpreter; done lazily in the background thread, it stalled
        whichever model call was in flight and inflated that call's measured time."""
        if os.environ.get("FIREDRILL_NO_INDEX") == "1":
            return
        try:
            import moss  # noqa: F401
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"

    def sync(self) -> int:
        """Copy unsynced decisions to the index. Returns how many were copied."""
        if os.environ.get("FIREDRILL_NO_INDEX") == "1":
            # For a host too small for the Moss SDK's embedding model: skip the copy.
            # Questions are then answered from the decision log, which is always passed.
            return 0
        with self._sync_lock:
            pending = self.log.unsynced(self.task_id)
            if not pending:
                return 0
            started = time.perf_counter()
            try:
                asyncio.run(self._push(pending))
            except Exception as exc:  # the index is a copy; never fail the task over it
                self.last_error = f"{type(exc).__name__}: {exc}"
                return 0
            self.log.mark_synced([d["id"] for d in pending])
            self.last_sync_seconds = time.perf_counter() - started
            self.last_error = None
            return len(pending)

    async def _push(self, decisions: list[dict]) -> None:
        from moss import DocumentInfo, MossClient as MossContext  # optional dependency

        client = MossContext(*self._credentials)
        docs = [DocumentInfo(id=f"decision-{d['id']}", text=as_document(d)) for d in decisions]
        existing = {info.name for info in await client.list_indexes()}
        if self.index in existing:
            await client.add_docs(self.index, docs)
        else:
            await client.create_index(self.index, docs, "moss-minilm")

    def sync_in_background(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self.sync, daemon=True)
        self._thread.start()

    def wait(self, timeout: float = 60.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    # -- answering -----------------------------------------------------------

    def answer(self, question: str) -> Reply:
        """Answer from the Moss index, plus any decisions not yet copied to it."""
        fresh = self.log.unsynced(self.task_id)
        everything = self.log.all(self.task_id)
        any_synced = len(fresh) < len(everything)
        # The question alone is what Moss searches the index with: a longer input made
        # the search, and so the first token, several times slower. Everything else the
        # answer may need rides in the instructions.
        context = ""
        # The index finds decisions by meaning, and one invoice's decision reads much
        # like another's. A question that names an invoice or a vendor is also matched
        # by that name against the decision log, so the right record is always in view.
        named = [d for d in everything if d not in fresh and _names(question, d)][:4]
        if named:
            context += "\n\nDecisions about what the question names:\n" + "\n\n".join(
                as_document(d) for d in named)
        # The index returns only its closest few documents, which is not enough for
        # "which" and "how many" questions. One line per decision covers those.
        if everything:
            # Counted here, not by the model: asked to count twelve lines, it has
            # answered "twelve paid" when eleven were paid and one was held.
            kinds = Counter(d["decision"].split(" ", 1)[0] for d in everything)
            tally = ", ".join(f"{n} {word.lower()}" for word, n in kinds.most_common())
            context += (f"\n\nTotals for this run, already counted: {len(everything)} "
                        f"invoices handled ({tally}). Use these numbers; do not recount.")
            context += "\n\nEvery decision in this run, one line each:\n" + "\n".join(
                d["decision"].split(". ")[0][:140] for d in everything[:60])
        if fresh:
            context += "\n\nMost recent decisions, not yet in the index:\n" + "\n\n".join(
                as_document(d) for d in fresh)
        return self.inference.respond(
            question,
            instructions=("You are the operator console of a payables agent. Answer the "
                          "question in one or two sentences using only the decision history "
                          "provided. If the history does not cover it, say so." + context),
            # When the question names an invoice or a vendor, its decision is already
            # in the context by exact match, so the index search (and its extra delay
            # before the first token) is skipped. Questions that name nothing still
            # search the index by meaning.
            indexes=[self.index] if any_synced and not named else None,
            max_output_tokens=120,
        )
