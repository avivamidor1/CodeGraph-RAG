"""The agent, compiled: every node and edge of the LangGraph workflow (Stage 7.7).

(This is the LangGraph graph, the agent's workflow; the code graph of the repo is
``codegraph.graph``.)

::

    START -> route -> hybrid_search | graph_search (one or both, in parallel) -> merge
          -> grade_context -> generate | rewrite_query
    rewrite_query -> hybrid_search (+ graph_search) | generate
    generate -> grounding_check | END (a refusal)
    grounding_check -> generate (one revision) | END

``build_agent(settings)`` builds the real components (Jev with the Haiku fallback, the
query writer, hybrid search, the graph toolkit, Haiku as the graph planner and, by
default, for the answer) unless a test passes its own through ``AgentComponents``.
``Agent.run(question)`` opens the trace's root span ``agent.run``, runs the graph with the
run's ``AgentOptions`` as LangGraph's ``Runtime`` context, and returns an ``AgentAnswer``.
``Agent.stream`` is the same run reporting a ``NodeEvent`` after each node, then the answer
(Stage 10.3); ``run`` is its last item, so the CLI, the evaluation and the API share
one code path and one trace.
"""

import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from langgraph.graph import END, START, StateGraph

from codegraph.agent.answer import (
    SourceLines,
    make_answer_model,
    make_generate,
    make_planner_model,
)
from codegraph.agent.context import ContextTrim
from codegraph.agent.events import node_event
from codegraph.agent.grounding import after_generate, after_grounding, make_grounding_check
from codegraph.agent.loop import after_grade, after_rewrite, make_grade_context, make_rewrite_query
from codegraph.agent.models import AgentAnswer, AgentOptions, NodeEvent
from codegraph.agent.node import ROOT_SPAN, jsonable, traced_node
from codegraph.agent.prompts import AGENT_PROMPT_VERSION
from codegraph.agent.retrieve import (
    make_graph_search,
    make_hybrid_search,
    make_merge,
    make_route,
    search_branches,
)
from codegraph.agent.state import AgentState, initial_state
from codegraph.decider import Prices
from codegraph.decider.prompts import PROMPT_VERSION as DECIDER_PROMPT_VERSION
from codegraph.graph.names import NameLookup
from codegraph.target import IndexTarget
from codegraph.tracing import TraceLinks, traced_span

TRACE_NAME = "agent"
RECURSION_LIMIT = 50  # the longest path (two rewrites, both searches, a revision) is ~20 steps


@dataclass
class AgentComponents:
    decider: Any  # plan, grade_context, check_grounding
    writer: Any  # extract_entities, rewrite_query
    retriever: Any  # search(query, config, filter)
    toolkit: Any  # tools(), call(tool, **arguments)
    planner: Any  # a LangChain chat model for the graph tools
    answer_model: Any  # a LangChain chat model for the answer
    lines: SourceLines  # chunks' source with file line numbers
    rewriter: Any = None  # rewrite_query (8.12: its own effort); None: the writer


@dataclass(frozen=True)
class AgentConfig:
    """What the agent is built with (fixed at build time; per-run options are separate)."""

    top_k: int = 10
    max_context_chunks: int = 20
    merge_rerank: bool = True  # Fix 1 (D1): new chunks ordered by rerank score at the merge
    bridge_pins: int = 2  # Fix 1 (D2): cut chunks connecting kept ones, pinned in
    # Fix 1 (D9): a bridge's two ends must be graded relevant or in the merge's first this many
    # (the hybrid search's own depth, AGENT_HYBRID_TOP_K); None lets any kept chunk be an end
    bridge_endpoint_depth: int | None = 10
    name_lookup: bool = True  # R2: tell the answer which of the question's names do not exist
    graph_max_tool_calls: int = 4
    graph_max_rounds: int = 2
    sufficient_thresholds: tuple[tuple[str, float], ...] = (("jev", 0.90), ("llm", 0.80))
    supported_threshold: float = 0.50
    commit: str = ""
    answer_model: str | None = None
    planner_model: str | None = None
    planner_cache: bool = False
    context_trim: ContextTrim = field(default_factory=ContextTrim)

    @classmethod
    def from_settings(cls, settings: Any) -> "AgentConfig":
        return cls(
            top_k=settings.agent_hybrid_top_k,
            max_context_chunks=settings.agent_max_context_chunks,
            merge_rerank=settings.agent_merge_rerank,
            bridge_pins=settings.agent_bridge_pins,
            bridge_endpoint_depth=settings.agent_hybrid_top_k,
            name_lookup=settings.agent_name_lookup,
            graph_max_tool_calls=settings.agent_graph_max_tool_calls,
            graph_max_rounds=settings.agent_graph_max_rounds,
            sufficient_thresholds=tuple(sorted(settings.agent_sufficient_thresholds.items())),
            supported_threshold=settings.agent_supported_threshold,
            commit=settings.target_repo_commit,
            answer_model=settings.answer_llm_model,
            planner_model=settings.fast_llm_model,
            planner_cache=settings.agent_planner_cache,
            context_trim=ContextTrim(
                test_max_lines=settings.agent_context_test_max_lines or None,
                test_window=settings.agent_context_test_window,
                outline_max_entries=settings.agent_context_outline_max_entries or None,
            ),
        )


