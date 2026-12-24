"""The graph tools, as LangChain tools (Stage 5.6).

Seven structured tools over the code graph: ``find_entity``, ``get_callers``,
``get_callees``, ``get_subclasses``, ``get_bases``, ``get_impact`` and ``get_path``. Each
takes a name as a person writes it (resolved by ``codegraph.graph.entities``), runs a
traversal or a path search, and returns LangChain's ``content_and_artifact``: the outline
for the LLM as content, and the chunks as ``Document``s as the artifact
(``codegraph.graph.context``). A name that does not resolve, a tie, or an empty result
comes back as content the LLM can act on, never as an exception.

A ``GraphToolkit`` holds what the tools share (the graph, the chunks, the resolver, the
path finder, the Langfuse client), and every call goes through ``GraphToolkit.call``: one
Langfuse observation of type ``tool``, named after the tool, with the arguments as input
and, as output, how each name resolved, the result's nodes and counts, the chunk ids, the
outline's size and the elapsed time. The hybrid-search fallback nests its own
``retrieve`` observation under it. Stage 7's LangChain handler also records tool runs;
Stage 7 decides which of the two keeps the record, so each call is recorded once.

The argument schemas follow ``codegraph.graph.tool_spec``, so the tools accept exactly
what the evaluation's tool-call plans may name.
"""

import time
from collections.abc import Callable
from typing import Any

from langchain_core.documents import Document
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from codegraph.config import Settings
from codegraph.graph.context import (
    ChunkStore,
    GraphContext,
    path_context,
    resolution_context,
    traversal_context,
)
from codegraph.graph.dependencies import DependencyNames, dependencies_path
from codegraph.graph.entities import EntityResolver, NameSearcher
from codegraph.graph.paths import PathFinder
from codegraph.graph.schema import CallContext, Confidence, NodeKind
from codegraph.graph.store import GraphStore
from codegraph.graph.tool_spec import (
    DEFAULT_LIMIT,
    DEPTH,
    MAX_HOPS,
    MAX_LIMIT,
    TOOL_NAMES,
    CodeSourceKind,
)
from codegraph.graph.traverse import TraversalFilters, traverse
from codegraph.ingestion.chunk import estimate_tokens
from codegraph.target import IndexTarget
from codegraph.tracing import traced_span

# --- argument schemas -----------------------------------------------------------------

_NAME = (
    "The function, method, class or module, as you would write it: a short name "
    "('solve_dependencies'), a dotted one ('APIRouter.get', 'fastapi.Depends'), or a short "
    "description of what the code does when you do not know its name."
)
_KIND = "Optional: the kind you mean, to choose between nodes of the same name."
_MIN_CONFIDENCE = (
    "Lowest edge confidence to follow: 'high', 'medium' (default) or 'low'. Ask for 'low' "
    "when the result says more exist there."
)
_CONTEXTS = (
    "Where calls count: 'body', 'decorator', 'module' (the default), plus 'signature' "
    "(calls in parameter defaults and annotations, such as Depends(...) or Security(...)) "
    "and 'class_body'."
)
_SOURCE_KINDS = "Only list nodes from these: 'library', 'test', 'example'. Default: all."
_WITHIN = (
    "Only list nodes under this qualified-name prefix: a package, module or class, such as "
    "'fastapi.security' or 'fastapi.routing.APIRouter'."
)
_REFERENCES = (
    "Count Depends(...)/Security(...) declarations as calls (default true): FastAPI calls a "
    "dependency on behalf of the function that declares it."
)
_LIMIT = f"Most nodes to list (default {DEFAULT_LIMIT}), nearest and library code first."


def _depth(tool: str) -> Any:
    default, maximum = DEPTH[tool]
    return Field(
        default=None,
        ge=1,
        le=maximum,
        description=f"How many steps to follow (default {default}, at most {maximum}).",
    )


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FindEntityArgs(_Args):
    name: str = Field(min_length=1, description=_NAME)
    kind: NodeKind | None = Field(default=None, description=_KIND)


class _TraversalArgs(_Args):
    name: str = Field(min_length=1, description=_NAME)
    kind: NodeKind | None = Field(default=None, description=_KIND)
    min_confidence: Confidence | None = Field(default=None, description=_MIN_CONFIDENCE)
    source_kinds: list[CodeSourceKind] | None = Field(default=None, description=_SOURCE_KINDS)
    within: str | None = Field(default=None, min_length=1, description=_WITHIN)
    limit: int | None = Field(default=None, ge=1, le=MAX_LIMIT, description=_LIMIT)


