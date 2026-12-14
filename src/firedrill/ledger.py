"""Write-ahead ledger: every write is recorded durably before it is sent."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

PENDING = "PENDING"        # recorded, may or may not have reached the service
CONFIRMED = "CONFIRMED"    # the effect is known to have landed
ESCALATED = "ESCALATED"    # recovery could not decide; a human must


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS entries (
                effect_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                tool TEXT NOT NULL,
                args TEXT NOT NULL,
                contract TEXT NOT NULL,
                drill TEXT NOT NULL,
                state TEXT NOT NULL,
                result TEXT,
                resolution TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL,
                updated REAL NOT NULL
            )
            """
        )

    def record_intent(self, effect_id: str, task_id: str, tool: str, args: dict[str, Any],
                      contract: dict, drill: dict) -> None:
        now = time.time()
        self._db.execute(
            "INSERT INTO entries (effect_id, task_id, tool, args, contract, drill, state,"
            " created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (effect_id, task_id, tool, json.dumps(args), json.dumps(contract),
             json.dumps(drill), PENDING, now, now),
        )

    def confirm(self, effect_id: str, result: dict, resolution: str = "acknowledged") -> None:
        self._db.execute(
            "UPDATE entries SET state = ?, result = ?, resolution = ?, updated = ?"
            " WHERE effect_id = ?",
            (CONFIRMED, json.dumps(result), resolution, time.time(), effect_id),
        )

    def escalate(self, effect_id: str, reason: str) -> None:
        self._db.execute(
            "UPDATE entries SET state = ?, resolution = ?, updated = ? WHERE effect_id = ?",
            (ESCALATED, reason, time.time(), effect_id),
        )

    def get(self, effect_id: str) -> dict | None:
        row = self._db.execute(
            "SELECT * FROM entries WHERE effect_id = ?", (effect_id,)
        ).fetchone()
        return _decode(row) if row else None

    def pending(self) -> list[dict]:
        rows = self._db.execute(
            "SELECT * FROM entries WHERE state = ? ORDER BY created", (PENDING,)
        ).fetchall()
        return [_decode(r) for r in rows]

    def all(self) -> list[dict]:
        rows = self._db.execute("SELECT * FROM entries ORDER BY created").fetchall()
        return [_decode(r) for r in rows]

    def close(self) -> None:
        self._db.close()


def _decode(row: sqlite3.Row) -> dict:
    entry = dict(row)
    for column in ("args", "contract", "drill", "result"):
        if entry[column] is not None:
            entry[column] = json.loads(entry[column])
    return entry
