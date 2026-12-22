"""The API's own state, behind one interface (Stage 10; Postgres from 12.2).

What it keeps:
- ``spend``: today's spend, per UTC day, so a restart does not reset the daily budget (10.5);
- ``issued_traces``: each trace's owner for 24 hours, so feedback is accepted only from the
  owner (10.4);
- ``conversations`` and their ``turns`` (10.7); an expired conversation is deleted with its
  turns when it is next touched or when another is created;
- ``users`` with their ``login_tokens``, ``sessions`` and ``events`` (12.3);
- ``reservations`` and the ``ledger``: each user's budget (12.4).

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

import hashlib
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
from typing import TYPE_CHECKING, Any, Literal, Protocol

from codegraph.api.limits import utc_day

if TYPE_CHECKING:
    from codegraph.config import Settings

logger = logging.getLogger(__name__)

TRACE_TTL_S = 24 * 3600
MICROS = 1_000_000
_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_MIGRATION = re.compile(r"^(\d{4})_([a-z0-9_]+?)(?:\.(sqlite|postgres))?\.sql$")
_MIGRATION_LOCK = 7_310_412_001  # pg_advisory_xact_lock key: "codegraph migrations"
_PLACES_LOCK = 7_310_412_002  # ... and "codegraph places": approvals, one at a time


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


UserStatus = Literal["pending", "approved", "rejected", "revoked"]
_USER_COLUMNS = (
    "id, email, status, role, budget_micros, spent_micros, reserved_micros,"
    " created, decided, last_seen, email_error"
)


@dataclass(frozen=True)
class UserRow:
    id: int
    email: str
    status: UserStatus
    role: Literal["user", "admin"]
    budget_micros: int
    spent_micros: int
    reserved_micros: int
    created: float
    decided: float | None
    last_seen: float | None
    email_error: str | None

    @property
    def remaining_micros(self) -> int:
        return self.budget_micros - self.spent_micros - self.reserved_micros

    @property
    def owner(self) -> str:
        """Who owns this user's conversations and traces (12.3)."""
        return f"user:{self.id}"


@dataclass(frozen=True)
class Redeemed:
    session_token: str
    expires: float
    user: UserRow


@dataclass(frozen=True)
class Reservation:
    """What ``reserve`` decided (12.4): only ``ok`` holds money and lets the run start."""

    outcome: Literal["ok", "busy", "exhausted", "not-approved"]
    remaining_micros: int = 0  # before this reservation


@dataclass(frozen=True)
class LedgerRow:
    user_id: int
    kind: str  # run, turn, expired; grant, set, reset (12.6)
    micros: int
    trace_id: str | None
    actor: str
    at: float


