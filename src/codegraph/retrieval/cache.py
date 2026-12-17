"""A small on-disk cache for paid API results (embeddings now, rerank scores in 3.5).

One SQLite file per kind of result under ``data/cache/`` (gitignored). Keys are
sha256 hex digests of everything that determines the result (the model, its
settings and the input), so a changed setting can never return a stale value;
values are bytes the caller encodes. Re-running an experiment or rebuilding the
index then costs nothing.
"""

import hashlib
import sqlite3
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path

_BATCH = 500  # SQLite caps the number of parameters in one statement


def cache_key(*parts: str | int) -> str:
    """sha256 of the parts, joined with a separator that cannot appear in them."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


class BytesCache:
    """A persistent key -> bytes map in one SQLite file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # Used from one thread at a time, but not always the one that opened it
        # (Langfuse's experiment runner may run tasks on a worker thread).
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()  # concurrent questions (8.11) share one connection
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value BLOB)")
        self._db.commit()

    def get_many(self, keys: Iterable[str]) -> dict[str, bytes]:
        wanted = list(dict.fromkeys(keys))
        found: dict[str, bytes] = {}
        for start in range(0, len(wanted), _BATCH):
            batch = wanted[start : start + _BATCH]
            marks = ",".join("?" * len(batch))
            with self._lock:
                rows = self._db.execute(
                    f"SELECT key, value FROM cache WHERE key IN ({marks})", batch
                ).fetchall()
            found.update(rows)
        return found

    def put_many(self, items: Mapping[str, bytes]) -> None:
        with self._lock:
            self._db.executemany(
                "INSERT OR REPLACE INTO cache (key, value) VALUES (?, ?)", items.items()
            )
            self._db.commit()

    def __len__(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM cache").fetchone()[0]

    def close(self) -> None:
        self._db.close()
