"""The agent end to end on a split, with its traces read back and checked (Stage 7.8).

Each question is run through ``Agent.run`` as an item of a Langfuse experiment (or locally),
and scored on its path, not on the answer's correctness (Stage 8's judges). Per question:

    route_correct        the route taken is the gold route (``both`` taken after a failed plan
                         or a fallback counts as taken)
    pool_recall          the share of essential gold groups the final context holds (matched as
                         in Stage 3: any of a group's chunks or equivalents)
    essential_cited      the share of essential gold groups the answer cites: some citation's
                         lines fall inside one of the group's chunks
    citations_in_gold    the share of the answer's citations that fall inside a gold chunk
                         (essential or supporting)
    citations_library    the share of the answer's citations into library code (Fix 1: the
                         verified set takes only library code as evidence, not docs or tests)
    outside_context      citations no context chunk holds
    grounded             1, 0, or None (a refusal, or an unchecked answer)
    refused_correct      for unanswerable questions: refused (1) or not (0)
    not_refused          for answerable ones: anything but refused (1) or refused (0)
    graph_recall         for questions with a Stage 5 hand-written plan: the essential recall
                         of the chunks the agent's own graph calls returned, beside the plan's
                         (None when the route did not use the graph)

plus the counts (rewrites, tool calls, revisions), cost and time.

**The trace check.** After the run, every question's trace is read back from Langfuse
(observations by trace id) and checked against the trace contract (``codegraph.agent.node``):
one ``agent.run`` span; one ``agent.<node>`` span per node visit the answer reports, each a
child of ``agent.run``, with ``node`` and ``round`` in its metadata and every contract field
in its output; a span at level ``ERROR`` wherever the answer reports a handled error; one
``tool`` observation per graph call that ran; and one ``generation`` per model request the
nodes paid for (chat models and uncached decisions; Voyage's are counted apart).
"""

import json
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from codegraph.agent.models import AgentAnswer
from codegraph.agent.node import CONTRACT_FIELDS, CONTRACT_METADATA, ROOT_SPAN, SPAN_PREFIX
from codegraph.agent.prompts import AGENT_PROMPT_VERSION
from codegraph.decider.prompts import PROMPT_VERSION as DECIDER_PROMPT_VERSION
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.judge import JUDGE_METRICS
from codegraph.evaluation.retrieval_metrics import group_ranks
from codegraph.ingestion.files import source_kind

RUN_FORMAT = 1
METRICS = (
    "route_correct",
    "pool_recall",
    "essential_cited",
    "citations_in_gold",
    "citations_library",
    "grounded",
    "refused_correct",
    "not_refused",
    "graph_recall",
    "cost_usd",
    "elapsed_s",
    "trace_ok",
)


def results_dir(paths: DatasetPaths) -> Path:
    return paths.root / "results" / "agent"


def run_path(paths: DatasetPaths, split: str, tag: str = "", prefix: str = "agent") -> Path:
    """``agent-v2-dev[-tag].json``; a baseline's prefix is ``pipeline-<config>`` (8.4)."""
    suffix = f"-{tag}" if tag else ""
    return results_dir(paths) / f"{prefix}-{AGENT_PROMPT_VERSION}-{split}{suffix}.json"


# --- scoring ----------------------------------------------------------------------------------


def _inside(citation: Mapping[str, Any], chunk: Any) -> bool:
    return (
        citation["file_path"] == chunk.file_path
        and chunk.start_line <= citation["start_line"]
        and citation["end_line"] <= chunk.end_line
    )


def _group_chunks(group: Any, chunk_lines: Mapping[str, Any]) -> list[Any]:
    """A gold group's chunks with their lines: the resolved ones plus equivalents we know."""
    found = list(group.chunks)
    found += [chunk_lines[c] for c in group.equivalents if c in chunk_lines]
    return found


