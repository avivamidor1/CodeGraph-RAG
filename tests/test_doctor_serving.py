"""The doctor's serving checks (Stage 10.14): the served collection with its bundle, and the API."""

from pathlib import Path

import httpx
import pytest
import qdrant_client
from qdrant_client import QdrantClient

from codegraph.config import Settings
from codegraph.doctor import check_serve_api, check_serve_index
from codegraph.serving.bundle import write_bundle
from tests.test_incremental import LIVE
from tests.test_serving_bundle import served_at_v3, upstream  # noqa: F401 (a fixture)

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


def use_client(monkeypatch: pytest.MonkeyPatch, client: QdrantClient) -> None:
    client.close = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(qdrant_client, "QdrantClient", lambda **_: client)


def test_serve_index_warns_then_passes_then_fails(
    upstream,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, client, commits = served_at_v3(upstream, tmp_path)
    settings = settings.model_copy(update={"serve_collection": LIVE})

    use_client(monkeypatch, QdrantClient(":memory:"))
    missing = check_serve_index(settings)
    assert missing.status == "warn" and "serve init" in missing.detail

    use_client(monkeypatch, client)
    no_bundle = check_serve_index(settings)
    assert no_bundle.status == "fail" and "serve bundle" in no_bundle.detail

    report = write_bundle(settings, LIVE, client=client, release="v3")
    ok = check_serve_index(settings)
    assert ok.status == "pass" and commits[3][:7] in ok.detail and "(v3)" in ok.detail

    (report.path / "graph.json").write_text("{}")  # a file that no longer matches its hash
    changed = check_serve_index(settings)
    assert changed.status == "fail" and "does not match" in changed.detail


def test_the_evaluation_collection_is_never_checked_as_served() -> None:
    settings = Settings(_env_file=None, serve_collection="codegraph_chunks")
    result = check_serve_index(settings)
    assert result.status == "fail" and "QDRANT_COLLECTION" in result.detail


def fake_get(monkeypatch: pytest.MonkeyPatch, response: httpx.Response | Exception) -> list[str]:
    urls: list[str] = []

    def get(url: str, **_: object) -> httpx.Response:
        urls.append(url)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx, "get", get)
    return urls


def test_serve_api_reports_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None, app_host="0.0.0.0", app_port=8123)

    urls = fake_get(monkeypatch, httpx.ConnectError("refused"))
    down = check_serve_api(settings)
    assert down.status == "warn" and urls == ["http://127.0.0.1:8123/readyz"]

    fake_get(monkeypatch, httpx.Response(200, json={"status": "ready", "commit": "0124309edd"}))
    ready = check_serve_api(settings)
    assert ready.status == "pass" and "0124309" in ready.detail

    body = {"status": "unavailable", "checks": {"qdrant": "ok", "collection": "missing"}}
    fake_get(monkeypatch, httpx.Response(503, json=body))
    unready = check_serve_api(settings)
    assert unready.status == "fail" and "collection: missing" in unready.detail
    assert "qdrant" not in unready.detail
