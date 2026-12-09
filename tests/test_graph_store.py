import json
from pathlib import Path

import networkx as nx
import pytest
from pydantic import ValidationError

from codegraph.config import Settings
from codegraph.graph.schema import (
    RULE_CONFIDENCE,
    SCHEMA_VERSION,
    Edge,
    GraphFingerprint,
    Node,
    Site,
    UnresolvedCall,
    at_least,
)
from codegraph.graph.store import GraphMismatchError, GraphStore, NetworkXGraphStore, graph_paths

FINGERPRINT = GraphFingerprint(
    builder_version=1, repo="fastapi", commit="0124309edd2a", chunks_sha256="a" * 64
)


def module(name: str, file_path: str, end: int = 100) -> Node:
    return Node(
        id=name,
        kind="module",
        name=name.rsplit(".", 1)[-1],
        file_path=file_path,
        start_line=1,
        end_line=end,
        module=name,
        source_kind="library",
        chunk_ids=(name,),
    )


def definition(
    qualified_name: str, kind: str, module_name: str, file_path: str, lines=(1, 5), **kw
) -> Node:
    return Node(
        id=qualified_name,
        kind=kind,
        name=qualified_name.rsplit(".", 1)[-1].split("@")[0],
        file_path=file_path,
        start_line=lines[0],
        end_line=lines[1],
        module=module_name,
        source_kind=kw.pop("source_kind", "library"),
        chunk_ids=kw.pop("chunk_ids", (qualified_name,)),
        **kw,
    )


def external(name: str, package: str, stdlib: bool = False) -> Node:
    return Node(
        id=name, kind="external", name=name.rsplit(".", 1)[-1], package=package, stdlib=stdlib
    )


def call(line: int, rule: str = "scope", context: str = "body") -> Site:
    return Site(line=line, rule=rule, context=context)


def sample_store() -> NetworkXGraphStore:
    """A small graph shaped like FastAPI's routing module."""
    store = NetworkXGraphStore(FINGERPRINT)
    store.add_node(module("fastapi.routing", "fastapi/routing.py", 500))
    store.add_node(
        definition(
            "fastapi.routing.APIRouter", "class", "fastapi.routing", "fastapi/routing.py", (10, 400)
        )
    )
    store.add_node(
        definition(
            "fastapi.routing.APIRouter.api_route",
            "method",
            "fastapi.routing",
            "fastapi/routing.py",
            (20, 60),
            chunk_ids=(
                "fastapi.routing.APIRouter.api_route#part1",
                "fastapi.routing.APIRouter.api_route#part2",
            ),
        )
    )
    store.add_node(
        definition(
            "fastapi.routing.APIRouter.get",
            "method",
            "fastapi.routing",
            "fastapi/routing.py",
            (70, 90),
        )
    )
    store.add_node(
        definition(
            "fastapi.routing.APIRouter.post",
            "method",
            "fastapi.routing",
            "fastapi/routing.py",
            (100, 120),
        )
    )
    store.add_node(external("starlette.routing.Router", "starlette"))

    for child in (
        "fastapi.routing.APIRouter.api_route",
        "fastapi.routing.APIRouter.get",
        "fastapi.routing.APIRouter.post",
    ):
        store.add_site(
            "fastapi.routing.APIRouter", child, "CONTAINS", Site(line=1, rule="definition")
        )
    store.add_site(
        "fastapi.routing", "fastapi.routing.APIRouter", "CONTAINS", Site(line=10, rule="definition")
    )
    store.add_site(
        "fastapi.routing.APIRouter",
        "starlette.routing.Router",
        "INHERITS",
        Site(line=10, rule="scope"),
    )
    store.add_site(
        "fastapi.routing.APIRouter.get",
        "fastapi.routing.APIRouter.api_route",
        "CALLS",
        call(88, "self_mro"),
    )
    store.add_site(
        "fastapi.routing.APIRouter.post",
        "fastapi.routing.APIRouter.api_route",
        "CALLS",
        call(118, "unique_method_name"),
    )
    store.add_site(
        "fastapi.routing",
        "starlette.routing.Router",
        "IMPORTS",
        Site(line=3, rule="import", as_written="starlette.routing.Router"),
    )
    return store


# --- schema --------------------------------------------------------------------


