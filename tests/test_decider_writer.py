"""The query writer: entity extraction and query rewriting (Stage 6.6)."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from codegraph.config import Settings
from codegraph.decider import (
    CallLog,
    ChunkGrade,
    ContextGrade,
    DeciderError,
    DecisionMeta,
    SufficiencyDecision,
    make_query_writer,
)
from codegraph.decider.llm import LLMBackend
from codegraph.decider.models import EntitiesAnswer, ExtractedEntity, QueryAnswer
from codegraph.decider.writer import QueryWriter
from codegraph.retrieval.cache import BytesCache
from tests.decider_support import RecordingLangfuse, Recordings
from tests.test_decider_llm import RECORD, RECORDINGS, _answering, _client

QUESTION = "Which functions call solve_dependencies, and how does APIRouter.get reach it?"


class ScriptedWriter:
    def __init__(self, name: str = "llm", *, fail: bool = False) -> None:
        self.name = name
        self.model = "scripted-writer"
        self.fail = fail
        self.contexts: list[dict[str, Any]] = []

    def _call(self, calls: CallLog, method: str) -> None:
        with calls.generation(f"{self.name}.{method}", model=self.model, input={}) as gen:
            if self.fail:
                raise DeciderError("scripted failure", backend=self.name)
            gen.record(model=self.model, usage={"input": 5, "output": 5})

    def extract_entities(self, question: str, calls: CallLog) -> EntitiesAnswer:
        self._call(calls, "extract_entities")
        return EntitiesAnswer(
            entities=(
                ExtractedEntity(text="solve_dependencies", kind="name"),
                ExtractedEntity(text="get", kind="name"),
                ExtractedEntity(text="nothing_like_this", kind="name"),
                ExtractedEntity(text="the function that reads cookies", kind="description"),
            )
        )

    def rewrite_query(self, context: dict[str, Any], calls: CallLog) -> QueryAnswer:
        self.contexts.append(context)
        self._call(calls, "rewrite_query")
        return QueryAnswer(query="solve_dependencies callers", entity="solve_dependencies")


def _candidate(node_id: str) -> Any:
    return SimpleNamespace(node=SimpleNamespace(id=node_id))


class FakeResolver:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def resolve(self, text: str) -> Any:
        self.asked.append(text)
        if text == "solve_dependencies":
            return SimpleNamespace(
                status="resolved",
                tied=0,
                candidates=(_candidate("fastapi.dependencies.utils.solve_dependencies"),),
            )
        if text == "get":
            ids = ("fastapi.applications.FastAPI.get", "fastapi.routing.APIRouter.get", "x.get")
            return SimpleNamespace(status="tie", tied=2, candidates=tuple(map(_candidate, ids)))
        return SimpleNamespace(status="suggestions", tied=0, candidates=())


def _grade() -> ContextGrade:
    return ContextGrade(
        chunks=(
            ChunkGrade(chunk_id="a.b", label="partial", confidence=0.6),
            ChunkGrade(chunk_id="c.d", label="irrelevant", confidence=0.9),
        ),
        sufficient=SufficiencyDecision(sufficient=False, confidence=0.8),
        meta=DecisionMeta(backend="jev", model="jev-1.14.0"),
    )


# --- Extraction ------------------------------------------------------------------------------


def test_names_are_resolved_and_descriptions_left_alone() -> None:
    resolver = FakeResolver()
    question = QUESTION + " Is nothing_like_this involved?"
    result = QueryWriter([ScriptedWriter()], resolver=resolver).extract_entities(question)
    by_text = {e.text: e for e in result.entities}
    assert by_text["solve_dependencies"].status == "resolved"
    assert by_text["solve_dependencies"].resolved_to == (
        "fastapi.dependencies.utils.solve_dependencies"
    )
    assert by_text["get"].status == "tie"
    assert by_text["get"].candidates == (
        "fastapi.applications.FastAPI.get",
        "fastapi.routing.APIRouter.get",
    )
    assert by_text["nothing_like_this"].status == "not_found"  # suggestions are not used
    assert by_text["the function that reads cookies"].status == "unchecked"
    assert "the function that reads cookies" not in resolver.asked
    assert result.names == ("solve_dependencies", "get", "nothing_like_this")
    assert result.resolved == ("fastapi.dependencies.utils.solve_dependencies",)


def test_without_a_resolver_names_stay_unchecked() -> None:
    result = QueryWriter([ScriptedWriter()]).extract_entities(QUESTION)
    assert {e.status for e in result.entities} == {"unchecked"}
    assert "nothing_like_this" not in result.names  # not written in the question: dropped


def test_a_cached_extraction_is_resolved_again(tmp_path: Path) -> None:
    cache = BytesCache(tmp_path / "c.sqlite")
    QueryWriter([ScriptedWriter()], cache=cache).extract_entities(QUESTION)
    again = QueryWriter([ScriptedWriter()], cache=cache, resolver=FakeResolver())
    result = again.extract_entities(QUESTION)
    assert result.meta.cached and result.resolved  # the lookup is never cached


# --- Rewriting -------------------------------------------------------------------------------


def test_rewriting_sends_the_grades_and_the_queries_tried() -> None:
    backend = ScriptedWriter()
    rewritten = QueryWriter([backend]).rewrite_query(QUESTION, _grade())
    assert (rewritten.query, rewritten.entity) == (
        "solve_dependencies callers",
        "solve_dependencies",
    )
    assert backend.contexts[0] == {
        "question": QUESTION,
        "tried_queries": [QUESTION],
        "chunks": [{"id": "a.b", "label": "partial"}, {"id": "c.d", "label": "irrelevant"}],
        "sufficient": False,
    }
    QueryWriter([backend]).rewrite_query(QUESTION, _grade(), ["first", "second"])
    assert backend.contexts[1]["tried_queries"] == ["first", "second"]


def test_writer_spans_and_fallback() -> None:
    langfuse = RecordingLangfuse()
    writer = QueryWriter([ScriptedWriter("a", fail=True), ScriptedWriter("b")], langfuse=langfuse)
    rewritten = writer.rewrite_query(QUESTION, _grade())
    assert rewritten.meta.backend == "b" and rewritten.meta.fallback_from == ("a",)
    (span,) = langfuse.named("write.rewrite_query")
    assert span["output"]["query"] == "solve_dependencies callers"


# --- On the Haiku backend --------------------------------------------------------------------


@pytest.fixture(scope="module")
def recordings():  # type: ignore[no-untyped-def]
    store = Recordings(
        RECORDINGS, record=RECORD, how="record with CODEGRAPH_RECORD_LLM=1 and an Anthropic key"
    )
    yield store
    store.save()


def test_haiku_extracts_the_names_a_question_writes(recordings: Recordings) -> None:
    writer = QueryWriter([LLMBackend(_client(recordings.handle), "claude-haiku-5-5")])
    result = writer.extract_entities(QUESTION)
    names = set(result.names)
    assert "solve_dependencies" in names
    assert names & {"APIRouter.get", "get"}


def test_haiku_rewrites_a_query(recordings: Recordings) -> None:
    writer = QueryWriter([LLMBackend(_client(recordings.handle), "claude-haiku-5-5")])
    rewritten = writer.rewrite_query(QUESTION, _grade())
    assert rewritten.query and rewritten.query != QUESTION


def test_haiku_entities_are_deduplicated() -> None:
    output = {
        "entities": [{"text": "Depends", "kind": "name"}, {"text": " Depends ", "kind": "name"}]
    }
    writer = QueryWriter([LLMBackend(_client(_answering(output)), "claude-haiku-5-5")])
    assert [e.text for e in writer.extract_entities("Is Depends cached?").entities] == ["Depends"]


def test_an_empty_rewritten_query_is_an_error() -> None:
    writer = QueryWriter([LLMBackend(_client(_answering({"query": "  "})), "claude-haiku-5-5")])
    with pytest.raises(DeciderError, match="an empty query"):
        writer.rewrite_query(QUESTION, _grade())


def test_make_query_writer_uses_the_llm_backend(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path, decider_backend="jev")
    resolver = FakeResolver()
    writer = make_query_writer(
        settings, resolver=resolver, registry={"llm": lambda s: ScriptedWriter()}
    )
    assert [b.name for b in writer.backends] == ["llm"] and writer.resolver is resolver
    assert writer.cache is not None and writer.cache.path == tmp_path / "cache" / "decider.sqlite"


@pytest.mark.repo
def test_haiku_names_resolve_on_the_real_graph(recordings: Recordings) -> None:
    from codegraph.graph.entities import EntityResolver
    from codegraph.graph.show import load_graph

    settings = Settings()
    try:
        store = load_graph(settings)
    except FileNotFoundError:
        pytest.skip("no built graph: run 'uv run codegraph graph build'")
    writer = QueryWriter(
        [LLMBackend(_client(recordings.handle), "claude-haiku-5-5")],
        resolver=EntityResolver(store, None),
    )
    result = writer.extract_entities(QUESTION)
    assert "fastapi.dependencies.utils.solve_dependencies" in result.resolved
    assert json.dumps(result.model_dump())  # serializable for traces and run files


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("solve_dependencies", True),
        ("APIRouter.get", True),
        ("app.on_event", False),  # "app" and "on_event" must both be written
        ("get_dependant", False),  # the model's knowledge, not the question's words
    ],
)
def test_only_names_the_question_writes_are_kept(name: str, kept: bool) -> None:
    from codegraph.decider.writer import written_in

    assert written_in(name, QUESTION) is kept


def test_app_and_router_names_are_tried_on_their_classes() -> None:
    class AliasResolver(FakeResolver):
        def resolve(self, text: str) -> Any:
            self.asked.append(text)
            if text == "FastAPI.on_event":
                return SimpleNamespace(
                    status="resolved",
                    tied=0,
                    candidates=(_candidate("fastapi.applications.FastAPI.on_event"),),
                )
            return SimpleNamespace(status="not_found", tied=0, candidates=())

    class Writer(ScriptedWriter):
        def extract_entities(self, question: str, calls: CallLog) -> EntitiesAnswer:
            self._call(calls, "extract_entities")
            return EntitiesAnswer(entities=(ExtractedEntity(text="app.on_event", kind="name"),))

    resolver = AliasResolver()
    result = QueryWriter([Writer()], resolver=resolver).extract_entities(
        "Can I use app.on_event with lifespan?"
    )
    assert result.resolved == ("fastapi.applications.FastAPI.on_event",)
    assert resolver.asked == ["app.on_event", "FastAPI.on_event"]
