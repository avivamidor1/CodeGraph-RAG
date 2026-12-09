"""The code graph's schema: nodes, edges, sites, confidence and resolution rules.

Node IDs are the chunker's qualified names (``fastapi.routing.APIRouter.get``,
``fastapi.routing.get_request_handler.<locals>.app``), and a module node is named
after its module, so a node and its chunks share a name by construction. An
External node is named by the import path as written in the repo
(``starlette.routing.Route``).

There is at most one edge per (source, target, type). Each edge lists its
**sites**: the places in the source that produced it, each with the line, the
resolution rule and the confidence that rule gives. The edge's confidence is the
highest of its sites'.

Every rule has one confidence level (``RULE_CONFIDENCE``), so a site's
confidence can be read per rule as well as per level when precision is
measured (Stage 4.7).
"""

from typing import Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from codegraph.ingestion.files import SourceKind

NodeKind = Literal["module", "class", "function", "method", "external"]
EdgeType = Literal["CONTAINS", "IMPORTS", "CALLS", "INHERITS", "REFERENCES"]
Confidence = Literal["low", "medium", "high"]

# Where a call runs: a def's own body; its decorators, defaults or annotations
# (evaluated in the enclosing scope, as in Python); a class body; module-level code.
CallContext = Literal["body", "decorator", "signature", "class_body", "module"]

Rule = Literal[
    # CONTAINS mirrors the chunker's parent_name
    "definition",
    # IMPORTS: the imported name is defined in the target, or reached through re-exports
    "import",
    "reexport",
    # CALLS, INHERITS and REFERENCES, resolved through definitions and imports
    "scope",  # a name bound by def, class or import in an enclosing scope
    "module_attribute",  # module_alias.name
    "class_attribute",  # ClassName.method
    "self_mro",  # self.m / cls.m through the enclosing class's MRO
    "super_mro",  # super().m from the next class in that MRO
    # the receiver's type inferred in one step
    "constructor_type",  # x = SomeClass(...); self.x = SomeClass(...)
    "annotation_type",  # a parameter, variable or class-level attribute annotation
    # the receiver's type is unknown, but one class in the repo defines the name
    "unique_method_name",
]

RULE_CONFIDENCE: dict[str, Confidence] = {
    "definition": "high",
    "import": "high",
    "reexport": "high",
    "scope": "high",
    "module_attribute": "high",
    "class_attribute": "high",
    "self_mro": "high",
    "super_mro": "high",
    "constructor_type": "medium",
    "annotation_type": "medium",
    "unique_method_name": "low",
}

# Fixed before anything is measured (see the Stage 4 file).
UnresolvedReason = Literal[
    "dynamic_callable",  # a parameter, variable or attribute holding a callable, or a call result
    "ambiguous_method",  # unknown receiver, two or more classes in the repo define the name
    "unknown_receiver",  # unknown receiver, no class in the repo defines the name
    "unbound_name",  # a name bound nowhere visible
]

DependsVia = Literal["Depends", "Security"]
DependsForm = Literal["default", "annotated", "alias", "no_argument", "dependencies"]

CONFIDENCE_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
NODE_KINDS: tuple[str, ...] = get_args(NodeKind)
EDGE_TYPES: tuple[str, ...] = get_args(EdgeType)
CONFIDENCES: tuple[str, ...] = get_args(Confidence)
UNRESOLVED_REASONS: tuple[str, ...] = get_args(UnresolvedReason)

# Which rules may produce which edge type.
EDGE_RULES: dict[str, frozenset[str]] = {
    "CONTAINS": frozenset({"definition"}),
    "IMPORTS": frozenset({"import", "reexport"}),
    "CALLS": frozenset(
        {
            "scope",
            "module_attribute",
            "class_attribute",
            "self_mro",
            "super_mro",
            "constructor_type",
            "annotation_type",
            "unique_method_name",
        }
    ),
    "INHERITS": frozenset({"scope", "module_attribute", "class_attribute"}),
    # Depends() with no argument points at the annotation's class, resolved by "scope" too;
    # a callable instance (Depends(oauth2_scheme)) points at its class's __call__, typed
    # in one step like a call's receiver
    "REFERENCES": frozenset(
        {"scope", "module_attribute", "class_attribute", "constructor_type", "annotation_type"}
    ),
}

# Site fields that only one edge type may carry.
_IMPORT_FIELDS = ("as_written", "alias", "type_checking", "guarded", "star")
_REFERENCE_FIELDS = ("via", "form", "scopes", "use_cache")


def at_least(confidence: str, minimum: str) -> bool:
    """True when ``confidence`` is ``minimum`` or higher."""
    return CONFIDENCE_RANK[confidence] >= CONFIDENCE_RANK[minimum]


