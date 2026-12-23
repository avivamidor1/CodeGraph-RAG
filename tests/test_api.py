"""The API service (Stage 10.4), over a real serving bundle of the fixture repo and a fake
agent: the routes, the public answer, SSE, problems, request ids, and the contract file."""

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from codegraph.agent.models import AgentAnswer, Citation, NodeEvent, ToolCallRecord
from codegraph.api.app import create_app
from codegraph.api.auth import hash_key
from codegraph.api.contract import CONTRACT_PATH, differs
from codegraph.api.convert import Served, github_permalink
from codegraph.api.state import ServingState
from codegraph.api.store import SqliteStore
from codegraph.config.settings import ApiKeyEntry
from codegraph.graph.tools import GraphToolkit
from codegraph.serving.bundle import BundleError, open_served, write_bundle
from tests.test_incremental import LIVE
from tests.test_serving_bundle import served_at_v3

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

TRACE = "ab" * 16
QUESTION = "Who calls f?"


class FakeAgent:
    """Anything with ``Agent.stream``'s signature: two events, then an answer citing pkg.a.f
    with a graph tool call that returned the test that calls it."""

    def __init__(self, *, fail_after: int | None = None) -> None:
        self.fail_after = fail_after
        self.threads: list[int] = []
        self.calls: list[dict[str, Any]] = []

    def stream(self, question: str, options: Any = None, *, trace_attributes: Any = None):
        self.calls.append({"question": question, "trace_attributes": trace_attributes})
        events = [
            NodeEvent(node="route", summary={"route": "structural", "reason": "decided"}),
            NodeEvent(node="graph_search", elapsed_ms=12.5, summary={"pool": 1}),
        ]
        for i, event in enumerate(events):
            if self.fail_after is not None and i >= self.fail_after:
                raise RuntimeError("search failed: secret-ish internals")
            self.threads.append(threading.get_ident())
            yield event
        self.threads.append(threading.get_ident())
        yield AgentAnswer(
            question=question,
            answer="`test_f` calls it (pkg/a.py:7-9).",
            status="answered",
            citations=(
                Citation(
                    text="pkg/a.py:7-9",
                    file_path="pkg/a.py",
                    start_line=7,
                    end_line=9,
                    chunk_id="pkg.a.f",
                ),
            ),
            grounded=True,
            route="structural",
            route_confidence=0.9,
            nodes=("route", "graph_search"),
            tool_calls=(
                ToolCallRecord(
                    round=0,
                    tool="get_callers",
                    arguments={"name": "f"},
                    chunk_ids=("tests.test_a2.test_f",),
                ),
            ),
            chunk_ids=("pkg.a.f",),
            cost_usd=0.003,
            elapsed_ms=40.0,
            trace_id=TRACE,
            trace_url="http://localhost:3000/project/p/traces/" + TRACE,
        )


class FakeLangfuse:
    def __init__(self) -> None:
        self.scores: list[dict[str, Any]] = []

    def create_score(self, **kwargs: Any) -> None:
        self.scores.append(kwargs)

    def flush(self) -> None:
        pass


