"""The app store's contract, run on both backends (12.2).

SQLite always runs. Postgres runs when ``APP_TEST_DATABASE_URL`` names a database the tests
may create schemas in (CI starts a ``postgres`` service; locally, for example:
``docker run -d --rm --name codegraph-test-pg -e POSTGRES_PASSWORD=test
-e POSTGRES_DB=codegraph_test -p 127.0.0.1:55432:5432 postgres:17-alpine`` and
``APP_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/codegraph_test``). Each
test gets a schema of its own, dropped afterwards.
"""

import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator

import pytest

from codegraph.api.store import (
    PostgresStore,
    SqliteStore,
    StoreError,
    latest_migration,
    migrations,
    open_store,
    to_micros,
)
from codegraph.config import Settings

PG_URL = os.environ.get("APP_TEST_DATABASE_URL", "")
needs_pg = pytest.mark.skipif(not PG_URL, reason="APP_TEST_DATABASE_URL is not set")


@pytest.fixture
def pg_schema() -> Iterator[str]:
    import psycopg

    name = "test_" + secrets.token_hex(6)
    with psycopg.connect(PG_URL, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {name}")
    try:
        yield name
    finally:
        with psycopg.connect(PG_URL, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {name} CASCADE")


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_pg)])
def store(request, tmp_path) -> Iterator:
    if request.param == "sqlite":
        made = SqliteStore(tmp_path / "app.sqlite")
    else:
        made = PostgresStore(PG_URL, request.getfixturevalue("pg_schema"), max_size=12)
    try:
        yield made
    finally:
        made.close()


def test_amounts_are_micro_dollars_rounded_up() -> None:
    assert to_micros(0.003) == 3000  # float noise is not a micro-dollar
    assert to_micros(0.0000001) == 1  # any cost is at least one micro-dollar
    assert to_micros(0.30) == 300_000
    assert to_micros(0) == 0
    assert to_micros(-1.0) == 0


def test_migrations_are_numbered_once_per_backend() -> None:
    for dialect in ("sqlite", "postgres"):
        found = migrations(dialect)
        assert [m.version for m in found] == sorted({m.version for m in found})
        assert found[0].name == "app_state"
    assert latest_migration("postgres") >= latest_migration("sqlite")


def test_the_store_is_migrated_and_says_where_it_is(store) -> None:
    status = store.status()
    assert status.applied == status.latest >= 1
    assert "@" not in status.where and "test@" not in status.where  # never a user or password
    assert store.migrate() == []  # a second run applies nothing
    store.ping()


def test_spend_is_exact_and_per_utc_day(store) -> None:
    now = 1_800_000_000.0
    store.add_spend(0.97, now=now)
    store.add_spend(0.003, now=now)
    store.add_spend(0.0, now=now)  # nothing to add
    assert store.spent_today(now=now) == pytest.approx(0.973, abs=1e-12)
    assert store.spent_today(now=now + 86_400) == 0.0


