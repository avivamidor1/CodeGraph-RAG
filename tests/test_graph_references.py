from pathlib import Path

import pytest

from codegraph.config import Settings
from codegraph.graph.definitions import build_definitions
from codegraph.graph.imports import build_imports
from codegraph.graph.references import ReferenceBuilder, annotation_name, build_references
from codegraph.graph.schema import GraphFingerprint
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.parser import parse_python
from codegraph.ingestion.pipeline import chunk_files, output_paths

FIXTURE = Path(__file__).parent / "fixtures" / "graph_pkg"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py"]
FINGERPRINT = GraphFingerprint(
    builder_version=1, repo="pkg", commit="0" * 40, chunks_sha256="0" * 64
)


def build(root: Path, include: list[str]) -> ReferenceBuilder:
    files = discover_files(root, include)
    chunks = chunk_files(files, repo="pkg", commit="0" * 40, max_tokens=1500).chunks
    definitions = build_definitions(files, chunks, NetworkXGraphStore(FINGERPRINT))
    _, resolver = build_imports(definitions)
    return build_references(definitions, resolver)


@pytest.fixture(scope="module")
def builder() -> ReferenceBuilder:
    return build(FIXTURE, INCLUDE)


def calls_in(builder: ReferenceBuilder, file_path: str) -> set[tuple]:
    """(line, scope, target or ?callee, rule or reason, context) for one file."""
    prefix = "pkg.calls."
    rows = set()
    for edge in builder.store.edges("CALLS"):
        if builder.store.node(edge.source).file_path != file_path:
            continue
        for site in edge.sites:
            rows.add(
                (site.line, edge.source.removeprefix(prefix), edge.target, site.rule, site.context)
            )
    for call in builder.result.unresolved:
        if call.file_path == file_path:
            rows.add(
                (
                    call.line,
                    call.scope.removeprefix(prefix),
                    "?" + call.callee,
                    call.reason,
                    call.context,
                )
            )
    return rows


# Every call in pkg/calls.py, checked by hand against what Python would run.
EXPECTED_CALLS = {
    (12, "pkg.calls", "typing.TypeVar", "module_attribute", "module"),
    (13, "pkg.calls", "typing.NamedTuple", "module_attribute", "module"),
    # super() reaches the External base's method
    (18, "Service.__init__", "starlette.routing.Router.__init__", "super_mro", "body"),
    (20, "Service.__init__", "pkg.core.Base", "module_attribute", "body"),
    (21, "Service.__init__", "pkg.core.Router", "scope", "body"),
    (25, "Service.run", "pkg.calls.Service.prepare", "self_mro", "body"),
    (26, "Service.run", "starlette.routing.Router.add_route", "self_mro", "body"),
    # self.router = router, where the parameter is annotated Router; describe is inherited
    (27, "Service.run", "pkg.core.Base.describe", "annotation_type", "body"),
    (28, "Service.run", "pkg.core.Base.describe", "annotation_type", "body"),
    (29, "Service.run", "pkg.core.Router.make", "constructor_type", "body"),
    (30, "Service.run", "?self.callback", "dynamic_callable", "body"),
    (33, "Service.run.<locals>.inner", "pkg.calls.Service.prepare", "self_mro", "body"),
    (35, "Service.run", "pkg.calls.Service.run.<locals>.inner", "scope", "body"),
    (38, "Service.prepare", "pkg.core.helper@2", "scope", "body"),
    (42, "Service.create", "pkg.calls.Service", "self_mro", "body"),
    # a quoted name, X | None and Annotated[X, ...]
    (52, "Child.go", "pkg.core.Base.describe", "annotation_type", "body"),
    (53, "Child.go", "pkg.core.Base.describe", "annotation_type", "body"),
    (54, "Child.go", "pkg.core.Base.describe", "annotation_type", "body"),
    (55, "Child.go", "pkg.calls.Unique.only_here", "unique_method_name", "body"),
    (56, "Child.go", "?other.run", "ambiguous_method", "body"),
    (57, "Child.go", "?other.not_defined_anywhere", "unknown_receiver", "body"),
    (58, "Child.go", "pkg.core.Base.describe", "self_mro", "body"),
    (59, "Child.go", "pkg.core.Base.describe", "class_attribute", "body"),
    (60, "Child.go", "pkg.core.Base.describe", "class_attribute", "body"),
    (61, "Child.go", "pkg.core.helper@2", "module_attribute", "body"),
    (62, "Child.go", "pkg.api.routing.route", "module_attribute", "body"),
    (63, "Child.go", "typing.cast", "module_attribute", "body"),
    (66, "Child.go", "?other", "dynamic_callable", "body"),
    (68, "Child.go", '?handlers["x"]', "dynamic_callable", "body"),
    (69, "Child.go", "?missing_function", "unbound_name", "body"),
    (70, "Child.go", "pkg.core.Router", "scope", "body"),
    (70, "Child.go", "pkg.core.Router.make", "unique_method_name", "body"),
    (71, "Child.go", "?f", "dynamic_callable", "body"),  # a comprehension variable
    (72, "Child.go", "?(lambda g: g())", "dynamic_callable", "body"),
    (72, "Child.go", "?g", "dynamic_callable", "body"),  # a lambda parameter
    (100, "pkg.calls", "typing.NamedTuple", "module_attribute", "signature"),  # in a base
    (123, "Diamond.show", "pkg.calls.DiamondB.describe", "self_mro", "body"),  # C3 order
    (126, "pkg.calls", "pkg.core.Router", "scope", "module"),
    (127, "pkg.calls", "pkg.core.Router.make", "constructor_type", "module"),
    (130, "pkg.calls", "pkg.core.helper@2", "scope", "decorator"),
    (131, "pkg.calls", "pkg.core.helper@2", "scope", "signature"),
    # items = [] and self.cache = {} hold builtin types: lines 142 and 143 are builtins
    (144, "Holder2.use", "typing.cast", "module_attribute", "body"),
    # typing.cast is a function, not a constructor, so copied has no type
    (145, "Holder2.use", "?copied.refresh", "unknown_receiver", "body"),
    # one class defines stored(), but Holder2 keeps a callable in self.stored
    (146, "Holder2.use", "?other.stored", "ambiguous_method", "body"),
}


