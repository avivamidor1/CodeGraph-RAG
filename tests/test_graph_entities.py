from types import SimpleNamespace

import pytest

from codegraph.config import Settings
from codegraph.graph.entities import (
    CODE_ONLY,
    EntityResolver,
    RetrieverNameSearcher,
    is_identifier,
    normalize_name,
    plain_name,
)
from codegraph.graph.schema import Site
from codegraph.graph.show import load_graph
from codegraph.graph.store import GraphMismatchError, NetworkXGraphStore
from codegraph.retrieval.retriever import DEFAULT_CONFIG
from tests.test_graph_build import run
from tests.test_graph_store import FINGERPRINT, definition, external, module

# --- names ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("solve_dependencies", "solve_dependencies"),
        ("  `jsonable_encoder()`  ", "jsonable_encoder"),
        ("'APIRouter.get'", "APIRouter.get"),
        ("fastapi.routing.APIRouter.get#part3", "fastapi.routing.APIRouter.get"),
    ],
)
def test_normalize_name(text: str, expected: str) -> None:
    assert normalize_name(text) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("solve_dependencies", True),
        ("fastapi.routing.get_request_handler.<locals>.app", True),
        ("pkg.core.helper@2", True),
        ("resolve an endpoint's dependencies", False),
        ("status-code check", False),
    ],
)
def test_is_identifier(name: str, expected: bool) -> None:
    assert is_identifier(name) is expected


def test_plain_name_drops_locals_and_repeats() -> None:
    assert plain_name("a.f.<locals>.g@2") == "a.f.g"


# --- the fixture package's graph --------------------------------------------------------


@pytest.fixture(scope="module")
def resolver(tmp_path_factory: pytest.TempPathFactory) -> EntityResolver:
    output = run(tmp_path_factory.mktemp("entities"))
    return EntityResolver(NetworkXGraphStore.load(output.graph_path))


def _ids(resolution) -> list[str]:
    return [c.node.id for c in resolution.candidates]


def test_exact_name(resolver: EntityResolver) -> None:
    result = resolver.resolve("pkg.core.Router")
    assert (result.status, result.matched_by, _ids(result)) == (
        "resolved",
        "exact",
        ["pkg.core.Router"],
    )
    assert result.top is not None and result.top.node.id == "pkg.core.Router"


def test_a_part_suffix_is_dropped(resolver: EntityResolver) -> None:
    assert resolver.resolve("pkg.core.Router#part1").top.node.id == "pkg.core.Router"


def test_reexport_through_an_alias_import(resolver: EntityResolver) -> None:
    # pkg/api/__init__.py: from .routing import Router as Router; routing imports it from core
    result = resolver.resolve("pkg.api.Router")
    assert (result.matched_by, _ids(result)) == ("reexport", ["pkg.core.Router"])
    assert result.top.via == "pkg.api.Router"


def test_reexport_through_a_star_import(resolver: EntityResolver) -> None:
    # pkg/api/__init__.py: from .routing import *
    assert _ids(resolver.resolve("pkg.api.route")) == ["pkg.api.routing.route"]


def test_reexport_then_an_attribute(resolver: EntityResolver) -> None:
    assert _ids(resolver.resolve("pkg.api.Router.make")) == ["pkg.core.Router.make"]


def test_a_dotted_name_that_reaches_nothing_is_not_found(resolver: EntityResolver) -> None:
    result = resolver.resolve("pkg.api.nowhere")
    assert (result.status, result.candidates, result.top) == ("not_found", (), None)


def test_suffix_match(resolver: EntityResolver) -> None:
    result = resolver.resolve("Router.make")
    assert (result.status, result.matched_by, _ids(result)) == (
        "resolved",
        "suffix",
        ["pkg.core.Router.make"],
    )


def test_suffix_ignores_locals(resolver: EntityResolver) -> None:
    result = resolver.resolve("helper.inner")
    assert _ids(result) == ["pkg.core.helper.<locals>.inner"]


def test_a_repeated_definition_is_a_tie(resolver: EntityResolver) -> None:
    result = resolver.resolve("conditional")
    assert result.status == "tie"
    assert set(_ids(result)) == {
        "pkg.core.conditional",
        "pkg.core.conditional@2",
    }
    assert result.top is None and result.runners_up == ()


def test_the_repeat_a_package_imports_wins(resolver: EntityResolver) -> None:
    # pkg/api/__init__.py imports helper, which binds the second definition
    result = resolver.resolve("helper")
    assert (result.status, _ids(result)) == ("resolved", ["pkg.core.helper@2", "pkg.core.helper"])


