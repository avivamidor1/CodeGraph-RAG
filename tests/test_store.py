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


# --- users, magic links and sessions (12.3) ---------------------------------------------


def test_an_access_request_makes_one_pending_user(store) -> None:
    assert store.request_access("a@x.io", budget_micros=300_000, max_pending=5) == "created"
    assert store.request_access("a@x.io", budget_micros=300_000, max_pending=5) == "exists"
    user = store.user_by_email("a@x.io")
    assert user is not None and (user.status, user.role) == ("pending", "user")
    assert (user.budget_micros, user.spent_micros, user.remaining_micros) == (300_000, 0, 300_000)
    assert store.users("pending") == [user] and store.users("approved") == []
    assert [e[2] for e in store.events(user.id)] == ["requested"]


def test_requests_past_the_pending_cap_store_nothing(store) -> None:
    for i in range(2):
        assert store.request_access(f"u{i}@x.io", budget_micros=1, max_pending=2) == "created"
    assert store.request_access("late@x.io", budget_micros=1, max_pending=2) == "full"
    assert store.user_by_email("late@x.io") is None
    assert "request-dropped:pending-cap" in [e[2] for e in store.events()]


def test_parallel_requests_for_one_address_make_one_user(store) -> None:
    results: list[str] = []
    lock = threading.Lock()

    def ask() -> None:
        outcome = store.request_access("same@x.io", budget_micros=1, max_pending=50)
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("created") == 1 and results.count("exists") == 7
    assert len(store.users()) == 1


def test_the_admin_is_created_or_promoted(store) -> None:
    admin = store.ensure_admin("boss@x.io", budget_micros=1_000_000)
    assert (admin.role, admin.status) == ("admin", "approved")
    assert store.ensure_admin("boss@x.io", budget_micros=5).id == admin.id  # idempotent
    store.request_access("p@x.io", budget_micros=1, max_pending=5)
    promoted = store.ensure_admin("p@x.io", budget_micros=1)
    assert (promoted.role, promoted.status) == ("admin", "approved")


