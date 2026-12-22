"""The client's SSE parsing, its errors and the UI's settings."""

import httpx
import pytest

from codegraph_ui import api
from codegraph_ui.api import Api, ApiError, sse_events
from codegraph_ui.graph import graph_options, short_name
from codegraph_ui.models import Answer, Condensed, Progress, Subgraph
from codegraph_ui.settings import UiSettings
from tests import fakes


async def test_sse_events_skip_comments_and_join_data_lines() -> None:
    body = (
        b': ping\n\nevent: progress\nid: 1\ndata: {"a":\ndata:  1}\n\n'
        b": ping\n\nevent: answer\ndata: {}\n"
    )
    response = httpx.Response(200, content=body)
    events = [e async for e in sse_events(response)]
    assert events == [("progress", {"a": 1}), ("answer", {})]


async def test_a_turn_streams_typed_items_and_sends_the_key(fake_api) -> None:
    fake_api.rewrite = "Who calls get_dependant?"
    client = Api("http://api.test", "cgk_ui-test", end_user="visitor1")
    items = [i async for i in client.turn("conv_1", "Who calls it?")]
    await client.close()
    assert [type(i) for i in items] == [Condensed, Progress, Progress, Progress, Answer]
    assert items[-1].interpreted_as == "Who calls get_dependant?"
    request = fake_api.requests[-1]
    assert request.headers["authorization"] == "Bearer cgk_ui-test"
    assert request.headers["x-end-user"] == "visitor1"


async def test_refusals_and_error_events_raise_the_problem(fake_api, monkeypatch) -> None:
    fake_api.turn_problem = fakes.problem("budget-exhausted", 429, retry_after=3600)
    client = Api("http://api.test", "k")
    with pytest.raises(ApiError) as refused:
        [i async for i in client.turn("conv_1", "q")]
    assert refused.value.problem.kind == "budget-exhausted"

    def error_stream(request: httpx.Request) -> httpx.Response:
        body = fakes.sse([("error", fakes.problem("run-timeout", 504))])
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(api, "TRANSPORT", httpx.MockTransport(error_stream))
    client = Api("http://api.test", "k")
    with pytest.raises(ApiError) as timed_out:
        [i async for i in client.turn("conv_1", "q")]
    assert timed_out.value.problem.kind == "run-timeout"
    await client.close()


def test_settings_read_secrets_from_files(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("UI_API_KEY", raising=False)
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    (tmp_path / "ui_api_key").write_text("cgk_from_file\n")
    (tmp_path / "ui_storage_secret").write_text("s3cret")
    settings = UiSettings.from_env()
    assert settings.api_key == "cgk_from_file" and settings.storage_secret == "s3cret"
    monkeypatch.setenv("UI_API_KEY", "cgk_env")
    assert UiSettings.from_env().api_key == "cgk_env"  # the environment wins


def test_graph_options_color_by_role_and_keep_ids() -> None:
    options = graph_options(Subgraph.model_validate(fakes.GRAPH))
    series = options["series"][0]
    assert [c["name"] for c in series["categories"]] == ["cited", "tool"]
    assert [n["name"] for n in series["data"]] == [n["id"] for n in fakes.GRAPH["nodes"]]
    assert series["data"][0]["label"]["formatter"] == "get_dependant"
    assert series["links"][0]["lineStyle"]["type"] == "solid"
    assert short_name("fastapi.routing.APIRouter.get") == "APIRouter.get"


def test_cited_paths_become_inline_code() -> None:
    from codegraph_ui.answer import with_code_citations
    from codegraph_ui.models import Answer

    answer = Answer.model_validate(fakes.answer("q"))
    text = "It calls it (fastapi/routing.py:540-541; see `fastapi/routing.py:540-541`)."
    code = '<code class="cg-cited">fastapi/routing.py:540-541</code>'
    assert with_code_citations(text, answer) == f"It calls it ({code}; see {code})."


def test_underscores_in_cited_paths_survive_markdown() -> None:
    from codegraph_ui.answer import with_code_citations
    from codegraph_ui.models import Answer

    data = fakes.answer("q")
    path = "docs_src/custom_request_and_route/tutorial002.py:17-19"
    data["citations"][0] = {**data["citations"][0], "text": path}
    out = with_code_citations(f"See ({path}).", Answer.model_validate(data))
    assert "_" not in out and "docs&#95;src/custom&#95;request&#95;and&#95;route" in out


def test_neighbors_are_unlabeled_in_the_graph() -> None:
    graph = dict(fakes.GRAPH)
    graph["nodes"] = [*graph["nodes"], {**graph["nodes"][0], "id": "x.y", "role": "neighbor"}]
    series = graph_options(Subgraph.model_validate(graph))["series"][0]
    assert [n["label"]["show"] for n in series["data"]] == [True, True, False]
