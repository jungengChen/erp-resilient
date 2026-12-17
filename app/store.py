"""本地订单存储（SQLite，标准库实现）。

orders 表：本地待同步订单 + 状态 + 幂等键（幂等键持久化，重启后重发仍安全）
events 表：每次同步动作的流水，便于审计/统计
"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_no TEXT PRIMARY KEY,
    customer TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    idempotency_key TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    erp_id INTEGER,
    replayed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class Store:
    def __init__(self, db_path: str | Path = ":memory:"):
        path = str(db_path)
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    def add_order(self, order_no: str, customer: str = "", amount: float = 0.0) -> str:
        """新增待同步订单，返回生成的幂等键（之后每次重推都用它）。"""
        key = uuid.uuid4().hex
        try:
            self.conn.execute(
                "INSERT INTO orders (order_no, customer, amount, idempotency_key) VALUES (?, ?, ?, ?)",
                (order_no, customer, amount, key),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"本地已存在订单 {order_no}") from exc
        self.conn.commit()
        return key

    def get_order(self, order_no: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
        return dict(row) if row else None

    def list_orders(self, status: str | None = None) -> list[dict]:
        if status is None:
            rows = self.conn.execute("SELECT * FROM orders ORDER BY order_no").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM orders WHERE status = ? ORDER BY order_no", (status,)
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_synced(self, order_no: str, erp_id: int, replayed: bool = False):
        self.conn.execute(
            """UPDATE orders SET status = 'synced', erp_id = ?, replayed = ?,
                   last_error = NULL, updated_at = datetime('now') WHERE order_no = ?""",
            (erp_id, 1 if replayed else 0, order_no),
        )
        self.conn.commit()

    def mark_dead(self, order_no: str, error: str):
        self.conn.execute(
            """UPDATE orders SET status = 'dead', attempts = attempts + 1, last_error = ?,
                   updated_at = datetime('now') WHERE order_no = ?""",
            (error, order_no),
        )
        self.conn.commit()

    def record_event(self, order_no: str, outcome: str, detail: str | None = None):
        self.conn.execute(
            "INSERT INTO events (order_no, outcome, detail) VALUES (?, ?, ?)",
            (order_no, outcome, detail),
        )
        self.conn.commit()

    def list_events(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM events ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        rows = self.conn.execute("SELECT status, COUNT(*) AS n FROM orders GROUP BY status").fetchall()
        by_status = {r["status"]: r["n"] for r in rows}
        total = sum(by_status.values())
        attempts = self.conn.execute("SELECT COALESCE(SUM(attempts), 0) AS s FROM orders").fetchone()["s"]
        events = self.conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
        synced = by_status.get("synced", 0)
        return {
            "total": total,
            "pending": by_status.get("pending", 0),
            "synced": synced,
            "dead": by_status.get("dead", 0),
            "delivered_rate": synced / total if total else 0.0,
            "total_attempts": attempts,
            "events": events,
        }
