"""Entity resolution: from a name as a person or an LLM writes it to code-graph nodes.

The graph tools start from a node, but a question says ``solve_dependencies``,
``fastapi.Depends``, ``APIRouter.get`` or only describes what the code does. Resolution
tries these steps in order and stops at the first that matches:

1. **exact**: the qualified name itself (a ``#partN`` suffix, backticks and a trailing
   ``()`` are dropped first);
2. **reexport**: a dotted name read through the graph's IMPORTS sites, the way Python
   would look it up: ``fastapi.Depends`` → ``fastapi.param_functions.Depends``,
   ``fastapi.FastAPI.get`` → ``fastapi.applications.FastAPI.get``, star imports
   included, with a guard against cycles;
3. **suffix**: a dotted name that ends a qualified name at a dot (``APIRouter.get``,
   ``security.HTTPBase``); ``<locals>`` and ``@N`` are ignored when comparing, so
   ``get_request_handler.app`` finds ``get_request_handler.<locals>.app``;
4. **short_name**: a bare name, matched against every node's last segment;
5. **search**: hybrid search (Stage 3's default configuration) for code chunks, each
   mapped to its node by ``qualified_name``; the first few distinct nodes.

Several candidates are ranked by a fixed key, best first: a ``kind`` hint matched;
inside the tool's ``within`` scope, when the tool has one (``HTTPBase`` asked about
``within="fastapi.security"`` is ``fastapi.security.http.HTTPBase``, not the OpenAPI
model of the same name in ``fastapi.openapi.models``); library, then External, then
example, then test code; public before private; a name some package's ``__init__``
imports (the repo's public API) before one it does not; outside ``<locals>`` before
inside; fewer segments. When the best two share the whole key the result is a **tie**,
and the tools list the candidates instead of guessing.

Search results keep the search's order within the first three keys (kind hint,
``within``, source kind): a description of what FastAPI does should start from
FastAPI's code before a test that exercises it. For a description (text with spaces)
the top search result is used; for a name that only search found (a typo, or an
External the repo never imports) the results are **suggestions**, never used without
asking, since the name itself is not in the graph.

No LLM is involved: extracting entities from a question is Stage 6's.
"""

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from codegraph.graph.schema import Node
from codegraph.graph.store import GraphStore
from codegraph.graph.tool_spec import within_matches
from codegraph.retrieval.filters import SearchFilter
from codegraph.retrieval.retriever import DEFAULT_CONFIG, HybridRetriever, RetrievalConfig

MatchStep = Literal["exact", "reexport", "suffix", "short_name", "search"]
Status = Literal["resolved", "tie", "suggestions", "not_found"]

SEARCH_LIMIT = 3  # distinct nodes taken from search
MAX_CANDIDATES = 10  # candidates kept in a result

# Library code first: questions are about FastAPI. External names are what the library
# builds on, so they come before example and test code.
SOURCE_ORDER = {"library": 0, "external": 1, "example": 2, "test": 3, "doc": 4}

_PART = re.compile(r"#part\d+$")
_CALL = re.compile(r"\(\s*\)$")
_REPEAT = re.compile(r"@\d+$")
_IDENTIFIER = re.compile(r"[A-Za-z_<][\w<>@]*(?:\.[A-Za-z_<][\w<>@]*)*")

# Code chunks only: doc sections have no node.
CODE_ONLY = SearchFilter(kinds=("module", "class", "function", "method"))


def normalize_name(text: str) -> str:
    """The name without quotes, backticks, a trailing ``()`` or a ``#partN`` suffix."""
    name = text.strip().strip("`'\"").strip()
    name = _CALL.sub("", name)
    return _PART.sub("", name)


def is_identifier(name: str) -> bool:
    """True for a dotted Python name, False for a description."""
    return _IDENTIFIER.fullmatch(name) is not None


def plain_name(node_id: str) -> str:
    """The qualified name without ``<locals>`` segments and ``@N`` repeat markers."""
    return ".".join(_REPEAT.sub("", part) for part in node_id.split(".") if part != "<locals>")


def _is_private(node: Node) -> bool:
    if node.kind != "external":
        return node.is_private
    return any(
        part.startswith("_") and not (part.startswith("__") and part.endswith("__"))
        for part in node.id.split(".")
    )


