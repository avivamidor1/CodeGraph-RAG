import pytest

from codegraph.graph.schema import Site
from codegraph.graph.store import NetworkXGraphStore
from codegraph.graph.traverse import Traversal, TraversalFilters, traverse
from tests.test_graph_build import run
from tests.test_graph_store import FINGERPRINT, definition, external, module


def _call(line: int, rule: str = "scope", context: str = "body") -> Site:
    return Site(line=line, rule=rule, context=context)


def _store() -> NetworkXGraphStore:
    """A small graph where every edge and site is known.

    lib.m.f is called by g (body, high), h (signature only), k (low only), itself
    (recursion), tests.t.test_f, and referenced by ex.e.view through Depends. g is called
    by g2; test_f is called by lib.m.outer. f calls the External ext.X. Classes: D(C),
    E(D), C(ext.Base); make() builds C; D.__init__ calls C.__init__ through super().
    """
    store = NetworkXGraphStore(FINGERPRINT)
    store.add_node(module("lib.m", "lib/m.py", end=200))
    store.add_node(module("tests.t", "tests/t.py"))
    store.add_node(module("ex.e", "ex/e.py"))
    for name, lines in [
        ("f", (1, 9)),
        ("g", (10, 19)),
        ("h", (20, 29)),
        ("k", (30, 39)),
        ("g2", (40, 49)),
        ("outer", (50, 59)),
        ("make", (60, 69)),
    ]:
        store.add_node(definition(f"lib.m.{name}", "function", "lib.m", "lib/m.py", lines))
    for name, lines in [("C", (100, 119)), ("D", (120, 139)), ("E", (140, 149))]:
        store.add_node(definition(f"lib.m.{name}", "class", "lib.m", "lib/m.py", lines))
    for owner, lines in [("C", (101, 105)), ("D", (121, 125))]:
        store.add_node(definition(f"lib.m.{owner}.__init__", "method", "lib.m", "lib/m.py", lines))
    store.add_node(
        definition("tests.t.test_f", "function", "tests.t", "tests/t.py", source_kind="test")
    )
    store.add_node(definition("ex.e.view", "function", "ex.e", "ex/e.py", source_kind="example"))
    store.add_node(external("ext.X", "ext"))
    store.add_node(external("ext.Base", "ext"))

    store.add_site("lib.m.g", "lib.m.f", "CALLS", _call(12))
    store.add_site("lib.m.g", "lib.m.f", "CALLS", _call(14, "constructor_type"))
    store.add_site("lib.m.h", "lib.m.f", "CALLS", _call(20, context="signature"))
    store.add_site("lib.m.k", "lib.m.f", "CALLS", _call(31, "unique_method_name"))
    store.add_site("lib.m.f", "lib.m.f", "CALLS", _call(5))
    store.add_site("tests.t.test_f", "lib.m.f", "CALLS", _call(3))
    store.add_site(
        "ex.e.view",
        "lib.m.f",
        "REFERENCES",
        Site(line=4, rule="scope", via="Security", form="default", scopes=("me",)),
    )
    store.add_site("lib.m.g2", "lib.m.g", "CALLS", _call(41))
    store.add_site("lib.m.outer", "tests.t.test_f", "CALLS", _call(51))
    store.add_site("lib.m.f", "ext.X", "CALLS", _call(6))
    store.add_site("lib.m.make", "lib.m.C", "CALLS", _call(61))
    store.add_site("lib.m.D.__init__", "lib.m.C.__init__", "CALLS", _call(122, "super_mro"))
    store.add_site("lib.m.D", "lib.m.C", "INHERITS", Site(line=120, rule="scope"))
    store.add_site("lib.m.E", "lib.m.D", "INHERITS", Site(line=140, rule="scope"))
    store.add_site("lib.m.C", "ext.Base", "INHERITS", Site(line=100, rule="scope"))
    return store


STORE = _store()


def _ids(result: Traversal) -> list[str]:
    return [h.node.id for h in result.hits]


