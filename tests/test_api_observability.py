"""Stage 10.6: the access log, JSON logs, Prometheus metrics, the app's Langfuse attributes,
and answers served while Langfuse is unreachable."""

import json
import logging
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from codegraph.api.app import create_app
from codegraph.api.auth import hash_key
from codegraph.api.errors import request_id_var
from codegraph.api.observability import (
    JsonFormatter,
    Metrics,
    TelemetryLogHandler,
    configure_logging,
)
from codegraph.api.store import SqliteStore
from codegraph.config.settings import ApiKeyEntry
from tests.test_api import (
    KEY,
    QUESTION,
    TRACE,
    api_settings,
    build_served,
    build_upstream,
    make_client,
)
from tests.test_api_hardening import _loader

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

METRICS_KEY = "cgk_metrics"
CHUNK_ROUTE = "/v1/chunks/{chunk_id:path}"
KEYS = [
    ApiKeyEntry(id="tester", sha256=hash_key(KEY), kind="client"),
    ApiKeyEntry(id="prom", sha256=hash_key(METRICS_KEY), kind="metrics"),
]


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory):
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


def access_lines(caplog) -> list[dict[str, Any]]:
    return [
        {k: v for k, v in vars(r).items() if not k.startswith("_")}
        for r in caplog.records
        if r.name == "codegraph.api.access"
    ]


def test_one_access_line_per_request_with_the_runs_fields(served, caplog) -> None:
    caplog.set_level(logging.INFO, logger="codegraph.api.access")
    client, _ = make_client(served, app_api_keys=KEYS)
    with client:
        ok = client.post("/v1/ask", json={"question": QUESTION})
        client.get("/healthz")  # a passing probe is not logged
        client.get("/v1/chunks/pkg.a.f")
        client.post("/v1/ask", json={"question": QUESTION}, headers={"Authorization": "Bearer x"})
    lines = access_lines(caplog)
    assert [line["route"] for line in lines] == ["/v1/ask", "/v1/chunks/{chunk_id:path}", "/v1/ask"]
    ask, chunk, refused = lines
    assert ask["status"] == 200 and ask["method"] == "POST" and ask["key_id"] == "tester"
    assert ask["trace_id"] == TRACE and ask["cost_usd"] == 0.003
    assert (ask["answer_status"], ask["agent_route"]) == ("answered", "structural")
    assert "question" not in ask  # APP_LOG_QUESTIONS is off
    assert ask["latency_ms"] >= 0 and chunk["status"] == 200
    assert refused["status"] == 401 and refused["problem"] == "unauthorized"
    assert "key_id" not in refused
    assert ok.headers["x-request-id"]
    everything = caplog.text + json.dumps(lines, default=str)
    assert KEY not in everything and METRICS_KEY not in everything  # keys are never logged


def test_questions_are_logged_only_when_asked_for(served, caplog) -> None:
    caplog.set_level(logging.INFO, logger="codegraph.api.access")
    client, _ = make_client(served, app_log_questions=True)
    with client:
        client.post("/v1/ask/stream", json={"question": QUESTION})
    (line,) = access_lines(caplog)
    assert line["question"] == QUESTION and line["route"] == "/v1/ask/stream"
    assert line["answer_status"] == "answered" and line["events"] == 2


def test_failing_probes_are_logged(served, caplog) -> None:
    caplog.set_level(logging.INFO, logger="codegraph.api.access")

    def broken():
        raise FileNotFoundError("no bundle")

    client, _ = make_client(served, loader=broken)
    with client:
        assert client.get("/readyz").status_code == 503
    assert [(line["route"], line["status"]) for line in access_lines(caplog)] == [("/readyz", 503)]


def test_metrics_need_a_metrics_key_and_count_what_happened(served) -> None:
    client, _ = make_client(served, app_api_keys=KEYS)
    with client:
        client.post("/v1/ask", json={"question": QUESTION})
        client.get("/v1/chunks/pkg.big.big%23part2")
        client.get("/v1/chunks/nope")
        assert client.get("/metrics").status_code == 403  # a client key
        assert client.get("/metrics", headers={"Authorization": ""}).status_code == 401
        response = client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_KEY}"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    commit = served[4][3][:7]
    for line in (
        'codegraph_http_requests_total{code="200",method="POST",route="/v1/ask"} 1.0',
        f'codegraph_http_requests_total{{code="200",method="GET",route="{CHUNK_ROUTE}"}} 1.0',
        f'codegraph_http_requests_total{{code="404",method="GET",route="{CHUNK_ROUTE}"}} 1.0',
        'codegraph_problems_total{kind="not-found"} 1.0',
        'codegraph_problems_total{kind="forbidden"} 1.0',
        'codegraph_runs_total{route="structural",status="answered"} 1.0',
        "codegraph_run_cost_usd_total 0.003",
        "codegraph_runs_in_flight 0.0",
        "codegraph_spend_today_usd 0.003",
        "codegraph_budget_left_usd 0.997",
        'codegraph_index_state{state="ready"} 1.0',
        'codegraph_index_state{state="updating"} 0.0',
        f'codegraph_index_info{{commit="{commit}",release="v3"}} 1.0',
    ):
        assert line in text, line
    assert "codegraph_run_duration_seconds_count 1.0" in text
    assert "pkg.big.big" not in text  # labels are route templates, never ids


