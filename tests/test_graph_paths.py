import pytest

from codegraph.graph.paths import PathFinder
from codegraph.graph.schema import Site
from codegraph.graph.store import NetworkXGraphStore
from codegraph.graph.traverse import TraversalFilters
from tests.test_graph_build import run
from tests.test_graph_store import FINGERPRINT, definition, module


def _call(line: int, rule: str = "scope", context: str = "body") -> Site:
    return Site(line=line, rule=rule, context=context)


def _store() -> NetworkXGraphStore:
    """a -> b, which defines dec, which calls c; a -> alt -> c; c builds C, whose __init__
    calls d. a -> e at low only, e -> far. route depends on dep, dep -> d. a calls sig in
    its signature only."""
    store = NetworkXGraphStore(FINGERPRINT)
    store.add_node(module("lib.m", "lib/m.py", end=300))
    names = ["a", "b", "b.<locals>.dec", "c", "alt", "d", "e", "far", "route", "dep", "sig"]
    for i, name in enumerate(names):
        start = 10 * (i + 1)
        store.add_node(
            definition(f"lib.m.{name}", "function", "lib.m", "lib/m.py", (start, start + 5))
        )
        if "<locals>" not in name:
            store.add_site(
                "lib.m", f"lib.m.{name}", "CONTAINS", Site(line=start, rule="definition")
            )
    store.add_node(definition("lib.m.C", "class", "lib.m", "lib/m.py", (200, 220)))
    store.add_node(definition("lib.m.C.__init__", "method", "lib.m", "lib/m.py", (201, 205)))
    store.add_site("lib.m.b", "lib.m.b.<locals>.dec", "CONTAINS", Site(line=31, rule="definition"))
    store.add_site("lib.m.a", "lib.m.b", "CALLS", _call(11))
    store.add_site("lib.m.b.<locals>.dec", "lib.m.c", "CALLS", _call(32))
    store.add_site("lib.m.a", "lib.m.alt", "CALLS", _call(12))
    store.add_site("lib.m.alt", "lib.m.c", "CALLS", _call(51))
    store.add_site("lib.m.c", "lib.m.C", "CALLS", _call(41))
    store.add_site("lib.m.C.__init__", "lib.m.d", "CALLS", _call(202))
    store.add_site("lib.m.a", "lib.m.e", "CALLS", _call(13, "unique_method_name"))
    store.add_site("lib.m.e", "lib.m.far", "CALLS", _call(71))
    store.add_site(
        "lib.m.route",
        "lib.m.dep",
        "REFERENCES",
        Site(line=91, rule="scope", via="Depends", form="default"),
    )
    store.add_site("lib.m.dep", "lib.m.d", "CALLS", _call(101))
    store.add_site("lib.m.a", "lib.m.sig", "CALLS", _call(10, context="signature"))
    return store


FINDER = PathFinder(_store())


def _route(path) -> list[str]:
    return [path[0].source.id.removeprefix("lib.m.")] + [
        h.target.id.removeprefix("lib.m.") for h in path
    ]


def test_shortest_paths_first_through_a_closure_and_a_constructor() -> None:
    result = FINDER.find("lib.m.a", "lib.m.d")
    assert [_route(p) for p in result.paths] == [
        ["a", "alt", "c", "C", "C.__init__", "d"],
        ["a", "b", "b.<locals>.dec", "c", "C", "C.__init__", "d"],
    ]
    hops = result.paths[1]
    assert [h.type for h in hops] == [
        "CALLS",
        "CONTAINS",
        "CALLS",
        "CALLS",
        "CONSTRUCTS",
        "CALLS",
    ]
    assert [s.line for s in hops[0].sites] == [11]
    assert hops[4].sites == ()
    assert (result.shortest_at_low, result.shortest_unlimited) == (None, None)


def test_max_hops_cuts_longer_paths() -> None:
    result = FINDER.find("lib.m.a", "lib.m.d", max_hops=5)
    assert [_route(p) for p in result.paths] == [["a", "alt", "c", "C", "C.__init__", "d"]]