# --- callers ----------------------------------------------------------------------------


def test_callers_by_default() -> None:
    result = traverse(STORE, "lib.m.f", "callers")
    # nearest first, then library, example, test; h (signature) and k (low) left out
    assert _ids(result) == ["lib.m.f", "lib.m.g", "ex.e.view", "tests.t.test_f"]
    assert (result.total, result.truncated, result.excluded) == (4, 0, 0)
    assert result.more_at_low == 1  # k


def test_a_hit_keeps_its_edge_and_filtered_sites() -> None:
    hits = {h.node.id: h for h in traverse(STORE, "lib.m.f", "callers").hits}
    g = hits["lib.m.g"]
    assert (g.distance, g.parent, g.edge_type) == (1, "lib.m.f", "CALLS")
    assert (g.edge_source, g.edge_target) == ("lib.m.g", "lib.m.f")
    assert [s.line for s in g.sites] == [12, 14]
    view = hits["ex.e.view"]
    assert view.edge_type == "REFERENCES"
    assert (view.sites[0].via, view.sites[0].scopes) == ("Security", ("me",))


def test_a_high_minimum_drops_medium_sites() -> None:
    hits = traverse(STORE, "lib.m.f", "callers", filters=TraversalFilters(min_confidence="high"))
    g = next(h for h in hits.hits if h.node.id == "lib.m.g")
    assert [s.line for s in g.sites] == [12]
    assert hits.more_at_low == 1


def test_low_finds_the_low_caller_and_has_nothing_more() -> None:
    result = traverse(STORE, "lib.m.f", "callers", filters=TraversalFilters(min_confidence="low"))
    assert "lib.m.k" in _ids(result)
    assert result.more_at_low is None


def test_signature_context_on_request() -> None:
    filters = TraversalFilters(contexts=("body", "signature"))
    assert "lib.m.h" in _ids(traverse(STORE, "lib.m.f", "callers", filters=filters))


def test_references_can_be_left_out() -> None:
    filters = TraversalFilters(include_references=False)
    assert "ex.e.view" not in _ids(traverse(STORE, "lib.m.f", "callers", filters=filters))


def test_source_kinds_and_within_choose_what_is_listed() -> None:
    library = traverse(
        STORE, "lib.m.f", "callers", filters=TraversalFilters(source_kinds=("library",))
    )
    assert _ids(library) == ["lib.m.f", "lib.m.g"]
    assert library.excluded == 2
    within = traverse(STORE, "lib.m.f", "callers", filters=TraversalFilters(within="lib.m.g"))
    assert _ids(within) == ["lib.m.g"]


def test_depth_two_and_the_parent() -> None:
    result = traverse(STORE, "lib.m.f", "callers", depth=2)
    hits = {h.node.id: h for h in result.hits}
    assert (hits["lib.m.g2"].distance, hits["lib.m.g2"].parent) == (2, "lib.m.g")
    assert hits["lib.m.f"].distance == 1  # recursion is found once, and not expanded again


def test_the_search_passes_through_unlisted_nodes() -> None:
    filters = TraversalFilters(source_kinds=("library",))
    result = traverse(STORE, "lib.m.f", "callers", depth=2, filters=filters)
    outer = next(h for h in result.hits if h.node.id == "lib.m.outer")
    assert (outer.distance, outer.parent) == (2, "tests.t.test_f")


def test_the_limit_keeps_the_nearest_and_the_library() -> None:
    result = traverse(STORE, "lib.m.f", "callers", depth=2, filters=TraversalFilters(limit=2))
    assert _ids(result) == ["lib.m.f", "lib.m.g"]
    assert (result.total, result.truncated) == (6, 4)


def test_callers_of_init_count_constructor_calls() -> None:
    result = traverse(STORE, "lib.m.C.__init__", "callers")
    assert set(_ids(result)) == {"lib.m.make", "lib.m.D.__init__"}


