"""The graph tools' names, arguments, defaults and limits (Stage 5).

One place for what each tool accepts, shared by the tools themselves (5.6) and by the
hand-written tool-call plans the evaluation runs (5.1), so a plan can only name a call the
tools will take. The defaults are the Stage 5 decisions: medium confidence and above, CALLS
sites in a def's body, its decorators and module-level code, and REFERENCES (``Depends`` and
``Security``) counted with CALLS.
"""

from typing import Literal, get_args

from codegraph.graph.schema import CallContext, Confidence

ToolName = Literal[
    "find_entity",
    "get_callers",
    "get_callees",
    "get_subclasses",
    "get_bases",
    "get_impact",
    "get_path",
]
TOOL_NAMES: tuple[str, ...] = get_args(ToolName)

# Graph nodes come from code, so docs are not a source kind a traversal can return.
CodeSourceKind = Literal["library", "test", "example"]
CODE_SOURCE_KINDS: tuple[str, ...] = get_args(CodeSourceKind)

DEFAULT_MIN_CONFIDENCE: Confidence = "medium"
DEFAULT_CONTEXTS: tuple[CallContext, ...] = ("body", "decorator", "module")
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

# Depth for the traversals, hops for get_path: (default, max).
DEPTH: dict[str, tuple[int, int]] = {
    "get_callers": (1, 3),
    "get_callees": (1, 3),
    "get_subclasses": (1, 3),
    "get_bases": (1, 3),
    "get_impact": (2, 3),
}
MAX_HOPS: tuple[int, int] = (6, 8)

# The arguments each tool takes, besides its required ones.
_TRAVERSAL = frozenset({"kind", "depth", "min_confidence", "source_kinds", "within", "limit"})
TOOL_ARGUMENTS: dict[str, frozenset[str]] = {
    "find_entity": frozenset({"name", "kind"}),
    "get_callers": frozenset({"name", "contexts", "include_references"}) | _TRAVERSAL,
    "get_callees": frozenset({"name", "contexts", "include_references"}) | _TRAVERSAL,
    "get_subclasses": frozenset({"name"}) | _TRAVERSAL,
    "get_bases": frozenset({"name"}) | _TRAVERSAL,
    "get_impact": frozenset({"name", "contexts"}) | _TRAVERSAL,
    "get_path": frozenset(
        {"source", "target", "max_hops", "min_confidence", "contexts", "include_references"}
    ),
}
REQUIRED_ARGUMENTS: dict[str, frozenset[str]] = {
    tool: frozenset({"source", "target"}) if tool == "get_path" else frozenset({"name"})
    for tool in TOOL_NAMES
}


def within_matches(qualified_name: str, prefix: str) -> bool:
    """True when ``qualified_name`` is ``prefix`` or lies under it at a dot boundary.

    ``within`` names a package, a module or a class: ``fastapi.security`` holds
    ``fastapi.security.http.HTTPBase`` but not ``fastapi.security_utils``.
    """
    return qualified_name == prefix or qualified_name.startswith(prefix + ".")
