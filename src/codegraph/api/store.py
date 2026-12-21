"""The API's own state, behind one interface (Stage 10; Postgres from 12.2).

What it keeps:
- ``spend``: today's spend, per UTC day, so a restart does not reset the daily budget (10.5);
- ``issued_traces``: each trace's owner for 24 hours, so feedback is accepted only from the
  owner (10.4);
- ``conversations`` and their ``turns`` (10.7); an expired conversation is deleted with its
  turns when it is next touched or when another is created.

Two backends implement ``AppStore`` with the same SQL:
- ``SqliteStore``: one file (or ``:memory:``), for development, the tests and the local
  Compose stack;
- ``PostgresStore``: Supabase in production (12.1's design), through a small connection pool.
  The tables live in one schema (``APP_DATABASE_SCHEMA``), which must already exist and is
  never created by the app (the setup gives it to the app's own role).

``open_store(settings)`` picks Postgres when ``APP_DATABASE_URL`` is set. Amounts are integer
micro-dollars, exact in both; times are UTC epoch seconds. Each method is one transaction.
Migrations are the numbered ``.sql`` files in ``migrations/`` (``NNNN_name.sql`` for both
backends, ``NNNN_name.postgres.sql`` or ``.sqlite.sql`` for one), applied in order at open
and recorded in ``schema_migrations``; Postgres applies them under an advisory lock, so two
replicas starting together do not race. A Stage 10 SQLite file (no ``schema_migrations``,
``spend`` in dollars) is converted in place on first open.

Every method blocks: call it from async code with ``asyncio.to_thread``.
"""

import json
import logging
import math
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from codegraph.api.limits import utc_day

if TYPE_CHECKING:
    from codegraph.config import Settings

logger = logging.getLogger(__name__)

TRACE_TTL_S = 24 * 3600
MICROS = 1_000_000
_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_MIGRATION = re.compile(r"^(\d{4})_([a-z0-9_]+?)(?:\.(sqlite|postgres))?\.sql$")
_MIGRATION_LOCK = 7_310_412_001  # pg_advisory_xact_lock key: "codegraph migrations"


class StoreError(RuntimeError):
    """The store cannot be used as configured (a missing schema, a bad setting)."""


def to_micros(usd: float) -> int:
    """Dollars to micro-dollars, rounded up (a cost is never under-counted), after rounding
    away float noise such as 0.003 * 1e6 = 3000.0000000000005."""
    return max(0, math.ceil(round(usd * MICROS, 6)))


@dataclass(frozen=True)
class ConversationRow:
    id: str
    owner: str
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


@dataclass(frozen=True)
class StoreStatus:
    backend: str  # "sqlite" or "postgres"
    where: str  # the file, or host/database and schema; never a password
    applied: int  # the newest migration applied
    latest: int  # the newest migration this code has


class AppStore(Protocol):
    def record_trace(self, trace_id: str, owner: str, *, now: float | None = None) -> None: ...
    def trace_owner(self, trace_id: str, *, now: float | None = None) -> str | None: ...
    def add_spend(self, usd: float, *, now: float | None = None) -> None: ...
    def spent_today(self, *, now: float | None = None) -> float: ...
    def create_conversation(
        self, owner: str, ttl_s: float, *, now: float | None = None
    ) -> ConversationRow: ...
    def conversation(
        self, conversation_id: str, owner: str, *, now: float | None = None
    ) -> ConversationRow | None: ...
    def delete_conversation(self, conversation_id: str) -> None: ...
    def turns(self, conversation_id: str) -> list[TurnRow]: ...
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
    ) -> int | None: ...
    def turn_count(self, conversation_id: str) -> int: ...
    def ping(self) -> None: ...
    def status(self) -> StoreStatus: ...
    def close(self) -> None: ...


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    def statements(self, prefix: str) -> list[str]:
        """The file's statements, comments dropped, with ``{s}`` replaced by the prefix."""
        lines = [line for line in self.sql.splitlines() if not line.lstrip().startswith("--")]
        text = "\n".join(lines).replace("{s}", prefix)
        return [part.strip() for part in text.split(";") if part.strip()]


def migrations(dialect: str) -> list[Migration]:
    """The migrations for ``dialect``, in order; a version has at most one file a dialect."""
    found: dict[int, Migration] = {}
    for entry in resources.files("codegraph.api").joinpath("migrations").iterdir():
        match = _MIGRATION.match(entry.name)
        if match is None:
            continue
        version, name, only = int(match[1]), match[2], match[3]
        if only is not None and only != dialect:
            continue
        if version in found:
            raise StoreError(f"two migrations numbered {version:04d} for {dialect}")
        found[version] = Migration(version, name, entry.read_text(encoding="utf-8"))
    return [found[v] for v in sorted(found)]


