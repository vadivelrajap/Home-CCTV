"""SQLite-backed event journal.

Records motion events, snapshots taken, emails sent and mode changes so the
dashboard timeline and the daily-summary email have persistent data.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    epoch REAL NOT NULL,
    type TEXT NOT NULL,
    detail TEXT DEFAULT '',
    extra TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_epoch ON events(epoch DESC);
"""


class EventLog:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def add(self, etype: str, detail: str = "", extra: Optional[Dict[str, Any]] = None) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO events(ts, epoch, type, detail, extra) VALUES (?,?,?,?,?)",
                (datetime.fromtimestamp(now).isoformat(timespec="seconds"), now,
                 etype, detail, json.dumps(extra or {})),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def recent(self, limit: int = 50, etypes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM events"
        params: list[Any] = []
        if etypes:
            placeholders = ",".join("?" for _ in etypes)
            sql += f" WHERE type IN ({placeholders})"
            params.extend(etypes)
        sql += " ORDER BY epoch DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def since(self, epoch: float, etypes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM events WHERE epoch >= ?"
        params: list[Any] = [epoch]
        if etypes:
            placeholders = ",".join("?" for _ in etypes)
            sql += f" AND type IN ({placeholders})"
            params.extend(etypes)
        sql += " ORDER BY epoch ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def counts_by_type(self, since_epoch: float) -> Dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT type, COUNT(*) c FROM events WHERE epoch >= ? GROUP BY type",
                (since_epoch,),
            ).fetchall()
        return {r["type"]: r["c"] for r in rows}

    def prune_before(self, epoch: float) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM events WHERE epoch < ?", (epoch,))
            self._conn.commit()
            return cur.rowcount

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["extra"] = json.loads(d.get("extra") or "{}")
        except json.JSONDecodeError:
            d["extra"] = {}
        return d

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def yesterday_window() -> tuple[float, float]:
    """Epoch bounds covering the whole of yesterday (local time)."""
    today_midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    start = today_midnight - timedelta(days=1)
    return start.timestamp(), today_midnight.timestamp()
