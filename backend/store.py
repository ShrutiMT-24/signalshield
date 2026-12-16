"""Tiny SQLite store: one JSON record per alert (alert, gates, decision, explanation, action, order)."""
from __future__ import annotations

import json
import sqlite3
import threading

from .config import DATA_DIR


class Store:
    def __init__(self, path=None):
        self.conn = sqlite3.connect(str(path or DATA_DIR / "signalshield.db"), check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.conn.execute("CREATE TABLE IF NOT EXISTS alerts (id TEXT PRIMARY KEY, ts REAL, data TEXT)")
            self.conn.commit()

    def put(self, rec: dict) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO alerts VALUES (?,?,?)",
                              (rec["alert"]["id"], rec["alert"]["received_at"], json.dumps(rec, default=str)))
            self.conn.commit()

    def get(self, aid: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT data FROM alerts WHERE id=?", (aid,)).fetchone()
        return json.loads(row[0]) if row else None

    def recent(self, n: int = 50) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT data FROM alerts ORDER BY ts DESC LIMIT ?", (n,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def all(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT data FROM alerts ORDER BY ts").fetchall()
        return [json.loads(r[0]) for r in rows]

    def clear(self) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM alerts")
            self.conn.commit()
