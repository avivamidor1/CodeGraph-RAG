from pathlib import Path

import pytest

from codegraph.config import Settings
from codegraph.graph.definitions import build_definitions
from codegraph.graph.imports import ImportsResult, Resolver, build_imports
from codegraph.graph.schema import GraphFingerprint
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files, output_paths

FIXTURE = Path(__file__).parent / "fixtures" / "graph_pkg"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py"]
FINGERPRINT = GraphFingerprint(
    builder_version=1, repo="pkg", commit="0" * 40, chunks_sha256="0" * 64
)


@pytest.fixture(scope="module")
def built() -> tuple[ImportsResult, Resolver, NetworkXGraphStore]:
    files = discover_files(FIXTURE, INCLUDE)
    chunks = chunk_files(files, repo="pkg", commit="0" * 40, max_tokens=1500).chunks
    definitions = build_definitions(files, chunks, NetworkXGraphStore(FINGERPRINT))
    result, resolver = build_imports(definitions)
    return result, resolver, definitions.store


def imports_of(store: NetworkXGraphStore, scope: str) -> dict[str, list]:
    """Target -> sites of the IMPORTS edges out of ``scope``."""
    return {e.target: list(e.sites) for e in store.out_edges(scope, types=["IMPORTS"])}


# --- IMPORTS edges -------------------------------------------------------------


def test_plain_imports(built) -> None:
    store = built[2]
    edges = imports_of(store, "pkg.consumer")
    (cabc,) = edges["collections.abc"]
    assert (cabc.alias, cabc.rule, cabc.as_written) == ("cabc", "import", "collections.abc")
    assert store.node("collections.abc").stdlib is True
    assert store.node("collections.abc").package == "collections"
    tools = edges["pkg.sub.tools"]  # "import pkg.sub.tools" and "... as tools_mod"
    assert [s.alias for s in tools] == [None, "tools_mod", None]  # and "from .sub import tools"
    assert all(s.rule == "import" for s in tools)


def test_from_imports_and_externals(built) -> None:
    store = built[2]
    edges = imports_of(store, "pkg.consumer")
    (route,) = edges["starlette.routing.Route"]
    assert route.rule == "import"
    node = store.node("starlette.routing.Route")
    assert (node.kind, node.package, node.stdlib, node.name) == (
        "external",
        "starlette",
        False,
        "Route",
    )
    (core,) = edges["pkg.core"][:1]
    assert core.as_written == "pkg.core"
    # importing a module-level variable points at its module
    limit = [s for s in edges["pkg.core"] if s.as_written == "pkg.core.LIMIT"]
    assert len(limit) == 1 and limit[0].rule == "import"


def test_reexports_are_followed_to_the_definition(built) -> None:
    edges = imports_of(built[2], "pkg.consumer")
    (router,) = [s for s in edges["pkg.core.Router"] if s.as_written == "pkg.api.Router"]
    assert router.rule == "reexport"
    # "route" reaches pkg.api through "from .routing import *" and __all__
    (route,) = edges["pkg.api.routing.route"]
    assert (route.rule, route.as_written) == ("reexport", "pkg.api.route")
    # "from pkg.api import routing": pkg.api binds it with "from . import routing"
    (routing,) = edges["pkg.api.routing"]
    assert (routing.alias, routing.rule) == ("api_routing", "import")
    api = imports_of(built[2], "pkg.api")
    # "from . import routing" and "from .routing import *"
    assert [s.rule for s in api["pkg.api.routing"]] == ["import", "import"]
    assert [s.star for s in api["pkg.api.routing"]] == [None, True]
    assert [s.alias for s in api["pkg.core.Router"]] == ["Router"]
    assert "pkg.core.helper@2" in api  # the later definition of a repeated name wins


def test_flags_for_type_checking_try_except_and_star(built) -> None:
    edges = imports_of(built[2], "pkg.consumer")
    (base,) = [s for s in edges["pkg.core.Base"] if s.alias is None]
    assert base.type_checking is True and base.guarded is None
    (model,) = [s for s in edges["pkg.core.Base"] if s.alias == "Model"]
    assert model.guarded is True and model.type_checking is None
    (ujson,) = edges["ujson"]
    assert ujson.guarded is True
    (star,) = edges["pkg.star_src"]
    assert star.star is True
    assert [s.star for s in edges["os.path"]] == [
        None,
        True,
    ]  # "import os.path", "from os.path import *"