def score_answer(
    item: EvalItem,
    answer: AgentAnswer,
    *,
    chunk_lines: Mapping[str, Any] | None = None,
    plan_recall: float | None = None,
) -> dict[str, Any]:
    chunk_lines = chunk_lines or {}
    essential = [g for g in item.resolved_gold if g.role == "essential"]
    citations = [c.model_dump() for c in answer.citations]
    metrics: dict[str, Any] = {
        "route_correct": float(answer.route == item.gold_route),
        "grounded": None if answer.grounded is None else float(answer.grounded),
        "refused_correct": None,
        "not_refused": None,
        "pool_recall": None,
        "essential_cited": None,
        "citations_in_gold": None,
        "citations_library": None,
        "graph_recall": None,
        "cost_usd": answer.cost_usd,
        "elapsed_s": round(answer.elapsed_ms / 1000, 2),
    }
    if citations:
        library = [c for c in citations if source_kind(c["file_path"]) == "library"]
        metrics["citations_library"] = len(library) / len(citations)
    if not item.answerable:
        metrics["refused_correct"] = float(answer.status == "refused")
    else:
        metrics["not_refused"] = float(answer.status != "refused")
        ranks = group_ranks(item, list(answer.chunk_ids))
        found = [r for r in ranks if r.role == "essential" and r.rank is not None]
        metrics["pool_recall"] = len(found) / len(essential)
        cited = [
            g
            for g in essential
            if any(_inside(c, ch) for c in citations for ch in _group_chunks(g, chunk_lines))
        ]
        metrics["essential_cited"] = len(cited) / len(essential)
        if citations:
            gold_chunks = [ch for g in item.resolved_gold for ch in _group_chunks(g, chunk_lines)]
            in_gold = [c for c in citations if any(_inside(c, ch) for ch in gold_chunks)]
            metrics["citations_in_gold"] = len(in_gold) / len(citations)
        if plan_recall is not None and answer.route in ("structural", "both"):
            graph_ids: list[str] = []
            for call in answer.tool_calls:
                graph_ids.extend(c for c in call.chunk_ids if c not in graph_ids)
            granks = group_ranks(item, graph_ids)
            gfound = [r for r in granks if r.role == "essential" and r.rank is not None]
            metrics["graph_recall"] = len(gfound) / len(essential)
    return metrics


def question_record(
    item: EvalItem,
    answer: AgentAnswer,
    *,
    chunk_lines: Mapping[str, Any] | None = None,
    plan_recall: float | None = None,
) -> dict[str, Any]:
    return {
        "id": item.id,
        "category": item.category,
        "split": item.split,
        "answerable": item.answerable,
        "gold_route": item.gold_route,
        "plan_recall": plan_recall,
        "metrics": score_answer(item, answer, chunk_lines=chunk_lines, plan_recall=plan_recall),
        "answer": answer.model_dump(mode="json"),
    }


# --- the trace check --------------------------------------------------------------------------


def _get(obs: Any, *names: str) -> Any:
    for name in names:
        value = obs.get(name) if isinstance(obs, Mapping) else getattr(obs, name, None)
        if value is not None:
            return value
    return None


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def expected_generations(answer: Mapping[str, Any]) -> int:
    """Model requests the nodes paid for: chat models and uncached decisions."""
    calls = [c for step in answer["steps"] for c in step["calls"]]
    return sum(1 for c in calls if c["source"] in ("llm", "decider") and not c["cached"])