# --- callees, subclasses, bases ---------------------------------------------------------


def test_callees_include_externals_as_leaves() -> None:
    result = traverse(STORE, "lib.m.f", "callees", depth=3)
    assert _ids(result) == ["lib.m.f", "ext.X"]
    # External nodes are kept by source_kinds, dropped by within
    kept = traverse(
        STORE, "lib.m.f", "callees", filters=TraversalFilters(source_kinds=("library",))
    )
    assert "ext.X" in _ids(kept)
    dropped = traverse(STORE, "lib.m.f", "callees", filters=TraversalFilters(within="lib"))
    assert "ext.X" not in _ids(dropped)


def test_subclasses_direct_and_transitive() -> None:
    assert _ids(traverse(STORE, "lib.m.C", "subclasses")) == ["lib.m.D"]
    assert _ids(traverse(STORE, "lib.m.C", "subclasses", depth=2)) == ["lib.m.D", "lib.m.E"]


def test_bases_reach_the_external_and_stop() -> None:
    result = traverse(STORE, "lib.m.E", "bases", depth=3)
    assert _ids(result) == ["lib.m.D", "lib.m.C", "ext.Base"]
    assert [h.distance for h in result.hits] == [1, 2, 3]


def test_subclasses_of_an_external() -> None:
    assert _ids(traverse(STORE, "ext.Base", "subclasses")) == ["lib.m.C"]


# --- arguments and views ----------------------------------------------------------------


@pytest.mark.parametrize("depth", [0, 4])
def test_depth_outside_the_limits_is_refused(depth: int) -> None:
    with pytest.raises(ValueError, match="depth must be between 1 and 3"):
        traverse(STORE, "lib.m.f", "callers", depth=depth)


def test_unknown_start_and_bad_limit() -> None:
    with pytest.raises(KeyError):
        traverse(STORE, "lib.m.nothing", "callers")
    with pytest.raises(ValueError, match="limit"):
        TraversalFilters(limit=0)


def test_trace_view_and_filters_described() -> None:
    filters = TraversalFilters(source_kinds=("library",), within="lib.m", limit=5)
    view = traverse(STORE, "lib.m.f", "callers", filters=filters).trace_view()
    assert view["filters"] == {
        "min_confidence": "medium",
        "source_kinds": ["library"],
        "within": "lib.m",
        "limit": 5,
    }
    assert view["hits"][1] == {"id": "lib.m.g", "distance": 1, "via": "CALLS", "lines": [12, 14]}
    assert (view["start"], view["total"], view["excluded"]) == ("lib.m.f", 2, 2)


# --- the fixture package's graph --------------------------------------------------------


@pytest.fixture(scope="module")
def fixture_store(tmp_path_factory: pytest.TempPathFactory) -> NetworkXGraphStore:
    return NetworkXGraphStore.load(run(tmp_path_factory.mktemp("traverse")).graph_path)


def test_fixture_subclasses_and_bases(fixture_store: NetworkXGraphStore) -> None:
    assert "pkg.core.Router" in _ids(traverse(fixture_store, "pkg.core.Base", "subclasses"))
    assert _ids(traverse(fixture_store, "pkg.core.Router", "bases")) == ["pkg.core.Base"]


def test_fixture_callers_of_base_init(fixture_store: NetworkXGraphStore) -> None:
    # Router.__init__ calls super().__init__ and builds Base("child")
    callers = traverse(fixture_store, "pkg.core.Base.__init__", "callers")
    router_init = next(h for h in callers.hits if h.node.id == "pkg.core.Router.__init__")
    assert router_init.distance == 1


def test_fixture_dependency_users_with_scopes(fixture_store: NetworkXGraphStore) -> None:
    result = traverse(fixture_store, "pkg.deps.get_db", "callers")
    endpoint = next(h for h in result.hits if h.node.id == "pkg.deps.endpoint_a")
    assert endpoint.edge_type == "REFERENCES"
    assert ("me", "items") in {s.scopes for s in endpoint.sites}


