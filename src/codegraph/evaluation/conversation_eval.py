"""Stage 10.8: follow-up questions measured on the conversation set.

Each dialogue of ``conversations/conversations-v1.yaml`` (frozen, dev only) is played as the
API plays a conversation: every turn goes through the condenser (``codegraph.conversation``)
with the turns before it (the last ``APP_CONVERSATION_WINDOW``), then through the unchanged
agent; each turn's answer and cited names become history for the next. The earlier turns are
answered live, as in production. Only the final turn is scored:

1. **Pass-through:** a ``switch`` or ``standalone`` final turn reaches the agent byte for byte.
2. **Entities:** a ``follow_up``'s rewrite contains one of its ``entities_any``.
3. **End to end:** the final answer is judged (judge-v1, frozen) against the key points of the
   dialogue's ``target``, the dev question that is its standalone form, and compared, paired,
   with the target's judged answer in the baseline run (8.12's D* Haiku dev run, which the
   gate already ties to this code).

The final turns are the run file's ``questions`` (keyed by their target's id), so the judge
(``judge_run``), Langfuse scores and ``ae.summarize`` work on them unchanged; each also keeps
its dialogue id, kind and turns.
"""

import hashlib
import json
import re
import statistics
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict

from codegraph.conversation.condenser import HistoryTurn
from codegraph.evaluation import agent_eval as ae
from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.retrieval_metrics import bootstrap_ci

RUN_FORMAT = "conversation-v1"
CONVERSATIONS_DIR = "conversations"
SET_FILE = "conversations-v1.yaml"
MANIFEST_FILE = "conversations-v1.manifest.json"
BASELINE_RUN = "agent-v2-dev-dstar-haiku"
# Thresholds (Stage 10 file, "Follow-ups: the open points fixed", counts set in 10.8)
PASS_THROUGH_MIN = 10 / 11
ENTITIES_MIN = 20 / 22
MAX_GAP_POINTS = 5.0
# One condenser call over three turns of history (about 700 input and 60 output tokens of
# Haiku 5.5); the recorded calls in tests/fixtures/llm/condense-v1.json used ~200 and ~60.
CONDENSE_USD_ESTIMATE = 0.0001


class Dialogue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    kind: Literal["follow_up", "switch", "standalone"]
    history: tuple[str, ...]
    question: str
    target: str
    expect_standalone: bool
    entities_any: tuple[str, ...] = ()
    notes: str = ""
    target_question: str


class SetError(RuntimeError):
    pass


def set_paths(dataset_root: Path) -> tuple[Path, Path]:
    folder = dataset_root / CONVERSATIONS_DIR
    return folder / SET_FILE, folder / MANIFEST_FILE


def read_set(dataset_root: Path) -> tuple[list[Dialogue], dict[str, Any]]:
    """The frozen set, refused if it no longer matches its manifest's hash."""
    path, manifest_path = set_paths(dataset_root)
    if not manifest_path.exists():
        raise SetError(f"{manifest_path} is missing: the conversation set must be frozen")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    text = path.read_text(encoding="utf-8")
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != manifest["sha256"]:
        raise SetError(f"{path} no longer matches its manifest's hash")
    data = yaml.safe_load(text)
    dialogues = [Dialogue.model_validate(d) for d in data["dialogues"]]
    if len(dialogues) != manifest["dialogues"]:
        raise SetError(
            f"{path}: {len(dialogues)} dialogues, the manifest says {manifest['dialogues']}"
        )
    return dialogues, {"file": SET_FILE, "sha256": manifest["sha256"], "dialogues": len(dialogues)}


_SEPARATORS = re.compile(r"[\s_.\-]+")


def _flat(text: str) -> str:
    return _SEPARATORS.sub("", text.lower())


def entities_kept(text: str, entities: Sequence[str]) -> bool:
    """One of ``entities`` is in ``text``, ignoring case, spaces, underscores, dots and hyphens,
    so "API key" matches APIKeyQuery (10.8: the literal check missed a correct rewrite)."""
    flat = _flat(text)
    return any(_flat(e) in flat for e in entities)