def test_imports_inside_functions_and_classes(built) -> None:
    store = built[2]
    (lazy,) = imports_of(store, "pkg.consumer.lazy")["pkg.sub.tools.tool"]
    assert lazy.alias == "t"
    assert "pkg.core.helper@2" in imports_of(store, "pkg.consumer.Holder")


def test_namespace_folders_and_relative_test_imports(built) -> None:
    edges = imports_of(built[2], "tests.test_imports")
    assert set(edges) == {"docs_src.tutorial001", "tests.test_core.test_router"}
    assert [s.alias for s in edges["docs_src.tutorial001"]] == [None, "tut"]


def test_problems_are_reported_not_turned_into_edges(built) -> None:
    result, _, store = built
    problems = {(p.scope, p.imported, p.reason) for p in result.problems}
    assert problems == {
        ("pkg.broken_imports", "pkg.core.nothing_here", "missing_name"),
        ("pkg.broken_imports", "pkg.nomodule", "missing_module"),
        ("pkg.broken_imports", "..", "relative_beyond_top"),
        ("pkg.broken_imports", "pkg.cycle_a.thing", "missing_name"),
        ("pkg.cycle_a", "pkg.cycle_b.thing", "missing_name"),
        ("pkg.cycle_b", "pkg.cycle_a.thing", "missing_name"),
    }
    assert imports_of(store, "pkg.broken_imports") == {}
    assert not store.has_node("pkg.nomodule")


def test_every_import_is_an_edge_or_a_problem(built) -> None:
    result, _, store = built
    sites = sum(len(e.sites) for e in store.edges("IMPORTS"))
    beyond_top = sum(1 for p in result.problems if p.reason == "relative_beyond_top")
    missing = len(result.problems) - beyond_top
    assert sites == result.edges
    assert result.edges + missing == len(result.records)
    assert all(e.source in {n.id for n in store.nodes()} for e in store.edges("IMPORTS"))


# --- the resolver ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "name", "kind", "target"),
    [
        ("pkg.consumer", "Router", "node", "pkg.core.Router"),
        ("pkg.consumer", "R", "node", "pkg.core.Router"),  # an alias
        ("pkg.consumer", "Alias", "node", "pkg.core.Router"),  # an alias of an attribute
        ("pkg.consumer", "route", "node", "pkg.api.routing.route"),
        ("pkg.consumer", "exported", "node", "pkg.star_src.exported"),  # from a star import
        ("pkg.consumer", "hidden", "unbound", None),  # not in the star source's __all__
        ("pkg.consumer", "Route", "external", "starlette.routing.Route"),
        ("pkg.consumer", "Route.matches", "external", "starlette.routing.Route.matches"),
        ("pkg.consumer", "os.path.join", "external", "os.path.join"),
        ("pkg.consumer", "cabc.Mapping", "external", "collections.abc.Mapping"),
        ("pkg.consumer", "typing.Any", "external", "typing.Any"),
        ("pkg.consumer", "pkg.sub.tools.tool", "node", "pkg.sub.tools.tool"),
        ("pkg.consumer", "tools_mod.tool", "node", "pkg.sub.tools.tool"),
        ("pkg.consumer", "tools.tool", "node", "pkg.sub.tools.tool"),
        ("pkg.consumer", "core.Router.__init__", "node", "pkg.core.Router.__init__"),
        ("pkg.consumer", "Model", "node", "pkg.core.Base"),  # the except fallback loses
        ("pkg.consumer", "ujson", "external", "ujson"),
        ("pkg.consumer", "len", "builtin", "len"),
        ("pkg.consumer", "nowhere", "unbound", None),
        ("pkg.consumer.lazy", "t", "node", "pkg.sub.tools.tool"),
        ("pkg.consumer.uses_global", "R", "node", "pkg.core.Router"),
        ("pkg.consumer.Holder", "helper", "node", "pkg.core.helper@2"),
        ("pkg.consumer.Holder.method", "helper", "unbound", None),  # class scope is not seen
        ("pkg.api", "routing", "node", "pkg.api.routing"),
        ("pkg.api", "route", "node", "pkg.api.routing.route"),
        ("tests.test_imports", "docs_src.tutorial001", "node", "docs_src.tutorial001"),
        ("tests.test_imports", "docs_src", "namespace", "docs_src"),
        ("tests.test_imports", "tut", "node", "docs_src.tutorial001"),
        ("pkg.broken_imports", "thing", "missing", "pkg.cycle_a.thing"),  # a cycle, cut
        ("pkg.core.helper", "inner", "node", "pkg.core.helper.<locals>.inner"),
        ("pkg.core.helper.<locals>.inner", "x", "binding", None),  # the enclosing parameter
    ],
)
def test_resolve(built, scope: str, name: str, kind: str, target: str | None) -> None:
    resolution = built[1].resolve(scope, name)
    assert (resolution.kind, resolution.target) == (kind, target)
    if kind in ("node", "external"):
        assert resolution.resolved


