from pathlib import Path

import pytest
from langchain_core.documents import Document
from langchain_core.messages import ToolMessage
from pydantic import ValidationError

from codegraph import cli
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.tool_plans import read_tool_plans, tool_plans_path
from codegraph.graph.context import ChunkStore
from codegraph.graph.store import NetworkXGraphStore
from codegraph.graph.tool_spec import TOOL_ARGUMENTS, TOOL_NAMES
from codegraph.graph.tools import ARGS_SCHEMAS, DESCRIPTIONS, GraphToolkit, LazyNameSearcher
from codegraph.ingestion.chunk import read_chunks
from tests.test_graph_build import FIXTURE, run, write_fixture_chunks
from tests.test_pipeline import FakeLangfuse

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def parts(tmp_path_factory: pytest.TempPathFactory) -> tuple[NetworkXGraphStore, ChunkStore]:
    tmp = tmp_path_factory.mktemp("tools")
    store = NetworkXGraphStore.load(run(tmp).graph_path)
    chunks = ChunkStore(read_chunks(write_fixture_chunks(tmp / "chunks2")), repo_root=FIXTURE)
    return store, chunks


@pytest.fixture
def toolkit(parts) -> GraphToolkit:
    store, chunks = parts
    return GraphToolkit(store, chunks, langfuse=FakeLangfuse())


# --- schemas ----------------------------------------------------------------------------


def test_schemas_take_exactly_the_spec_arguments() -> None:
    assert set(ARGS_SCHEMAS) == set(TOOL_NAMES) == set(DESCRIPTIONS)
    for tool, schema in ARGS_SCHEMAS.items():
        assert set(schema.model_fields) == TOOL_ARGUMENTS[tool], tool


def test_every_committed_plan_call_validates() -> None:
    plans = read_tool_plans(tool_plans_path(DatasetPaths(ROOT / "evals" / "fastapi-0124309")))
    for plan in plans.plans:
        for call in plan.calls:
            ARGS_SCHEMAS[call.tool].model_validate(call.arguments())


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_callers", {"name": "x", "depth": 4}),
        ("get_callers", {"name": "x", "target": "y"}),
        ("get_subclasses", {"name": "x", "contexts": ["body"]}),
        ("get_path", {"source": "a"}),
        ("get_callers", {"name": ""}),
        ("get_callers", {"name": "x", "source_kinds": ["doc"]}),
    ],
)
def test_bad_arguments_are_refused(toolkit: GraphToolkit, tool: str, arguments: dict) -> None:
    with pytest.raises(ValidationError):
        toolkit.call(tool, **arguments)


def test_an_unknown_tool_is_refused(toolkit: GraphToolkit) -> None:
    with pytest.raises(ValueError, match="no graph tool"):
        toolkit.call("get_everything", name="x")


# --- calls ------------------------------------------------------------------------------


def test_callers_through_the_toolkit(toolkit: GraphToolkit) -> None:
    context = toolkit.call("get_callers", name="get_db")
    assert context.content.startswith("get_callers('get_db')\n  start → pkg.deps.get_db")
    assert "pkg.deps.endpoint_a" in context.content
    assert context.chunk_ids[0] == "pkg.deps.get_db"
    assert all(d.metadata["retrieval"] == "graph" for d in context.documents)


def test_a_call_is_one_tool_observation(toolkit: GraphToolkit) -> None:
    toolkit.call("get_subclasses", name="Base", within="pkg.core")
    (span,) = toolkit.langfuse.spans
    assert (span["name"], span["as_type"]) == ("get_subclasses", "tool")
    assert span["input"] == {"name": "Base", "within": "pkg.core"}
    output = span["output"]
    assert output["resolution"]["status"] == "resolved"
    assert output["result"]["start"] == "pkg.core.Base"
    assert "pkg.core.Router" in output["chunk_ids"]
    assert output["outline_tokens"] > 0 and output["elapsed_ms"] >= 0


def test_a_tie_comes_back_as_content(toolkit: GraphToolkit) -> None:
    context = toolkit.call("get_callers", name="conditional")
    assert "matches several nodes equally" in context.content
    assert context.documents == []
    assert toolkit.langfuse.spans[0]["output"]["resolution"]["status"] == "tie"
    assert "result" not in toolkit.langfuse.spans[0]["output"]