def check_trace(observations: Sequence[Any], answer: Mapping[str, Any]) -> list[str]:
    """Problems with one question's trace; empty when it meets the contract."""
    problems: list[str] = []
    by_id = {_get(o, "id"): o for o in observations}
    roots = [o for o in observations if _get(o, "name") == ROOT_SPAN]
    if len(roots) != 1:
        return [f"{len(roots)} {ROOT_SPAN} spans"]
    root_id = _get(roots[0], "id")
    nodes = sorted(
        (
            o
            for o in observations
            if str(_get(o, "name") or "").startswith(SPAN_PREFIX) and o is not roots[0]
        ),
        key=lambda o: str(_get(o, "startTime", "start_time")),
    )
    names = [str(_get(o, "name")).removeprefix(SPAN_PREFIX) for o in nodes]
    if sorted(names) != sorted(answer["nodes"]):
        problems.append(f"node spans {names} != path {list(answer['nodes'])}")
    errors = {e["node"] for e in answer["errors"]}
    for span in nodes:
        name = _get(span, "name")
        if _get(span, "parentObservationId", "parent_observation_id") != root_id:
            problems.append(f"{name}: not a child of {ROOT_SPAN}")
        metadata = _json(_get(span, "metadata")) or {}
        missing = [k for k in CONTRACT_METADATA if k not in metadata]
        if missing:
            problems.append(f"{name}: metadata lacks {missing}")
        output = _json(_get(span, "output"))
        if not isinstance(output, Mapping):
            problems.append(f"{name}: no output")
            continue
        missing = [k for k in CONTRACT_FIELDS if k not in output]
        if missing:
            problems.append(f"{name}: output lacks {missing}")
        node = str(name).removeprefix(SPAN_PREFIX)
        level = str(_get(span, "level"))
        if node in errors and output.get("error") is not None and not level.endswith("ERROR"):
            problems.append(f"{name}: error recorded but level {level}")
    for node in errors - set(names):
        problems.append(f"error in {node} but no span")
    types = [str(_get(o, "type")).upper().removeprefix("OBSERVATIONTYPE.") for o in observations]
    tools = sum(t == "TOOL" for t in types)
    # Graph calls are traced where they run: a replay (8.5) carries recorded ones, not run.
    ran = sum(1 for c in answer["tool_calls"] if not c["error"])
    if "graph_search" not in answer["nodes"]:
        ran = 0
    if tools != ran:
        problems.append(f"{tools} tool observations for {ran} graph calls")
    generations = [
        o
        for o, t in zip(observations, types, strict=True)
        if t == "GENERATION" and not str(_get(o, "model") or "").startswith(("voyage", "rerank"))
    ]
    expected = expected_generations(answer)
    if len(generations) != expected:
        problems.append(f"{len(generations)} model generations for {expected} paid requests")
    del by_id
    return problems


def fetch_observations(langfuse: Any, trace_id: str) -> list[Any]:
    observations: list[Any] = []
    cursor = None
    while True:
        page = langfuse.api.observations.get_many(
            trace_id=trace_id,
            fields="core,basic,io,metadata,model",
            limit=1000,
            cursor=cursor,
        )
        observations.extend(page.data)
        cursor = getattr(page.meta, "cursor", None)
        if not cursor:
            return observations


def check_traces(
    langfuse: Any,
    records: Sequence[dict[str, Any]],
    *,
    attempts: int = 6,
    wait_s: float = 5.0,
) -> dict[str, list[str]]:
    """Read each question's trace back and check it, waiting for ingestion to settle."""
    langfuse.flush()
    problems: dict[str, list[str]] = {}
    for record in records:
        answer = record["answer"]
        found: list[str] = ["trace not read"]
        for attempt in range(attempts):
            found = check_trace(fetch_observations(langfuse, answer["trace_id"]), answer)
            if not found:
                break
            if attempt + 1 < attempts:
                time.sleep(wait_s)
        problems[record["id"]] = found
        record["trace_problems"] = found
        record["metrics"]["trace_ok"] = float(not found)
    return problems


# --- the run ----------------------------------------------------------------------------------


