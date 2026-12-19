"""The API's own small state, in SQLite on the cache volume (10.1's thread and state model).

10.4: ``issued_traces`` (trace id → the key it was issued to, kept 24 hours), so feedback
is accepted only on traces issued to the same key. 10.5 adds the daily spend and 10.7 the
conversations, in the same file.
"""

import sqlite3
import threading
import time
from pathlib import Path

TRACE_TTL_S = 24 * 3600


class AppStore:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            if str(path) != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS issued_traces ("
                " trace_id TEXT PRIMARY KEY, key_id TEXT NOT NULL, created REAL NOT NULL)"
            )

    def record_trace(self, trace_id: str, key_id: str, *, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO issued_traces VALUES (?, ?, ?)", (trace_id, key_id, now)
            )
            self._db.execute("DELETE FROM issued_traces WHERE created < ?", (now - TRACE_TTL_S,))

    def trace_owner(self, trace_id: str, *, now: float | None = None) -> str | None:
        now = time.time() if now is None else now
        with self._lock:
            row = self._db.execute(
                "SELECT key_id FROM issued_traces WHERE trace_id = ? AND created >= ?",
                (trace_id, now - TRACE_TTL_S),
            ).fetchone()
        return row[0] if row else None

    def close(self) -> None:
        with self._lock:
            self._db.close()