def test_site_confidence_comes_from_its_rule() -> None:
    assert Site(line=3, rule="self_mro", context="body").confidence == "high"
    assert Site(line=3, rule="constructor_type", context="body").confidence == "medium"
    assert Site(line=3, rule="unique_method_name", context="body").confidence == "low"
    with pytest.raises(ValidationError, match="gives 'low'"):
        Site(line=3, rule="unique_method_name", confidence="high", context="body")
    assert set(RULE_CONFIDENCE.values()) == {"low", "medium", "high"}


def test_edge_confidence_is_the_highest_site() -> None:
    edge = Edge(
        source="a.f",
        target="a.g",
        type="CALLS",
        sites=(call(3, "unique_method_name"), call(9, "constructor_type")),
    )
    assert edge.confidence == "medium"
    assert at_least("high", "medium") and not at_least("low", "medium")


def test_edge_rejects_mismatched_sites() -> None:
    with pytest.raises(ValidationError, match="cannot produce a CONTAINS edge"):
        Edge(source="a", target="a.f", type="CONTAINS", sites=(Site(line=1, rule="scope"),))
    with pytest.raises(ValidationError, match="carry a context"):
        Edge(source="a.f", target="a.g", type="CALLS", sites=(Site(line=1, rule="scope"),))
    with pytest.raises(ValidationError, match="only for IMPORTS"):
        Edge(
            source="a", target="b", type="INHERITS", sites=(Site(line=1, rule="scope", alias="x"),)
        )
    with pytest.raises(ValidationError, match="needs via and form"):
        Edge(source="a.f", target="a.g", type="REFERENCES", sites=(Site(line=1, rule="scope"),))
    with pytest.raises(ValidationError, match="sorted by line"):
        Edge(source="a.f", target="a.g", type="CALLS", sites=(call(9), call(3)))
    Edge(
        source="a.f",
        target="a.get_db",
        type="REFERENCES",
        sites=(Site(line=4, rule="scope", via="Security", form="annotated", scopes=("me",)),),
    )


def test_node_kinds_are_checked() -> None:
    with pytest.raises(ValidationError, match="needs package and stdlib"):
        Node(id="starlette.routing.Route", kind="external", name="Route")
    with pytest.raises(ValidationError, match="needs file_path"):
        Node(id="fastapi.routing.f", kind="function", name="f")
    with pytest.raises(ValidationError, match="not inside module"):
        definition("fastapi.params.Param", "class", "fastapi.routing", "fastapi/routing.py")
    with pytest.raises(ValidationError, match="named after its module"):
        Node(
            id="x",
            kind="module",
            name="x",
            file_path="y.py",
            start_line=1,
            end_line=1,
            module="y",
            source_kind="test",
        )
    node = definition(
        "fastapi.routing.f", "function", "fastapi.routing", "fastapi/routing.py", (7, 7)
    )
    assert node.location == "fastapi/routing.py:7"
    assert external("typing.Any", "typing", stdlib=True).location is None


def test_unresolved_reason_is_one_of_the_fixed_list() -> None:
    UnresolvedCall(
        scope="a.f",
        file_path="a.py",
        line=3,
        callee="dependant.call",
        reason="dynamic_callable",
        context="body",
    )
    with pytest.raises(ValidationError):
        UnresolvedCall(
            scope="a.f", file_path="a.py", line=3, callee="x", reason="other", context="body"
        )


# --- store ---------------------------------------------------------------------


def test_store_satisfies_the_protocol() -> None:
    store: GraphStore = sample_store()
    assert store.fingerprint == FINGERPRINT


def test_lookup_by_id_and_short_name() -> None:
    store = sample_store()
    assert [n.id for n in store.find_nodes("fastapi.routing.APIRouter.get")] == [
        "fastapi.routing.APIRouter.get"
    ]
    assert [n.id for n in store.find_nodes("get")] == ["fastapi.routing.APIRouter.get"]
    assert [n.id for n in store.find_nodes("Router")] == ["starlette.routing.Router"]
    assert store.find_nodes("missing") == []
    assert store.node("missing") is None
    assert store.chunk_ids("fastapi.routing.APIRouter.api_route") == (
        "fastapi.routing.APIRouter.api_route#part1",
        "fastapi.routing.APIRouter.api_route#part2",
    )
    assert store.chunk_ids("starlette.routing.Router") == ()
    assert [n.id for n in store.nodes(kind="external")] == ["starlette.routing.Router"]