def test_resolution_details(built) -> None:
    resolver = built[1]
    router = resolver.resolve("pkg.consumer", "Router")
    assert (router.rule, router.hops) == ("scope", 2)
    method = resolver.resolve("pkg.consumer", "core.Router.__init__")
    assert method.rule == "class_attribute"
    attr = resolver.resolve("pkg.consumer", "core.Router")
    assert attr.rule == "module_attribute"
    # an inherited method needs pass 3's MRO: the rest is left over
    inherited = resolver.resolve("pkg.consumer", "core.Router.describe")
    assert (inherited.kind, inherited.target, inherited.rest) == (
        "node",
        "pkg.core.Router",
        ("describe",),
    )
    assert not inherited.resolved
    # a parameter shadows the module's name
    shadow = resolver.resolve("pkg.consumer.shadow", "Router")
    assert (shadow.kind, shadow.binding.kind, shadow.scope) == (
        "binding",
        "parameter",
        "pkg.consumer.shadow",
    )
    # a variable reached through an alias keeps its binding and scope
    first = resolver.resolve("pkg.consumer", "first.attr")
    assert (first.kind, first.scope, first.binding.name, first.rest) == (
        "binding",
        "pkg.core",
        "first",
        ("attr",),
    )
    # a function's attribute is not resolved here
    assert resolver.resolve("pkg.consumer", "lazy.cache").rest == ("cache",)


def test_line_of_use_picks_the_binding_in_effect(built) -> None:
    # a use sees bindings from earlier lines only: on the += line, total is still the first
    resolver = built[1]
    table = resolver.scopes["pkg.core.helper"]
    assign, augmented = table.lookup("total")
    early = resolver.resolve_name("pkg.core.helper", "total", augmented.line)
    late = resolver.resolve_name("pkg.core.helper", "total", augmented.line + 1)
    assert early.binding is assign and late.binding is augmented


# --- the real repo -------------------------------------------------------------


@pytest.mark.repo
def test_real_fastapi_imports() -> None:
    settings = Settings()
    repo_root = settings.repos_dir / "fastapi"
    chunks_path, _ = output_paths(settings.chunks_dir, "fastapi", settings.target_repo_commit)
    if not repo_root.exists() or not chunks_path.exists():
        pytest.skip("needs the cloned repo and its chunks (codegraph repo clone, codegraph chunk)")
    files = discover_files(repo_root, settings.index_include, settings.index_exclude)
    definitions = build_definitions(
        files, read_chunks(chunks_path), NetworkXGraphStore(FINGERPRINT)
    )
    result, resolver = build_imports(definitions)
    store = definitions.store
    assert resolver.resolve("fastapi", "Depends").target == "fastapi.param_functions.Depends"
    testclient = resolver.resolve("fastapi.testclient", "TestClient")
    assert (testclient.kind, testclient.target) == ("external", "starlette.testclient.TestClient")
    assert resolver.resolve("fastapi", "status").target == "starlette.status"
    (route,) = [
        e
        for e in store.out_edges("fastapi.routing", types=["IMPORTS"])
        if e.target == "starlette.routing"
    ]
    assert route.confidence == "high"
    # library code has no missing imports
    assert [p for p in result.problems if p.file_path.startswith("fastapi/")] == []