def test_no_path_within_the_hops_says_how_many_it_needs() -> None:
    result = FINDER.find("lib.m.a", "lib.m.d", max_hops=4)
    assert result.paths == ()
    assert result.shortest_unlimited == 5
    assert result.shortest_at_low == 5


def test_a_path_only_at_low_confidence() -> None:
    result = FINDER.find("lib.m.a", "lib.m.far")
    assert result.paths == ()
    assert (result.shortest_at_low, result.shortest_unlimited) == (2, None)
    low = FINDER.find("lib.m.a", "lib.m.far", filters=TraversalFilters(min_confidence="low"))
    assert [_route(p) for p in low.paths] == [["a", "e", "far"]]
    assert low.shortest_at_low is None


def test_a_dependency_is_a_hop_unless_left_out() -> None:
    result = FINDER.find("lib.m.route", "lib.m.d")
    assert [h.type for h in result.paths[0]] == ["REFERENCES", "CALLS"]
    assert result.paths[0][0].sites[0].via == "Depends"
    without = FINDER.find(
        "lib.m.route", "lib.m.d", filters=TraversalFilters(include_references=False)
    )
    assert without.paths == ()


def test_signature_calls_on_request() -> None:
    assert FINDER.find("lib.m.a", "lib.m.sig").paths == ()
    filters = TraversalFilters(contexts=("body", "signature"))
    assert len(FINDER.find("lib.m.a", "lib.m.sig", filters=filters).paths) == 1


def test_a_module_does_not_reach_its_definitions() -> None:
    # CONTAINS is a hop only into a def's own <locals>
    assert FINDER.find("lib.m", "lib.m.d").paths == ()


def test_the_hop_graph_is_built_once_per_filter_setting() -> None:
    finder = PathFinder(_store())
    assert finder.hop_graph(TraversalFilters()) is finder.hop_graph(TraversalFilters(limit=5))
    assert finder.hop_graph(TraversalFilters()) is not finder.hop_graph(
        TraversalFilters(min_confidence="low")
    )


@pytest.mark.parametrize(
    ("source", "target", "kwargs", "error"),
    [
        ("lib.m.a", "lib.m.a", {}, ValueError),
        ("lib.m.a", "lib.m.nothing", {}, KeyError),
        ("lib.m.a", "lib.m.d", {"max_hops": 9}, ValueError),
        ("lib.m.a", "lib.m.d", {"max_hops": 0}, ValueError),
    ],
)
def test_bad_arguments(source: str, target: str, kwargs: dict, error: type) -> None:
    with pytest.raises(error):
        FINDER.find(source, target, **kwargs)


def test_trace_view() -> None:
    view = FINDER.find("lib.m.route", "lib.m.d").trace_view()
    assert view["paths"] == [
        [
            {"source": "lib.m.route", "target": "lib.m.dep", "type": "REFERENCES", "lines": [91]},
            {"source": "lib.m.dep", "target": "lib.m.d", "type": "CALLS", "lines": [101]},
        ]
    ]
    assert view["filters"] == {"min_confidence": "medium"}


def test_fixture_path_through_a_constructor(tmp_path_factory: pytest.TempPathFactory) -> None:
    # Router.make() returns Router(), whose __init__ calls super().__init__
    store = NetworkXGraphStore.load(run(tmp_path_factory.mktemp("paths")).graph_path)
    result = PathFinder(store).find("pkg.core.Router.make", "pkg.core.Base.__init__")
    assert result.paths, result
    assert [h.type for h in result.paths[0]][:2] == ["CALLS", "CONSTRUCTS"]


def test_a_path_starts_from_a_decorated_definition() -> None:
    from tests.test_graph_traverse import DECLARATIONS

    result = PathFinder(DECLARATIONS).find("lib.m.view", "lib.m.route")
    assert [_route(p) for p in result.paths] == [["view", "route"]]
