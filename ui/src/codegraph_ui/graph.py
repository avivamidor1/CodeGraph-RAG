"""The answer's code subgraph as an ECharts ``graph`` series (D9): force layout, nodes
colored by their role, edges labeled with their type."""

from typing import Any

from codegraph_ui.models import Subgraph

ROLES = ["center", "cited", "tool", "neighbor"]
# Bright fills that stand out on the dark card (#121826); neighbors stay quiet.
ROLE_COLORS = {"center": "#C084FC", "cited": "#38BDF8", "tool": "#34D399", "neighbor": "#64748B"}
LABEL = "#E6EDF3"  # node labels: about 15:1 on the card
EDGE = "#475569"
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
        "backgroundColor": "transparent",
        "tooltip": {
            "formatter": "{b}",
            "backgroundColor": "#1A2233",
            "borderColor": "#263247",
            "textStyle": {"color": LABEL, "fontFamily": "JetBrains Mono, monospace"},
        },
        "legend": [{"data": categories, "top": 0, "textStyle": {"color": "#A3B1C2"}}],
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
                "label": {
                    "show": True,
                    "position": "right",
                    "fontSize": 11,
                    "color": LABEL,
                    "fontFamily": "JetBrains Mono, monospace",
                    "textBorderColor": "#0B0F17",
                    "textBorderWidth": 3,
                },
                "lineStyle": {"color": EDGE, "opacity": 0.9, "width": 1.2},
                "emphasis": {"focus": "adjacency", "lineStyle": {"width": 2.5}},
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