def compile_workflow(
    components: AgentComponents,
    config: AgentConfig,
    *,
    prices: Prices,
    langfuse: Any = None,
    callbacks: list[Any] | None = None,
) -> Any:
    c = components
    thresholds = dict(config.sufficient_thresholds)
    nodes = {
        "route": make_route(c.decider, c.writer),
        "hybrid_search": make_hybrid_search(c.retriever, config.top_k),
        "graph_search": make_graph_search(
            c.toolkit,
            c.planner,
            max_calls=config.graph_max_tool_calls,
            max_rounds=config.graph_max_rounds,
            callbacks=callbacks,
            cache_prefix=config.planner_cache,
        ),
        "merge": make_merge(
            config.max_context_chunks,
            reranker=_reranker(c.retriever) if config.merge_rerank else None,
            graph=getattr(c.toolkit, "store", None) if config.bridge_pins else None,
            chunks=getattr(c.toolkit, "chunks", None),
            bridge_pins=config.bridge_pins,
            strong_depth=config.bridge_endpoint_depth,
        ),
        "grade_context": make_grade_context(c.decider, thresholds),
        "rewrite_query": make_rewrite_query(c.rewriter or c.writer),
        "generate": make_generate(
            c.answer_model,
            c.lines,
            commit=config.commit,
            callbacks=callbacks,
            configured_model=config.answer_model,
            trim=config.context_trim,
            names=name_lookup(c.toolkit) if config.name_lookup else None,
        ),
        "grounding_check": make_grounding_check(c.decider, config.supported_threshold),
    }
    inputs = {
        "hybrid_search": lambda s: {"query": (s.get("queries") or [None])[-1]},
        "graph_search": lambda s: {"entity": s.get("graph_entity")},
        "merge": lambda s: {"pool": list(s.get("pool") or {})},
        "grade_context": lambda s: {"chunk_ids": list(s.get("pool") or {})},
        "rewrite_query": lambda s: {"queries": list(s.get("queries") or [])},
        "generate": lambda s: {"chunk_ids": list(s.get("pool") or {})},
        "grounding_check": lambda s: {"answer": s["drafts"][-1].text if s.get("drafts") else None},
    }
    builder = StateGraph(AgentState, context_schema=AgentOptions)
    for name, fn in nodes.items():
        builder.add_node(
            name, traced_node(name, fn, prices=prices, langfuse=langfuse, inputs=inputs.get(name))
        )
    builder.add_edge(START, "route")
    builder.add_conditional_edges("route", search_branches, ["hybrid_search", "graph_search"])
    # One edge each into merge (not add_edge([...], "merge"), which would wait for both).
    builder.add_edge("hybrid_search", "merge")
    builder.add_edge("graph_search", "merge")
    builder.add_edge("merge", "grade_context")
    builder.add_conditional_edges("grade_context", after_grade, ["generate", "rewrite_query"])
    builder.add_conditional_edges(
        "rewrite_query", after_rewrite, ["hybrid_search", "graph_search", "generate"]
    )
    builder.add_conditional_edges("generate", after_generate, ["grounding_check", END])
    builder.add_conditional_edges("grounding_check", after_grounding, ["generate", END])
    return builder.compile()


def name_lookup(toolkit: Any) -> NameLookup | None:
    """The lookup on the toolkit's code graph and source (None for a test's fake toolkit)."""
    store, chunks = getattr(toolkit, "store", None), getattr(toolkit, "chunks", None)
    if store is None or chunks is None:
        return None
    return NameLookup(store, chunks, getattr(toolkit, "dependencies", None))