def test_edges_filtered_by_type_and_confidence() -> None:
    store = sample_store()
    target = "fastapi.routing.APIRouter.api_route"
    callers = store.in_edges(target, types=["CALLS"])
    assert [e.source for e in callers] == [
        "fastapi.routing.APIRouter.get",
        "fastapi.routing.APIRouter.post",
    ]
    assert [e.source for e in store.in_edges(target, types=["CALLS"], min_confidence="medium")] == [
        "fastapi.routing.APIRouter.get"
    ]
    # sorted by (source, target, type): the class contains it, two methods call it
    assert [e.type for e in store.in_edges(target)] == ["CONTAINS", "CALLS", "CALLS"]
    out = store.out_edges("fastapi.routing.APIRouter", types={"INHERITS"})
    assert [(e.target, e.confidence) for e in out] == [("starlette.routing.Router", "high")]
    assert store.out_edges("missing") == []
    assert len(list(store.edges("CONTAINS"))) == 4


def test_sites_merge_into_one_edge_per_type() -> None:
    store = sample_store()
    source, target = "fastapi.routing.APIRouter.get", "fastapi.routing.APIRouter.api_route"
    store.add_site(source, target, "CALLS", call(80, "self_mro"))
    store.add_site(source, target, "CALLS", call(88, "self_mro"))  # a duplicate is dropped
    (edge,) = store.out_edges(source, types=["CALLS"])
    assert [s.line for s in edge.sites] == [80, 88]
    # Another type between the same nodes is its own edge.
    store.add_site(
        source, target, "REFERENCES", Site(line=71, rule="scope", via="Depends", form="default")
    )
    assert sorted(e.type for e in store.out_edges(source)) == ["CALLS", "REFERENCES"]


def test_building_errors() -> None:
    store = sample_store()
    with pytest.raises(KeyError, match="no node"):
        store.add_site("fastapi.routing.APIRouter.get", "nowhere", "CALLS", call(1))
    store.add_node(module("fastapi.routing", "fastapi/routing.py", 500))  # same node: no-op
    with pytest.raises(ValueError, match="other attributes"):
        store.add_node(module("fastapi.routing", "fastapi/routing.py", 501))


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    store = sample_store()
    path = tmp_path / "g.graph.json"
    store.save(path)
    loaded = NetworkXGraphStore.load(path, expected_chunks_sha256="a" * 64)
    assert loaded.fingerprint == store.fingerprint
    assert list(loaded.nodes()) == list(store.nodes())
    assert list(loaded.edges()) == list(store.edges())
    assert loaded.find_nodes("get") == store.find_nodes("get")


def test_saved_file_is_byte_identical_whatever_the_insertion_order(tmp_path: Path) -> None:
    first = sample_store()
    second = NetworkXGraphStore(FINGERPRINT)
    for node in reversed(list(first.nodes())):
        second.add_node(node)
    for edge in reversed(list(first.edges())):
        for site in reversed(edge.sites):
            second.add_site(edge.source, edge.target, edge.type, site)
    first.save(tmp_path / "a.json")
    second.save(tmp_path / "b.json")
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_saved_file_is_networkx_node_link(tmp_path: Path) -> None:
    path = tmp_path / "g.graph.json"
    sample_store().save(path)
    graph = nx.node_link_graph(json.loads(path.read_text()), edges="edges")
    assert isinstance(graph, nx.MultiDiGraph)
    assert graph.has_edge(
        "fastapi.routing.APIRouter.get", "fastapi.routing.APIRouter.api_route", key="CALLS"
    )
    assert graph.nodes["starlette.routing.Router"]["kind"] == "external"


def test_load_refuses_other_chunks_or_schema(tmp_path: Path) -> None:
    path = tmp_path / "g.graph.json"
    sample_store().save(path)
    with pytest.raises(GraphMismatchError, match="different chunks file"):
        NetworkXGraphStore.load(path, expected_chunks_sha256="b" * 64)
    data = json.loads(path.read_text())
    data["graph"]["fingerprint"]["schema_version"] = SCHEMA_VERSION + 1
    with pytest.raises(GraphMismatchError, match="schema version"):
        NetworkXGraphStore.from_node_link(data)
    data["graph"] = {}
    with pytest.raises(GraphMismatchError, match="not a code graph file"):
        NetworkXGraphStore.from_node_link(data)


def test_graph_paths_and_setting() -> None:
    graph, stats, unresolved = graph_paths(Path("data/graph"), "fastapi", "0124309edd2a59c8")
    assert graph == Path("data/graph/fastapi-0124309.graph.json")
    assert stats.name == "fastapi-0124309.stats.json"
    assert unresolved.name == "fastapi-0124309.unresolved.jsonl"
    assert Settings(_env_file=None).graph_dir == Path("data/graph")