def run_agent_eval(
    agent: Any,
    items: Sequence[EvalItem],
    backend: Any,
    *,
    split: str,
    dataset: Mapping[str, Any],
    chunk_lines: Mapping[str, Any] | None = None,
    plan_recalls: Mapping[str, float] | None = None,
    on_question: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    selected = [i for i in items if split == "all" or i.split == split]
    if not selected:
        raise ValueError(f"no questions in split {split!r}")
    plan_recalls = plan_recalls or {}

    def task(item: EvalItem) -> dict[str, Any]:
        answer = agent.run(item.question)
        record = question_record(
            item, answer, chunk_lines=chunk_lines, plan_recall=plan_recalls.get(item.id)
        )
        if on_question is not None:
            on_question(record)
        return record

    started = datetime.now(UTC)
    clock = time.perf_counter()
    system = getattr(agent, "system", "agent")
    run_name = f"{system} {AGENT_PROMPT_VERSION} {split} {started:%Y-%m-%dT%H:%M:%SZ}"
    records, info = backend.run(
        selected,
        task,
        run_name=run_name,
        description=f"{system} end to end ({split})",
        metadata={
            "split": split,
            "agent_prompt_version": AGENT_PROMPT_VERSION,
            "decider_prompt_version": DECIDER_PROMPT_VERSION,
            "dataset": str(dataset["name"]),
        },
    )
    return {
        "format": RUN_FORMAT,
        "system": system,
        "split": split,
        "agent_prompt_version": AGENT_PROMPT_VERSION,
        "decider_prompt_version": DECIDER_PROMPT_VERSION,
        "config": dict(agent.metadata(agent.options)),
        "dataset": dict(dataset),
        "created_at": started.isoformat(timespec="seconds"),
        "wall_seconds": round(time.perf_counter() - clock, 1),
        "langfuse": info,
        "questions": records,
    }


def write_run(path: Path, run: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def read_run(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# --- the summary ------------------------------------------------------------------------------


def _mean(values: Sequence[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return sum(kept) / len(kept) if kept else None


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def summarize(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    def metric(name: str, subset: Sequence[Mapping[str, Any]] = records) -> float | None:
        return _mean([r["metrics"].get(name) for r in subset])

    # The judges' metrics (8.2), once a run has been judged.
    judged = [m for m in JUDGE_METRICS if any(m in r["metrics"] for r in records)]

    answers = [r["answer"] for r in records]
    statuses = {
        s: sum(a["status"] == s for a in answers) for s in ("answered", "partial", "refused")
    }
    times = [a["elapsed_ms"] / 1000 for a in answers]
    costs = [a["cost_usd"] for a in answers if a["cost_usd"] is not None]
    by_category = {}
    for category in sorted({r["category"] for r in records}):
        subset = [r for r in records if r["category"] == category]
        by_category[category] = {
            "n": len(subset),
            **{m: metric(m, subset) for m in METRICS if m not in ("cost_usd", "elapsed_s")},
            **{m: metric(m, subset) for m in judged},
            "cost_usd": metric("cost_usd", subset),
            "rewrites": _mean([r["answer"]["rewrites"] for r in subset]),
        }
    graph = [r for r in records if r["plan_recall"] is not None]
    return {
        "n": len(records),
        "statuses": statuses,
        **{m: metric(m) for m in METRICS},
        **{m: metric(m) for m in judged},
        "rewrites_mean": _mean([a["rewrites"] for a in answers]),
        "rewrites_hist": {k: sum(a["rewrites"] == k for a in answers) for k in range(3)},
        "revised": sum(a["revised"] for a in answers),
        "tool_calls_mean": _mean([len(a["tool_calls"]) for a in answers]),
        "tool_calls_repeated": sum(
            c["error"] == "repeated" for a in answers for c in a["tool_calls"]
        ),
        "outside_context": sum(1 for a in answers for c in a["citations"] if c["chunk_id"] is None),
        "citations": sum(len(a["citations"]) for a in answers),
        "handled_errors": sum(len(a["errors"]) for a in answers),
        "elapsed_s_p50": _percentile(times, 0.5),
        "elapsed_s_p95": _percentile(times, 0.95),
        "cost_usd_total": sum(costs) if len(costs) == len(answers) else None,
        "cost_usd_p50": statistics.median(costs) if costs else None,
        "graph_vs_plans": {
            "n": len(graph),
            "agent": _mean([r["metrics"]["graph_recall"] for r in graph]),
            "plans": _mean([r["plan_recall"] for r in graph]),
            "route_used_graph": sum(r["metrics"]["graph_recall"] is not None for r in graph),
        },
        "by_category": by_category,
    }


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{100 * value:.1f}"


def format_run(run: Mapping[str, Any]) -> str:
    s = run["summary"]
    lines = [
        f"{run.get('system', 'agent')} {run['agent_prompt_version']} on {run['split']} "
        f"({s['n']} questions)",
        f"statuses: {s['statuses']}    revised: {s['revised']}    handled errors: "
        f"{s['handled_errors']}",
        f"route accuracy {_pct(s['route_correct'])}   pool essential recall "
        f"{_pct(s['pool_recall'])}   essential groups cited {_pct(s['essential_cited'])}",
        f"citations: {s['citations']}, in gold {_pct(s['citations_in_gold'])}, into library "
        f"code {_pct(s.get('citations_library'))}, outside the context "
        f"{s['outside_context']}    grounded {_pct(s['grounded'])}",
        f"unanswerable refused {_pct(s['refused_correct'])}   answerable not refused "
        f"{_pct(s['not_refused'])}",
        f"rewrites mean {s['rewrites_mean']:.2f} {s['rewrites_hist']}   tool calls mean "
        f"{s['tool_calls_mean']:.2f} (repeats skipped {s['tool_calls_repeated']})",
        f"graph recall vs hand plans ({s['graph_vs_plans']['n']} questions, route used the "
        f"graph on {s['graph_vs_plans']['route_used_graph']}): agent "
        f"{_pct(s['graph_vs_plans']['agent'])}, plans {_pct(s['graph_vs_plans']['plans'])}",
        f"time p50 {s['elapsed_s_p50']:.1f} s, p95 {s['elapsed_s_p95']:.1f} s    cost p50 "
        f"${s['cost_usd_p50']:.4f}, total "
        + ("unknown" if s["cost_usd_total"] is None else f"${s['cost_usd_total']:.3f}"),
        f"traces meeting the contract: {_pct(s['trace_ok'])}",
    ]
    if "correctness" in s:
        lines.append(
            f"judged: correctness {_pct(s['correctness'])}, correct {_pct(s['correct'])}   "
            f"faithfulness {_pct(s['faithfulness'])}, faithful {_pct(s['faithful'])}   "
            f"citations supported {_pct(s['citation_support'])}, claims cited "
            f"{_pct(s.get('claims_cited'))}, on gold lines {_pct(s['citation_gold_overlap'])}"
        )
    lines += [
        "",
        "| Category | n | Route | Pool recall | Cited | Grounded | Rewrites | Cost |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for category, c in s["by_category"].items():
        cost = "-" if c["cost_usd"] is None else f"${c['cost_usd']:.4f}"
        lines.append(
            f"| {category} | {c['n']} | {_pct(c['route_correct'])} | {_pct(c['pool_recall'])} "
            f"| {_pct(c['essential_cited'])} | {_pct(c['grounded'])} | {c['rewrites']:.2f} "
            f"| {cost} |"
        )
    lines += [
        "",
        "| Question | Route (gold) | Status | Grounded | Pool | Cited | Rewrites | "
        "Calls | Cost | s |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in run["questions"]:
        a, m = r["answer"], r["metrics"]
        grounded = {True: "yes", False: "NO", None: "-"}[a["grounded"]]
        cost = "-" if a["cost_usd"] is None else f"${a['cost_usd']:.3f}"
        lines.append(
            f"| {r['id']} | {a['route']} ({r['gold_route']}) | {a['status']} | {grounded} | "
            f"{_pct(m['pool_recall'])} | {_pct(m['essential_cited'])} | {a['rewrites']} | "
            f"{len(a['tool_calls'])} | {cost} | {a['elapsed_ms'] / 1000:.0f} |"
        )
    if "correctness" in s:
        lines += [
            "",
            "| Category | n | Correctness | Correct | Faithfulness | Faithful | Citations "
            "supported | Claims cited | On gold lines |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for category, c in s["by_category"].items():
            lines.append(
                f"| {category} | {c['n']} | {_pct(c.get('correctness'))} | "
                f"{_pct(c.get('correct'))} | {_pct(c.get('faithfulness'))} | "
                f"{_pct(c.get('faithful'))} | {_pct(c.get('citation_support'))} | "
                f"{_pct(c.get('claims_cited'))} | {_pct(c.get('citation_gold_overlap'))} |"
            )
    return "\n".join(lines)
