"""Stage 10.5: keys, rate limits, the daily budget, run slots, deadlines, the index watcher,
the body cap, security headers and draining at shutdown."""

import asyncio
import json
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from codegraph.api.app import create_app
from codegraph.api.auth import check_auth_settings, find_key, hash_key, is_loopback
from codegraph.api.convert import Served
from codegraph.api.errors import ProblemError
from codegraph.api.limits import RateLimiter, RunSlots, seconds_to_midnight, utc_day
from codegraph.api.state import ServingState
from codegraph.api.store import SqliteStore
from codegraph.config import Settings
from codegraph.config.settings import ApiKeyEntry
from codegraph.graph.tools import GraphToolkit
from codegraph.incremental import run_index_update
from codegraph.serving.bundle import open_served, write_bundle
from codegraph.target import ServeConfigError
from tests.test_api import (
    KEY,
    QUESTION,
    FakeAgent,
    api_settings,
    build_served,
    build_upstream,
    is_problem,
    make_client,
    sse_events,
)
from tests.test_incremental import LIVE, make_embedder
from tests.test_serving_bundle import served_at_v3

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory):
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


UI_KEY = "cgk_ui-key"
METRICS_KEY = "cgk_metrics-key"
KEYS = [
    ApiKeyEntry(id="tester", sha256=hash_key(KEY), kind="client"),
    ApiKeyEntry(id="web", sha256=hash_key(UI_KEY), kind="ui"),
    ApiKeyEntry(id="prom", sha256=hash_key(METRICS_KEY), kind="metrics"),
]


class SlowAgent(FakeAgent):
    """Blocks in its first node until ``release`` is set (or ``sleep_s`` passes)."""

    def __init__(self, sleep_s: float | None = None) -> None:
        super().__init__()
        self.release = threading.Event()
        self.started = threading.Event()
        self.finished = threading.Event()
        self.sleep_s = sleep_s

    def stream(self, question: str, options: Any = None, *, trace_attributes: Any = None):
        self.started.set()
        if self.sleep_s is not None:
            time.sleep(self.sleep_s)
        else:
            self.release.wait(10)
        yield from super().stream(question, options, trace_attributes=trace_attributes)
        self.finished.set()


