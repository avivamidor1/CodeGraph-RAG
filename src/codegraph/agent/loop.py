"""The agent's loop: grade the pool, and rewrite the query while it is not enough (Stage 7.4).

``grade_context`` grades every chunk in the pool with ``Decider.grade_context`` and decides
sufficiency on the yes probability, at the threshold of the backend that answered (0.90 for
Jev, 0.80 for Haiku, from Stage 6's dev split). Haiku gives no probability, so its yes
probability is its confidence for a yes and one minus it for a no, as Stage 6 scored it.
Chunks graded ``irrelevant`` leave the pool. An empty pool (the searches found nothing) is
not graded.

The grade also decides where the run goes (``next_step``, recorded in the ``GradeRecord`` and
the span, and read by the ``after_grade`` edge): to ``generate`` when the pool suffices, when
the grade failed (every backend failed: the pool goes to the answer ungraded) or when the
run's ``max_rewrites`` are spent; otherwise to ``rewrite_query``.

``rewrite_query`` asks ``QueryWriter.rewrite_query`` for a query aimed at what is missing (and
an entity to start graph tools from), given the last grade and the queries tried. The next
round's searches add to the pool; nothing is replaced (Stage 6: adding raised recall@10 on
dev from 0.446 to 0.583 where replacing did not). After an empty pool it searches the
question itself, since there is no grade to rewrite from. A rewrite that fails, or repeats a
query already tried with no new entity, stops the loop: the run answers with what it has.
"""

from typing import Any, Literal

from codegraph.agent.models import GradeRecord
from codegraph.agent.node import NodeCall, NodeOutcome
from codegraph.agent.retrieve import search_branches
from codegraph.agent.state import AgentState, PoolUpdate
from codegraph.decider import DeciderError
from codegraph.evaluation.decider_metrics import p_yes


def threshold_for(backend: str, thresholds: dict[str, float]) -> float:
    """The answering backend's threshold; the strictest configured one for any other."""
    if backend in thresholds:
        return thresholds[backend]
    return max(thresholds.values()) if thresholds else 0.5


def next_step(record: GradeRecord, round_: int, max_rewrites: int) -> str:
    if record.failed or record.sufficient or round_ >= max_rewrites:
        return "generate"
    return "rewrite_query"


def make_grade_context(decider: Any, thresholds: dict[str, float]) -> Any:
    def grade_context(state: AgentState, call: NodeCall) -> NodeOutcome:
        pool = state.get("pool") or {}
        documents = list(pool.values())
        limit = call.options.max_rewrites
        if not call.options.grade:  # the ablation: answer whatever was found, ungraded
            return NodeOutcome(
                update={"fixed_status": "answered"},
                decision={"graded": False, "reason": "grading off", "next": "generate"},
                chunk_ids=list(pool),
            )
        if not documents:
            record = GradeRecord(round=call.round, grade=None, empty=True)
            record = record.model_copy(update={"next": next_step(record, call.round, limit)})
            return NodeOutcome(
                update={"grades": [record]}, decision={"empty": True, "next": record.next}
            )
        try:
            grade = decider.grade_context(state["question"], documents)
        except DeciderError as exc:
            record = GradeRecord(round=call.round, grade=None, pool=tuple(pool))  # next: generate
            return NodeOutcome(
                update={"grades": [record]},
                decision={"graded": False, "next": record.next},
                chunk_ids=list(pool),
                error=exc,
            )
        call.usage.add_decision(grade.meta)
        sufficiency = grade.sufficient
        p = p_yes(sufficiency.sufficient, sufficiency.probability, sufficiency.confidence)
        threshold = threshold_for(grade.meta.backend, thresholds)
        pruned = tuple(g.chunk_id for g in grade.chunks if g.label == "irrelevant")
        record = GradeRecord(
            round=call.round,
            grade=grade,
            pool=tuple(pool),
            threshold=threshold,
            p_sufficient=p,
            sufficient=p >= threshold,
            pruned=pruned,
        )
        record = record.model_copy(update={"next": next_step(record, call.round, limit)})
        kept = [cid for cid in pool if cid not in pruned]
        return NodeOutcome(
            update={"grades": [record], "pool": PoolUpdate(drop=pruned)},
            decision={
                "grades": {g.chunk_id: g.label for g in grade.chunks},
                "sufficient": record.sufficient,
                "p_sufficient": p,
                "threshold": threshold,
                "backend": grade.meta.backend,
                "pruned": list(pruned),
                "cut_chunks": list(grade.meta.cut_chunks),
                "next": record.next,
            },
            confidence=p,
            chunk_ids=kept,
        )

    return grade_context


def after_grade(state: AgentState) -> Literal["generate", "rewrite_query"]:
    record = (state.get("grades") or [None])[-1]
    return "generate" if record is None else record.next


def make_rewrite_query(writer: Any) -> Any:
    def rewrite_query(state: AgentState, call: NodeCall) -> NodeOutcome:
        question = state["question"]
        tried = list(state.get("queries") or [question])
        record: GradeRecord = state["grades"][-1]
        next_round = call.round + 1
        if record.empty:
            return NodeOutcome(
                update={"queries": [question], "round": next_round, "graph_entity": None},
                decision={"query": question, "entity": None, "reason": "empty pool"},
            )
        try:
            rewritten = writer.rewrite_query(question, record.grade, tried)
        except DeciderError as exc:
            return NodeOutcome(
                update={"rewrite_stopped": True},
                decision={"query": None, "reason": "failed"},
                error=exc,
            )
        call.usage.add_decision(rewritten.meta)
        repeated = rewritten.query.strip().casefold() in {q.strip().casefold() for q in tried}
        if repeated and not rewritten.entity:
            return NodeOutcome(
                update={"rewrite_stopped": True},
                decision={"query": rewritten.query, "entity": None, "reason": "repeated"},
            )
        return NodeOutcome(
            update={
                "queries": [rewritten.query],
                "round": next_round,
                "graph_entity": rewritten.entity,
            },
            decision={"query": rewritten.query, "entity": rewritten.entity, "repeated": repeated},
        )

    return rewrite_query


def after_rewrite(state: AgentState) -> list[str]:
    """The next round's searches, or straight to the answer when the rewrite stopped."""
    if state.get("rewrite_stopped"):
        return ["generate"]
    return search_branches(state)