class CallersArgs(_TraversalArgs):
    depth: int | None = _depth("get_callers")
    contexts: list[CallContext] | None = Field(default=None, description=_CONTEXTS)
    include_references: bool | None = Field(default=None, description=_REFERENCES)


class CalleesArgs(_TraversalArgs):
    depth: int | None = _depth("get_callees")
    contexts: list[CallContext] | None = Field(default=None, description=_CONTEXTS)
    include_references: bool | None = Field(default=None, description=_REFERENCES)


class SubclassesArgs(_TraversalArgs):
    depth: int | None = _depth("get_subclasses")


class BasesArgs(_TraversalArgs):
    depth: int | None = _depth("get_bases")


class ImpactArgs(_TraversalArgs):
    depth: int | None = _depth("get_impact")
    contexts: list[CallContext] | None = Field(default=None, description=_CONTEXTS)


class PathArgs(_Args):
    source: str = Field(min_length=1, description="Where the chain starts. " + _NAME)
    target: str = Field(min_length=1, description="Where the chain ends. " + _NAME)
    max_hops: int | None = Field(
        default=None,
        ge=1,
        le=MAX_HOPS[1],
        description=f"Longest chain to look for (default {MAX_HOPS[0]}, at most {MAX_HOPS[1]}).",
    )
    min_confidence: Confidence | None = Field(default=None, description=_MIN_CONFIDENCE)
    contexts: list[CallContext] | None = Field(default=None, description=_CONTEXTS)
    include_references: bool | None = Field(default=None, description=_REFERENCES)


ARGS_SCHEMAS: dict[str, type[_Args]] = {
    "find_entity": FindEntityArgs,
    "get_callers": CallersArgs,
    "get_callees": CalleesArgs,
    "get_subclasses": SubclassesArgs,
    "get_bases": BasesArgs,
    "get_impact": ImpactArgs,
    "get_path": PathArgs,
}

DESCRIPTIONS: dict[str, str] = {
    "find_entity": (
        "Find which function, method, class or module in the FastAPI code a name or a short "
        "description refers to. Returns the best matches with their file and lines. Use it "
        "when a name may be ambiguous; the other tools resolve names themselves."
    ),
    "get_callers": (
        "List the functions and methods that call the given one (or build the given class), "
        "and those that declare it as a dependency with Depends/Security, each with the file, "
        "line and source line of the call. Use for 'who calls X', 'where is X used'."
    ),
    "get_callees": (
        "List what the given function or method calls (and the dependencies it declares), "
        "each with the line of the call. Code outside the repo is listed but not followed."
    ),
    "get_subclasses": (
        "List the classes that inherit from the given class (directly by default; set depth "
        "for subclasses of subclasses). The class may be outside the repo, such as "
        "'starlette.routing.Route'."
    ),
    "get_bases": (
        "List the base classes the given class inherits from (directly by default), including "
        "bases outside the repo, which are listed but not followed."
    ),
    "get_impact": (
        "List what could be affected if the given function, method or class changes: its "
        "callers, the functions that depend on it, its subclasses, and theirs in turn (two "
        "steps by default). Tests are summed by module."
    ),
    "get_path": (
        "Find the shortest call chains from one function, method or class to another, through "
        "calls, dependency declarations, inner functions (such as a returned decorator) and a "
        "class's __init__. Each step shows the line where it happens."
    ),
}


# --- the toolkit ----------------------------------------------------------------------


class LazyNameSearcher:
    """A ``NameSearcher`` built on first use, so making the tools needs no Qdrant or Voyage.

    A failure to build it propagates to the resolver, which reports it in the result.
    """

    def __init__(self, factory: Callable[[], NameSearcher]) -> None:
        self._factory = factory
        self._searcher: NameSearcher | None = None

    def search_names(self, query: str, limit: int) -> list[str]:
        if self._searcher is None:
            self._searcher = self._factory()
        return self._searcher.search_names(query, limit)


