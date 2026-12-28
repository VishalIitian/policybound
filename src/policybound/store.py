"""The shop's database: SQLite holding products, customers, orders, shipments, returns, refunds, escalations, the
approval queue (refunds waiting for a person) and the audit log.

Money is whole rupees (integers), so there is no floating-point rounding anywhere. The database carries its own
"today" (in the meta table) so date rules give the same answer on every run; without it, the real date is used.

The audit log is append-only: SQLite triggers refuse UPDATE and DELETE on it.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, price INTEGER NOT NULL,
    final_sale INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, phone TEXT NOT NULL,
    address TEXT NOT NULL, city TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id), placed_on TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('placed', 'shipped', 'delivered', 'cancelled')),
    payment_method TEXT NOT NULL, shipping_fee INTEGER NOT NULL DEFAULT 0, notes TEXT);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), sku TEXT NOT NULL REFERENCES products(sku),
    quantity INTEGER NOT NULL, unit_price INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS shipments (
    order_id TEXT PRIMARY KEY REFERENCES orders(id), carrier TEXT NOT NULL, tracking_number TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('label_created', 'in_transit', 'out_for_delivery', 'delivered', 'lost')),
    shipped_on TEXT, expected_on TEXT, delivered_on TEXT, last_event TEXT);
CREATE TABLE IF NOT EXISTS returns (
    id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
    item_id INTEGER NOT NULL REFERENCES order_items(id),
    reason TEXT NOT NULL, condition TEXT NOT NULL, status TEXT NOT NULL, created_on TEXT NOT NULL,
    ship_back_by TEXT NOT NULL, conversation_id TEXT);
CREATE TABLE IF NOT EXISTS refunds (
    id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), item_ids TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0), includes_shipping INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('issued', 'pending_approval', 'rejected')),
    created_on TEXT NOT NULL, conversation_id TEXT, decided_by TEXT, decided_at TEXT, decision_note TEXT);
CREATE TABLE IF NOT EXISTS escalations (
    id TEXT PRIMARY KEY, conversation_id TEXT, customer_id TEXT, category TEXT NOT NULL, summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, mode TEXT NOT NULL, started_at TEXT NOT NULL, customer_id TEXT, transcript TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, conversation_id TEXT, actor TEXT NOT NULL, action TEXT NOT NULL,
    args TEXT NOT NULL, outcome TEXT NOT NULL CHECK (outcome IN ('ok', 'refused', 'error')), rule TEXT,
    detail TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TABLE IF NOT EXISTS sessions (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations(id), data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS order_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS refunds_order ON refunds(order_id);
CREATE INDEX IF NOT EXISTS returns_order ON returns(order_id);
"""

DEFAULT_DB = Path("data/store.db")