# --- ranking, on a hand-made graph ------------------------------------------------------


def _ranking_store() -> NetworkXGraphStore:
    store = NetworkXGraphStore(FINGERPRINT)
    store.add_node(module("lib", "lib/__init__.py"))
    for name in ("lib.models", "lib.security", "lib.other"):
        store.add_node(module(name, name.replace(".", "/") + ".py"))
    store.add_node(module("tests.test_x", "tests/test_x.py"))
    store.add_node(module("lib.a", "lib/a.py"))
    store.add_node(module("lib.b", "lib/b.py"))
    # two library classes of one name: the package __init__ exports one of them
    store.add_node(definition("lib.models.Base", "class", "lib.models", "lib/models.py"))
    store.add_node(definition("lib.security.Base", "class", "lib.security", "lib/security.py"))
    # a public and a private function of one name
    store.add_node(definition("lib.other.run", "function", "lib.other", "lib/other.py"))
    store.add_node(
        definition("lib.models._x.run", "function", "lib.models", "lib/models.py", is_private=True)
    )
    # library before test, and a kind hint
    store.add_node(definition("lib.other.Item", "class", "lib.other", "lib/other.py"))
    store.add_node(
        definition(
            "tests.test_x.Item", "function", "tests.test_x", "tests/test_x.py", source_kind="test"
        )
    )
    store.add_node(definition("lib.other.Thing", "class", "lib.other", "lib/other.py"))
    store.add_node(external("ext.Thing", "ext"))
    # two library modules that star-import each other
    store.add_site(
        "lib.a", "lib.b", "IMPORTS", Site(line=1, rule="import", as_written="lib.b", star=True)
    )
    store.add_site(
        "lib.b", "lib.a", "IMPORTS", Site(line=1, rule="import", as_written="lib.a", star=True)
    )
    return store


def test_two_library_classes_of_one_name_tie() -> None:
    store = NetworkXGraphStore(FINGERPRINT)
    for name in ("lib.models", "lib.security"):
        store.add_node(module(name, name.replace(".", "/") + ".py"))
    store.add_node(definition("lib.models.Base", "class", "lib.models", "lib/models.py"))
    store.add_node(definition("lib.security.Base", "class", "lib.security", "lib/security.py"))
    assert EntityResolver(store).resolve("Base").status == "tie"


def test_within_breaks_the_tie() -> None:
    store = NetworkXGraphStore(FINGERPRINT)
    for name in ("lib.models", "lib.security"):
        store.add_node(module(name, name.replace(".", "/") + ".py"))
    store.add_node(definition("lib.models.Base", "class", "lib.models", "lib/models.py"))
    store.add_node(definition("lib.security.Base", "class", "lib.security", "lib/security.py"))
    result = EntityResolver(store).resolve("Base", within="lib.security")
    assert result.status == "resolved"
    assert _ids(result) == ["lib.security.Base", "lib.models.Base"]
    assert [c.node.id for c in result.runners_up] == ["lib.models.Base"]


def test_a_name_the_package_exports_comes_first() -> None:
    store = _ranking_store()
    store.add_site(
        "lib",
        "lib.models.Base",
        "IMPORTS",
        Site(line=1, rule="import", as_written="lib.models.Base"),
    )
    result = EntityResolver(store).resolve("Base")
    assert (result.status, _ids(result)[0]) == ("resolved", "lib.models.Base")
    # and the export is also a way in: lib.Base is lib.models.Base
    assert _ids(EntityResolver(store).resolve("lib.Base")) == ["lib.models.Base"]


def test_public_before_private() -> None:
    result = EntityResolver(_ranking_store()).resolve("run")
    assert (result.status, _ids(result)) == ("resolved", ["lib.other.run", "lib.models._x.run"])


def test_library_before_tests_and_a_kind_hint_wins() -> None:
    resolver = EntityResolver(_ranking_store())
    assert _ids(resolver.resolve("Item"))[0] == "lib.other.Item"
    assert _ids(resolver.resolve("Item", kind="function"))[0] == "tests.test_x.Item"
    # a function hint also accepts a method, and the reverse
    assert _ids(resolver.resolve("Item", kind="method"))[0] == "tests.test_x.Item"


def test_library_before_external() -> None:
    result = EntityResolver(_ranking_store()).resolve("Thing")
    assert _ids(result) == ["lib.other.Thing", "ext.Thing"]


def test_star_imports_in_a_cycle_end() -> None:
    result = EntityResolver(_ranking_store()).resolve("lib.a.missing")
    assert result.status == "not_found"


# --- the search fallback ----------------------------------------------------------------