def test_api_runs_carry_the_release_and_ids_to_langfuse(served) -> None:
    client, agent = make_client(served)
    with client:
        client.post("/v1/ask", json={"question": QUESTION}, headers={"X-Request-ID": "req-42"})
    attributes = agent.calls[0]["trace_attributes"]
    assert attributes["tags"] == ["source:api", "release:v3"]
    assert attributes["metadata"] == {"request_id": "req-42", "commit": served[4][3][:7]}
    assert attributes["user_id"] == "tester"


def test_the_apps_langfuse_has_its_own_environment(monkeypatch) -> None:
    from codegraph.api import app as app_module
    from codegraph.config import Settings

    seen: list[str] = []
    monkeypatch.setattr(
        "codegraph.tracing.get_langfuse",
        lambda settings: seen.append(settings.langfuse_environment),
    )
    app_module._optional_langfuse(Settings(_env_file=None, langfuse_environment="development"))
    assert seen == ["production"]


def test_answers_are_served_while_langfuse_is_unreachable(served, tmp_path) -> None:
    """A real Agent (fake components) and a real Langfuse client pointed at a closed port:
    the API answers, without a trace link, and the metrics count the failed links."""
    from langfuse import Langfuse

    from codegraph.agent.graph import Agent
    from tests.test_agent_answer import PRICES
    from tests.test_agent_e2e import make_agent

    langfuse = Langfuse(
        public_key=f"pk-lf-{uuid.uuid4().hex}",
        secret_key="sk-lf-test",
        base_url="http://127.0.0.1:9",
        timeout=1,
        flush_at=1000,
    )
    try:
        fake, _, _ = make_agent(
            grades=[(0.95, {}, "jev")] * 2,
            checks=[[0.9]] * 2,
            answers=["It sends 422 (h.py:1-2)."] * 2,
            by_query={QUESTION: ["h", "x"]},
        )
        agent = Agent(fake.components, fake.config, prices=PRICES, langfuse=langfuse)
        app = create_app(
            api_settings(served[0]),
            loader=_loader(served, agent),
            store=SqliteStore(tmp_path / "app.sqlite"),
            client=served[1],
            langfuse=langfuse,
        )
        with TestClient(app, headers={"Authorization": f"Bearer {KEY}"}) as client:
            for _ in range(2):
                response = client.post("/v1/ask", json={"question": QUESTION})
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["status"] == "answered" and body["trace"]["url"] is None
                assert len(body["trace"]["id"]) == 32
            failures = app.state.ctx.metrics.trace_link_failures._value.get()
            assert failures == 1  # the lookup is not retried within the minute (10.3)
    finally:
        langfuse.shutdown()


def test_tracing_trouble_is_counted_and_quieted() -> None:
    metrics = Metrics()
    handler = TelemetryLogHandler(metrics, quiet_s=300)
    shown: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            shown.append(record)

    root, capture = logging.getLogger(), Capture()
    root.addHandler(capture)
    handler.attach()
    try:
        exporter = logging.getLogger("opentelemetry.exporter.otlp.proto.http.trace_exporter")
        for _ in range(3):
            exporter.error("Failed to export spans batch")
        logging.getLogger("codegraph.tracing").warning("no Langfuse trace link (ConnectError: x)")
        logging.getLogger("langfuse").warning("a warning is not an export failure")
    finally:
        handler.detach()
        root.removeHandler(capture)
    assert metrics.trace_export_failures._value.get() == 3
    assert metrics.trace_link_failures._value.get() == 1
    exported = [r for r in shown if r.name.startswith("opentelemetry")]
    assert len(exported) == 1  # one line per five minutes gets through
    assert logging.getLogger("langfuse").propagate is True  # restored


def test_json_log_lines(capsys) -> None:
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        configure_logging("info")
        token = request_id_var.set("req-7")
        logging.getLogger("codegraph.api.access").info(
            "request", extra={"route": "/v1/ask", "status": 200}
        )
        request_id_var.reset(token)
        try:
            raise ValueError("boom")
        except ValueError:
            logging.getLogger("x").exception("failed")
    finally:
        root.handlers[:], level = saved
        root.setLevel(level)
        logging.getLogger("uvicorn.access").disabled = False
    first, second = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert first["message"] == "request" and first["request_id"] == "req-7"
    assert first["route"] == "/v1/ask" and first["status"] == 200 and first["level"] == "info"
    assert second["level"] == "error" and "ValueError: boom" in second["exception"]
    assert "request_id" not in second


def test_the_formatter_keeps_extra_fields() -> None:
    record = logging.LogRecord("n", logging.INFO, "f", 1, "m %s", ("x",), None)
    record.key_id = "tester"
    line = json.loads(JsonFormatter().format(record))
    assert line["message"] == "m x" and line["key_id"] == "tester"
