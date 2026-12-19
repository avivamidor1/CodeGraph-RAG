"""What ``Agent.stream`` reports after each node (Stage 10.3).

The stream is LangGraph's ``values`` mode: the whole state after every step. Each node
appends a ``StepRecord`` to ``steps`` (``codegraph.agent.node``), so the records a step
added say which nodes ran (two when the hybrid and graph searches ran in parallel), and the
state they left gives the summary. Nothing inside a node changes for this.
"""

from typing import Any

from codegraph.agent.models import NodeEvent, StepRecord, grade_summary


def _last(state: dict[str, Any], key: str) -> Any:
    records = state.get(key) or []
    return records[-1] if records else None


def summarize(node: str, round_: int, state: dict[str, Any]) -> dict[str, Any]:
    """A short summary of what ``node`` left in ``state``; ids and numbers, no chunk text."""
    pool = len(state.get("pool") or {})
    queries = state.get("queries") or []
    if node == "route":
        plan = state.get("plan")
        return {
            "route": state.get("route"),
            "reason": state.get("route_reason"),
            "confidence": plan.route.confidence if plan else None,
        }
    if node == "hybrid_search":
        return {"query": queries[-1] if queries else None, "pool": pool}
    if node == "graph_search":
        calls = [c for c in state.get("tool_calls") or [] if c.round == round_]
        return {
            "tool_calls": [
                {"tool": c.tool, "arguments": c.arguments, "error": c.error} for c in calls
            ],
            "pool": pool,
        }
    if node == "merge":
        return {"pool": pool}
    if node == "grade_context":
        grade = _last(state, "grades")
        if grade is None:
            return {}
        summary = grade_summary(grade)
        keys = ("p_sufficient", "threshold", "sufficient", "relevant", "partial", "irrelevant")
        return {**{k: summary[k] for k in keys}, "empty": grade.empty, "next": grade.next}
    if node == "rewrite_query":
        return {
            "query": queries[-1] if queries else None,
            "stopped": bool(state.get("rewrite_stopped")),
        }
    if node == "generate":
        draft = _last(state, "drafts")
        if draft is None:
            return {}
        return {
            "status": draft.status,
            "revision": draft.revision,
            "citations": len(draft.citations),
        }
    if node == "grounding_check":
        grounding = _last(state, "groundings")
        if grounding is None:
            return {}
        return {
            "grounded": grounding.grounded,
            "unsupported": len(grounding.unsupported),
            "revise": grounding.revise,
        }
    return {}


def node_event(step: StepRecord, state: dict[str, Any]) -> NodeEvent:
    return NodeEvent(
        node=step.node,
        round=step.round,
        elapsed_ms=step.elapsed_ms,
        cost_usd=step.cost_usd,
        error=step.error,
        summary=summarize(step.node, step.round, state),
    )