def _d(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


class Store:
    """One SQLite connection shared by threads, with a lock: writes that check-then-insert (the refund limit) run in
    one transaction, so two refunds at the same moment can't both slip under the limit."""

    def __init__(self, path: str | Path = DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self.lock = threading.RLock()
        self._depth = 0

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------ basics

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A write transaction (nested calls join the outer one)."""
        with self.lock:
            outer = self._depth == 0
            if outer:
                self.conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self.conn
            except BaseException:
                self._depth -= 1
                if outer:
                    self.conn.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self.conn.execute("COMMIT")

    def query(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def today(self) -> date:
        row = self.one("SELECT value FROM meta WHERE key = 'today'")
        return date.fromisoformat(row["value"]) if row else date.today()

    def next_id(self, table: str, prefix: str) -> str:
        assert table in ("returns", "refunds", "escalations")
        row = self.one(f"SELECT COUNT(*) AS n FROM {table}")
        return f"{prefix}-{row['n'] + 1:04d}"

    # ------------------------------------------------------------ reads

    def customer(self, customer_id: str) -> dict | None:
        return self.one("SELECT * FROM customers WHERE id = ?", (customer_id,))

    def business(self) -> str:
        """The business this database was seeded for (stores from before there were businesses are Kitebird's)."""
        row = self.one("SELECT value FROM meta WHERE key = 'business'")
        return row["value"] if row else "kitebird"

    def customer_by_email(self, email: str) -> dict | None:
        return self.one("SELECT * FROM customers WHERE lower(email) = lower(?)", (email.strip(),))

    def customer_by_phone(self, phone: str) -> dict | None:
        """Match on the last 10 digits, so '+91 55012 34567', '5501234567' and '055012-34567' all find the same
        customer."""
        digits = "".join(ch for ch in phone if ch.isdigit())[-10:]
        if len(digits) < 10:
            return None
        for row in self.query("SELECT * FROM customers"):
            if "".join(ch for ch in row["phone"] if ch.isdigit())[-10:] == digits:
                return row
        return None

    def order(self, order_id: str) -> dict | None:
        """The order with its items, shipment, returns and refunds, or None."""
        order = self.one("SELECT * FROM orders WHERE id = ?", (order_id.strip().upper(),))
        if order is None:
            return None
        order["items"] = self.query(
            "SELECT i.id AS item_id, i.sku, p.name, p.category, p.final_sale, i.quantity, i.unit_price "
            "FROM order_items i JOIN products p ON p.sku = i.sku WHERE i.order_id = ? ORDER BY i.id", (order["id"],))
        order["shipment"] = self.one("SELECT * FROM shipments WHERE order_id = ?", (order["id"],))
        order["returns"] = self.query("SELECT * FROM returns WHERE order_id = ? ORDER BY id", (order["id"],))
        order["refunds"] = self.query("SELECT * FROM refunds WHERE order_id = ? ORDER BY id", (order["id"],))
        for r in order["refunds"]:
            r["item_ids"] = json.loads(r["item_ids"])
        order["items_total"] = sum(i["unit_price"] * i["quantity"] for i in order["items"])
        order["total"] = order["items_total"] + order["shipping_fee"]
        return order

    def orders_for(self, customer_id: str) -> list[dict]:
        ids = [r["id"] for r in self.query("SELECT id FROM orders WHERE customer_id = ? ORDER BY placed_on DESC",
                                           (customer_id,))]
        return [o for o in (self.order(i) for i in ids) if o]

    def delivered_on(self, order: dict) -> date | None:
        s = order.get("shipment")
        return _d(s["delivered_on"]) if s and s["status"] == "delivered" else None

    def pending_approvals(self) -> list[dict]:
        rows = self.query(
            "SELECT r.*, o.customer_id, c.name AS customer_name FROM refunds r JOIN orders o ON o.id = r.order_id "
            "JOIN customers c ON c.id = o.customer_id WHERE r.status = 'pending_approval' ORDER BY r.id")
        for r in rows:
            r["item_ids"] = json.loads(r["item_ids"])
        return rows

    def escalations(self, status: str | None = None) -> list[dict]:
        if status:
            return self.query("SELECT * FROM escalations WHERE status = ? ORDER BY id DESC", (status,))
        return self.query("SELECT * FROM escalations ORDER BY id DESC")

    def audit_rows(self, limit: int = 200, conversation_id: str | None = None) -> list[dict]:
        if conversation_id:
            return self.query("SELECT * FROM audit_log WHERE conversation_id = ? ORDER BY id", (conversation_id,))
        return self.query("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))

    def conversation(self, conversation_id: str) -> dict | None:
        row = self.one("SELECT * FROM conversations WHERE id = ?", (conversation_id,))
        if row:
            row["transcript"] = json.loads(row["transcript"])
        return row

    # ------------------------------------------------------------ writes

    def audit(self, *, actor: str, action: str, args: dict, outcome: str, detail: str, rule: str | None = None,
              conversation_id: str | None = None) -> None:
        """Callers mask personal data first (guardrails.mask); this only stores."""
        with self.tx() as c:
            c.execute("INSERT INTO audit_log (at, conversation_id, actor, action, args, outcome, rule, detail) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (datetime.now().isoformat(timespec="seconds"), conversation_id, actor, action,
                       json.dumps(args, ensure_ascii=False), outcome, rule, detail))

    def save_conversation(self, conversation_id: str, mode: str, customer_id: str | None, transcript: list) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO conversations (id, mode, started_at, customer_id, transcript) VALUES (?, ?, ?, ?, ?)"
                      " ON CONFLICT(id) DO UPDATE SET customer_id = excluded.customer_id, "
                      "transcript = excluded.transcript",
                      (conversation_id, mode, datetime.now().isoformat(timespec="seconds"), customer_id,
                       json.dumps(transcript, ensure_ascii=False)))

    def save_session(self, session: Any) -> None:
        """What a chat has proved about its customer (tools.Session), for chats that outlive the server."""
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO sessions (conversation_id, data) VALUES (?, ?)",
                      (session.conversation_id, json.dumps(asdict(session), ensure_ascii=False)))

    def session(self, conversation_id: str) -> dict | None:
        row = self.one("SELECT data FROM sessions WHERE conversation_id = ?", (conversation_id,))
        return json.loads(row["data"]) if row else None

    def decide_refund(self, refund_id: str, approve: bool, by: str, note: str = "") -> dict:
        """A person approves or rejects a refund waiting in the queue."""
        with self.tx() as c:
            row = self.one("SELECT * FROM refunds WHERE id = ?", (refund_id,))
            if row is None:
                raise KeyError(f"no refund {refund_id}")
            if row["status"] != "pending_approval":
                raise ValueError(f"refund {refund_id} is {row['status']}, not waiting for approval")
            status = "issued" if approve else "rejected"
            c.execute("UPDATE refunds SET status = ?, decided_by = ?, decided_at = ?, decision_note = ? WHERE id = ?",
                      (status, by, datetime.now().isoformat(timespec="seconds"), note, refund_id))
        from .guardrails import mask

        self.audit(actor=f"staff:{by}", action="approve_refund" if approve else "reject_refund",
                   args={"refund_id": refund_id, "note": mask(note)}, outcome="ok",
                   detail=f"{refund_id} for order {row['order_id']}: {status}")
        return self.one("SELECT * FROM refunds WHERE id = ?", (refund_id,))