def latest_migration(dialect: str) -> int:
    return max((m.version for m in migrations(dialect)), default=0)


class _SqlStore:
    """The SQL both backends share. A backend gives ``_tx`` (one transaction, yielding a
    connection whose ``execute`` returns a cursor), ``_prefix`` and ``_param``."""

    dialect = ""
    _prefix = ""
    _for_update = ""  # row lock for read-then-write in one transaction (Postgres)

    @contextmanager
    def _tx(self) -> Iterator[Any]:  # pragma: no cover - each backend has its own
        raise NotImplementedError
        yield

    def _q(self, sql: str) -> str:
        return sql.replace("{s}", self._prefix)

    # --- issued traces (10.4) ---------------------------------------------------------------

    def record_trace(self, trace_id: str, owner: str, *, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._tx() as db:
            db.execute(
                self._q(
                    "INSERT INTO {s}issued_traces (trace_id, owner, created) VALUES (?, ?, ?)"
                    " ON CONFLICT (trace_id) DO UPDATE"
                    " SET owner = excluded.owner, created = excluded.created"
                ),
                (trace_id, owner, now),
            )
            db.execute(
                self._q("DELETE FROM {s}issued_traces WHERE created < ?"), (now - TRACE_TTL_S,)
            )

    def trace_owner(self, trace_id: str, *, now: float | None = None) -> str | None:
        now = time.time() if now is None else now
        with self._tx() as db:
            row = db.execute(
                self._q("SELECT owner FROM {s}issued_traces WHERE trace_id = ? AND created >= ?"),
                (trace_id, now - TRACE_TTL_S),
            ).fetchone()
        return row[0] if row else None

    # --- the daily budget (10.5) ------------------------------------------------------------

    def add_spend(self, usd: float, *, now: float | None = None) -> None:
        micros = to_micros(usd)
        if micros <= 0:
            return
        with self._tx() as db:
            db.execute(
                self._q(
                    "INSERT INTO {s}spend (day, micros) VALUES (?, ?)"
                    " ON CONFLICT (day) DO UPDATE SET micros = {s}spend.micros + excluded.micros"
                ),
                (utc_day(now), micros),
            )

    def spent_today(self, *, now: float | None = None) -> float:
        with self._tx() as db:
            row = db.execute(
                self._q("SELECT micros FROM {s}spend WHERE day = ?"), (utc_day(now),)
            ).fetchone()
        return int(row[0]) / MICROS if row else 0.0

    # --- conversations (10.7) ---------------------------------------------------------------

    def create_conversation(
        self, owner: str, ttl_s: float, *, now: float | None = None
    ) -> ConversationRow:
        now = time.time() if now is None else now
        row = ConversationRow(
            id="conv_" + secrets.token_urlsafe(16), owner=owner, created=now, expires=now + ttl_s
        )
        with self._tx() as db:
            db.execute(self._q("DELETE FROM {s}conversations WHERE expires < ?"), (now,))
            db.execute(
                self._q(
                    "INSERT INTO {s}conversations (id, owner, created, expires) VALUES (?, ?, ?, ?)"
                ),
                (row.id, row.owner, row.created, row.expires),
            )
        return row

    def conversation(
        self, conversation_id: str, owner: str, *, now: float | None = None
    ) -> ConversationRow | None:
        """The conversation if it exists, has not expired and belongs to ``owner``; an
        expired one is deleted. Another owner's is reported as absent."""
        now = time.time() if now is None else now
        with self._tx() as db:
            found = db.execute(
                self._q("SELECT id, owner, created, expires FROM {s}conversations WHERE id = ?"),
                (conversation_id,),
            ).fetchone()
            if found is not None and found[3] < now:
                db.execute(self._q("DELETE FROM {s}conversations WHERE id = ?"), (conversation_id,))
                return None
        if found is None or found[1] != owner:
            return None
        return ConversationRow(*found)

    def delete_conversation(self, conversation_id: str) -> None:
        with self._tx() as db:
            db.execute(self._q("DELETE FROM {s}conversations WHERE id = ?"), (conversation_id,))

    def turns(self, conversation_id: str) -> list[TurnRow]:
        with self._tx() as db:
            rows = db.execute(
                self._q(
                    "SELECT n, question, interpreted_as, answer, cited, trace_id, created"
                    " FROM {s}turns WHERE conversation_id = ? ORDER BY n"
                ),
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
        """Append a turn; None when the conversation is gone or full. The conversation's row
        is locked first, so two turns of one conversation cannot take the same number."""
        now = time.time() if now is None else now
        with self._tx() as db:
            exists = db.execute(
                self._q("SELECT 1 FROM {s}conversations WHERE id = ?" + self._for_update),
                (conversation_id,),
            ).fetchone()
            if exists is None:
                return None
            count = db.execute(
                self._q("SELECT COUNT(*) FROM {s}turns WHERE conversation_id = ?"),
                (conversation_id,),
            ).fetchone()[0]
            if count >= max_turns:
                return None
            db.execute(
                self._q(
                    "INSERT INTO {s}turns (conversation_id, n, question, interpreted_as,"
                    " answer, cited, trace_id, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                ),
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
        with self._tx() as db:
            return db.execute(
                self._q("SELECT COUNT(*) FROM {s}turns WHERE conversation_id = ?"),
                (conversation_id,),
            ).fetchone()[0]

    # --- upkeep -----------------------------------------------------------------------------

    def ping(self) -> None:
        """A small read of a real table: the heartbeat that keeps a Supabase Free project
        from being paused for inactivity (12.1)."""
        with self._tx() as db:
            db.execute(self._q("SELECT COUNT(*) FROM {s}schema_migrations")).fetchone()

    def _applied(self, db: Any) -> int:
        row = db.execute(self._q("SELECT MAX(version) FROM {s}schema_migrations")).fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    def _apply_migrations(self, db: Any) -> list[int]:
        """Apply what is missing, in the caller's transaction. Returns the versions applied."""
        db.execute(
            self._q(
                "CREATE TABLE IF NOT EXISTS {s}schema_migrations ("
                " version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                " applied DOUBLE PRECISION NOT NULL)"
            )
        )
        done = {r[0] for r in db.execute(self._q("SELECT version FROM {s}schema_migrations"))}
        applied = []
        for migration in migrations(self.dialect):
            if migration.version in done:
                continue
            for statement in migration.statements(self._prefix):
                db.execute(statement)
            db.execute(
                self._q(
                    "INSERT INTO {s}schema_migrations (version, name, applied) VALUES (?, ?, ?)"
                ),
                (migration.version, migration.name, time.time()),
            )
            applied.append(migration.version)
        return applied


class SqliteStore(_SqlStore):
    """One SQLite file (WAL) or ``:memory:``, one connection under a lock."""

    dialect = "sqlite"

    def __init__(self, path: Path | str, *, migrate: bool = True) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=5000")
        if migrate:
            self.migrate()
        with self._lock:
            self._db.execute("PRAGMA foreign_keys=ON")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def migrate(self) -> list[int]:
        with self._lock:
            self._db.execute("PRAGMA foreign_keys=OFF")  # while tables are renamed and copied
            self._db.execute("BEGIN IMMEDIATE")
            try:
                legacy = self._legacy_tables()
                for table in legacy:
                    self._db.execute(f"ALTER TABLE {table} RENAME TO legacy_{table}")
                applied = self._apply_migrations(self._db)
                if legacy:
                    self._convert_legacy(legacy)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            self._db.execute("PRAGMA foreign_keys=ON")
        if legacy:
            logger.info("converted the Stage 10 store %s (%s)", self.path, ", ".join(legacy))
        return applied

    def _legacy_tables(self) -> list[str]:
        """Stage 10's tables, in a file that predates migrations."""
        names = {
            r[0] for r in self._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if "schema_migrations" in names:
            return []
        return [t for t in ("spend", "issued_traces", "conversations", "turns") if t in names]

    def _convert_legacy(self, legacy: list[str]) -> None:
        db = self._db
        if "spend" in legacy:
            for day, usd in db.execute("SELECT day, usd FROM legacy_spend").fetchall():
                db.execute("INSERT INTO spend (day, micros) VALUES (?, ?)", (day, to_micros(usd)))
        if "issued_traces" in legacy:
            db.execute(
                "INSERT INTO issued_traces (trace_id, owner, created)"
                " SELECT trace_id, key_id, created FROM legacy_issued_traces"
            )
        if "conversations" in legacy:
            db.execute(
                "INSERT INTO conversations (id, owner, created, expires)"
                " SELECT id, key_id, created, expires FROM legacy_conversations"
            )
        if "turns" in legacy:
            db.execute(
                "INSERT INTO turns SELECT conversation_id, n, question, interpreted_as, answer,"
                " cited, trace_id, created FROM legacy_turns"
            )
        for table in ("turns", "conversations", "issued_traces", "spend"):  # children first
            if table in legacy:
                db.execute(f"DROP TABLE legacy_{table}")

    def status(self) -> StoreStatus:
        with self._tx() as db:
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            applied = self._applied(db) if "schema_migrations" in names else 0
        return StoreStatus("sqlite", self.path, applied, latest_migration(self.dialect))

    def close(self) -> None:
        with self._lock:
            self._db.close()


class PostgresStore(_SqlStore):
    """Postgres through a ``psycopg_pool.ConnectionPool``. Prepared statements are off, so
    it also works behind a transaction-mode pooler; production uses Supabase's session
    pooler (12.1). TLS and its checks come from the URL (``sslmode=verify-full`` and
    ``sslrootcert=...``)."""

    dialect = "postgres"
    _for_update = " FOR UPDATE"

    def __init__(
        self,
        url: str,
        schema: str = "codegraph",
        *,
        max_size: int = 8,
        timeout_s: float = 10.0,
        migrate: bool = True,
    ) -> None:
        from psycopg_pool import ConnectionPool

        if not _SCHEMA.match(schema):
            raise StoreError(f"APP_DATABASE_SCHEMA {schema!r}: lower case letters, digits, _")
        self.schema = schema
        self._prefix = f"{schema}."
        self.where = _describe_url(url, schema)
        self._pool = ConnectionPool(
            url,
            min_size=1,
            max_size=max(1, max_size),
            kwargs={
                "prepare_threshold": None,
                "connect_timeout": int(timeout_s),
                "application_name": "codegraph-api",
            },
            check=ConnectionPool.check_connection,  # a dropped connection is replaced
            timeout=timeout_s,
            name="codegraph-store",
            open=False,
        )
        try:
            self._pool.open(wait=True, timeout=timeout_s * 3)
            self._check_schema()
            if migrate:
                self.migrate()
        except BaseException:
            self._pool.close()
            raise

    def _q(self, sql: str) -> str:
        return super()._q(sql).replace("?", "%s")

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        with self._pool.connection() as conn:  # commits on success, rolls back on error
            yield conn

    def _check_schema(self) -> None:
        with self._tx() as db:
            found = db.execute(
                "SELECT 1 FROM pg_namespace WHERE nspname = %s", (self.schema,)
            ).fetchone()
        if found is None:
            raise StoreError(
                f"schema {self.schema!r} does not exist in {self.where}: create it for the "
                "app's role (deploy/railway.md, the Supabase step)"
            )

    def migrate(self) -> list[int]:
        with self._tx() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
            applied = self._apply_migrations(db)
        if applied:
            logger.info("applied migrations %s to %s", applied, self.where)
        return applied

    def status(self) -> StoreStatus:
        with self._tx() as db:
            exists = db.execute(
                "SELECT 1 FROM information_schema.tables"
                " WHERE table_schema = %s AND table_name = 'schema_migrations'",
                (self.schema,),
            ).fetchone()
            applied = self._applied(db) if exists else 0
        return StoreStatus("postgres", self.where, applied, latest_migration(self.dialect))

    def close(self) -> None:
        self._pool.close()


def _describe_url(url: str, schema: str) -> str:
    """host/database and schema, for logs and the doctor: never the user or password."""
    from psycopg.conninfo import conninfo_to_dict

    try:
        parts = conninfo_to_dict(url)
    except Exception:
        return f"postgres (schema {schema})"
    host = parts.get("host") or "localhost"
    port = parts.get("port")
    where = f"{host}:{port}" if port else str(host)
    return f"{where}/{parts.get('dbname') or 'postgres'} (schema {schema})"


def open_store(settings: "Settings", *, migrate: bool = True) -> AppStore:
    """Postgres when ``APP_DATABASE_URL`` is set, else ``DATA_DIR/cache/app.sqlite``."""
    url = settings.app_database_url
    if url is not None and url.get_secret_value().strip():
        return PostgresStore(
            url.get_secret_value().strip(),
            settings.app_database_schema,
            max_size=settings.app_max_concurrent_runs + settings.app_max_queued_runs + 2,
            migrate=migrate,
        )
    return SqliteStore(settings.cache_dir / "app.sqlite", migrate=migrate)