def test_parallel_spend_loses_nothing(store) -> None:
    now = time.time()
    threads = [
        threading.Thread(target=lambda: [store.add_spend(0.001, now=now) for _ in range(5)])
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert store.spent_today(now=now) == pytest.approx(0.040, abs=1e-12)


def test_issued_traces_are_kept_for_a_day(store) -> None:
    store.record_trace("t1", "user:1", now=1000.0)
    assert store.trace_owner("t1", now=1000.0 + 3600) == "user:1"
    assert store.trace_owner("t1", now=1000.0 + 25 * 3600) is None
    store.record_trace("t1", "user:2", now=2000.0)  # issued again: the newest owner
    assert store.trace_owner("t1", now=2000.0) == "user:2"
    assert store.trace_owner("missing") is None


def test_conversations_belong_to_their_owner_and_expire(store) -> None:
    row = store.create_conversation("user:1", ttl_s=60, now=1000.0)
    assert row.id.startswith("conv_") and row.owner == "user:1"
    assert store.conversation(row.id, "user:1", now=1030.0) == row
    assert store.conversation(row.id, "user:2", now=1030.0) is None  # another owner's
    assert store.conversation(row.id, "user:1", now=1100.0) is None  # expired, and deleted
    assert store.turn_count(row.id) == 0
    assert store.conversation(row.id, "user:1", now=1030.0) is None  # gone for good


def test_turns_are_numbered_capped_and_deleted_with_their_conversation(store) -> None:
    row = store.create_conversation("user:1", ttl_s=3600)
    for n in (1, 2):
        assert (
            store.add_turn(
                row.id,
                question=f"q{n}",
                interpreted_as=f"standalone q{n}",
                answer={"answer": "ünïcode", "n": n},
                cited=("fastapi.FastAPI",),
                trace_id=f"t{n}",
                max_turns=2,
            )
            == n
        )
    full = store.add_turn(
        row.id, question="q3", interpreted_as="q3", answer={}, cited=(), trace_id=None, max_turns=2
    )
    assert full is None
    turns = store.turns(row.id)
    assert [t.n for t in turns] == [1, 2]
    assert turns[0].answer == {"answer": "ünïcode", "n": 1}
    assert turns[0].cited == ("fastapi.FastAPI",)
    store.delete_conversation(row.id)
    assert store.turns(row.id) == []  # the turns went with it
    assert (
        store.add_turn(
            row.id,
            question="q",
            interpreted_as="q",
            answer={},
            cited=(),
            trace_id=None,
            max_turns=5,
        )
        is None
    )


def test_parallel_turns_of_one_conversation_take_distinct_numbers(store) -> None:
    row = store.create_conversation("user:1", ttl_s=3600)
    numbers: list[int | None] = []
    lock = threading.Lock()

    def add(i: int) -> None:
        n = store.add_turn(
            row.id,
            question=f"q{i}",
            interpreted_as="q",
            answer={},
            cited=(),
            trace_id=None,
            max_turns=6,
        )
        with lock:
            numbers.append(n)

    threads = [threading.Thread(target=add, args=(i,)) for i in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(n for n in numbers if n is not None) == [1, 2, 3, 4, 5, 6]
    assert numbers.count(None) == 4  # past the cap


def test_a_stage_10_sqlite_file_is_converted_in_place(tmp_path) -> None:
    path = tmp_path / "app.sqlite"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE issued_traces (trace_id TEXT PRIMARY KEY, key_id TEXT NOT NULL,
          created REAL NOT NULL);
        CREATE TABLE spend (day TEXT PRIMARY KEY, usd REAL NOT NULL);
        CREATE TABLE conversations (id TEXT PRIMARY KEY, key_id TEXT NOT NULL,
          created REAL NOT NULL, expires REAL NOT NULL);
        CREATE TABLE turns (
          conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
          n INTEGER NOT NULL, question TEXT NOT NULL, interpreted_as TEXT NOT NULL,
          answer TEXT NOT NULL, cited TEXT NOT NULL, trace_id TEXT,
          created REAL NOT NULL, PRIMARY KEY (conversation_id, n));
        INSERT INTO spend VALUES ('2027-01-02', 0.973);
        INSERT INTO issued_traces VALUES ('t1', 'ui/visitor', 1000.0);
        INSERT INTO conversations VALUES ('conv_a', 'ui/visitor', 1000.0, 9e12);
        INSERT INTO turns VALUES ('conv_a', 1, 'q', 'q', '{"answer": "a"}', '[]', 't1', 1000.0);
        """
    )
    db.commit()
    db.close()

    store = SqliteStore(path)
    noon = 1798891200.0  # 2027-01-02 12:00 UTC
    assert store.spent_today(now=noon) == pytest.approx(0.973, abs=1e-12)
    assert store.trace_owner("t1", now=1000.0) == "ui/visitor"
    assert store.conversation("conv_a", "ui/visitor") is not None
    assert [t.answer for t in store.turns("conv_a")] == [{"answer": "a"}]
    store.delete_conversation("conv_a")  # foreign keys still cascade
    assert store.turns("conv_a") == []
    store.close()
    tables = {r[0] for r in sqlite3.connect(path).execute("SELECT name FROM sqlite_master")}
    assert not any(name.startswith("legacy_") for name in tables)


def test_open_store_uses_sqlite_without_a_database_url(tmp_path) -> None:
    store = open_store(Settings(_env_file=None, data_dir=tmp_path))
    try:
        assert isinstance(store, SqliteStore)
        assert store.status().where == str(tmp_path / "cache" / "app.sqlite")
    finally:
        store.close()


@needs_pg
def test_postgres_needs_its_schema_to_exist() -> None:
    with pytest.raises(StoreError, match="does not exist"):
        PostgresStore(PG_URL, "test_missing_" + secrets.token_hex(4))
    with pytest.raises(StoreError, match="lower case"):
        PostgresStore(PG_URL, "Bad-Name")


@needs_pg
def test_postgres_tables_have_row_level_security(pg_schema) -> None:
    import psycopg

    PostgresStore(PG_URL, pg_schema).close()
    with psycopg.connect(PG_URL) as conn:
        rows = conn.execute(
            "SELECT c.relname, c.relrowsecurity FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = %s AND c.relkind = 'r'",
            (pg_schema,),
        ).fetchall()
    assert {name for name, _ in rows} >= {"spend", "issued_traces", "conversations", "turns"}
    assert all(secured for _, secured in rows)


@needs_pg
def test_postgres_replicas_starting_together_migrate_once(pg_schema) -> None:
    opened: list[PostgresStore] = []
    errors: list[BaseException] = []

    def start() -> None:
        try:
            opened.append(PostgresStore(PG_URL, pg_schema, max_size=2))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert {s.status().applied for s in opened} == {latest_migration("postgres")}
    for made in opened:
        made.close()


@needs_pg
def test_open_store_uses_postgres_with_a_database_url(pg_schema) -> None:
    settings = Settings(_env_file=None, app_database_url=PG_URL, app_database_schema=pg_schema)
    store = open_store(settings)
    try:
        assert isinstance(store, PostgresStore)
        assert "test@" not in store.status().where  # the password is never shown
        assert pg_schema in store.status().where
    finally:
        store.close()