def check_targets(dialogues: Sequence[Dialogue], items: Mapping[str, EvalItem]) -> list[str]:
    problems = []
    for d in dialogues:
        item = items.get(d.target)
        if item is None:
            problems.append(f"{d.id}: no dev question {d.target}")
        elif item.split != "dev":
            problems.append(f"{d.id}: {d.target} is not a dev question")
        elif item.question != d.target_question:
            problems.append(f"{d.id}: target_question differs from {d.target}")
    return problems


# --- the estimate -------------------------------------------------------------------------------


def estimate(
    dialogues: Sequence[Dialogue],
    baseline: Mapping[str, Any],
    *,
    condense_usd: float,
) -> dict[str, Any]:
    """The run's cost before it starts, from the baseline run's measured costs."""
    costs = sorted(q["answer"]["cost_usd"] or 0.0 for q in baseline["questions"])
    mean = statistics.mean(costs)
    p90 = costs[min(len(costs) - 1, round(0.9 * (len(costs) - 1)))]
    judge = baseline.get("judge") or {}
    judge_each = (judge.get("cost_usd") or 0.0) / max(1, len(baseline["questions"]))
    turns = sum(len(d.history) + 1 for d in dialogues)
    condensed = sum(len(d.history) for d in dialogues)  # every turn after the first
    finals = len(dialogues)
    agent_mean, agent_high = turns * mean, turns * p90
    condenser = condensed * condense_usd
    judging = finals * judge_each
    return {
        "dialogues": finals,
        "agent_runs": turns,
        "condenser_calls": condensed,
        "judged_answers": finals,
        "per_agent_run_usd": {"mean": round(mean, 5), "p90": round(p90, 5)},
        "agent_usd": {"expected": round(agent_mean, 3), "high": round(agent_high, 3)},
        "condenser_usd": round(condenser, 4),
        "judge_usd": round(judging, 3),
        "total_usd": {
            "expected": round(agent_mean + condenser + judging, 3),
            "high": round(agent_high + condenser + judging, 3),
        },
    }


# --- the run ------------------------------------------------------------------------------------


def _cited(answer: Any, chunks: Any) -> tuple[str, ...]:
    names = []
    for citation in answer.citations:
        chunk = chunks.get(citation.chunk_id) if citation.chunk_id else None
        if chunk is not None:
            names.append(chunk.qualified_name)
    return tuple(dict.fromkeys(names))


def play(
    dialogue: Dialogue,
    agent: Any,
    condenser: Any,
    chunks: Any,
    *,
    window: int,
    session_id: str,
) -> tuple[list[dict[str, Any]], Any, Any]:
    """Every turn of ``dialogue``, as the API plays it. Returns the turns (each with its
    condensation and a short answer), the final condensation and the final ``AgentAnswer``."""
    history: list[HistoryTurn] = []
    turns: list[dict[str, Any]] = []
    condensation = answer = None
    for question in (*dialogue.history, dialogue.question):
        condensation = condenser.condense(question, history[-window:], session_id=session_id)
        answer = agent.run(
            condensation.question,
            trace_attributes={
                "session_id": session_id,
                "tags": ["eval:conversation"],
                "metadata": {"dialogue": dialogue.id},
            },
        )
        cited = _cited(answer, chunks)
        history.append(
            HistoryTurn(
                question=question,
                interpreted_as=condensation.question,
                answer=answer.answer,
                cited=cited,
            )
        )
        turns.append(
            {
                "question": question,
                "interpreted_as": condensation.question,
                "condensation": condensation.model_dump(mode="json"),
                "status": answer.status,
                "answer": answer.answer,
                "cited": list(cited),
                "trace_id": answer.trace_id,
                "cost_usd": answer.cost_usd,
                "elapsed_ms": answer.elapsed_ms,
            }
        )
    return turns, condensation, answer