def wait_until(check, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def ask(client: TestClient, **headers: str):
    return client.post("/v1/ask", json={"question": QUESTION}, headers=headers)


# --- keys --------------------------------------------------------------------------------


def test_every_v1_route_needs_a_valid_key(served) -> None:
    client, agent = make_client(served, key=None, app_api_keys=KEYS)
    with client:
        for method, path in (
            ("post", "/v1/ask"),
            ("post", "/v1/ask/stream"),
            ("get", "/v1/index"),
            ("get", "/v1/source?path=pkg/a.py&start=1&end=1"),
            ("get", "/v1/chunks/pkg.a.f"),
            ("get", "/v1/graph/neighbors/pkg.a.f"),
            ("post", "/v1/feedback"),
        ):
            body = {"json": {"question": QUESTION}} if method == "post" else {}
            response = getattr(client, method)(path, **body)
            is_problem(response, 401, "unauthorized")
            assert response.headers["www-authenticate"].startswith("Bearer")
        wrong = client.post(
            "/v1/ask", json={"question": QUESTION}, headers={"Authorization": "Bearer nope"}
        )
        is_problem(wrong, 401, "unauthorized")
        metrics = ask(client, Authorization=f"Bearer {METRICS_KEY}")
        is_problem(metrics, 403, "forbidden")
        assert client.get("/healthz").status_code == 200  # no key needed
        assert client.get("/readyz").status_code == 200
        assert ask(client, Authorization=f"Bearer {UI_KEY}").status_code == 200
    assert len(agent.calls) == 1
    assert agent.calls[0]["trace_attributes"]["user_id"] == "web"


def test_find_key_compares_digests() -> None:
    assert find_key(KEYS, KEY).id == "tester"
    assert find_key(KEYS, UI_KEY).kind == "ui"
    assert find_key(KEYS, KEY + "x") is None and find_key([], KEY) is None


def test_unsafe_configurations_refuse_to_start(served) -> None:
    base = served[0]

    def starts(**changes: Any) -> None:
        app = create_app(api_settings(base, **changes), loader=lambda: None, client=served[1])
        with TestClient(app):
            pass

    with pytest.raises(ServeConfigError, match="loopback"):
        starts(app_auth="off", app_host="0.0.0.0")
    with pytest.raises(ServeConfigError, match="no client or ui key"):
        starts(app_api_keys=[])
    with pytest.raises(ServeConfigError, match="no client or ui key"):
        starts(app_api_keys=[KEYS[2]])
    with pytest.raises(ServeConfigError, match="same id"):
        starts(app_api_keys=[KEYS[0], KEYS[0]])
    with pytest.raises(ServeConfigError, match="QDRANT_COLLECTION"):
        starts(serve_collection=base.qdrant_collection)
    for host in ("127.0.0.1", "::1", "localhost"):
        assert is_loopback(host)
    for host in ("0.0.0.0", "10.0.0.5", "example.com"):
        assert not is_loopback(host)


def test_auth_off_on_loopback_makes_everyone_anonymous(served) -> None:
    client, agent = make_client(served, key=None, app_auth="off", app_host="127.0.0.1")
    with client:
        assert ask(client).status_code == 200
    assert agent.calls[0]["trace_attributes"]["user_id"] == "anonymous"
    check_auth_settings(Settings(_env_file=None, app_auth="off", app_host="::1"))


# --- rate limits and the budget ------------------------------------------------------------


def test_the_rate_limit_counts_each_key_and_each_end_user(served) -> None:
    client, _ = make_client(served, app_api_keys=KEYS, app_rate_limit_per_minute=2)
    ui = f"Bearer {UI_KEY}"
    with client:
        assert ask(client).status_code == 200
        assert ask(client).status_code == 200
        limited = ask(client)
        body = is_problem(limited, 429, "rate-limited")
        assert 1 <= int(limited.headers["retry-after"]) <= 30 and body["retry_after"]
        # Other callers are counted apart: the ui key per end user.
        for user in ("alice", "alice", "bob", "bob"):
            assert ask(client, Authorization=ui, **{"X-End-User": user}).status_code == 200
        is_problem(ask(client, Authorization=ui, **{"X-End-User": "alice"}), 429, "rate-limited")
        bad = ask(client, Authorization=ui, **{"X-End-User": "no spaces please"})
        is_problem(bad, 422, "invalid-request")
        # A client key's X-End-User is ignored: it cannot dodge its own limit.
        is_problem(ask(client, **{"X-End-User": "carol"}), 429, "rate-limited")


def test_the_bucket_refills() -> None:
    now = [0.0]
    limiter = RateLimiter(6, clock=lambda: now[0])  # one every 10 s
    for _ in range(6):
        limiter.take("k")
    with pytest.raises(ProblemError) as refused:
        limiter.take("k")
    assert refused.value.kind == "rate-limited" and refused.value.retry_after == 10
    now[0] = 10.0
    limiter.take("k")
    limiter.take("other")


def test_the_daily_budget_counts_every_answer_and_survives_restarts(served, tmp_path) -> None:
    db = tmp_path / "app.sqlite"
    store = SqliteStore(db)
    store.add_spend(0.97)
    app = create_app(
        api_settings(served[0], app_daily_budget_usd=0.99, app_run_cost_reserve_usd=0.02),
        loader=_loader(served, FakeAgent()),
        store=store,
        client=served[1],
        langfuse=None,
    )
    with TestClient(app, headers={"Authorization": f"Bearer {KEY}"}) as c:
        assert ask(c).status_code == 200  # 0.97 + 0.02 reserve fits a $0.99 budget
        wait_until(lambda: store.spent_today() > 0.97)
        assert store.spent_today() == pytest.approx(0.973)
        refused = ask(c)  # 0.973 + 0.02 > 0.99
        body = is_problem(refused, 429, "budget-exhausted")
        assert int(refused.headers["retry-after"]) == body["retry_after"] <= 86_400
    assert SqliteStore(db).spent_today() == pytest.approx(0.973)  # in SQLite, not in memory
    assert SqliteStore(db).spent_today(now=time.time() + 86_400) == 0.0  # a new UTC day


def _loader(served, agent):
    _, _, index, toolkit, _ = served
    m = index.bundle.manifest

    def load() -> ServingState:
        return ServingState(
            agent=agent,
            served=Served(
                store=toolkit.store,
                chunks=toolkit.chunks,
                repo=m.repo,
                repo_url=m.repo_url,
                commit=m.commit,
                release=m.release,
            ),
            bundle=index.bundle,
            collection=LIVE,
        )

    return load


def test_time_helpers() -> None:
    assert utc_day(0) == "1970-01-01"
    assert seconds_to_midnight(86_400 - 10) == 10 and seconds_to_midnight(0) == 86_400


# --- run slots and deadlines ---------------------------------------------------------------


def test_past_the_slots_and_the_queue_a_question_is_refused(served) -> None:
    agent = SlowAgent()
    client, _ = make_client(
        served, agent, app_max_concurrent_runs=1, app_max_queued_runs=0, app_queue_timeout_s=5
    )
    with client:
        first: list[Any] = []
        thread = threading.Thread(target=lambda: first.append(ask(client)))
        thread.start()
        assert agent.started.wait(5)
        busy = ask(client)
        body = is_problem(busy, 503, "overloaded")
        assert "queue is full" in body["detail"] and busy.headers["retry-after"] == "5"
        agent.release.set()
        thread.join(5)
        assert first[0].status_code == 200
        wait_until(lambda: client.app.state.ctx.slots.running == 0)
        assert ask(client).status_code == 200  # the slot came back


def test_a_queued_question_waits_then_gives_up(served) -> None:
    agent = SlowAgent()
    client, _ = make_client(
        served, agent, app_max_concurrent_runs=1, app_max_queued_runs=1, app_queue_timeout_s=0.3
    )
    with client:
        thread = threading.Thread(target=lambda: ask(client))
        thread.start()
        assert agent.started.wait(5)
        started = time.monotonic()
        waited = ask(client)
        assert time.monotonic() - started >= 0.3
        assert "no run slot freed" in is_problem(waited, 503, "overloaded")["detail"]
        agent.release.set()
        thread.join(5)


def test_a_run_past_its_deadline_is_a_504_and_still_finishes(served, tmp_path) -> None:
    agent = SlowAgent(sleep_s=0.6)
    store = SqliteStore(tmp_path / "app.sqlite")
    app = create_app(
        api_settings(served[0], app_run_timeout_s=0.2),
        loader=_loader(served, agent),
        store=store,
        client=served[1],
    )
    with TestClient(app, headers={"Authorization": f"Bearer {KEY}"}) as client:
        late = ask(client)
        assert "0.2 s" in is_problem(late, 504, "run-timeout")["detail"]
        assert agent.finished.wait(5)
        wait_until(lambda: app.state.ctx.slots.running == 0)  # the slot came back
        wait_until(lambda: store.spent_today() > 0)  # and its cost was counted

        agent.finished.clear()
        stream = client.post("/v1/ask/stream", json={"question": QUESTION})
        events = sse_events(stream.text)
        assert events[-1]["event"] == "error"
        assert events[-1]["data"]["type"].endswith("/run-timeout")


def test_stream_refusals_come_before_the_stream(served) -> None:
    client, _ = make_client(served, app_rate_limit_per_minute=1)
    with client:
        first = client.post("/v1/ask/stream", json={"question": QUESTION})
        assert first.status_code == 200
        second = client.post("/v1/ask/stream", json={"question": QUESTION})
        is_problem(second, 429, "rate-limited")


def test_draining_refuses_new_runs_and_waits_for_running_ones() -> None:
    async def scenario() -> None:
        slots = RunSlots(1, max_queued=0, timeout_s=1)
        await slots.acquire()
        asyncio.get_running_loop().call_later(0.1, slots.release)
        assert await slots.drain(2.0) is True
        with pytest.raises(ProblemError, match="shutting down"):
            await slots.acquire()
        stuck = RunSlots(1, max_queued=0, timeout_s=1)
        await stuck.acquire()
        assert await stuck.drain(0.05) is False

    asyncio.run(scenario())


# --- the index watcher ----------------------------------------------------------------------


def test_the_watcher_follows_updates_and_swaps_bundles(upstream, tmp_path) -> None:
    settings, qdrant, commits = served_at_v3(upstream, tmp_path)
    write_bundle(settings, LIVE, client=qdrant)
    agent = FakeAgent()

    def load() -> ServingState:  # as load_serving_state, with the fake agent
        index = open_served(settings.model_copy(update={"serve_collection": LIVE}), qdrant)
        toolkit = GraphToolkit.from_settings(settings, search=False, target=index.target)
        m = index.bundle.manifest
        return ServingState(
            agent=agent,
            served=Served(
                store=toolkit.store,
                chunks=toolkit.chunks,
                repo=m.repo,
                repo_url=m.repo_url,
                commit=m.commit,
                release=m.release,
            ),
            bundle=index.bundle,
            collection=LIVE,
        )

    app = create_app(
        api_settings(settings), loader=load, store=SqliteStore(":memory:"), client=qdrant
    )
    with TestClient(app, headers={"Authorization": f"Bearer {KEY}"}) as client:
        ctx = app.state.ctx
        assert client.get("/v1/index").json()["commit"] == commits[3]

        qdrant.update_collection(LIVE, metadata={"update_in_progress": {"from": "a", "to": "b"}})
        ctx.refresh()
        is_problem(ask(client), 503, "index-updating")
        assert client.get("/readyz").json()["status"] == "updating"
        assert client.get("/v1/index").json()["state"] == "updating"
        qdrant.update_collection(LIVE, metadata={"update_in_progress": None})

        run_index_update(
            settings, to_ref="v5", collection=LIVE, embedder=make_embedder()[0], client=qdrant
        )
        ctx.refresh()  # a new commit, no bundle yet: unavailable, and says why
        body = is_problem(ask(client), 503, "index-unavailable")
        assert "no serving bundle" in body["detail"]
        assert client.get("/readyz").status_code == 503

        write_bundle(settings, LIVE, client=qdrant)
        ctx.refresh()  # swapped without a restart
        assert client.get("/readyz").status_code == 200
        assert client.get("/v1/index").json()["commit"] == commits[5]
        answer = ask(client).json()
        assert answer["index"]["commit"] == commits[5]
        assert answer["citations"][0]["source_url"].startswith("/v1/source")


def test_the_watcher_says_when_qdrant_is_gone(served) -> None:
    client, _ = make_client(served)
    with client:
        ctx = client.app.state.ctx
        ctx.client = QdrantClient(url="http://127.0.0.1:9", timeout=1, check_compatibility=False)
        ctx.refresh()
        body = is_problem(ask(client), 503, "index-unavailable")
        assert "Qdrant is not reachable" in body["detail"]
        assert client.get("/readyz").json()["checks"]["qdrant"].startswith("unreachable")


# --- body cap, headers, CORS, docs ----------------------------------------------------------


def test_a_large_body_is_refused(served) -> None:
    client, agent = make_client(served, app_max_body_bytes=2048)
    with client:
        big = client.post("/v1/ask", json={"question": "x" * 3000})
        is_problem(big, 413, "body-too-large")

        def chunks():
            yield json.dumps({"question": "y" * 1500}).encode()[:1000]
            yield b"y" * 2000

        chunked = client.post(
            "/v1/ask", content=chunks(), headers={"content-type": "application/json"}
        )
        is_problem(chunked, 413, "body-too-large")
    assert agent.calls == []


def test_security_headers_cors_and_docs(served) -> None:
    client, _ = make_client(served)
    with client:
        for path in ("/healthz", "/v1/index"):
            headers = client.get(path).headers
            assert headers["x-content-type-options"] == "nosniff"
            assert headers["x-frame-options"] == "DENY"
            assert "default-src 'none'" in headers["content-security-policy"]
        assert client.get("/v1/index").headers["cache-control"] == "no-store"
        assert "content-security-policy" not in client.get("/docs").headers
        preflight = client.options(
            "/v1/ask",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        assert "access-control-allow-origin" not in preflight.headers  # no CORS by default

    client, _ = make_client(served, app_cors_origins=["https://ui.example"], app_docs=False)
    with client:
        ok = client.options(
            "/v1/ask",
            headers={"Origin": "https://ui.example", "Access-Control-Request-Method": "POST"},
        )
        assert ok.headers["access-control-allow-origin"] == "https://ui.example"
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 200  # the contract stays public


def test_serve_key_prints_a_key_and_its_entry(capsys) -> None:
    from codegraph.cli import main

    assert main(["serve", "key", "--id", "web", "--kind", "ui"]) == 0
    lines = capsys.readouterr().out.splitlines()
    key = lines[0].rsplit(" ", 1)[1]
    entry = ApiKeyEntry.model_validate(json.loads(lines[-1]))
    assert entry.id == "web" and entry.kind == "ui" and entry.sha256 == hash_key(key)
    assert key.startswith("cgk_") and len(key) > 40
