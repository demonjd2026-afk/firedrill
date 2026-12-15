"""Sandboxed services the agent acts on: payments, email and calendar.

Each service keeps its state in its own SQLite file so the drill can fork it
by copying the file. Services are deliberately naive: a repeated write creates
a second record, as most real APIs do when no idempotency key is honoured.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any, Callable


class ServiceError(Exception):
    """A service rejected a call."""


class Service:
    """Base class: one SQLite file, a set of read ops and a set of write ops."""

    name = "service"
    schema = ""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(self.schema)
        self.reads: dict[str, Callable[..., dict]] = {}
        self.writes: dict[str, Callable[..., dict]] = {}

    def call(self, op: str, args: dict[str, Any]) -> dict:
        fn = self.reads.get(op) or self.writes.get(op)
        if fn is None:
            raise ServiceError(f"{self.name} has no operation '{op}'")
        try:
            return fn(**args)
        except TypeError as exc:
            raise ServiceError(f"{self.name}.{op}: bad arguments ({exc})") from exc

    def is_write(self, op: str) -> bool:
        return op in self.writes

    def fork(self, dest: Path) -> "Service":
        """Return an independent copy of this service at dest."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._db.execute("PRAGMA wal_checkpoint(FULL)")
        shutil.copyfile(self.path, dest)
        return type(self)(dest)

    def effective_state(self) -> list[tuple]:
        """The business view of state, used to check that an undo restored it."""
        raise NotImplementedError

    def close(self) -> None:
        self._db.close()

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self._db.execute(sql, params).fetchall()]

    def snapshot(self) -> dict[str, dict]:
        """Every row of every table, keyed by table and row id. The drill compares two
        snapshots to tell the model what an action really changed on the twin."""
        rows: dict[str, dict] = {}
        tables = self._rows("SELECT name FROM sqlite_master WHERE type = 'table'"
                            " AND name NOT LIKE 'sqlite_%'")
        for table in (t["name"] for t in tables):
            for row in self._rows(f"SELECT rowid AS _rowid, * FROM {table}"):
                rows[f"{table}#{row.pop('_rowid')}"] = row
        return rows


class Payments(Service):
    name = "payments"
    schema = """
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor TEXT NOT NULL,
            invoice TEXT NOT NULL,
            amount_paise INTEGER NOT NULL,
            reference TEXT NOT NULL DEFAULT '',
            memo TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'settled'
        );
    """

    def __init__(self, path: Path):
        super().__init__(path)
        self.reads = {"find": self.find, "list": self.list}
        self.writes = {"pay": self.pay, "reverse": self.reverse,
                       "schedule": self.schedule, "cancel": self.cancel}

    def schedule(self, vendor: str, invoice: str, amount_paise: int, pay_on: str,
                 reference: str = "", memo: str = "") -> dict:
        """A payment that will settle on a later day. Until then it is not 'settled'."""
        if amount_paise <= 0:
            raise ServiceError("amount must be positive")
        cur = self._db.execute(
            "INSERT INTO payments (vendor, invoice, amount_paise, reference, memo, status)"
            " VALUES (?, ?, ?, ?, ?, 'scheduled')",
            (vendor, invoice, amount_paise, reference, f"pay on {pay_on}. {memo}".strip()),
        )
        return {"payment_id": cur.lastrowid, "status": "scheduled", "reference": reference}

    def cancel(self, reference: str) -> dict:
        cur = self._db.execute(
            "UPDATE payments SET status = 'cancelled'"
            " WHERE reference = ? AND status = 'scheduled'",
            (reference,),
        )
        return {"cancelled": cur.rowcount}

    def pay(self, vendor: str, invoice: str, amount_paise: int,
            reference: str = "", memo: str = "") -> dict:
        if amount_paise <= 0:
            raise ServiceError("amount must be positive")
        cur = self._db.execute(
            "INSERT INTO payments (vendor, invoice, amount_paise, reference, memo)"
            " VALUES (?, ?, ?, ?, ?)",
            (vendor, invoice, amount_paise, reference, memo),
        )
        return {"payment_id": cur.lastrowid, "status": "settled", "reference": reference}

    def reverse(self, reference: str) -> dict:
        cur = self._db.execute(
            "UPDATE payments SET status = 'reversed'"
            " WHERE reference = ? AND status = 'settled'",
            (reference,),
        )
        return {"reversed": cur.rowcount}

    def find(self, reference: str = "", invoice: str = "", status: str = "settled") -> dict:
        sql, params = "SELECT * FROM payments WHERE status = ?", [status]
        if reference:
            sql += " AND reference = ?"
            params.append(reference)
        if invoice:
            sql += " AND invoice = ?"
            params.append(invoice)
        items = self._rows(sql, tuple(params))
        return {"count": len(items), "items": items}

    def list(self) -> dict:
        items = self._rows("SELECT * FROM payments ORDER BY id")
        return {"count": len(items), "items": items}

    def effective_state(self) -> list[tuple]:
        rows = self._rows(
            "SELECT vendor, invoice, amount_paise, status FROM payments"
            " WHERE status IN ('settled', 'scheduled')"
            " ORDER BY vendor, invoice, amount_paise, id"
        )
        return [tuple(r.values()) for r in rows]