def _reranker(retriever: Any) -> Any:
    """The retriever's reranker, when it has one that scores (test fakes may not)."""
    reranker = getattr(retriever, "reranker", None)
    return reranker if callable(getattr(reranker, "rerank", None)) else None


def compile_pipeline(
    components: AgentComponents,
    config: AgentConfig,
    retrieval: Any,
    *,
    prices: Prices,
    langfuse: Any = None,
    callbacks: list[Any] | None = None,
) -> Any:
    """The baselines A, B and C (8.4): one search with ``retrieval`` (its top ``top_k``), then
    the agent's own answer and grounding nodes, with one revision. No route, grade or loop:
    every answer is "answered" (``fixed_status``), so the answer step is the agent's and only
    what reaches it differs.

    ::

        START -> hybrid_search -> generate -> grounding_check -> generate (one revision) | END
    """
    c = components
    nodes = {
        "hybrid_search": make_hybrid_search(c.retriever, config.top_k, retrieval),
        "generate": make_generate(
            c.answer_model,
            c.lines,
            commit=config.commit,
            callbacks=callbacks,
            configured_model=config.answer_model,
            trim=config.context_trim,
        ),
        "grounding_check": make_grounding_check(c.decider, config.supported_threshold),
    }
    inputs = {
        "hybrid_search": lambda s: {"query": (s.get("queries") or [None])[-1]},
        "generate": lambda s: {"chunk_ids": list(s.get("pool") or {})},
        "grounding_check": lambda s: {"answer": s["drafts"][-1].text if s.get("drafts") else None},
    }
    builder = StateGraph(AgentState, context_schema=AgentOptions)
    for name, fn in nodes.items():
        builder.add_node(
            name, traced_node(name, fn, prices=prices, langfuse=langfuse, inputs=inputs.get(name))
        )
    builder.add_edge(START, "hybrid_search")
    builder.add_edge("hybrid_search", "generate")
    builder.add_conditional_edges("generate", after_generate, ["grounding_check", END])
    builder.add_conditional_edges("grounding_check", after_grounding, ["generate", END])
    return builder.compile()


class Agent:
    def __init__(
        self,
        components: AgentComponents,
        config: AgentConfig,
        *,
        prices: Prices,
        options: AgentOptions | None = None,
        langfuse: Any = None,
        callbacks: list[Any] | None = None,
        workflow: Any = None,
        settings_record: Mapping[str, Any] | None = None,
        links: TraceLinks | None = None,
    ) -> None:
        self.components = components
        self.links = links or TraceLinks(langfuse)
        self.config = config
        self.settings_record = dict(settings_record) if settings_record else None
        self.options = options or AgentOptions()
        self.langfuse = langfuse
        self.workflow = workflow or compile_workflow(
            components, config, prices=prices, langfuse=langfuse, callbacks=callbacks
        )

    system = "agent"

    def initial(self, question: str) -> AgentState:
        return initial_state(question)

    def metadata(self, options: AgentOptions) -> dict[str, Any]:
        return {
            "agent_prompt_version": AGENT_PROMPT_VERSION,
            "decider_prompt_version": DECIDER_PROMPT_VERSION,
            "config": jsonable(self.config.__dict__),
            "options": jsonable(options.__dict__),
            **({"settings": self.settings_record} if self.settings_record else {}),
        }

    def stream(
        self,
        question: str,
        options: AgentOptions | None = None,
        *,
        trace_attributes: Mapping[str, Any] | None = None,
    ) -> Iterator[NodeEvent | AgentAnswer]:
        """Run the agent, yielding a ``NodeEvent`` after each node visit and the
        ``AgentAnswer`` last. Iterate it to the end on one thread: the trace's spans are
        attached to the thread that opens them. ``trace_attributes`` (``user_id``,
        ``session_id``, ``tags``, ``metadata``) are added to the trace."""
        options = options or self.options
        started = time.perf_counter()
        trace_id = trace_url = None
        with traced_span(
            self.langfuse,
            ROOT_SPAN,
            input={"question": question},
            metadata=self.metadata(options),
        ) as root:
            if self.langfuse is not None:
                trace_id = self.langfuse.get_current_trace_id()
                trace_url = self.links.url(trace_id)
            final: dict[str, Any] | None = None
            try:
                with _trace_attributes(self.langfuse, trace_attributes):
                    seen = 0
                    for part in self.workflow.stream(
                        self.initial(question),
                        context=options,
                        config={"recursion_limit": RECURSION_LIMIT},
                        stream_mode="values",
                        version="v2",
                    ):
                        state = part["data"]
                        steps = state.get("steps") or []
                        new, seen = steps[seen:], len(steps)
                        final = state
                        for step in new:
                            yield node_event(step, state)
                if final is None:
                    raise RuntimeError("the workflow produced no state")
            except Exception as exc:
                root.update(
                    output={"error": {"type": type(exc).__name__, "message": str(exc)}},
                    level="ERROR",
                    status_message=f"{type(exc).__name__}: {exc}",
                )
                raise
            elapsed = (time.perf_counter() - started) * 1000
            answer = AgentAnswer.from_state(
                final, elapsed_ms=round(elapsed, 1), trace_id=trace_id, trace_url=trace_url
            )
            root.update(output=root_output(answer))
        yield answer

    def run(
        self,
        question: str,
        options: AgentOptions | None = None,
        *,
        trace_attributes: Mapping[str, Any] | None = None,
    ) -> AgentAnswer:
        """The last item of ``stream``."""
        answer = None
        for item in self.stream(question, options, trace_attributes=trace_attributes):
            if isinstance(item, AgentAnswer):
                answer = item
        assert answer is not None
        return answer

    def flush(self) -> None:
        if self.langfuse is not None:
            self.langfuse.flush()