def test_find_entity(toolkit: GraphToolkit) -> None:
    context = toolkit.call("find_entity", name="pkg.api.Router")
    assert context.content.splitlines()[1].startswith("  1. pkg.core.Router (class")


def test_get_path(toolkit: GraphToolkit) -> None:
    context = toolkit.call("get_path", source="Router.make", target="Base.__init__")
    assert "1 shortest path" in context.content or "shortest paths" in context.content
    assert toolkit.langfuse.spans[0]["output"]["result"]["paths"]


def test_get_path_with_an_unknown_end(toolkit: GraphToolkit) -> None:
    context = toolkit.call("get_path", source="Router.make", target="nowhere_at_all")
    assert context.content.startswith("get_path: target 'nowhere_at_all' is not in the graph")


def test_get_path_to_itself(toolkit: GraphToolkit) -> None:
    context = toolkit.call("get_path", source="pkg.core.Router", target="pkg.api.Router")
    assert context.content == "get_path: source and target are the same node, pkg.core.Router."


# --- LangChain --------------------------------------------------------------------------


def test_every_tool_runs_through_langchain(toolkit: GraphToolkit) -> None:
    arguments = {
        "find_entity": {"name": "Router"},
        "get_callers": {"name": "get_db"},
        "get_callees": {"name": "Router.__init__"},
        "get_subclasses": {"name": "Base"},
        "get_bases": {"name": "Router"},
        "get_impact": {"name": "Base"},
        "get_path": {"source": "Router.make", "target": "Base.__init__"},
    }
    tools = {t.name: t for t in toolkit.tools()}
    assert list(tools) == list(TOOL_NAMES)
    for name, args in arguments.items():
        message = tools[name].invoke(
            {"args": args, "id": f"call-{name}", "name": name, "type": "tool_call"}
        )
        assert isinstance(message, ToolMessage), name
        assert message.content.startswith(name), (name, message.content[:80])
        assert isinstance(message.artifact, list)
        assert all(isinstance(d, Document) for d in message.artifact)
    assert [s["name"] for s in toolkit.langfuse.spans] == list(arguments)


def test_a_tool_schema_is_what_the_llm_sees(toolkit: GraphToolkit) -> None:
    schema = toolkit.tool("get_callers").tool_call_schema.model_json_schema()
    assert schema["required"] == ["name"]
    assert "Depends" in schema["properties"]["include_references"]["description"]


# --- the search fallback ----------------------------------------------------------------


def test_the_lazy_searcher_is_built_once() -> None:
    built = []

    class Searcher:
        def search_names(self, query: str, limit: int) -> list[str]:
            return ["pkg.core.Router"]

    def factory() -> Searcher:
        built.append(1)
        return Searcher()

    lazy = LazyNameSearcher(factory)
    assert built == []
    assert lazy.search_names("q", 3) == ["pkg.core.Router"]
    lazy.search_names("q", 3)
    assert built == [1]


def test_a_search_that_cannot_start_is_reported(parts) -> None:
    store, chunks = parts

    def factory():
        raise ConnectionError("qdrant is down")

    toolkit = GraphToolkit(store, chunks, searcher=LazyNameSearcher(factory))
    context = toolkit.call("get_callers", name="the thing that routes requests")
    assert "search failed: ConnectionError: qdrant is down" in context.content


# --- the command ------------------------------------------------------------------------


def test_query_command(parts, monkeypatch, capsys) -> None:
    store, chunks = parts
    monkeypatch.setattr(
        GraphToolkit,
        "from_settings",
        classmethod(lambda cls, settings, **kw: cls(store, chunks)),
    )
    code = cli.main(
        ["graph", "query", "get_callers", "get_db", "--source-kind", "library", "--no-trace"]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "get_callers('get_db')" in out and "source_kinds=['library']" in out
    assert "\nchunks (" in out and "  pkg.deps.get_db" in out
    assert cli.main(["graph", "query", "get_path", "Router.make", "--no-trace"]) == 2
    assert cli.main(["graph", "query", "get_callers", "x", "--depth", "9", "--no-trace"]) == 2
    code = cli.main(
        ["graph", "query", "get_path", "Router.make", "--to", "Base.__init__", "--no-trace"]
    )
    assert code == 0 and "get_path('Router.make' → 'Base.__init__')" in capsys.readouterr().out