def test_every_call_in_the_calls_fixture(builder) -> None:
    assert calls_in(builder, "pkg/calls.py") == EXPECTED_CALLS


def test_annotations_that_name_no_class_give_no_type(builder) -> None:
    # Any, ModuleType and Callable: a member looked up on them would be invented (4.7)
    rows = calls_in(builder, "pkg/no_types.py")
    assert {r for r in rows if r[0] in (10, 11, 12)} == {
        # Store defines keys(), and so does dict: ambiguous, not a guess
        (10, "pkg.no_types.no_types", "?value.keys", "ambiguous_method", "body"),
        (11, "pkg.no_types.no_types", "?mod.anything", "unknown_receiver", "body"),
        # two fixture classes define method(): no single target by name either
        (12, "pkg.no_types.no_types", "?fn.method", "ambiguous_method", "body"),
    }
    assert not any(
        builder.store.has_node(n) for n in ("typing.Any.keys", "types.ModuleType.anything")
    )
    # only Store defines keys(), but dicts have keys() too: the name fallback refuses it
    assert (28, "pkg.no_types.builtin_named", "?value.keys", "ambiguous_method", "body") in rows


def test_a_use_sees_earlier_bindings_and_augmented_keeps_the_type(builder) -> None:
    # path = path.rstrip("/"): the right side's path is the str parameter, a builtin;
    # message += ... keeps the str from message = "start" (Stage 4.8)
    lines = {row[0] for row in calls_in(builder, "pkg/no_types.py")}
    assert 32 not in lines and 39 not in lines
    assert 38 in lines  # helper_text() itself is a call to a function in the module


def test_builtins_and_literal_receivers_get_no_edge(builder) -> None:
    rows = calls_in(builder, "pkg/calls.py")
    lines = {row[0] for row in rows}
    # len([]) on 64, ", ".join on 65, object's __init__ through super() on 46,
    # methods of a list and a dict on 142 and 143
    assert {46, 64, 65, 142, 143}.isdisjoint(lines)
    assert not builder.store.has_node("len") and not builder.store.has_node("builtins.len")


def test_call_counts_add_up(builder) -> None:
    calls = builder.result.calls
    sites = sum(len(e.sites) for e in builder.store.edges("CALLS"))
    assert calls["resolved"] == sum(builder.result.calls_by_rule.values())
    assert calls["resolved"] >= sites  # two identical calls on one line share a site
    assert calls["unresolved"] == len(builder.result.unresolved)
    by_kind = builder.result.calls_by_kind
    for outcome in ("resolved", "builtin", "unresolved"):
        assert sum(n for (_, o), n in by_kind.items() if o == outcome) == calls[outcome]


def test_inherits_edges_and_unresolved_bases(builder) -> None:
    store = builder.store
    inherits = {(e.source, e.target, e.sites[0].rule) for e in store.edges("INHERITS")}
    assert inherits == {
        ("pkg.calls.Box", "typing.Generic", "module_attribute"),
        ("pkg.calls.Child", "pkg.core.Base", "scope"),
        ("pkg.calls.Diamond", "pkg.calls.DiamondA", "scope"),
        ("pkg.calls.Diamond", "pkg.calls.DiamondB", "scope"),
        ("pkg.calls.DiamondA", "pkg.core.Base", "scope"),
        ("pkg.calls.DiamondB", "pkg.core.Base", "scope"),
        ("pkg.calls.Service", "starlette.routing.Router", "scope"),
        ("pkg.calls.UsesInner", "pkg.calls.Outer.Inner", "class_attribute"),
        ("pkg.core.Router", "pkg.core.Base", "scope"),
    }
    assert store.node("starlette.routing.Router").kind == "external"
    unresolved = {(b.class_id, b.base, b.reason) for b in builder.result.unresolved_bases}
    assert unresolved == {
        ("pkg.calls.FromVar", "SomeVar", "not_a_class"),
        ("pkg.calls.FromCall", 'typing.NamedTuple("X", [])', "dynamic"),
        ("pkg.calls.FromMissing", "NotDefined", "unbound"),
    }
    result = builder.result
    assert result.builtin_bases == 1  # Error(Exception); metaclass= is not a base
    assert result.bases == result.resolved_bases + result.builtin_bases + len(
        result.unresolved_bases
    )