def root_output(answer: AgentAnswer) -> dict[str, Any]:
    return {
        "answer": answer.answer,
        "status": answer.status,
        "grounded": answer.grounded,
        "route": answer.route,
        "route_reason": answer.route_reason,
        "rewrites": answer.rewrites,
        "revised": answer.revised,
        "chunk_ids": list(answer.chunk_ids),
        "citations_outside_context": [c.text for c in answer.outside_context],
        "usage": answer.usage,
        "cost_usd": answer.cost_usd,
        "elapsed_ms": answer.elapsed_ms,
        "errors": [e.model_dump() for e in answer.errors],
    }


class _NoAttributes:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: Any) -> None:
        return None


def _trace_attributes(langfuse: Any, extra: Mapping[str, Any] | None = None) -> Any:
    """Name the trace (Langfuse's trace name, for filtering in its UI), plus the caller's
    ``user_id``, ``session_id``, ``metadata`` and extra ``tags`` (the API's, Stage 10)."""
    if langfuse is None:
        return _NoAttributes()
    from langfuse import propagate_attributes

    extra = dict(extra or {})
    unknown = set(extra) - {"user_id", "session_id", "metadata", "tags"}
    if unknown:
        raise ValueError(f"unknown trace attributes: {sorted(unknown)}")
    tags = ["agent", AGENT_PROMPT_VERSION, *extra.pop("tags", ())]
    return propagate_attributes(trace_name=TRACE_NAME, tags=tags, **extra)


class Pipeline(Agent):
    """A baseline (8.4): ``compile_pipeline`` behind the agent's interface, so the eval runner,
    the trace check, the judge and the reports work on it unchanged."""

    def __init__(
        self,
        components: AgentComponents,
        config: AgentConfig,
        retrieval_name: str,
        retrieval: Any,
        *,
        prices: Prices,
        options: AgentOptions | None = None,
        langfuse: Any = None,
        callbacks: list[Any] | None = None,
        links: TraceLinks | None = None,
    ) -> None:
        self.retrieval_name = retrieval_name
        self.retrieval = retrieval
        self.system = f"pipeline {retrieval_name}"
        workflow = compile_pipeline(
            components, config, retrieval, prices=prices, langfuse=langfuse, callbacks=callbacks
        )
        super().__init__(
            components,
            config,
            prices=prices,
            options=options,
            langfuse=langfuse,
            callbacks=callbacks,
            workflow=workflow,
            links=links,
        )

    def initial(self, question: str) -> AgentState:
        state = initial_state(question)
        state.update(
            route="lookup", route_reason="pipeline", fixed_status="answered", queries=[question]
        )
        return state

    def metadata(self, options: AgentOptions) -> dict[str, Any]:
        return {
            **super().metadata(options),
            "pipeline": {"retrieval": self.retrieval_name, "config": self.retrieval.model_dump()},
        }