class FakeSearcher:
    def __init__(self, names: list[str] | Exception) -> None:
        self.names = names
        self.queries: list[tuple[str, int]] = []

    def search_names(self, query: str, limit: int) -> list[str]:
        self.queries.append((query, limit))
        if isinstance(self.names, Exception):
            raise self.names
        return list(self.names)


def test_a_description_goes_to_search_and_library_comes_first() -> None:
    searcher = FakeSearcher(["tests.test_x.Item", "unknown.name", "lib.other.run", "lib.other.run"])
    resolver = EntityResolver(_ranking_store(), searcher)
    result = resolver.resolve("what runs the other thing")
    assert searcher.queries == [("what runs the other thing", 3)]
    assert result.status == "resolved"
    assert result.matched_by == "search"
    # unknown names are skipped, repeats kept once, library before test
    assert _ids(result) == ["lib.other.run", "tests.test_x.Item"]


def test_search_keeps_its_own_order_among_equals() -> None:
    searcher = FakeSearcher(["lib.other.Thing", "lib.other.run"])
    result = EntityResolver(_ranking_store(), searcher).resolve("some description")
    # both library and public: the search order stands, not the name ranking
    assert _ids(result) == ["lib.other.Thing", "lib.other.run"]


def test_a_name_found_only_by_search_is_a_suggestion() -> None:
    result = EntityResolver(_ranking_store(), FakeSearcher(["lib.other.run"])).resolve("runn")
    assert (result.status, result.top, _ids(result)) == ("suggestions", None, ["lib.other.run"])


def test_a_name_in_the_graph_never_searches() -> None:
    searcher = FakeSearcher(["lib.other.Thing"])
    EntityResolver(_ranking_store(), searcher).resolve("run")
    assert searcher.queries == []


def test_a_search_failure_is_reported_not_raised() -> None:
    searcher = FakeSearcher(ConnectionError("qdrant is down"))
    result = EntityResolver(_ranking_store(), searcher).resolve("a description")
    assert result.status == "not_found"
    assert result.search_error == "ConnectionError: qdrant is down"
    assert result.trace_view()["search_error"] == result.search_error


def test_nothing_found_without_a_searcher() -> None:
    assert EntityResolver(_ranking_store()).resolve("a description").status == "not_found"
    assert EntityResolver(_ranking_store()).resolve("   ").status == "not_found"


def test_the_retriever_searcher_asks_for_code_chunks_and_dedupes() -> None:
    calls = []

    def chunk(name: str):
        return SimpleNamespace(chunk=SimpleNamespace(qualified_name=name))

    class FakeRetriever:
        def search(self, query, config, search_filter):
            calls.append((query, config, search_filter))
            return SimpleNamespace(chunks=[chunk("a.f"), chunk("a.f"), chunk("a.g"), chunk("a.h")])

    names = RetrieverNameSearcher(FakeRetriever()).search_names("q", limit=2)
    assert names == ["a.f", "a.g"]
    assert calls == [("q", DEFAULT_CONFIG, CODE_ONLY)]


def test_trace_view_is_small() -> None:
    result = EntityResolver(_ranking_store()).resolve("run")
    view = result.trace_view()
    assert view["status"] == "resolved"
    assert view["candidates"][0] == {
        "id": "lib.other.run",
        "kind": "function",
        "matched_by": "short_name",
        "location": "lib/other.py:1-5",
    }


# --- the real repo ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def real() -> EntityResolver:
    try:
        return EntityResolver(load_graph(Settings()))
    except (FileNotFoundError, GraphMismatchError) as error:
        pytest.skip(f"needs the built graph (codegraph graph build): {error}")


@pytest.mark.repo
def test_real_reexports(real: EntityResolver) -> None:
    assert _ids(real.resolve("fastapi.Depends")) == ["fastapi.param_functions.Depends"]
    assert _ids(real.resolve("fastapi.FastAPI.post")) == ["fastapi.applications.FastAPI.post"]
    # a re-export of a Starlette class reaches the External node
    assert _ids(real.resolve("fastapi.Request")) == ["starlette.requests.Request"]


@pytest.mark.repo
def test_real_ranking(real: EntityResolver) -> None:
    # the function fastapi exports before the class in fastapi.params
    assert _ids(real.resolve("Depends"))[0] == "fastapi.param_functions.Depends"
    # FastAPI.get and APIRouter.get rank the same: the tool must ask
    assert real.resolve("get").status == "tie"
    assert _ids(real.resolve("get_request_handler.app")) == [
        "fastapi.routing.get_request_handler.<locals>.app"
    ]