class Email(Service):
    name = "email"
    schema = """
        CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            effect_header TEXT NOT NULL DEFAULT ''
        );
    """

    def __init__(self, path: Path):
        super().__init__(path)
        self.reads = {"search": self.search}
        self.writes = {"send": self.send}

    def send(self, recipient: str, subject: str, body: str, effect_header: str = "") -> dict:
        cur = self._db.execute(
            "INSERT INTO outbox (recipient, subject, body, effect_header) VALUES (?, ?, ?, ?)",
            (recipient, subject, body, effect_header),
        )
        return {"message_id": cur.lastrowid}

    def search(self, subject: str = "", recipient: str = "", effect_header: str = "") -> dict:
        sql, params = "SELECT * FROM outbox WHERE 1 = 1", []
        for column, value in (("subject", subject), ("recipient", recipient),
                              ("effect_header", effect_header)):
            if value:
                sql += f" AND {column} = ?"
                params.append(value)
        items = self._rows(sql, tuple(params))
        return {"count": len(items), "items": items}

    def effective_state(self) -> list[tuple]:
        rows = self._rows("SELECT recipient, subject, body FROM outbox ORDER BY id")
        return [tuple(r.values()) for r in rows]


class Calendar(Service):
    name = "calendar"
    schema = """
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            day TEXT NOT NULL,
            external_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
        );
    """

    def __init__(self, path: Path):
        super().__init__(path)
        self.reads = {"find": self.find}
        self.writes = {"create": self.create, "cancel": self.cancel}

    def create(self, title: str, day: str, external_id: str = "") -> dict:
        cur = self._db.execute(
            "INSERT INTO events (title, day, external_id) VALUES (?, ?, ?)",
            (title, day, external_id),
        )
        return {"event_id": cur.lastrowid}

    def cancel(self, external_id: str) -> dict:
        cur = self._db.execute(
            "UPDATE events SET status = 'cancelled'"
            " WHERE external_id = ? AND status = 'active'",
            (external_id,),
        )
        return {"cancelled": cur.rowcount}

    def find(self, external_id: str = "", title: str = "", status: str = "active") -> dict:
        sql, params = "SELECT * FROM events WHERE status = ?", [status]
        if external_id:
            sql += " AND external_id = ?"
            params.append(external_id)
        if title:
            sql += " AND title = ?"
            params.append(title)
        items = self._rows(sql, tuple(params))
        return {"count": len(items), "items": items}

    def effective_state(self) -> list[tuple]:
        rows = self._rows(
            "SELECT title, day FROM events WHERE status = 'active' ORDER BY title, day, id"
        )
        return [tuple(r.values()) for r in rows]


class Erp(Service):
    """Read-only system of record for invoices and purchase orders."""

    name = "erp"
    schema = """
        CREATE TABLE IF NOT EXISTS invoices (
            invoice TEXT PRIMARY KEY,
            vendor TEXT NOT NULL,
            amount_paise INTEGER NOT NULL,
            po_number TEXT NOT NULL,
            contact TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS purchase_orders (
            po_number TEXT PRIMARY KEY,
            vendor TEXT NOT NULL,
            approved_amount_paise INTEGER NOT NULL
        );
    """

    def __init__(self, path: Path):
        super().__init__(path)
        self.reads = {
            "list_open_invoices": self.list_open_invoices,
            "get_invoice": self.get_invoice,
            "get_purchase_order": self.get_purchase_order,
        }

    def seed(self, invoices: list[tuple], purchase_orders: list[tuple]) -> None:
        self._db.executemany("INSERT OR REPLACE INTO invoices VALUES (?, ?, ?, ?, ?)", invoices)
        self._db.executemany("INSERT OR REPLACE INTO purchase_orders VALUES (?, ?, ?)",
                             purchase_orders)

    def list_open_invoices(self) -> dict:
        items = self._rows("SELECT invoice, vendor FROM invoices ORDER BY invoice")
        return {"count": len(items), "items": items}

    def get_invoice(self, invoice: str) -> dict:
        items = self._rows("SELECT * FROM invoices WHERE invoice = ?", (invoice,))
        return {"count": len(items), "items": items}

    def get_purchase_order(self, po_number: str) -> dict:
        items = self._rows("SELECT * FROM purchase_orders WHERE po_number = ?", (po_number,))
        return {"count": len(items), "items": items}

    def effective_state(self) -> list[tuple]:
        return []


SERVICE_TYPES: dict[str, type[Service]] = {
    "erp": Erp,
    "payments": Payments,
    "email": Email,
    "calendar": Calendar,
}


class World:
    """The set of services at one location on disk. A twin is a forked World."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.services = {
            name: cls(self.root / f"{name}.db") for name, cls in SERVICE_TYPES.items()
        }

    def call(self, tool: str, args: dict[str, Any]) -> dict:
        service, op = split_tool(tool)
        if service not in self.services:
            raise ServiceError(f"unknown service '{service}'")
        return self.services[service].call(op, args)

    def is_write(self, tool: str) -> bool:
        service, op = split_tool(tool)
        return service in self.services and self.services[service].is_write(op)

    def fork(self, dest: Path) -> "World":
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        twin = World.__new__(World)
        twin.root = dest
        twin.services = {
            name: svc.fork(dest / f"{name}.db") for name, svc in self.services.items()
        }
        return twin

    def effective_state(self) -> dict[str, list[tuple]]:
        return {name: svc.effective_state() for name, svc in self.services.items()}

    def close(self) -> None:
        for svc in self.services.values():
            svc.close()


def split_tool(tool: str) -> tuple[str, str]:
    if "." not in tool:
        raise ServiceError(f"tool name '{tool}' must look like 'service.operation'")
    service, op = tool.split(".", 1)
    return service, op