def build_pipeline(
    settings: Any,
    retrieval_name: str,
    retrieval: Any,
    *,
    langfuse: Any = None,
    components: AgentComponents | None = None,
    use_cache: bool = True,
) -> Pipeline:
    """A baseline on the agent's components (only the retriever, the answer model, the
    decider's grounding check and the source lines are used)."""
    if components is None:
        components = real_components(settings, langfuse=langfuse, use_cache=use_cache)
    callbacks = None
    if langfuse is not None:
        from langfuse.langchain import CallbackHandler

        callbacks = [CallbackHandler()]
    return Pipeline(
        components,
        AgentConfig.from_settings(settings),
        retrieval_name,
        retrieval,
        prices=Prices(settings.llm_prices_per_mtok),
        options=AgentOptions(),
        langfuse=langfuse,
        callbacks=callbacks,
        links=TraceLinks.from_settings(langfuse, settings),
    )


def recorded_settings(settings: Any) -> dict[str, Any]:
    """The settings a run depends on beyond ``AgentConfig`` and ``AgentOptions`` (8.13): the
    decider, the models' effort, the retrieval configuration. Recorded in every run file from
    8.13 and checked by ``codegraph eval gate``."""
    from codegraph.retrieval.retriever import DEFAULT_CONFIG

    names = (
        "decider_backend",
        "jev_model",
        "fast_llm_model",
        "decider_llm_effort",
        "decider_llm_thinking",
        "writer_rewrite_effort",
        "writer_rewrite_thinking",
        "agent_planner_effort",
        "answer_llm_effort",
        "answer_llm_thinking",
        "answer_llm_max_tokens",
        "answer_llm_fallbacks",
        "embedding_model",
        "reranker_model",
    )
    record: dict[str, Any] = {n: getattr(settings, n) for n in names}
    record["retrieval"] = DEFAULT_CONFIG.model_dump(mode="json")
    return record


def build_agent(
    settings: Any,
    *,
    langfuse: Any = None,
    components: AgentComponents | None = None,
    options: AgentOptions | None = None,
    use_cache: bool = True,
    target: IndexTarget | None = None,
) -> Agent:
    """The agent as configured, over ``target`` (the evaluation's index unless named), whose
    commit the refusals name. Real components unless ``components`` is given."""
    config = AgentConfig.from_settings(settings)
    if target is not None:
        config = replace(config, commit=target.commit)
    if components is None:
        components = real_components(
            settings, langfuse=langfuse, use_cache=use_cache, target=target
        )
    callbacks = None
    if langfuse is not None:
        from langfuse.langchain import CallbackHandler

        callbacks = [CallbackHandler()]
    return Agent(
        components,
        config,
        prices=Prices(settings.llm_prices_per_mtok),
        options=options or AgentOptions.from_settings(settings),
        langfuse=langfuse,
        callbacks=callbacks,
        settings_record=recorded_settings(settings),
        links=TraceLinks.from_settings(langfuse, settings),
    )


def real_components(
    settings: Any,
    *,
    langfuse: Any = None,
    use_cache: bool = True,
    target: IndexTarget | None = None,
) -> AgentComponents:
    from codegraph.decider import make_decider, make_query_writer
    from codegraph.graph.entities import EntityResolver
    from codegraph.graph.tools import GraphToolkit
    from codegraph.retrieval.retriever import HybridRetriever

    target = target or IndexTarget.evaluation(settings)
    toolkit = GraphToolkit.from_settings(settings, langfuse=langfuse, target=target)
    return AgentComponents(
        decider=make_decider(settings, langfuse=langfuse, use_cache=use_cache),
        # Names are resolved on the code graph without search (Stage 6.6).
        writer=make_query_writer(
            settings,
            langfuse=langfuse,
            use_cache=use_cache,
            resolver=EntityResolver(toolkit.store, None),
        ),
        rewriter=make_query_writer(
            settings.model_copy(
                update={
                    "decider_llm_effort": settings.writer_rewrite_effort,
                    "decider_llm_thinking": settings.writer_rewrite_thinking,
                }
            ),
            langfuse=langfuse,
            use_cache=use_cache,
            resolver=EntityResolver(toolkit.store, None),
        ),
        retriever=HybridRetriever.from_settings(
            settings, langfuse=langfuse, use_cache=use_cache, collection=target.collection
        ),
        toolkit=toolkit,
        planner=make_planner_model(settings),
        answer_model=make_answer_model(settings),
        lines=SourceLines(toolkit.chunks),
    )