def dialogue_record(
    dialogue: Dialogue,
    item: EvalItem,
    turns: list[dict[str, Any]],
    condensation: Any,
    answer: Any,
    *,
    chunk_lines: Mapping[str, Any] | None,
) -> dict[str, Any]:
    record = ae.question_record(item, answer, chunk_lines=chunk_lines)
    interpreted = condensation.question
    metrics = record["metrics"]
    metrics["passed_through"] = float(interpreted == dialogue.question)
    if dialogue.kind == "follow_up" and dialogue.entities_any:
        metrics["entities_kept"] = float(entities_kept(interpreted, dialogue.entities_any))
    else:
        metrics["entities_kept"] = None
    turn_costs = [t["cost_usd"] for t in turns]
    condense_costs = [t["condensation"].get("cost_usd") or 0.0 for t in turns]
    metrics["dialogue_cost_usd"] = sum(c or 0.0 for c in turn_costs) + sum(condense_costs)
    return {
        **record,
        "dialogue": dialogue.id,
        "kind": dialogue.kind,
        "final_question": dialogue.question,
        "interpreted_as": interpreted,
        "turns": turns,
    }


def run_conversation_eval(
    dialogues: Sequence[Dialogue],
    items: Mapping[str, EvalItem],
    agent: Any,
    condenser: Any,
    chunks: Any,
    *,
    window: int,
    dataset: Mapping[str, Any],
    conversation_set: Mapping[str, Any],
    chunk_lines: Mapping[str, Any] | None = None,
    concurrency: int = 4,
    on_dialogue: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    started = datetime.now(UTC)
    clock = time.perf_counter()
    stamp = f"{started:%Y%m%dT%H%M%SZ}"

    def task(dialogue: Dialogue) -> dict[str, Any]:
        turns, condensation, answer = play(
            dialogue,
            agent,
            condenser,
            chunks,
            window=window,
            session_id=f"eval-conv-{stamp}-{dialogue.id}",
        )
        record = dialogue_record(
            dialogue, items[dialogue.target], turns, condensation, answer, chunk_lines=chunk_lines
        )
        if on_dialogue is not None:
            on_dialogue(record)
        return record

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        records = list(pool.map(task, dialogues))
    return {
        "format": RUN_FORMAT,
        "system": "conversation",
        "split": "dev",
        "agent_prompt_version": agent.metadata(agent.options)["agent_prompt_version"],
        "decider_prompt_version": agent.metadata(agent.options)["decider_prompt_version"],
        "config": dict(agent.metadata(agent.options)),
        "condenser": dict(condenser.record),
        "window": window,
        "dataset": dict(dataset),
        "conversation_set": dict(conversation_set),
        "baseline_run": BASELINE_RUN,
        "created_at": started.isoformat(timespec="seconds"),
        "wall_seconds": round(time.perf_counter() - clock, 1),
        "questions": records,
    }


def rescore(run: dict[str, Any], dialogues: Sequence[Dialogue]) -> None:
    """Recompute a saved run's pass-through and entity metrics with this code (no calls)."""
    by_id = {d.id: d for d in dialogues}
    for record in run["questions"]:
        dialogue = by_id[record["dialogue"]]
        metrics = record["metrics"]
        metrics["passed_through"] = float(record["interpreted_as"] == dialogue.question)
        if dialogue.kind == "follow_up" and dialogue.entities_any:
            kept = entities_kept(record["interpreted_as"], dialogue.entities_any)
            metrics["entities_kept"] = float(kept)
        else:
            metrics["entities_kept"] = None


# --- the summary --------------------------------------------------------------------------------


def _correctness(record: Mapping[str, Any]) -> float | None:
    return record.get("metrics", {}).get("correctness")


def summarize(run: Mapping[str, Any], baseline: Mapping[str, Any]) -> dict[str, Any]:
    records = run["questions"]
    base = {q["id"]: _correctness(q) for q in baseline["questions"]}
    by_kind: dict[str, list[Mapping[str, Any]]] = {}
    for r in records:
        by_kind.setdefault(r["kind"], []).append(r)
    as_is = by_kind.get("switch", []) + by_kind.get("standalone", [])
    follow = by_kind.get("follow_up", [])
    passed = [r for r in as_is if r["metrics"]["passed_through"]]
    with_entities = [r for r in follow if r["metrics"]["entities_kept"] is not None]
    kept = [r for r in with_entities if r["metrics"]["entities_kept"]]
    outcomes = Counter()
    for r in records:
        c = r["turns"][-1]["condensation"]
        if not c["called"]:
            outcomes["skipped"] += 1
        elif c.get("error"):
            outcomes["error"] += 1
        else:
            outcomes["as_written" if c["standalone"] else "rewritten"] += 1

    def gaps(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        pairs = [
            (base[r["id"]], _correctness(r))
            for r in rows
            if base.get(r["id"]) is not None and _correctness(r) is not None
        ]
        if not pairs:
            return {"n": 0}
        diffs = [100 * (b - c) for b, c in pairs]  # points below the baseline
        low, high = bootstrap_ci(diffs) if len(diffs) > 1 else (diffs[0], diffs[0])
        return {
            "n": len(pairs),
            "baseline": round(100 * statistics.mean(b for b, _ in pairs), 1),
            "conversation": round(100 * statistics.mean(c for _, c in pairs), 1),
            "gap_points": round(statistics.mean(diffs), 1),
            "gap_interval": [round(low, 1), round(high, 1)],
        }

    judged = [r for r in records if _correctness(r) is not None]
    agent_cost = sum(t["cost_usd"] or 0.0 for r in records for t in r["turns"])
    condense_cost = sum(
        t["condensation"].get("cost_usd") or 0.0 for r in records for t in r["turns"]
    )
    summary = {
        "dialogues": len(records),
        "kinds": {k: len(v) for k, v in by_kind.items()},
        "condensations": dict(outcomes),
        "pass_through": {"passed": len(passed), "of": len(as_is)},
        "entities": {"kept": len(kept), "of": len(with_entities)},
        "follow_ups_rewritten": sum(
            1 for r in follow if r["interpreted_as"] != r["final_question"]
        ),
        "end_to_end": {
            "follow_up": gaps(follow),
            "as_is": gaps(as_is),
        },
        "judged": len(judged),
        "agent_cost_usd": round(agent_cost, 4),
        "condenser_cost_usd": round(condense_cost, 5),
        "statuses": dict(Counter(r["answer"]["status"] for r in records)),
    }
    pt, ent, e2e = summary["pass_through"], summary["entities"], summary["end_to_end"]["follow_up"]
    summary["thresholds"] = {
        "pass_through": pt["of"] > 0 and pt["passed"] / pt["of"] >= PASS_THROUGH_MIN - 1e-9,
        "entities": ent["of"] > 0 and ent["kept"] / ent["of"] >= ENTITIES_MIN - 1e-9,
        "end_to_end": e2e.get("n", 0) > 0 and e2e["gap_points"] <= MAX_GAP_POINTS,
    }
    return summary


def format_summary(run: Mapping[str, Any]) -> str:
    s = run["summary"]
    ok = s["thresholds"]

    def mark(name: str) -> str:
        return "pass" if ok[name] else "FAIL"

    lines = [
        f"conversation run: {s['dialogues']} dialogues {s['kinds']}",
        f"  condenser outcomes (final turns): {s['condensations']}",
        f"  pass-through: {s['pass_through']['passed']}/{s['pass_through']['of']} "
        f"(min {PASS_THROUGH_MIN:.0%}) {mark('pass_through')}",
        f"  entities kept: {s['entities']['kept']}/{s['entities']['of']} "
        f"(min {ENTITIES_MIN:.0%}) {mark('entities')}",
        f"  follow-ups rewritten: {s['follow_ups_rewritten']}/{s['kinds'].get('follow_up', 0)}",
    ]
    for name, label in (("follow_up", "follow-ups"), ("as_is", "switch + standalone")):
        g = s["end_to_end"][name]
        if g.get("n"):
            lines.append(
                f"  correctness, {label}: {g['conversation']} against {g['baseline']} asked alone"
                f" (gap {g['gap_points']:+.1f} points, 95% interval {g['gap_interval']},"
                f" n={g['n']})"
            )
    lines.append(f"  end to end (gap at most {MAX_GAP_POINTS:g} points): {mark('end_to_end')}")
    lines.append(
        f"  cost: agent ${s['agent_cost_usd']:.4f}, condenser ${s['condenser_cost_usd']:.5f}"
        + (
            f", judge ${run['judge'].get('cost_usd', 0):.4f}"
            if isinstance(run.get("judge"), Mapping)
            else ""
        )
    )
    return "\n".join(lines)


def run_path(dataset_root: Path, tag: str = "") -> Path:
    name = "conversation-v1-dev" + (f"-{tag}" if tag else "")
    return dataset_root / "results" / "conversation" / f"{name}.json"