class Node(BaseModel):
    """A module, class, function, method, or an External name outside the repo."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # the qualified name (or the import path, for an External)
    kind: NodeKind
    name: str  # the short name as written: "get", "routing", "Route"

    # In-repo nodes only
    file_path: str | None = None
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    module: str | None = None
    source_kind: SourceKind | None = None
    is_test: bool = False
    is_private: bool = False
    chunk_ids: tuple[str, ...] = ()  # every #partN; empty for a module with no chunk

    # External nodes only
    package: str | None = None  # the top-level package: "starlette", "typing"
    stdlib: bool | None = None

    @model_validator(mode="after")
    def _check_kind(self) -> Self:
        if self.kind == "external":
            if self.package is None or self.stdlib is None:
                raise ValueError("an External node needs package and stdlib")
            if self.file_path is not None or self.chunk_ids or self.module is not None:
                raise ValueError("an External node has no file, module or chunks")
            return self
        if self.package is not None or self.stdlib is not None:
            raise ValueError("package and stdlib are only for External nodes")
        if (
            self.file_path is None
            or self.start_line is None
            or self.end_line is None
            or self.module is None
            or self.source_kind is None
        ):
            raise ValueError(f"a {self.kind} node needs file_path, lines, module and source_kind")
        if self.end_line < self.start_line:
            raise ValueError(f"end_line {self.end_line} is before start_line {self.start_line}")
        if self.kind == "module" and self.id != self.module:
            raise ValueError("a module node is named after its module")
        if self.kind != "module" and not self.id.startswith(f"{self.module}."):
            raise ValueError(f"{self.id!r} is not inside module {self.module!r}")
        return self

    @property
    def location(self) -> str | None:
        """``fastapi/routing.py:2413-2470``, or None for an External node."""
        if self.file_path is None:
            return None
        if self.start_line == self.end_line:
            return f"{self.file_path}:{self.start_line}"
        return f"{self.file_path}:{self.start_line}-{self.end_line}"


class Site(BaseModel):
    """One place in the source that produced an edge."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line: int = Field(ge=1)  # 1-based, in the source node's file
    rule: Rule
    confidence: Confidence  # derived from the rule when not given

    # CALLS
    context: CallContext | None = None

    # IMPORTS
    as_written: str | None = None  # the dotted name in the import statement
    alias: str | None = None  # the name bound by "as"
    type_checking: bool | None = None  # inside "if TYPE_CHECKING:"
    guarded: bool | None = None  # inside "try: ... except ImportError:"
    star: bool | None = None  # reached through "from x import *"

    # REFERENCES
    via: DependsVia | None = None
    form: DependsForm | None = None
    scopes: tuple[str, ...] | None = None  # Security(..., scopes=[...])
    use_cache: bool | None = None  # set only when written as use_cache=False

    @model_validator(mode="before")
    @classmethod
    def _derive_confidence(cls, data: object) -> object:
        if (
            isinstance(data, dict)
            and "confidence" not in data
            and data.get("rule") in RULE_CONFIDENCE
        ):
            data = {**data, "confidence": RULE_CONFIDENCE[data["rule"]]}
        return data

    @model_validator(mode="after")
    def _check_confidence(self) -> Self:
        if self.confidence != RULE_CONFIDENCE[self.rule]:
            raise ValueError(
                f"rule {self.rule!r} gives {RULE_CONFIDENCE[self.rule]!r}, not {self.confidence!r}"
            )
        return self

    def sort_key(self) -> tuple[int, str, str]:
        return (self.line, self.rule, self.model_dump_json(exclude_none=True))


class Edge(BaseModel):
    """A typed edge with every site that produced it, sorted by line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    target: str
    type: EdgeType
    sites: tuple[Site, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_sites(self) -> Self:
        allowed = EDGE_RULES[self.type]
        for site in self.sites:
            if site.rule not in allowed:
                raise ValueError(f"rule {site.rule!r} cannot produce a {self.type} edge")
            if (site.context is not None) != (self.type == "CALLS"):
                raise ValueError("CALLS sites, and only they, carry a context")
            if self.type != "IMPORTS" and any(getattr(site, f) is not None for f in _IMPORT_FIELDS):
                raise ValueError(f"{_IMPORT_FIELDS} are only for IMPORTS sites")
            if self.type != "REFERENCES" and any(
                getattr(site, f) is not None for f in _REFERENCE_FIELDS
            ):
                raise ValueError(f"{_REFERENCE_FIELDS} are only for REFERENCES sites")
            if self.type == "REFERENCES" and (site.via is None or site.form is None):
                raise ValueError("a REFERENCES site needs via and form")
        if list(self.sites) != sorted(self.sites, key=Site.sort_key):
            raise ValueError("sites must be sorted by line")
        return self

    @property
    def confidence(self) -> Confidence:
        """The highest confidence among the edge's sites."""
        return max((s.confidence for s in self.sites), key=CONFIDENCE_RANK.__getitem__)


class UnresolvedCall(BaseModel):
    """A call site no rule could resolve, with the reason (``.unresolved.jsonl``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: str  # the node the call runs in
    file_path: str
    line: int = Field(ge=1)
    callee: str  # the callee as written, e.g. "dependant.call" or "response.json"
    reason: UnresolvedReason
    context: CallContext
    candidates: int = Field(default=0, ge=0)  # classes defining the name, for ambiguous_method


SCHEMA_VERSION = 1


class GraphFingerprint(BaseModel):
    """What a graph was built from; a graph built from other chunks is refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = SCHEMA_VERSION
    builder_version: int
    repo: str
    commit: str
    chunks_sha256: str