# --- impact -----------------------------------------------------------------------------


def test_impact_follows_calls_references_and_inheritance() -> None:
    result = traverse(STORE, "lib.m.C", "impact", depth=2)
    hits = {h.node.id: h for h in result.hits}
    assert hits["lib.m.D"].edge_type == "INHERITS"
    assert hits["lib.m.make"].edge_type == "CALLS"
    assert (hits["lib.m.E"].distance, hits["lib.m.E"].parent) == (2, "lib.m.D")
    assert result.depth == 2


def test_impact_defaults_to_two_steps_and_counts_before_the_cap() -> None:
    result = traverse(STORE, "lib.m.f", "impact", filters=TraversalFilters(limit=2))
    assert result.depth == 2
    assert result.total == 6 and len(result.hits) == 2
    assert result.counts == {
        1: {"example": 1, "library": 2, "test": 1},
        2: {"library": 2},
    }
    assert result.test_modules == {"tests.t": 1}
    assert result.trace_view()["counts"] == {"1": result.counts[1], "2": result.counts[2]}


def test_impact_of_init_counts_constructor_calls() -> None:
    result = traverse(STORE, "lib.m.C.__init__", "impact")
    assert {"lib.m.make", "lib.m.D.__init__"} <= set(_ids(result))


# --- declaration sites ----------------------------------------------------------------


def _declarations_store() -> NetworkXGraphStore:
    """lib.m's module code holds view's decorator (line 100) and a call in view's
    signature (line 101); line 120 is plain module code."""
    store = NetworkXGraphStore(FINGERPRINT)
    store.add_node(module("lib.m", "lib/m.py", end=200))
    store.add_node(definition("lib.m.view", "function", "lib.m", "lib/m.py", (100, 110)))
    store.add_node(definition("lib.m.dep", "function", "lib.m", "lib/m.py", (10, 15)))
    store.add_node(definition("lib.m.route", "function", "lib.m", "lib/m.py", (20, 25)))
    store.add_site("lib.m", "lib.m.view", "CONTAINS", Site(line=100, rule="definition"))
    store.add_site("lib.m", "lib.m.dep", "CONTAINS", Site(line=10, rule="definition"))
    store.add_site("lib.m", "lib.m.route", "CONTAINS", Site(line=20, rule="definition"))
    store.add_site("lib.m", "lib.m.route", "CALLS", _call(100, context="decorator"))
    store.add_site("lib.m", "lib.m.dep", "CALLS", _call(101, context="signature"))
    store.add_site("lib.m", "lib.m.dep", "CALLS", _call(120, context="module"))
    return store


DECLARATIONS = _declarations_store()


def test_a_decorator_call_is_credited_to_the_decorated_definition() -> None:
    result = traverse(DECLARATIONS, "lib.m.route", "callers")
    (hit,) = result.hits
    assert (hit.node.id, hit.edge_source, [s.line for s in hit.sites]) == (
        "lib.m.view",
        "lib.m.view",
        [100],
    )


def test_a_signature_call_is_credited_and_module_code_is_not() -> None:
    filters = TraversalFilters(contexts=("body", "decorator", "module", "signature"))
    hits = {
        h.node.id: h for h in traverse(DECLARATIONS, "lib.m.dep", "callers", filters=filters).hits
    }
    assert [s.line for s in hits["lib.m.view"].sites] == [101]
    assert [s.line for s in hits["lib.m"].sites] == [120]
    # by default signature calls do not count, so only the module-level call is left
    assert _ids(traverse(DECLARATIONS, "lib.m.dep", "callers")) == ["lib.m"]


def test_callees_follow_the_credit() -> None:
    assert _ids(traverse(DECLARATIONS, "lib.m.view", "callees")) == ["lib.m.route"]
    # the module keeps only what is its own
    assert _ids(traverse(DECLARATIONS, "lib.m", "callees")) == ["lib.m.dep"]