def test_mro(builder) -> None:
    assert builder.mro("pkg.calls.Diamond") == [
        "pkg.calls.Diamond",
        "pkg.calls.DiamondA",
        "pkg.calls.DiamondB",
        "pkg.core.Base",
    ]
    assert builder.mro("pkg.calls.Service") == ["pkg.calls.Service", "starlette.routing.Router"]
    assert builder.mro("pkg.core.Base") == ["pkg.core.Base"]
    member = builder.member("pkg.calls.Diamond", "describe", after="pkg.calls.DiamondA")
    assert member.target == "pkg.calls.DiamondB.describe"
    assert builder.member("pkg.core.Router", "nothing") is None


def test_inconsistent_hierarchy_falls_back_to_depth_first(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "bad.py").write_text(
        "class A:\n    pass\n\nclass B(A):\n    pass\n\nclass C(A, B):\n    pass\n"
    )
    builder = build(root, ["pkg/**/*.py"])
    assert builder.mro("pkg.bad.C") == ["pkg.bad.C", "pkg.bad.A", "pkg.bad.B"]


def test_attribute_types(builder) -> None:
    assert builder.attribute_type("pkg.calls.Service", "router") == (
        "pkg.core.Router",
        "annotation_type",
    )
    assert builder.attribute_type("pkg.calls.Service", "engine") == (
        "pkg.core.Base",
        "annotation_type",
    )
    assert builder.attribute_type("pkg.calls.Service", "child") == (
        "pkg.core.Router",
        "constructor_type",
    )
    assert builder.attribute_type("pkg.calls.Service", "callback") is None


@pytest.mark.parametrize(
    ("annotation", "name"),
    [
        ("Request", "Request"),
        ("routing.APIRouter", "routing.APIRouter"),
        ("Optional[Request]", "Request"),
        ("typing.Optional[Request]", "Request"),
        ("Request | None", "Request"),
        ("None | Request", "Request"),
        ("Union[Request, None]", "Request"),
        ("Annotated[Request, Doc('x')]", "Request"),
        ('"Request"', "Request"),
        ("list[Request]", None),
        ("Request | Response", None),
        ("Union[A, B]", None),
        ('"list[Request]"', None),
    ],
)
def test_annotation_name(annotation: str, name: str | None) -> None:
    tree = parse_python(f"def f(x: {annotation}): pass\n".encode())
    params = tree.root.named_children[0].child_by_field_name("parameters")
    typed = params.named_children[0].child_by_field_name("type")
    assert annotation_name(typed) == name


# --- the real repo -------------------------------------------------------------


@pytest.mark.repo
def test_real_fastapi_calls_and_bases() -> None:
    settings = Settings()
    repo_root = settings.repos_dir / "fastapi"
    chunks_path, _ = output_paths(settings.chunks_dir, "fastapi", settings.target_repo_commit)
    if not repo_root.exists() or not chunks_path.exists():
        pytest.skip("needs the cloned repo and its chunks (codegraph repo clone, codegraph chunk)")
    files = discover_files(repo_root, settings.index_include, settings.index_exclude)
    definitions = build_definitions(
        files, read_chunks(chunks_path), NetworkXGraphStore(FINGERPRINT)
    )
    _, resolver = build_imports(definitions)
    builder = build_references(definitions, resolver)
    store = builder.store

    def out(source: str, edge_type: str) -> dict[str, str]:
        return {e.target: e.confidence for e in store.out_edges(source, types=[edge_type])}

    # cases outside the evaluation dataset's gold
    assert out("fastapi.routing.APIRoute", "INHERITS") == {"starlette.routing.Route": "high"}
    assert out("fastapi.applications.FastAPI", "INHERITS") == {
        "starlette.applications.Starlette": "high"
    }
    # FastAPI.post delegates through self.router, annotated routing.APIRouter
    assert (
        out("fastapi.applications.FastAPI.post", "CALLS")["fastapi.routing.APIRouter.post"]
        == "medium"
    )
    # APIRouter.post calls its own api_route through self
    assert (
        out("fastapi.routing.APIRouter.post", "CALLS")["fastapi.routing.APIRouter.api_route"]
        == "high"
    )
    assert builder.mro("fastapi.routing.APIRouter")[1:] == ["starlette.routing.Router"]