class GraphToolkit:
    def __init__(
        self,
        store: GraphStore,
        chunks: ChunkStore,
        *,
        searcher: NameSearcher | None = None,
        langfuse: Any = None,
        dependencies: DependencyNames | None = None,
    ) -> None:
        self.dependencies = dependencies  # the locked dependencies' names, for the name lookup
        self.store = store
        self.chunks = chunks
        self.resolver = EntityResolver(store, searcher)
        self.paths = PathFinder(store)
        self.langfuse = langfuse

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        langfuse: Any = None,
        search: bool = True,
        target: IndexTarget | None = None,
    ) -> "GraphToolkit":
        """The saved graph and chunks of ``target`` (the evaluation's by default), with
        hybrid search (Stage 3's default) over its collection as the fallback."""
        from codegraph.graph.entities import RetrieverNameSearcher
        from codegraph.graph.show import load_graph
        from codegraph.retrieval.retriever import HybridRetriever

        target = target or IndexTarget.evaluation(settings)
        searcher = None
        if search:
            searcher = LazyNameSearcher(
                lambda: RetrieverNameSearcher(
                    HybridRetriever.from_settings(
                        settings, langfuse=langfuse, collection=target.collection
                    )
                )
            )
        return cls(
            load_graph(settings, target),
            ChunkStore.from_path(target.chunks_path, target.source_root),
            searcher=searcher,
            langfuse=langfuse,
            dependencies=DependencyNames.load(dependencies_path(target.graph_path)),
        )

    # --- the calls ---------------------------------------------------------------------

    def call(self, tool: str, **arguments: Any) -> GraphContext:
        """Run one tool call, validated against its schema, as one traced observation."""
        if tool not in ARGS_SCHEMAS:
            raise ValueError(f"no graph tool {tool!r}")
        args = ARGS_SCHEMAS[tool].model_validate(arguments)
        given = args.model_dump(exclude_none=True)
        started = time.perf_counter()
        with traced_span(self.langfuse, tool, as_type="tool", input=given) as span:
            context, trace = self._run(tool, args)
            elapsed = (time.perf_counter() - started) * 1000
            output = {
                **trace,
                "chunk_ids": context.chunk_ids,
                "outline_tokens": estimate_tokens(context.content),
                "elapsed_ms": round(elapsed, 1),
            }
            span.update(output=output)
        context.trace = output
        return context

    def _run(self, tool: str, args: Any) -> tuple[GraphContext, dict[str, Any]]:
        if tool == "find_entity":
            resolution = self.resolver.resolve(args.name, kind=args.kind)
            return resolution_context(tool, resolution), {"resolution": resolution.trace_view()}
        if tool == "get_path":
            return self._path(args)
        resolution = self.resolver.resolve(args.name, kind=args.kind, within=args.within)
        trace: dict[str, Any] = {"resolution": resolution.trace_view()}
        if resolution.top is None:
            return resolution_context(tool, resolution), trace
        traversal = traverse(
            self.store,
            resolution.top.node.id,
            tool.removeprefix("get_"),  # type: ignore[arg-type]
            depth=args.depth,
            filters=self._filters(args),
        )
        trace["result"] = traversal.trace_view()
        context = traversal_context(
            traversal, self.chunks, store=self.store, query=args.name, resolution=resolution
        )
        return context, trace

    def _path(self, args: PathArgs) -> tuple[GraphContext, dict[str, Any]]:
        source = self.resolver.resolve(args.source)
        target = self.resolver.resolve(args.target)
        trace: dict[str, Any] = {"source": source.trace_view(), "target": target.trace_view()}
        for role, resolution in (("source", source), ("target", target)):
            if resolution.top is None:
                return resolution_context("get_path", resolution, role), trace
        assert source.top is not None and target.top is not None
        if source.top.node.id == target.top.node.id:
            text = f"get_path: source and target are the same node, {source.top.node.id}."
            return GraphContext(text), trace
        result = self.paths.find(
            source.top.node.id,
            target.top.node.id,
            max_hops=args.max_hops,
            filters=self._filters(args),
        )
        trace["result"] = result.trace_view()
        context = path_context(
            result,
            self.chunks,
            source_query=args.source,
            target_query=args.target,
            resolutions=(source, target),
        )
        return context, trace

    @staticmethod
    def _filters(args: Any) -> TraversalFilters:
        values: dict[str, Any] = {}
        for name in ("min_confidence", "include_references", "within", "limit"):
            value = getattr(args, name, None)
            if value is not None:
                values[name] = value
        for name in ("contexts", "source_kinds"):
            value = getattr(args, name, None)
            if value is not None:
                values[name] = tuple(value)
        return TraversalFilters(**values)

    # --- LangChain ---------------------------------------------------------------------

    def tools(self) -> list[StructuredTool]:
        return [self.tool(name) for name in TOOL_NAMES]

    def tool(self, name: str) -> StructuredTool:
        def run(**arguments: Any) -> tuple[str, list[Document]]:
            context = self.call(name, **arguments)
            return context.content, context.documents

        return StructuredTool.from_function(
            func=run,
            name=name,
            description=DESCRIPTIONS[name],
            args_schema=ARGS_SCHEMAS[name],
            response_format="content_and_artifact",
        )
