"""The answer's code subgraph as an ECharts ``graph`` series (D9): force layout, nodes
colored by their role, edges labeled with their type."""

from typing import Any

from codegraph_ui.models import Subgraph

ROLES = ["center", "cited", "tool", "neighbor"]
ROLE_COLORS = {"center": "#7c3aed", "cited": "#2563eb", "tool": "#059669", "neighbor": "#9ca3af"}
ROLE_SIZES = {"center": 26, "cited": 22, "tool": 18, "neighbor": 12}


def short_name(qualified: str) -> str:
    """``fastapi.routing.APIRouter.get`` -> ``APIRouter.get`` (class and member, if any)."""
    parts = qualified.split(".")
    if len(parts) >= 2 and parts[-2][:1].isupper():
        return ".".join(parts[-2:])
    return parts[-1]


def graph_options(graph: Subgraph) -> dict[str, Any]:
    categories = [r for r in ROLES if any(n.role == r for n in graph.nodes)]
    index = {r: i for i, r in enumerate(categories)}
    return {
        "tooltip": {"formatter": "{b}"},
        "legend": [{"data": categories, "top": 0}],
        "series": [
            {
                "type": "graph",
                "layout": "force",
                "roam": True,
                "draggable": True,
                "force": {"repulsion": 220, "edgeLength": 90},
                "categories": [
                    {"name": r, "itemStyle": {"color": ROLE_COLORS[r]}} for r in categories
                ],
                "label": {"show": True, "position": "right", "fontSize": 11},
                "edgeSymbol": ["none", "arrow"],
                "edgeLabel": {"show": False},
                "data": [
                    {
                        "name": node.id,
                        "category": index[node.role],
                        "symbolSize": ROLE_SIZES.get(node.role, 12),
                        # neighbors are named on hover only: 40 labels overlap (10.9)
                        "label": {
                            "show": node.role != "neighbor",
                            "formatter": short_name(node.id),
                        },
                    }
                    for node in graph.nodes
                    if node.role in index
                ],
                "links": [
                    {
                        "source": edge.source,
                        "target": edge.target,
                        "label": {"show": False, "formatter": edge.type},
                        "lineStyle": {"type": "solid" if edge.confidence == "high" else "dashed"},
                    }
                    for edge in graph.edges
                ],
            }
        ],
    }