def _kind_matches(kind: str, hint: str) -> bool:
    # A function and a method are easy to confuse when naming them.
    if {kind, hint} <= {"function", "method"}:
        return True
    return kind == hint


@dataclass(frozen=True)
class Candidate:
    node: Node
    matched_by: MatchStep
    via: str | None = None  # the name a reexport was read through, as written

    def trace_view(self) -> dict[str, Any]:
        view: dict[str, Any] = {
            "id": self.node.id,
            "kind": self.node.kind,
            "matched_by": self.matched_by,
        }
        if self.node.location:
            view["location"] = self.node.location
        return view


@dataclass(frozen=True)
class Resolution:
    query: str  # as given
    name: str  # normalized
    status: Status
    candidates: tuple[Candidate, ...] = ()
    total: int = 0  # candidates found, before the cap
    tied: int = 0  # for a tie: how many candidates share the best rank
    search_error: str | None = None

    @property
    def top(self) -> Candidate | None:
        """The candidate to use, or None when the result is a tie, suggestions or nothing."""
        return self.candidates[0] if self.status == "resolved" else None

    @property
    def runners_up(self) -> tuple[Candidate, ...]:
        return self.candidates[1:] if self.status == "resolved" else ()

    @property
    def matched_by(self) -> MatchStep | None:
        return self.candidates[0].matched_by if self.candidates else None

    def trace_view(self) -> dict[str, Any]:
        view: dict[str, Any] = {
            "query": self.query,
            "status": self.status,
            "matched_by": self.matched_by,
            "candidates": [c.trace_view() for c in self.candidates[:5]],
            "total": self.total,
        }
        if self.search_error:
            view["search_error"] = self.search_error
        return view


class NameSearcher(Protocol):
    """Finds the qualified names of code chunks for a text, best first."""

    def search_names(self, query: str, limit: int) -> list[str]: ...


class RetrieverNameSearcher:
    """The Stage 3 hybrid retriever, over code chunks, as a ``NameSearcher``."""

    def __init__(self, retriever: HybridRetriever, config: RetrievalConfig = DEFAULT_CONFIG):
        self.retriever = retriever
        self.config = config

    def search_names(self, query: str, limit: int) -> list[str]:
        result = self.retriever.search(query, self.config, CODE_ONLY)
        names: list[str] = []
        for retrieved in result.chunks:
            name = retrieved.chunk.qualified_name
            if name and name not in names:
                names.append(name)
                if len(names) == limit:
                    break
        return names