def new_token() -> str:
    """A magic-link or session token: 256 random bits, URL-safe."""
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    """What the store keeps of a token: its SHA-256, so a stolen table opens nothing."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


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
    def user(self, user_id: int) -> UserRow | None: ...
    def user_by_email(self, email: str) -> UserRow | None: ...
    def users(self, status: UserStatus | None = None) -> list[UserRow]: ...
    def set_email_error(
        self, user_id: int, error: str | None, *, now: float | None = None
    ) -> None: ...
    def request_access(
        self, email: str, *, budget_micros: int, max_pending: int, now: float | None = None
    ) -> Literal["created", "exists", "full"]: ...
    def create_user(
        self,
        email: str,
        *,
        status: UserStatus,
        budget_micros: int,
        actor: str,
        role: Literal["user", "admin"] = "user",
        now: float | None = None,
    ) -> UserRow: ...
    def ensure_admin(
        self, email: str, *, budget_micros: int, now: float | None = None
    ) -> UserRow: ...
    def set_status(
        self,
        user_id: int,
        status: UserStatus,
        *,
        actor: str,
        only_from: UserStatus | None = None,
        now: float | None = None,
    ) -> UserRow | None: ...
    def approve(
        self,
        *,
        max_users: int,
        actor: str,
        user_id: int | None = None,
        invite: tuple[str, int] | None = None,
        only_from: UserStatus | None = None,
        now: float | None = None,
    ) -> tuple[Literal["approved", "unchanged", "full", "missing"], UserRow | None]: ...
    def change_budget(
        self,
        user_id: int,
        op: Literal["add", "set", "reset-spent"],
        micros: int = 0,
        *,
        actor: str,
        now: float | None = None,
    ) -> UserRow | None: ...
    def delete_user(
        self, user_id: int, *, actor: str, now: float | None = None
    ) -> Literal["deleted", "busy", "missing"]: ...
    def issue_token(
        self,
        user_id: int,
        purpose: Literal["approval", "sign-in"],
        ttl_s: float,
        *,
        now: float | None = None,
    ) -> str: ...
    def redeem_token(
        self, token: str, session_ttl_s: float, *, now: float | None = None
    ) -> Redeemed | None: ...
    def session_user(self, token: str, *, now: float | None = None) -> UserRow | None: ...
    def delete_session(self, token: str) -> None: ...
    def record_event(
        self, user_id: int | None, actor: str, action: str, *, now: float | None = None
    ) -> None: ...
    def events(self, user_id: int | None = None) -> list[tuple[int | None, str, str, float]]: ...
    def reserve(
        self, reservation_id: str, user_id: int, micros: int, *, now: float | None = None
    ) -> Reservation: ...
    def release(self, reservation_id: str) -> None: ...
    def settle(
        self,
        reservation_id: str,
        *,
        micros: int,
        kind: Literal["run", "turn", "expired"],
        at_least_reserve: bool = False,
        trace_id: str | None = None,
        now: float | None = None,
    ) -> int | None: ...
    def expire_reservations(self, older_than_s: float, *, now: float | None = None) -> int: ...
    def ledger(self, user_id: int) -> list[LedgerRow]: ...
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
            self._add_spend(db, micros, now)

    def _add_spend(self, db: Any, micros: int, now: float | None) -> None:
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

    # --- users, magic links and sessions (12.3) ---------------------------------------------

    def _user_row(self, row: Any) -> UserRow | None:
        return UserRow(*row) if row else None

    def user(self, user_id: int) -> UserRow | None:
        with self._tx() as db:
            return self._user_row(
                db.execute(
                    self._q(f"SELECT {_USER_COLUMNS} FROM {{s}}users WHERE id = ?"), (user_id,)
                ).fetchone()
            )

    def user_by_email(self, email: str) -> UserRow | None:
        with self._tx() as db:
            return self._user_row(
                db.execute(
                    self._q(f"SELECT {_USER_COLUMNS} FROM {{s}}users WHERE email = ?"), (email,)
                ).fetchone()
            )

    def users(self, status: UserStatus | None = None) -> list[UserRow]:
        sql = f"SELECT {_USER_COLUMNS} FROM {{s}}users"
        params: tuple[Any, ...] = ()
        if status is not None:
            sql, params = sql + " WHERE status = ?", (status,)
        with self._tx() as db:
            rows = db.execute(self._q(sql + " ORDER BY created, id"), params).fetchall()
        return [UserRow(*r) for r in rows]

    def set_email_error(self, user_id: int, error: str | None, *, now: float | None = None) -> None:
        """The last email about this user failed (12.5, for the admin to resend), or, with
        None, went out."""
        now = time.time() if now is None else now
        with self._tx() as db:
            changed = db.execute(
                self._q(
                    "UPDATE {s}users SET email_error = ?"
                    " WHERE id = ? AND COALESCE(email_error, '') <> ?"
                ),
                (error, user_id, error or ""),
            ).rowcount
            if changed and error:
                self._event(db, user_id, "system", "email-failed", now)

    def _insert_user(
        self, db: Any, email: str, status: str, role: str, budget_micros: int, now: float
    ) -> int | None:
        """Insert a user; None when the address is already there (even from a race)."""
        row = db.execute(
            self._q(
                "INSERT INTO {s}users (email, status, role, budget_micros, created, decided)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (email) DO NOTHING RETURNING id"
            ),
            (email, status, role, budget_micros, now, None if status == "pending" else now),
        ).fetchone()
        return int(row[0]) if row else None

    def _event(self, db: Any, user_id: int | None, actor: str, action: str, now: float) -> None:
        db.execute(
            self._q("INSERT INTO {s}events (user_id, actor, action, at) VALUES (?, ?, ?, ?)"),
            (user_id, actor, action, now),
        )

    def request_access(
        self, email: str, *, budget_micros: int, max_pending: int, now: float | None = None
    ) -> Literal["created", "exists", "full"]:
        """A visitor's request: a new pending user, unless the address is known (nothing
        changes) or ``max_pending`` requests already wait (nothing is stored)."""
        now = time.time() if now is None else now
        with self._tx() as db:
            known = db.execute(
                self._q("SELECT 1 FROM {s}users WHERE email = ?"), (email,)
            ).fetchone()
            if known:
                return "exists"
            pending = db.execute(
                self._q("SELECT COUNT(*) FROM {s}users WHERE status = 'pending'")
            ).fetchone()[0]
            if pending >= max_pending:
                self._event(db, None, "visitor", "request-dropped:pending-cap", now)
                return "full"
            user_id = self._insert_user(db, email, "pending", "user", budget_micros, now)
            if user_id is None:
                return "exists"
            self._event(db, user_id, "visitor", "requested", now)
        return "created"

    def create_user(
        self,
        email: str,
        *,
        status: UserStatus,
        budget_micros: int,
        actor: str,
        role: Literal["user", "admin"] = "user",
        now: float | None = None,
    ) -> UserRow:
        now = time.time() if now is None else now
        with self._tx() as db:
            user_id = self._insert_user(db, email, status, role, budget_micros, now)
            if user_id is None:
                raise StoreError("a user with that email already exists")
            self._event(db, user_id, actor, f"created:{status}", now)
        found = self.user(user_id)
        assert found is not None
        return found

    def ensure_admin(self, email: str, *, budget_micros: int, now: float | None = None) -> UserRow:
        """The admin (``APP_ADMIN_EMAIL``): created approved, or made admin and approved."""
        now = time.time() if now is None else now
        with self._tx() as db:
            for (old,) in db.execute(  # an earlier APP_ADMIN_EMAIL is an ordinary user now
                self._q("SELECT id FROM {s}users WHERE role = 'admin' AND email <> ?"), (email,)
            ).fetchall():
                db.execute(self._q("UPDATE {s}users SET role = 'user' WHERE id = ?"), (old,))
                self._event(db, old, "system", "no-longer-admin", now)
            user_id = self._insert_user(db, email, "approved", "admin", budget_micros, now)
            if user_id is not None:
                self._event(db, user_id, "system", "created:admin", now)
            else:
                row = db.execute(
                    self._q("SELECT id, role, status FROM {s}users WHERE email = ?"), (email,)
                ).fetchone()
                user_id = int(row[0])
                if (row[1], row[2]) != ("admin", "approved"):
                    db.execute(
                        self._q(
                            "UPDATE {s}users SET role = 'admin', status = 'approved',"
                            " decided = ? WHERE id = ?"
                        ),
                        (now, user_id),
                    )
                    self._event(db, user_id, "system", "made-admin", now)
        found = self.user(user_id)
        assert found is not None
        return found

    def set_status(
        self,
        user_id: int,
        status: UserStatus,
        *,
        actor: str,
        only_from: UserStatus | None = None,
        now: float | None = None,
    ) -> UserRow | None:
        """Change a user's status (with ``only_from``, only if it is that one now). Anything
        but ``approved`` also removes their sessions and unused links, in the same transaction,
        so access ends at once."""
        now = time.time() if now is None else now
        with self._tx() as db:
            changed = db.execute(
                self._q(
                    "UPDATE {s}users SET status = ?, decided = ? WHERE id = ?"
                    " AND status = COALESCE(?, status)"
                ),
                (status, now, user_id, only_from),
            ).rowcount
            if not changed:
                return None
            if status != "approved":
                db.execute(self._q("DELETE FROM {s}sessions WHERE user_id = ?"), (user_id,))
                db.execute(
                    self._q("DELETE FROM {s}login_tokens WHERE user_id = ? AND used IS NULL"),
                    (user_id,),
                )
            self._event(db, user_id, actor, status, now)
        return self.user(user_id)

    # --- the admin's operations (12.6) --------------------------------------------------------

    def _lock_places(self, db: Any) -> None:
        """Hold the cap's count still until the transaction ends (SQLite's already does)."""

    def approve(
        self,
        *,
        max_users: int,
        actor: str,
        user_id: int | None = None,
        invite: tuple[str, int] | None = None,
        only_from: UserStatus | None = None,
        now: float | None = None,
    ) -> tuple[Literal["approved", "unchanged", "full", "missing"], UserRow | None]:
        """Give a place to a user, by id or by ``invite`` (email, budget: made if unknown),
        while fewer than ``max_users`` have one (the admin not counted). ``unchanged``: they
        already had one, or are not in ``only_from``. Counting and approving are one step, so
        two approvals at once cannot both take the last place."""
        now = time.time() if now is None else now
        where, value = ("id", user_id) if invite is None else ("email", invite[0])
        with self._tx() as db:
            self._lock_places(db)
            user = self._user_row(
                db.execute(
                    self._q(
                        f"SELECT {_USER_COLUMNS} FROM {{s}}users WHERE {where} = ?"
                        + self._for_update
                    ),
                    (value,),
                ).fetchone()
            )
            if user is None and invite is None:
                return "missing", None
            if user is not None and (
                user.status == "approved" or only_from not in (None, user.status)
            ):
                return "unchanged", user
            taken = db.execute(
                self._q("SELECT COUNT(*) FROM {s}users WHERE status = 'approved' AND role = 'user'")
            ).fetchone()[0]
            if taken >= max_users:
                return "full", user
            if user is None:
                assert invite is not None
                found_id = self._insert_user(db, invite[0], "approved", "user", invite[1], now)
                if found_id is None:  # the address asked for access just now
                    found_id = db.execute(
                        self._q("SELECT id FROM {s}users WHERE email = ?"), (invite[0],)
                    ).fetchone()[0]
            else:
                found_id = user.id
            db.execute(
                self._q("UPDATE {s}users SET status = 'approved', decided = ? WHERE id = ?"),
                (now, found_id),
            )
            self._event(db, found_id, actor, "approved" if user else "invited", now)
        return "approved", self.user(found_id)

    def change_budget(
        self,
        user_id: int,
        op: Literal["add", "set", "reset-spent"],
        micros: int = 0,
        *,
        actor: str,
        now: float | None = None,
    ) -> UserRow | None:
        """Add to a budget, set it, or forget what was spent. The ledger keeps the change
        itself, so its ``grant`` and ``set`` rows sum to how far the budget has moved, and
        the others to what is spent."""
        now = time.time() if now is None else now
        with self._tx() as db:
            row = db.execute(
                self._q(
                    "SELECT budget_micros, spent_micros FROM {s}users WHERE id = ?"
                    + self._for_update
                ),
                (user_id,),
            ).fetchone()
            if row is None:
                return None
            budget, spent = int(row[0]), int(row[1])
            if op == "add":
                kind, change = "grant", micros
            elif op == "set":
                kind, change = "set", micros - budget
            else:
                kind, change = "reset", -spent
            column = "spent_micros" if op == "reset-spent" else "budget_micros"
            db.execute(
                self._q(f"UPDATE {{s}}users SET {column} = {column} + ? WHERE id = ?"),
                (change, user_id),
            )
            db.execute(
                self._q(
                    "INSERT INTO {s}ledger (user_id, kind, micros, trace_id, actor, at)"
                    " VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (user_id, kind, change, None, actor, now),
            )
        return self.user(user_id)

    def delete_user(
        self, user_id: int, *, actor: str, now: float | None = None
    ) -> Literal["deleted", "busy", "missing"]:
        """Delete a user and everything of theirs here: sessions, links, ledger, events (by
        cascade), conversations and issued traces (by owner). ``busy`` while a question of
        theirs runs, so its cost is not lost. The audit keeps that it was done, by number."""
        now = time.time() if now is None else now
        with self._tx() as db:
            found = db.execute(
                self._q("SELECT 1 FROM {s}users WHERE id = ?" + self._for_update), (user_id,)
            ).fetchone()
            if found is None:
                return "missing"
            running = db.execute(
                self._q("SELECT 1 FROM {s}reservations WHERE user_id = ?"), (user_id,)
            ).fetchone()
            if running:
                return "busy"
            owner = f"user:{user_id}"
            db.execute(self._q("DELETE FROM {s}conversations WHERE owner = ?"), (owner,))
            db.execute(self._q("DELETE FROM {s}issued_traces WHERE owner = ?"), (owner,))
            db.execute(self._q("DELETE FROM {s}users WHERE id = ?"), (user_id,))
            self._event(db, None, actor, f"deleted:{owner}", now)
        return "deleted"

    def issue_token(
        self,
        user_id: int,
        purpose: Literal["approval", "sign-in"],
        ttl_s: float,
        *,
        now: float | None = None,
    ) -> str:
        """A new single-use link token; older unused ones of the same purpose stop working."""
        now = time.time() if now is None else now
        token = new_token()
        with self._tx() as db:
            db.execute(
                self._q(
                    "DELETE FROM {s}login_tokens WHERE user_id = ? AND purpose = ? AND used IS NULL"
                ),
                (user_id, purpose),
            )
            db.execute(
                self._q(
                    "INSERT INTO {s}login_tokens (token_sha256, user_id, purpose, created,"
                    " expires) VALUES (?, ?, ?, ?, ?)"
                ),
                (token_digest(token), user_id, purpose, now, now + ttl_s),
            )
            self._event(db, user_id, "system", f"link:{purpose}", now)
        return token

    def redeem_token(
        self, token: str, session_ttl_s: float, *, now: float | None = None
    ) -> Redeemed | None:
        """Use a link token once: a new session for its approved user, or None (unknown, used,
        expired, or the user is no longer approved). The token is spent either way."""
        now = time.time() if now is None else now
        with self._tx() as db:
            row = db.execute(
                self._q(
                    "UPDATE {s}login_tokens SET used = ?"
                    " WHERE token_sha256 = ? AND used IS NULL AND expires > ? RETURNING user_id"
                ),
                (now, token_digest(token), now),
            ).fetchone()
            if row is None:
                return None
            user_id = int(row[0])
            user = self._user_row(
                db.execute(
                    self._q(f"SELECT {_USER_COLUMNS} FROM {{s}}users WHERE id = ?"), (user_id,)
                ).fetchone()
            )
            if user is None or user.status != "approved":
                return None
            session = new_token()
            expires = now + session_ttl_s
            db.execute(
                self._q(
                    "INSERT INTO {s}sessions (token_sha256, user_id, created, expires, last_seen)"
                    " VALUES (?, ?, ?, ?, ?)"
                ),
                (token_digest(session), user_id, now, expires, now),
            )
            db.execute(self._q("UPDATE {s}users SET last_seen = ? WHERE id = ?"), (now, user_id))
            self._event(db, user_id, f"user:{user_id}", "signed-in", now)
        return Redeemed(session_token=session, expires=expires, user=user)

    def session_user(self, token: str, *, now: float | None = None) -> UserRow | None:
        """The user behind a live session (whatever their status; the caller decides), or
        None. ``last_seen`` moves at most once a minute, to keep requests read-mostly."""
        now = time.time() if now is None else now
        digest = token_digest(token)
        with self._tx() as db:
            row = db.execute(
                self._q(
                    "SELECT user_id, last_seen FROM {s}sessions"
                    " WHERE token_sha256 = ? AND expires > ?"
                ),
                (digest, now),
            ).fetchone()
            if row is None:
                return None
            user_id, seen = int(row[0]), float(row[1])
            if now - seen >= 60:
                db.execute(
                    self._q("UPDATE {s}sessions SET last_seen = ? WHERE token_sha256 = ?"),
                    (now, digest),
                )
                db.execute(
                    self._q("UPDATE {s}users SET last_seen = ? WHERE id = ?"), (now, user_id)
                )
            return self._user_row(
                db.execute(
                    self._q(f"SELECT {_USER_COLUMNS} FROM {{s}}users WHERE id = ?"), (user_id,)
                ).fetchone()
            )

    def delete_session(self, token: str) -> None:
        with self._tx() as db:
            db.execute(
                self._q("DELETE FROM {s}sessions WHERE token_sha256 = ?"), (token_digest(token),)
            )

    def record_event(
        self, user_id: int | None, actor: str, action: str, *, now: float | None = None
    ) -> None:
        with self._tx() as db:
            self._event(db, user_id, actor, action, time.time() if now is None else now)

    def events(self, user_id: int | None = None) -> list[tuple[int | None, str, str, float]]:
        sql, params = "SELECT user_id, actor, action, at FROM {s}events", ()
        if user_id is not None:
            sql, params = sql + " WHERE user_id = ?", (user_id,)
        with self._tx() as db:
            rows = db.execute(self._q(sql + " ORDER BY id"), params).fetchall()
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    # --- per-user budgets (12.4): reserve, run, settle ---------------------------------------
    #
    # Every method locks the user's row before the reservation's, so two of them cannot
    # deadlock, and a reservation's row is what makes ending it once-only: whoever deletes it
    # moves the money, and a second settle or release finds nothing to do.

    def reserve(
        self, reservation_id: str, user_id: int, micros: int, *, now: float | None = None
    ) -> Reservation:
        """Hold ``micros`` of the user's budget for one run, if they are approved, have no
        other run in flight and what is left covers it."""
        now = time.time() if now is None else now
        with self._tx() as db:
            user = self._user_row(
                db.execute(
                    self._q(
                        f"SELECT {_USER_COLUMNS} FROM {{s}}users WHERE id = ?" + self._for_update
                    ),
                    (user_id,),
                ).fetchone()
            )
            if user is None or user.status != "approved":
                return Reservation("not-approved")
            active = db.execute(
                self._q("SELECT 1 FROM {s}reservations WHERE user_id = ?"), (user_id,)
            ).fetchone()
            if active:
                return Reservation("busy", user.remaining_micros)
            if user.remaining_micros < micros:
                return Reservation("exhausted", user.remaining_micros)
            db.execute(
                self._q("UPDATE {s}users SET reserved_micros = reserved_micros + ? WHERE id = ?"),
                (micros, user_id),
            )
            db.execute(
                self._q(
                    "INSERT INTO {s}reservations (id, user_id, micros, started) VALUES (?, ?, ?, ?)"
                ),
                (reservation_id, user_id, micros, now),
            )
        return Reservation("ok", user.remaining_micros)

    def _end_reservation(self, db: Any, reservation_id: str) -> tuple[int, int] | None:
        """Delete the reservation and give its hold back: (user id, micros held), or None when
        it has already ended."""
        row = db.execute(
            self._q("SELECT user_id FROM {s}reservations WHERE id = ?"), (reservation_id,)
        ).fetchone()
        if row is None:
            return None
        user_id = int(row[0])
        db.execute(
            self._q("SELECT 1 FROM {s}users WHERE id = ?" + self._for_update), (user_id,)
        ).fetchone()
        gone = db.execute(
            self._q("DELETE FROM {s}reservations WHERE id = ? RETURNING micros"),
            (reservation_id,),
        ).fetchone()
        if gone is None:  # another call ended it while this one waited for the lock
            return None
        held = int(gone[0])
        db.execute(
            self._q("UPDATE {s}users SET reserved_micros = reserved_micros - ? WHERE id = ?"),
            (held, user_id),
        )
        return user_id, held

    def release(self, reservation_id: str) -> None:
        """Give a reservation back at no charge: nothing ran."""
        with self._tx() as db:
            self._end_reservation(db, reservation_id)

    def settle(
        self,
        reservation_id: str,
        *,
        micros: int,
        kind: Literal["run", "turn", "expired"],
        at_least_reserve: bool = False,
        trace_id: str | None = None,
        now: float | None = None,
    ) -> int | None:
        """End a reservation with what the run cost: the user's spend, the day's spend and a
        ledger row, in one transaction. ``at_least_reserve`` is for a cost that is not fully
        known. Returns what was charged, or None when it had already ended (safe to retry)."""
        now = time.time() if now is None else now
        with self._tx() as db:
            ended = self._end_reservation(db, reservation_id)
            if ended is None:
                return None
            user_id, held = ended
            charged = max(micros, held) if at_least_reserve else micros
            db.execute(
                self._q("UPDATE {s}users SET spent_micros = spent_micros + ? WHERE id = ?"),
                (charged, user_id),
            )
            db.execute(
                self._q(
                    "INSERT INTO {s}ledger (user_id, kind, micros, trace_id, actor, at)"
                    " VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (user_id, kind, charged, trace_id, "system", now),
            )
            if charged:
                self._add_spend(db, charged, now)
        return charged

    def expire_reservations(self, older_than_s: float, *, now: float | None = None) -> int:
        """Settle at their full reserve the reservations of runs that never came back (a
        crash, a lost database connection). Returns how many."""
        now = time.time() if now is None else now
        with self._tx() as db:
            stale = [
                r[0]
                for r in db.execute(
                    self._q("SELECT id FROM {s}reservations WHERE started < ?"),
                    (now - older_than_s,),
                ).fetchall()
            ]
        settled = [
            self.settle(i, micros=0, kind="expired", at_least_reserve=True, now=now) for i in stale
        ]
        return sum(charged is not None for charged in settled)

    def ledger(self, user_id: int) -> list[LedgerRow]:
        with self._tx() as db:
            rows = db.execute(
                self._q(
                    "SELECT user_id, kind, micros, trace_id, actor, at FROM {s}ledger"
                    " WHERE user_id = ? ORDER BY id"
                ),
                (user_id,),
            ).fetchall()
        return [LedgerRow(*r) for r in rows]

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

    def _lock_places(self, db: Any) -> None:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (_PLACES_LOCK,))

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
