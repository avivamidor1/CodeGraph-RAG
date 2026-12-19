"""The API's own small state, in SQLite on the cache volume (10.1's thread and state model).

10.4: ``issued_traces`` (trace id → the key it was issued to, kept 24 hours), so feedback
is accepted only on traces issued to the same key. 10.5: ``spend`` (USD per UTC day), so a
restart does not reset the daily budget. 10.7: ``conversations`` (owner key, created,
expires) and ``turns`` (each turn's question, the question the agent answered, the public
answer as JSON, the qualified names it cited, its trace id); an expired conversation is
deleted with its turns when it is next touched or when another is created.
"""

import json
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codegraph.api.limits import utc_day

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
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS spend (day TEXT PRIMARY KEY, usd REAL NOT NULL)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS conversations ("
                " id TEXT PRIMARY KEY, key_id TEXT NOT NULL,"
                " created REAL NOT NULL, expires REAL NOT NULL)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS turns ("
                " conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,"
                " n INTEGER NOT NULL, question TEXT NOT NULL, interpreted_as TEXT NOT NULL,"
                " answer TEXT NOT NULL, cited TEXT NOT NULL, trace_id TEXT,"
                " created REAL NOT NULL, PRIMARY KEY (conversation_id, n))"
            )
            self._db.execute("PRAGMA foreign_keys=ON")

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

    def add_spend(self, usd: float, *, now: float | None = None) -> None:
        if usd <= 0:
            return
        day = utc_day(now)
        with self._lock:
            self._db.execute(
                "INSERT INTO spend VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET usd = usd + ?",
                (day, usd, usd),
            )

    def spent_today(self, *, now: float | None = None) -> float:
        with self._lock:
            row = self._db.execute(
                "SELECT usd FROM spend WHERE day = ?", (utc_day(now),)
            ).fetchone()
        return float(row[0]) if row else 0.0

    # --- conversations (10.7) ------------------------------------------------------------

    def create_conversation(
        self, key_id: str, ttl_s: float, *, now: float | None = None
    ) -> "ConversationRow":
        now = time.time() if now is None else now
        row = ConversationRow(
            id="conv_" + secrets.token_urlsafe(16), key_id=key_id, created=now, expires=now + ttl_s
        )
        with self._lock:
            self._db.execute("DELETE FROM conversations WHERE expires < ?", (now,))
            self._db.execute(
                "INSERT INTO conversations VALUES (?, ?, ?, ?)",
                (row.id, row.key_id, row.created, row.expires),
            )
        return row

    def conversation(
        self, conversation_id: str, key_id: str, *, now: float | None = None
    ) -> "ConversationRow | None":
        """The conversation if it exists, has not expired and belongs to ``key_id``; an
        expired one is deleted. Another key's is reported as absent."""
        now = time.time() if now is None else now
        with self._lock:
            found = self._db.execute(
                "SELECT id, key_id, created, expires FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if found is not None and found[3] < now:
                self._db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
                return None
        if found is None or found[1] != key_id:
            return None
        return ConversationRow(*found)

    def delete_conversation(self, conversation_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))

    def turns(self, conversation_id: str) -> list["TurnRow"]:
        with self._lock:
            rows = self._db.execute(
                "SELECT n, question, interpreted_as, answer, cited, trace_id, created"
                " FROM turns WHERE conversation_id = ? ORDER BY n",
                (conversation_id,),
            ).fetchall()
        return [
            TurnRow(
                n=r[0],
                question=r[1],
                interpreted_as=r[2],
                answer=json.loads(r[3]),
                cited=tuple(json.loads(r[4])),
                trace_id=r[5],
                created=r[6],
            )
            for r in rows
        ]

    def add_turn(
        self,
        conversation_id: str,
        *,
        question: str,
        interpreted_as: str,
        answer: dict[str, Any],
        cited: tuple[str, ...],
        trace_id: str | None,
        max_turns: int,
        now: float | None = None,
    ) -> int | None:
        """Append a turn; None when the conversation is gone or full."""
        now = time.time() if now is None else now
        with self._lock:
            exists = self._db.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            count = self._db.execute(
                "SELECT COUNT(*) FROM turns WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()[0]
            if exists is None or count >= max_turns:
                return None
            self._db.execute(
                "INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conversation_id,
                    count + 1,
                    question,
                    interpreted_as,
                    json.dumps(answer, ensure_ascii=False),
                    json.dumps(list(cited)),
                    trace_id,
                    now,
                ),
            )
        return count + 1

    def turn_count(self, conversation_id: str) -> int:
        with self._lock:
            return self._db.execute(
                "SELECT COUNT(*) FROM turns WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._db.close()


@dataclass(frozen=True)
class ConversationRow:
    id: str
    key_id: str
    created: float
    expires: float


@dataclass(frozen=True)
class TurnRow:
    n: int
    question: str
    interpreted_as: str
    answer: dict[str, Any]
    cited: tuple[str, ...]
    trace_id: str | None
    created: float