def test_a_link_works_once_for_an_approved_user(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    token = store.issue_token(user.id, "approval", ttl_s=60, now=1000.0)
    assert len(token) >= 40
    redeemed = store.redeem_token(token, session_ttl_s=3600, now=1010.0)
    assert redeemed is not None and redeemed.user.id == user.id
    assert redeemed.expires == 1010.0 + 3600
    assert store.redeem_token(token, session_ttl_s=3600, now=1011.0) is None  # used
    assert store.session_user(redeemed.session_token, now=1020.0).id == user.id
    assert store.session_user(redeemed.session_token, now=1010.0 + 3601) is None  # expired
    assert store.session_user("not-a-session") is None


def test_links_expire_and_a_newer_one_cancels_the_older(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    old = store.issue_token(user.id, "sign-in", ttl_s=60, now=1000.0)
    new = store.issue_token(user.id, "sign-in", ttl_s=60, now=1001.0)
    assert store.redeem_token(old, 3600, now=1002.0) is None  # cancelled by the newer
    assert store.redeem_token(new, 3600, now=1062.0) is None  # expired
    other = store.issue_token(user.id, "approval", ttl_s=60, now=1003.0)
    store.issue_token(user.id, "sign-in", ttl_s=60, now=1004.0)  # another purpose
    assert store.redeem_token(other, 3600, now=1005.0) is not None


def test_only_digests_of_tokens_are_stored(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    token = store.issue_token(user.id, "sign-in", ttl_s=60)
    session = store.redeem_token(token, 3600).session_token
    with store._tx() as db:
        kept = [r[0] for r in db.execute(store._q("SELECT token_sha256 FROM {s}login_tokens"))] + [
            r[0] for r in db.execute(store._q("SELECT token_sha256 FROM {s}sessions"))
        ]
    assert token not in kept and session not in kept
    assert all(len(k) == 64 for k in kept)


def test_a_link_of_a_user_no_longer_approved_opens_nothing(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    token = store.issue_token(user.id, "approval", ttl_s=60)
    with store._tx() as db:  # as if the status changed by hand, keeping the link
        db.execute(store._q("UPDATE {s}users SET status = 'rejected' WHERE id = ?"), (user.id,))
    assert store.redeem_token(token, 3600) is None


def test_revoking_ends_sessions_and_links_at_once(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    session = store.redeem_token(store.issue_token(user.id, "sign-in", 60), 3600).session_token
    pending_link = store.issue_token(user.id, "approval", 60)
    revoked = store.set_status(user.id, "revoked", actor="user:1")
    assert revoked is not None and revoked.status == "revoked"
    assert store.session_user(session) is None
    assert store.redeem_token(pending_link, 3600) is None
    assert store.set_status(999_999, "revoked", actor="x") is None
    assert [e[2] for e in store.events(user.id)][-1] == "revoked"


def test_parallel_redeems_of_one_link_make_one_session(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    token = store.issue_token(user.id, "sign-in", 60)
    results = []
    lock = threading.Lock()

    def redeem() -> None:
        found = store.redeem_token(token, 3600)
        with lock:
            results.append(found)

    threads = [threading.Thread(target=redeem) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(r is not None for r in results) == 1


def test_signing_out_deletes_the_session(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    session = store.redeem_token(store.issue_token(user.id, "sign-in", 60), 3600).session_token
    store.delete_session(session)
    assert store.session_user(session) is None


def test_deleting_a_user_deletes_their_links_sessions_and_events(store) -> None:
    user = store.create_user("a@x.io", status="approved", budget_micros=1, actor="admin")
    session = store.redeem_token(store.issue_token(user.id, "sign-in", 60), 3600).session_token
    with store._tx() as db:
        db.execute(store._q("DELETE FROM {s}users WHERE id = ?"), (user.id,))
    assert store.session_user(session) is None
    assert store.events(user.id) == []


# --- per-user budgets (12.4) ---------------------------------------------------------------

RESERVE = 30_000


def funded(store, email: str = "a@x.io", budget_micros: int = 300_000):
    return store.create_user(email, status="approved", budget_micros=budget_micros, actor="admin")


def test_a_run_reserves_then_settles_its_real_cost(store) -> None:
    user = funded(store)
    assert store.reserve("r1", user.id, RESERVE).outcome == "ok"
    held = store.user(user.id)
    assert (held.spent_micros, held.reserved_micros, held.remaining_micros) == (0, 30_000, 270_000)
    assert store.settle("r1", micros=2_500, kind="run", trace_id="t1", now=1000.0) == 2_500
    after = store.user(user.id)
    assert (after.spent_micros, after.reserved_micros) == (2_500, 0)
    (row,) = store.ledger(user.id)
    assert (row.kind, row.micros, row.trace_id, row.at) == ("run", 2_500, "t1", 1000.0)
    assert store.spent_today(now=1000.0) == pytest.approx(0.0025)  # the day's cap counts it too


def test_a_reservation_ends_only_once(store) -> None:
    user = funded(store)
    store.reserve("r1", user.id, RESERVE)
    assert store.settle("r1", micros=1_000, kind="run") == 1_000
    assert store.settle("r1", micros=1_000, kind="run") is None  # a retry charges nothing
    store.release("r1")
    after = store.user(user.id)
    assert (after.spent_micros, after.reserved_micros) == (1_000, 0)
    assert len(store.ledger(user.id)) == 1


def test_a_release_charges_nothing(store) -> None:
    user = funded(store)
    store.reserve("r1", user.id, RESERVE)
    store.release("r1")
    assert store.user(user.id).remaining_micros == 300_000
    assert store.ledger(user.id) == [] and store.spent_today() == 0.0


def test_an_unknown_cost_is_charged_at_the_reserve_or_the_known_part(store) -> None:
    user = funded(store)
    store.reserve("r1", user.id, RESERVE)
    assert store.settle("r1", micros=200, kind="turn", at_least_reserve=True) == RESERVE
    store.reserve("r2", user.id, RESERVE)
    assert store.settle("r2", micros=50_000, kind="turn", at_least_reserve=True) == 50_000


def test_reserve_refuses_a_second_run_an_empty_budget_and_the_unapproved(store) -> None:
    user = funded(store, budget_micros=40_000)
    assert store.reserve("r1", user.id, RESERVE).outcome == "ok"
    # busy, not exhausted: the money is only held, and waiting does help
    assert store.reserve("r2", user.id, RESERVE).outcome == "busy"
    store.settle("r1", micros=10_000, kind="run")
    assert store.reserve("r3", user.id, RESERVE).outcome == "ok"  # exactly the reserve is left
    store.settle("r3", micros=35_000, kind="run")  # dearer than the reserve: charged in full
    refused = store.reserve("r4", user.id, RESERVE)
    assert (refused.outcome, refused.remaining_micros) == ("exhausted", -5_000)
    store.set_status(user.id, "revoked", actor="admin")
    assert store.reserve("r5", user.id, RESERVE).outcome == "not-approved"
    assert store.reserve("r6", 999_999, RESERVE).outcome == "not-approved"
    assert store.user(user.id).reserved_micros == 0


def test_a_run_in_flight_when_its_user_is_revoked_is_still_charged(store) -> None:
    user = funded(store)
    store.reserve("r1", user.id, RESERVE)
    store.set_status(user.id, "revoked", actor="admin")
    assert store.settle("r1", micros=2_000, kind="run") == 2_000
    assert store.user(user.id).spent_micros == 2_000


def _parallel(count: int, work) -> list:
    results, errors, lock = [], [], threading.Lock()
    gate = threading.Barrier(count)

    def run(i: int) -> None:
        gate.wait()
        try:
            found = work(i)
        except Exception as exc:
            with lock:
                errors.append(exc)
        else:
            with lock:
                results.append(found)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    return results


def test_of_parallel_reservations_one_wins(store) -> None:
    user = funded(store)
    found = _parallel(8, lambda i: store.reserve(f"r{i}", user.id, RESERVE).outcome)
    assert sorted(found) == ["busy"] * 7 + ["ok"]
    assert store.user(user.id).reserved_micros == RESERVE


def test_of_parallel_settles_one_charges(store) -> None:
    user = funded(store)
    store.reserve("r1", user.id, RESERVE)
    found = _parallel(6, lambda i: store.settle("r1", micros=1_000, kind="run"))
    assert [f for f in found if f is not None] == [1_000]
    assert store.user(user.id).spent_micros == 1_000


def test_parallel_users_and_runs_never_overspend(store) -> None:
    """Ten users (the demo's cap), each hammering from two threads until refused."""
    users = [funded(store, f"u{i}@x.io", budget_micros=100_000) for i in range(10)]

    def spend(i: int) -> None:
        user = users[i % 10]
        for n in range(200):
            outcome = store.reserve(f"{i}-{n}", user.id, RESERVE).outcome
            if outcome == "ok":
                store.settle(f"{i}-{n}", micros=RESERVE, kind="run")
            elif outcome == "exhausted":
                return
            time.sleep(0.001)

    _parallel(20, spend)
    for user in users:
        after = store.user(user.id)
        assert (after.spent_micros, after.reserved_micros) == (90_000, 0)
        assert sum(r.micros for r in store.ledger(user.id)) == after.spent_micros
    assert store.spent_today() == pytest.approx(0.9)


def test_lost_reservations_expire_at_the_reserve(store) -> None:
    lost, live = funded(store, "lost@x.io"), funded(store, "live@x.io")
    store.reserve("old", lost.id, RESERVE, now=1_000.0)
    store.reserve("new", live.id, RESERVE, now=1_700.0)
    assert store.expire_reservations(720, now=1_800.0) == 1
    after = store.user(lost.id)
    assert (after.spent_micros, after.reserved_micros) == (RESERVE, 0)
    assert [(r.kind, r.micros) for r in store.ledger(lost.id)] == [("expired", RESERVE)]
    assert store.user(live.id).reserved_micros == RESERVE  # still running
    assert store.settle("old", micros=2_000, kind="run") is None  # it came back too late
    assert store.expire_reservations(720, now=1_800.0) == 0


def test_deleting_a_user_deletes_their_reservations_and_ledger(store) -> None:
    user = funded(store)
    store.reserve("r1", user.id, RESERVE)
    store.settle("r1", micros=1, kind="run")
    store.reserve("r2", user.id, RESERVE)
    with store._tx() as db:
        db.execute(store._q("DELETE FROM {s}users WHERE id = ?"), (user.id,))
    assert store.ledger(user.id) == []
    assert store.settle("r2", micros=1, kind="run") is None


def test_an_email_error_is_kept_and_cleared(store) -> None:
    user = funded(store)
    store.set_email_error(user.id, None)  # nothing to clear
    store.set_email_error(user.id, "Resend answered 403")
    store.set_email_error(user.id, "Resend answered 403")  # the same again: one event
    assert store.user(user.id).email_error == "Resend answered 403"
    assert [e[2] for e in store.events(user.id)].count("email-failed") == 1
    store.set_email_error(user.id, None)
    assert store.user(user.id).email_error is None


# --- the admin's operations (12.6) ---------------------------------------------------------


def waiting(store, email: str):
    store.request_access(email, budget_micros=300_000, max_pending=100)
    return store.user_by_email(email)


def test_approving_takes_a_place_until_none_is_left(store) -> None:
    store.ensure_admin("boss@x.io", budget_micros=1)  # does not count
    a, b, c = (waiting(store, f"{n}@x.io") for n in "abc")
    outcome, user = store.approve(user_id=a.id, max_users=2, actor="user:1")
    assert (outcome, user.status) == ("approved", "approved") and user.decided is not None
    assert store.approve(user_id=a.id, max_users=2, actor="t")[0] == "unchanged"
    assert store.approve(invite=("d@x.io", 5), max_users=2, actor="t")[1].budget_micros == 5
    assert store.approve(user_id=b.id, max_users=2, actor="t")[0] == "full"
    assert store.approve(invite=("e@x.io", 5), max_users=2, actor="t") == ("full", None)
    assert store.user_by_email("e@x.io") is None and store.user(b.id).status == "pending"
    store.set_status(a.id, "revoked", actor="t")
    assert store.approve(invite=("c@x.io", 5), max_users=2, actor="t")[1].id == c.id  # waiting
    assert store.user(c.id).budget_micros == 300_000
    assert store.approve(user_id=a.id, max_users=9, actor="t", only_from="pending")[0] == (
        "unchanged"
    )
    assert store.approve(user_id=99_999, max_users=9, actor="t") == ("missing", None)
    assert [e[1:3] for e in store.events(a.id)][1] == ("user:1", "approved")


def test_parallel_approvals_cannot_share_the_last_place(store) -> None:
    ids = [waiting(store, f"u{i}@x.io").id for i in range(5)]

    def work(i: int) -> str:
        if i < 5:
            return store.approve(user_id=ids[i], max_users=3, actor="t")[0]
        return store.approve(invite=(f"new{i}@x.io", 1), max_users=3, actor="t")[0]

    assert sorted(_parallel(10, work)) == ["approved"] * 3 + ["full"] * 7
    assert len(store.users("approved")) == 3


def test_a_status_changes_only_from_the_one_expected(store) -> None:
    user = waiting(store, "a@x.io")
    assert store.set_status(user.id, "revoked", actor="t", only_from="approved") is None
    assert store.user(user.id).status == "pending"
    assert store.set_status(user.id, "rejected", actor="t", only_from="pending") is not None


def test_budget_changes_agree_with_the_ledger(store) -> None:
    user = funded(store)
    store.reserve("r1", user.id, RESERVE)
    store.settle("r1", micros=9_000, kind="run")
    assert store.change_budget(user.id, "add", 100_000, actor="cli").budget_micros == 400_000
    assert store.change_budget(user.id, "set", 50_000, actor="cli").budget_micros == 50_000
    after = store.change_budget(user.id, "reset-spent", actor="cli")
    assert (after.budget_micros, after.spent_micros) == (50_000, 0)
    rows = store.ledger(user.id)
    assert [(r.kind, r.micros) for r in rows] == [
        ("run", 9_000),
        ("grant", 100_000),
        ("set", -350_000),
        ("reset", -9_000),
    ]
    budget = sum(r.micros for r in rows if r.kind in ("grant", "set"))
    assert 300_000 + budget == after.budget_micros
    assert sum(r.micros for r in rows if r.kind not in ("grant", "set")) == after.spent_micros
    assert store.change_budget(99_999, "add", 1, actor="cli") is None


def test_deleting_removes_everything_but_not_while_a_question_runs(store) -> None:
    user, other = funded(store), funded(store, "b@x.io")
    mine = store.create_conversation(user.owner, 60)
    theirs = store.create_conversation(other.owner, 60)
    store.record_trace("t1", user.owner)
    store.reserve("r1", user.id, RESERVE)
    assert store.delete_user(user.id, actor="cli") == "busy"
    store.settle("r1", micros=1, kind="run")
    assert store.delete_user(user.id, actor="cli") == "deleted"
    assert store.delete_user(user.id, actor="cli") == "missing"
    assert store.user(user.id) is None and store.trace_owner("t1") is None
    assert store.conversation(mine.id, user.owner) is None
    assert store.conversation(theirs.id, other.owner) is not None
    assert (None, "cli", f"deleted:user:{user.id}") in [e[:3] for e in store.events()]


def test_only_the_configured_address_is_admin(store) -> None:
    old = store.ensure_admin("old@x.io", budget_micros=1)
    new = store.ensure_admin("new@x.io", budget_micros=1)
    assert (store.user(old.id).role, new.role) == ("user", "admin")