@dataclass
class EntityResolver:
    store: GraphStore
    searcher: NameSearcher | None = None
    search_limit: int = SEARCH_LIMIT
    max_candidates: int = MAX_CANDIDATES
    _by_last: dict[str, list[str]] = field(init=False, repr=False)
    _exported: frozenset[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        by_last: dict[str, list[str]] = defaultdict(list)
        exported: set[str] = set()
        for node in self.store.nodes():
            by_last[plain_name(node.id).rsplit(".", 1)[-1]].append(node.id)
            if node.kind == "module" and (node.file_path or "").endswith("__init__.py"):
                exported.update(e.target for e in self.store.out_edges(node.id, ["IMPORTS"]))
        self._by_last = dict(by_last)
        self._exported = frozenset(exported)

    # --- the steps -------------------------------------------------------------------

    def resolve(self, text: str, kind: str | None = None, within: str | None = None) -> Resolution:
        """Resolve ``text``; ``kind`` and ``within`` only rank candidates, never drop them."""
        prefs = (kind, within)
        name = normalize_name(text)
        if not name:
            return Resolution(query=text, name=name, status="not_found")

        node = self.store.node(name)
        if node is not None:
            return self._result(text, name, [Candidate(node, "exact")], prefs, ranked=False)

        if is_identifier(name):
            if "." in name:
                target = self._through_imports(name, set())
                if target is not None:
                    found = self.store.node(target)
                    assert found is not None
                    candidate = Candidate(found, "reexport", via=name)
                    return self._result(text, name, [candidate], prefs, ranked=False)
                plain = plain_name(name)
                last = plain.rsplit(".", 1)[-1]
                suffix = [
                    Candidate(self._node(i), "suffix")
                    for i in self._by_last.get(last, ())
                    if plain_name(i).endswith("." + plain)
                ]
                if suffix:
                    return self._result(text, name, suffix, prefs, ranked=True)
            else:
                short = [
                    Candidate(self._node(i), "short_name") for i in self._by_last.get(name, ())
                ]
                if short:
                    return self._result(text, name, short, prefs, ranked=True)

        return self._search(text, name, prefs)

    def _through_imports(self, name: str, seen: set[str]) -> str | None:
        """The node a dotted name reaches through module imports, or None.

        The longest prefix that is a module decides; the next segment must be a name that
        module imports (``from x import y [as z]``, or any of its star imports), and the
        rest is looked up under what it imported.
        """
        if name in seen:
            return None
        seen.add(name)
        parts = name.split(".")
        for i in range(len(parts) - 1, 0, -1):
            prefix = ".".join(parts[:i])
            module = self.store.node(prefix)
            if module is None or module.kind != "module":
                continue
            head, rest = parts[i], parts[i + 1 :]
            stars: list[str] = []
            for edge in self.store.out_edges(prefix, ["IMPORTS"]):
                for site in edge.sites:
                    if site.star:
                        stars.append(edge.target)
                        continue
                    bound = site.alias or (site.as_written or "").rsplit(".", 1)[-1]
                    if bound == head:
                        found = self._lookup(".".join([edge.target, *rest]), seen)
                        if found is not None:
                            return found
            for star in stars:
                found = self._lookup(".".join([star, head, *rest]), seen)
                if found is not None:
                    return found
            return None
        return None

    def _lookup(self, name: str, seen: set[str]) -> str | None:
        if self.store.has_node(name):
            return name
        return self._through_imports(name, seen)

    def _search(self, text: str, name: str, prefs: tuple[str | None, str | None]) -> Resolution:
        if self.searcher is None:
            return Resolution(query=text, name=name, status="not_found")
        try:
            names = self.searcher.search_names(name, self.search_limit)
        except Exception as error:  # a search outage must not break the tool
            return Resolution(
                query=text,
                name=name,
                status="not_found",
                search_error=f"{type(error).__name__}: {error}",
            )
        hits: list[Candidate] = []
        for qualified in names:
            node = self.store.node(qualified)
            if node is not None and all(h.node.id != node.id for h in hits):
                hits.append(Candidate(node, "search"))
        if not hits:
            return Resolution(query=text, name=name, status="not_found")
        order = {c.node.id: rank for rank, c in enumerate(hits)}
        hits.sort(key=lambda c: (*self._rank_key(c.node, prefs)[:3], order[c.node.id]))
        status: Status = "suggestions" if is_identifier(name) else "resolved"
        return Resolution(
            query=text, name=name, status=status, candidates=tuple(hits), total=len(hits)
        )

    # --- ranking ---------------------------------------------------------------------

    def _rank_key(self, node: Node, prefs: tuple[str | None, str | None]) -> tuple[int, ...]:
        kind, within = prefs
        return (
            0 if kind is None or _kind_matches(node.kind, kind) else 1,
            0 if within is None or within_matches(node.id, within) else 1,
            SOURCE_ORDER[node.source_kind or "external"],
            1 if _is_private(node) else 0,
            0 if node.id in self._exported else 1,
            1 if "<locals>" in node.id else 0,
            len(plain_name(node.id).split(".")),
        )

    def _result(
        self,
        text: str,
        name: str,
        candidates: Sequence[Candidate],
        prefs: tuple[str | None, str | None],
        *,
        ranked: bool,
    ) -> Resolution:
        ordered = sorted(candidates, key=lambda c: (self._rank_key(c.node, prefs), c.node.id))
        best = self._rank_key(ordered[0].node, prefs)
        tied = sum(1 for c in ordered if self._rank_key(c.node, prefs) == best)
        tie = ranked and tied > 1
        return Resolution(
            query=text,
            name=name,
            status="tie" if tie else "resolved",
            candidates=tuple(ordered[: self.max_candidates]),
            total=len(ordered),
            tied=tied if tie else 0,
        )

    def _node(self, node_id: str) -> Node:
        node = self.store.node(node_id)
        assert node is not None
        return node