def build_upstream(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    from tests.test_ingestion_update import build_history, git

    root, commits = build_history(tmp_path_factory.mktemp("upstream") / "repo")
    for i, commit in enumerate(commits):
        git(root, "tag", f"v{i}", commit)
    return root, commits


def build_served(upstream, tmp_path_factory: pytest.TempPathFactory):
    """The fixture repo indexed at v3 in local Qdrant, bundled, and its graph and chunks."""
    settings, client, commits = served_at_v3(upstream, tmp_path_factory.mktemp("api"))
    write_bundle(settings, LIVE, client=client, release="v3")
    index = open_served(settings, client, LIVE)
    toolkit = GraphToolkit.from_settings(settings, search=False, target=index.target)
    return settings, client, index, toolkit, commits


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


KEY = "cgk_test-key"


def api_settings(settings, **changes: Any):
    """The fixture's settings serving ``live`` with one client key (and any changes)."""
    return settings.model_copy(
        update={
            "serve_collection": LIVE,
            "app_api_keys": [ApiKeyEntry(id="tester", sha256=hash_key(KEY), kind="client")],
            "app_index_poll_s": 3600.0,  # the tests call refresh() themselves
            **changes,
        }
    )


def make_client(
    served, agent=None, *, loader=None, langfuse=None, key: str | None = KEY, **changes: Any
) -> tuple[TestClient, Any]:
    settings, qdrant, index, toolkit, _ = served
    settings = api_settings(settings, **changes)
    agent = agent or FakeAgent()
    m = index.bundle.manifest

    def load() -> ServingState:
        return ServingState(
            agent=agent,
            served=Served(
                store=toolkit.store,
                chunks=toolkit.chunks,
                repo=m.repo,
                repo_url="https://github.com/acme/repo.git",
                commit=m.commit,
                release=m.release,
            ),
            bundle=index.bundle,
            collection=LIVE,
        )

    app = create_app(
        settings,
        loader=loader or load,
        store=SqliteStore(":memory:"),
        client=qdrant,
        langfuse=langfuse or FakeLangfuse(),
    )
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return TestClient(app, headers=headers), agent


def is_problem(response, status: int, kind: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["type"].endswith("/" + kind) and body["status"] == status
    assert body["request_id"] == response.headers["x-request-id"]
    assert "Traceback" not in response.text
    return body


def sse_events(text: str) -> list[dict[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        event: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            field, _, value = line.partition(": ")
            event[field] = json.loads(value) if field == "data" else value
        if event:
            events.append(event)
    return events


def test_the_committed_contract_is_the_apps() -> None:
    path = Path(__file__).resolve().parents[1] / CONTRACT_PATH
    assert not differs(path), "run 'uv run codegraph serve openapi' and commit the change"


def test_health_readiness_and_index(served) -> None:
    client, _ = make_client(served)
    commit = served[4][3]
    with client:
        assert client.get("/healthz").json() == {"status": "ok"}
        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "checks": {"qdrant": "ok", "collection": "ok", "bundle": "ok", "graph": "ok"},
            "commit": commit,
        }
        index = client.get("/v1/index").json()
        assert (index["state"], index["commit"], index["release"]) == ("ready", commit, "v3")
        assert index["chunks"] > 0
        assert index["evaluated"]["release"] == "0.165.2"  # what the examples were recorded on


def test_ask_returns_the_public_answer(served) -> None:
    client, agent = make_client(served)
    commit = served[4][3]
    with client:
        response = client.post("/v1/ask", json={"question": f"  {QUESTION}\x07 "})
    assert response.status_code == 200, response.text
    body = response.json()
    assert agent.calls[0]["question"] == QUESTION  # trimmed, control characters dropped
    attributes = agent.calls[0]["trace_attributes"]
    assert attributes["user_id"] == "tester" and "source:api" in attributes["tags"]
    assert attributes["metadata"]["request_id"] == response.headers["x-request-id"]
    assert body["id"] == TRACE and body["status"] == "answered" and body["debug"] is None
    assert body["route"] == {
        "route": "structural",
        "reason": "decided",
        "confidence": 0.9,
        "rewrites": 0,
        "queries": [],
    }
    (citation,) = body["citations"]
    assert citation["qualified_name"] == "pkg.a.f" and citation["in_context"] is True
    assert citation["source_url"] == "/v1/source?path=pkg%2Fa.py&start=7&end=9"
    assert citation["permalink"] == (f"https://github.com/acme/repo/blob/{commit}/pkg/a.py#L7-L9")
    assert body["tool_calls"] == [
        {"tool": "get_callers", "arguments": {"name": "f"}, "error": None}
    ]
    roles = {n["id"]: n["role"] for n in body["graph"]["nodes"]}
    assert roles == {"pkg.a.f": "cited", "tests.test_a2.test_f": "tool"}
    assert body["graph"]["edges"] == [
        {
            "source": "tests.test_a2.test_f",
            "target": "pkg.a.f",
            "type": "CALLS",
            "confidence": "high",
        }
    ]
    assert body["index"] == {"repo": "repo", "release": "v3", "commit": commit}
    assert body["trace"]["url"].endswith(TRACE)
    assert body["usage"] == {"elapsed_ms": 40.0, "cost_usd": 0.003}


def test_debug_adds_the_runs_records(served) -> None:
    client, _ = make_client(served)
    with client:
        body = client.post("/v1/ask", json={"question": QUESTION, "debug": True}).json()
    assert body["debug"]["nodes"] == ["route", "graph_search"]
    assert body["debug"]["chunk_ids"] == ["pkg.a.f"]


def test_request_ids_are_echoed_or_made(served) -> None:
    client, _ = make_client(served)
    with client:
        given = client.get("/healthz", headers={"X-Request-ID": "req-1.a_b"})
        assert given.headers["x-request-id"] == "req-1.a_b"
        for bad in ("", "x" * 65, "has space", "semi;colon"):
            made = client.get("/healthz", headers={"X-Request-ID": bad})
            assert made.headers["x-request-id"] not in (bad, "")


@pytest.mark.parametrize(
    "body",
    [
        {"question": "hi"},
        {"question": "x" * 2001},
        {"question": "  \t \n "},
        {"question": "fine question", "extra": 1},
        {},
    ],
)
def test_an_invalid_question_is_a_problem(served, body) -> None:
    client, agent = make_client(served)
    with client:
        response = client.post("/v1/ask", json=body)
    is_problem(response, 422, "invalid-request")
    assert agent.calls == []


def test_a_failed_run_is_a_problem_without_internals(served) -> None:
    client, _ = make_client(served, FakeAgent(fail_after=1))
    with client:
        response = client.post("/v1/ask", json={"question": QUESTION})
    body = is_problem(response, 500, "internal")
    assert "secret-ish" not in response.text and body["request_id"] in body["detail"]


def test_the_stream_sends_progress_then_the_answer(served) -> None:
    client, agent = make_client(served)
    with client:
        response = client.post("/v1/ask/stream", json={"question": QUESTION})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse_events(response.text)
    assert [e["event"] for e in events] == ["progress", "progress", "answer"]
    assert [e["id"] for e in events] == ["1", "2", "3"]
    assert events[0]["data"] == {
        "node": "route",
        "round": 0,
        "elapsed_ms": 0.0,
        "summary": {"route": "structural", "reason": "decided"},
    }
    assert events[2]["data"]["citations"][0]["qualified_name"] == "pkg.a.f"
    # One thread ran the whole agent stream, and it was not the event loop's.
    assert len(set(agent.threads)) == 1 and threading.get_ident() not in agent.threads


def test_a_stream_that_fails_ends_with_an_error_event(served) -> None:
    client, _ = make_client(served, FakeAgent(fail_after=1))
    with client:
        response = client.post("/v1/ask/stream", json={"question": QUESTION})
    events = sse_events(response.text)
    assert [e["event"] for e in events] == ["progress", "error"]
    error = events[-1]["data"]
    assert error["type"].endswith("/internal") and error["status"] == 500
    assert error["request_id"] == response.headers["x-request-id"]
    assert "secret-ish" not in response.text


def test_an_invalid_stream_request_fails_before_the_stream(served) -> None:
    client, _ = make_client(served)
    with client:
        response = client.post("/v1/ask/stream", json={"question": "no"})
    is_problem(response, 422, "invalid-request")


def test_source_serves_only_bundled_files(served) -> None:
    client, _ = make_client(served)
    with client:
        response = client.get("/v1/source", params={"path": "pkg/a.py", "start": 7, "end": 9})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["highlight"] == [7, 9] and body["start_line"] == 2
        assert body["lines"][5]["number"] == 7 and body["lines"][5]["text"].startswith("def f")
        assert body["permalink"].endswith("/pkg/a.py#L7-L9")
        no_context = client.get(
            "/v1/source", params={"path": "pkg/a.py", "start": 7, "end": 7, "context": 0}
        ).json()
        assert [line["number"] for line in no_context["lines"]] == [7]
        for path in ("../manifest.json", "/etc/passwd", "manifest.json", "pkg/../pkg/a.py"):
            missing = client.get("/v1/source", params={"path": path, "start": 1, "end": 1})
            is_problem(missing, 404, "not-found")
        for params in (
            {"start": 9, "end": 7},
            {"start": 1, "end": 401},
            {"start": 500, "end": 501},
            {"start": 0, "end": 1},
        ):
            bad = client.get("/v1/source", params={"path": "pkg/a.py", **params})
            is_problem(bad, 422, "invalid-request")


def test_chunks_and_graph_neighbors(served) -> None:
    client, _ = make_client(served)
    with client:
        part = client.get("/v1/chunks/pkg.big.big%23part2")
        assert part.status_code == 200 and part.json()["chunk_id"] == "pkg.big.big#part2"
        doc = client.get("/v1/chunks/docs/en/docs/page.md%23page")
        assert doc.json()["kind"] == "doc_section"
        is_problem(client.get("/v1/chunks/nope"), 404, "not-found")

        graph = client.get("/v1/graph/neighbors/pkg.a.f").json()
        roles = {n["id"]: n["role"] for n in graph["nodes"]}
        assert roles["pkg.a.f"] == "center" and roles["tests.test_a2.test_f"] == "neighbor"
        assert roles["pkg.a"] == "neighbor"  # CONTAINS, in
        only_calls = client.get(
            "/v1/graph/neighbors/f", params={"edge_types": ["CALLS"], "direction": "in"}
        ).json()
        assert {n["id"] for n in only_calls["nodes"]} == {"pkg.a.f", "tests.test_a2.test_f"}
        limited = client.get("/v1/graph/neighbors/pkg.a", params={"limit": 1}).json()
        assert len(limited["nodes"]) == 2 and limited["truncated"] is True
        is_problem(client.get("/v1/graph/neighbors/nothing_here"), 404, "not-found")


def test_feedback_only_on_this_callers_answers(served) -> None:
    langfuse = FakeLangfuse()
    client, _ = make_client(served, langfuse=langfuse)
    with client:
        unknown = client.post("/v1/feedback", json={"trace_id": TRACE, "value": 1})
        is_problem(unknown, 404, "not-found")
        client.post("/v1/ask", json={"question": QUESTION})
        ok = client.post(
            "/v1/feedback", json={"trace_id": TRACE, "value": -1, "comment": "wrong file"}
        )
        assert ok.status_code == 202
        bad = client.post("/v1/feedback", json={"trace_id": "not-hex", "value": 1})
        is_problem(bad, 422, "invalid-request")
        is_problem(
            client.post("/v1/feedback", json={"trace_id": TRACE, "value": 5}),
            422,
            "invalid-request",
        )
    assert langfuse.scores == [
        {
            "name": "user_feedback",
            "value": -1.0,
            "trace_id": TRACE,
            "data_type": "NUMERIC",
            "comment": "wrong file",
        }
    ]


def test_an_index_that_does_not_load_leaves_the_app_up_but_unready(served) -> None:
    def broken() -> ServingState:
        raise BundleError("no serving bundle for repo-1234567")

    client, _ = make_client(served, loader=broken)
    with client:
        assert client.get("/healthz").status_code == 200
        ready = client.get("/readyz")
        assert ready.status_code == 503 and ready.json()["status"] == "unavailable"
        body = is_problem(
            client.post("/v1/ask", json={"question": QUESTION}), 503, "index-unavailable"
        )
        assert "no serving bundle" in body["detail"] and body["retry_after"] == 30
        index = client.get("/v1/index").json()
        assert index["state"] == "unavailable" and "no serving bundle" in index["detail"]
        is_problem(client.get("/v1/nothing"), 404, "not-found")


def test_github_permalinks() -> None:
    assert github_permalink("https://github.com/fastapi/fastapi.git", "abc", "a b.py", 3, 3) == (
        "https://github.com/fastapi/fastapi/blob/abc/a%20b.py#L3"
    )
    assert github_permalink("git@github.com:o/r.git", "c", "x.py", 1, 2).endswith("x.py#L1-L2")
    assert github_permalink("file:///tmp/repo", "c", "x.py", 1, 2) is None


def test_the_store_remembers_issued_traces_for_a_day() -> None:
    store = SqliteStore(":memory:")
    store.record_trace("t1", "key-a", now=1000.0)
    assert store.trace_owner("t1", now=1000.0 + 3600) == "key-a"
    assert store.trace_owner("t1", now=1000.0 + 25 * 3600) is None
    assert store.trace_owner("t2") is None


def test_an_unexpected_load_error_shows_its_kind_only(served) -> None:
    """10.14: an exception we did not write may carry a URL or a path; callers see its kind,
    the log keeps its text."""

    def broken() -> ServingState:
        raise RuntimeError("http://user:pw@internal:6333 refused at /srv/secret/path")

    client, _ = make_client(served, loader=broken)
    with client:
        index = client.get("/v1/index").json()
        assert index["state"] == "unavailable" and "RuntimeError" in index["detail"]
        assert "internal" not in index["detail"] and "/srv" not in index["detail"]
