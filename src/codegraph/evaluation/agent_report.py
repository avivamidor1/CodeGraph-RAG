"""Stage 8.1: where an agent run's money, time and context went, and two runs compared.

``agent_report(run, items, chunks)`` reads one run file (``codegraph eval agent``) and says:

- **cost:** by model and by node, per question and per 1,000 questions;
- **time:** by node, its share of the summed node time and its p50 and p95 per visit;
- **context:** what the final answer was given, by the last grade's label and by source kind,
  against what it cited (tokens are the chunk store's estimates, characters / 4);
- **the loop:** essential gold groups in the pool after each round, the rewrites that added a
  group and the rounds that lost one, and the yes probability per round;
- **routing:** the misroutes with their confidence, and what a route fallback at a few
  thresholds would change (recomputed from the recorded confidences, no new calls);
- **graph tools:** calls, repeats, and how long their outlines are.

Run files from 8.1 on carry each round's pool and labels and the answer's context size. Older
ones (Stage 7's) do not: ``backfill_from_traces`` reads them from the run's Langfuse traces
(the ``agent.merge``, ``agent.grade_context`` and ``agent.generate`` spans), in memory only.

``compare_agent_runs(a, b)`` gives ``b - a`` for every per-question metric the two runs share
(paired by question, with Stage 3's bootstrap interval), overall and per category, plus the
statuses, cost per 1,000 questions, latency and the per-node time and cost.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from itertools import pairwise
from typing import Any

from codegraph.evaluation.agent_eval import _get, _json, _mean, _percentile
from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.retrieval_metrics import group_ranks, paired_difference

FALLBACK_THRESHOLDS = (0.5, 0.6, 0.7, 0.8)
UNGRADED = "ungraded"  # in the final pool but not in the last grade (it failed or was cut)

ChunkInfo = Mapping[str, tuple[int, str]]  # chunk id -> (token estimate, source kind)


# --- old run files: filled from their traces --------------------------------------------------


def rounds_from_observations(observations: Sequence[Any]) -> dict[str, Any]:
    """Each round's pool (the ``agent.merge`` span's chunk ids) and labels (the following
    ``agent.grade_context`` span's grades), and the last ``agent.generate``'s context size."""

    def spans(name: str) -> list[Any]:
        found = [o for o in observations if _get(o, "name") == name]
        return sorted(found, key=lambda o: str(_get(o, "startTime", "start_time")))

    def output(o: Any) -> Mapping[str, Any]:
        value = _json(_get(o, "output"))
        return value if isinstance(value, Mapping) else {}

    merges, grades = spans("agent.merge"), spans("agent.grade_context")
    rounds = []
    for merge, grade in zip(merges, grades, strict=False):
        decision = output(grade).get("decision") or {}
        rounds.append(
            {
                "pool": list(output(merge).get("chunk_ids") or []),
                "labels": dict(decision.get("grades") or {}),
            }
        )
    generates = spans("agent.generate")
    tokens = None
    if generates:
        tokens = (output(generates[-1]).get("decision") or {}).get("context_tokens")
    return {"grades": rounds, "context_tokens": tokens}


def needs_backfill(run: Mapping[str, Any]) -> bool:
    return any("labels" not in g for q in run["questions"] for g in q["answer"].get("grades") or ())


def backfill_from_traces(run: dict[str, Any], fetch: Callable[[str], Sequence[Any]]) -> int:
    """Fill each round's ``pool`` and ``labels`` and the answer's ``context_tokens`` from the
    question's trace, where the run file lacks them. ``fetch(trace_id)`` returns the trace's
    observations. Returns the number of questions filled; a trace whose rounds do not match
    the run file's is left alone."""
    filled = 0
    for question in run["questions"]:
        answer = question["answer"]
        grades = answer.get("grades") or []
        if all("labels" in g for g in grades) and "context_tokens" in answer:
            continue
        if not answer.get("trace_id"):
            continue
        found = rounds_from_observations(fetch(answer["trace_id"]))
        if len(found["grades"]) != len(grades):
            continue
        for grade, extra in zip(grades, found["grades"], strict=True):
            grade.setdefault("pool", extra["pool"])
            grade.setdefault("labels", extra["labels"])
        if answer.get("context_tokens") is None and answer["status"] != "refused":
            answer["context_tokens"] = found["context_tokens"]
        filled += 1
    return filled


# --- the report -------------------------------------------------------------------------------


def _share(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def _essential_found(item: EvalItem, ids: Sequence[str]) -> tuple[int, int]:
    """(essential groups found in ``ids``, essential groups)."""
    ranks = [r for r in group_ranks(item, list(ids)) if r.role == "essential"]
    return sum(r.rank is not None for r in ranks), len(ranks)


def _essential_ids(item: EvalItem, ids: Sequence[str]) -> list[str]:
    """The chunks in ``ids`` that match an essential group."""
    wanted = {c for g in item.resolved_gold if g.role == "essential" for c in g.match_ids}
    return [c for c in ids if c in wanted]


def cost_section(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_model: dict[str, dict[str, Any]] = defaultdict(lambda: {"cost_usd": 0.0, "usage": {}})
    by_node: dict[str, float] = defaultdict(float)
    for q in questions:
        for step in q["answer"]["steps"]:
            by_node[step["node"]] += step.get("cost_usd") or 0.0
            for call in step["calls"]:
                entry = by_model[call["model"]]
                entry["cost_usd"] += call.get("cost_usd") or 0.0
                for key, value in (call.get("usage") or {}).items():
                    entry["usage"][key] = entry["usage"].get(key, 0) + value
    costs = [q["answer"]["cost_usd"] for q in questions if q["answer"]["cost_usd"] is not None]
    total = sum(costs)
    return {
        "total_usd": total,
        "mean_usd": _mean(costs),
        "p50_usd": _percentile(costs, 0.5),
        "per_1000_usd": 1000 * _mean(costs) if costs else None,
        "by_model": {
            m: {**v, "share": _share(v["cost_usd"], total)}
            for m, v in sorted(by_model.items(), key=lambda kv: -kv[1]["cost_usd"])
        },
        "by_node": {
            n: {"cost_usd": c, "share": _share(c, total)}
            for n, c in sorted(by_node.items(), key=lambda kv: -kv[1])
        },
    }


def time_section(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    visits: dict[str, list[float]] = defaultdict(list)
    for q in questions:
        for step in q["answer"]["steps"]:
            visits[step["node"]].append(step["elapsed_ms"] / 1000)
    summed = sum(sum(v) for v in visits.values())
    elapsed = [q["answer"]["elapsed_ms"] / 1000 for q in questions]
    return {
        "p50_s": _percentile(elapsed, 0.5),
        "p95_s": _percentile(elapsed, 0.95),
        "summed_node_s": summed,
        "by_node": {
            n: {
                "visits": len(v),
                "total_s": sum(v),
                "share": _share(sum(v), summed),
                "p50_s": _percentile(v, 0.5),
                "p95_s": _percentile(v, 0.95),
            }
            for n, v in sorted(visits.items(), key=lambda kv: -sum(kv[1]))
        },
    }


def context_section(
    questions: Sequence[Mapping[str, Any]], items: Mapping[str, EvalItem], chunks: ChunkInfo
) -> dict[str, Any]:
    by_label: dict[str, Counter[str]] = defaultdict(Counter)
    by_kind: dict[str, Counter[str]] = defaultdict(Counter)
    essential_labels: Counter[str] = Counter()
    rows = []
    for q in questions:
        a = q["answer"]
        if a["status"] == "refused" or not a["chunk_ids"]:
            continue
        grades = a.get("grades") or []
        labels = (grades[-1].get("labels") if grades else None) or {}
        cited = {c["chunk_id"] for c in a["citations"] if c["chunk_id"]}
        tokens = cited_tokens = 0
        for cid in a["chunk_ids"]:
            size, kind = chunks.get(cid, (0, "unknown"))
            label = labels.get(cid, UNGRADED)
            tokens += size
            for table, key in ((by_label, label), (by_kind, kind)):
                table[key]["chunks"] += 1
                table[key]["tokens"] += size
                if cid in cited:
                    table[key]["cited_chunks"] += 1
                    table[key]["cited_tokens"] += size
            if cid in cited:
                cited_tokens += size
        item = items.get(q["id"])
        if item is not None and item.answerable:
            for cid in _essential_ids(item, a["chunk_ids"]):
                essential_labels[labels.get(cid, UNGRADED)] += 1
        rows.append(
            {
                "id": q["id"],
                "status": a["status"],
                "chunks": len(a["chunk_ids"]),
                "context_tokens": a.get("context_tokens"),
                "chunk_tokens": tokens,
                "cited_chunks": len(cited),
                "cited_tokens": cited_tokens,
            }
        )
    total = sum(r["chunk_tokens"] for r in rows)
    cited_total = sum(r["cited_tokens"] for r in rows)
    return {
        "questions": rows,
        "chunk_tokens": total,
        "cited_tokens": cited_total,
        "cited_share": _share(cited_total, total),
        "by_label": {k: dict(v) for k, v in sorted(by_label.items())},
        "by_source_kind": {k: dict(v) for k, v in sorted(by_kind.items())},
        "essential_chunk_labels": dict(essential_labels),
        "labels_known": any(
            "labels" in g for q in questions for g in q["answer"].get("grades") or ()
        ),
    }


def loop_section(
    questions: Sequence[Mapping[str, Any]], items: Mapping[str, EvalItem]
) -> dict[str, Any]:
    rows = []
    gained: Counter[int] = Counter()  # rewrites that added an essential group, by round
    lost: Counter[int] = Counter()
    rewrites_answerable = 0
    for q in questions:
        a = q["answer"]
        grades = a.get("grades") or []
        item = items.get(q["id"])
        recall: list[float | None] = []
        if item is not None and item.answerable:
            for g in grades:
                if "pool" not in g:
                    recall.append(None)
                    continue
                found, total = _essential_found(item, g["pool"])
                recall.append(found / total if total else None)
            rewrites_answerable += a["rewrites"]
            for round_, (before, after) in enumerate(pairwise(recall), start=1):
                if before is None or after is None:
                    continue
                if after > before:
                    gained[round_] += 1
                elif after < before:
                    lost[round_] += 1
        final = q["metrics"].get("pool_recall")
        rows.append(
            {
                "id": q["id"],
                "answerable": q["answerable"],
                "status": a["status"],
                "rewrites": a["rewrites"],
                "p_sufficient": [g.get("p_sufficient") for g in grades],
                "essential_recall_by_round": recall,
                "complete_but_not_answered": bool(
                    q["answerable"] and final == 1.0 and a["status"] != "answered"
                ),
                "answered_without_evidence": bool(
                    q["answerable"] and a["status"] == "answered" and (final or 0) < 1.0
                ),
            }
        )
    return {
        "rewrites": sum(q["answer"]["rewrites"] for q in questions),
        "rewrites_on_answerable": rewrites_answerable,
        "rewrites_adding_essential": dict(sorted(gained.items())),
        "rounds_losing_essential": dict(sorted(lost.items())),
        "pools_known": any("pool" in g for q in questions for g in q["answer"].get("grades") or ()),
        "questions": rows,
    }


def routing_section(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    misroutes = [
        {
            "id": q["id"],
            "route": q["answer"]["route"],
            "gold": q["gold_route"],
            "confidence": q["answer"]["route_confidence"],
        }
        for q in questions
        if q["answer"]["route"] != q["gold_route"]
    ]
    what_if = {}
    for threshold in FALLBACK_THRESHOLDS:
        low = [
            q
            for q in questions
            if q["answer"]["route"] != "both"
            and q["answer"]["route_reason"] == "decided"
            and q["answer"]["route_confidence"] is not None
            and q["answer"]["route_confidence"] < threshold
        ]
        what_if[str(threshold)] = {
            # Searching both is a superset of either route: a misroute sent to both is covered.
            "misroutes_covered": [q["id"] for q in low if q["answer"]["route"] != q["gold_route"]],
            "correct_moved": [q["id"] for q in low if q["answer"]["route"] == q["gold_route"]],
        }
    return {"misroutes": misroutes, "fallback": what_if}


def graph_section(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    calls = [c for q in questions for c in q["answer"]["tool_calls"]]
    ran = [c for c in calls if not c.get("error")]
    outline_tokens = [len(c.get("outline") or "") // 4 for c in ran]
    chunks = [len(c.get("chunk_ids") or ()) for c in ran]
    longest = max(ran, key=lambda c: len(c.get("outline") or ""), default=None)
    return {
        "calls": len(calls),
        "ran": len(ran),
        "repeated": sum(c.get("error") == "repeated" for c in calls),
        "budget": sum(c.get("error") == "budget" for c in calls),
        "outline_tokens_mean": _mean(outline_tokens),
        "outline_tokens_max": max(outline_tokens, default=0),
        "outline_tokens_total": sum(outline_tokens),
        "chunks_per_call_max": max(chunks, default=0),
        "longest": None
        if longest is None
        else {"tool": longest["tool"], "arguments": longest.get("arguments")},
    }


def agent_report(
    run: Mapping[str, Any], items: Mapping[str, EvalItem], chunks: ChunkInfo
) -> dict[str, Any]:
    questions = run["questions"]
    return {
        "run": {
            "split": run["split"],
            "n": len(questions),
            "agent_prompt_version": run.get("agent_prompt_version"),
            "created_at": run.get("created_at"),
            "wall_seconds": run.get("wall_seconds"),
            "cache": run.get("cache"),
        },
        "cost": cost_section(questions),
        "time": time_section(questions),
        "context": context_section(questions, items, chunks),
        "loop": loop_section(questions, items),
        "routing": routing_section(questions),
        "graph": graph_section(questions),
    }


# --- the report as Markdown -------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{100 * value:.1f}%"


def _num(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def format_report(report: Mapping[str, Any]) -> str:
    r, cost, time_, ctx = report["run"], report["cost"], report["time"], report["context"]
    loop, routing, graph = report["loop"], report["routing"], report["graph"]
    out = [
        f"# Agent run report: {r['split']}, {r['n']} questions "
        f"(prompt {r['agent_prompt_version']}, {r['created_at']}, cache {r['cache']})",
        "",
        f"Cost ${cost['total_usd']:.3f} in all, mean ${_num(cost['mean_usd'], 4)}, p50 "
        f"${_num(cost['p50_usd'], 4)}, ${_num(cost['per_1000_usd'])} per 1,000 questions. "
        f"Time p50 {_num(time_['p50_s'], 1)} s, p95 {_num(time_['p95_s'], 1)} s.",
        "",
        "## Cost by model",
        "| Model | Cost | Share | Usage |",
        "|---|---|---|---|",
    ]
    for model, v in cost["by_model"].items():
        usage = ", ".join(f"{k} {n:,}" for k, n in v["usage"].items())
        out.append(f"| {model} | ${v['cost_usd']:.4f} | {_pct(v['share'])} | {usage} |")
    out += [
        "",
        "## Cost and time by node",
        "| Node | Cost share | Time share | Visits | p50 s | p95 s |",
        "|---|---|---|---|---|---|",
    ]
    for node, t in time_["by_node"].items():
        c = cost["by_node"].get(node, {})
        out.append(
            f"| {node} | {_pct(c.get('share'))} | {_pct(t['share'])} | {t['visits']} | "
            f"{_num(t['p50_s'])} | {_num(t['p95_s'])} |"
        )
    out += ["", "## The answer's context"]
    if not ctx["labels_known"]:
        out.append("(No grade labels in this run file: run with traces to fill them.)")
    out.append(
        f"Chunk tokens in the final contexts {ctx['chunk_tokens']:,}, in cited chunks "
        f"{ctx['cited_tokens']:,} ({_pct(ctx['cited_share'])}). Essential gold chunks by their "
        f"last label: {ctx['essential_chunk_labels']}."
    )
    for title, table in (("Last grade label", "by_label"), ("Source kind", "by_source_kind")):
        out += [
            "",
            f"| {title} | Chunks | Cited | Tokens | Token share | Cited tokens |",
            "|---|---|---|---|---|---|",
        ]
        for key, v in ctx[table].items():
            out.append(
                f"| {key} | {v.get('chunks', 0)} | {v.get('cited_chunks', 0)} | "
                f"{v.get('tokens', 0):,} | {_pct(_share(v.get('tokens', 0), ctx['chunk_tokens']))}"
                f" | {v.get('cited_tokens', 0):,} |"
            )
    out += [
        "",
        "| Question | Status | Chunks | Context tokens | Chunk tokens | Cited chunks | "
        "Cited tokens |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in ctx["questions"]:
        out.append(
            f"| {row['id']} | {row['status']} | {row['chunks']} | {row['context_tokens'] or '-'}"
            f" | {row['chunk_tokens']:,} | {row['cited_chunks']} | {row['cited_tokens']:,} |"
        )
    out += [
        "",
        "## The loop",
        f"Rewrites {loop['rewrites']} ({loop['rewrites_on_answerable']} on answerable "
        f"questions); rewrites that added an essential group, by round: "
        f"{loop['rewrites_adding_essential'] or 'none'}; rounds that lost one: "
        f"{loop['rounds_losing_essential'] or 'none'}.",
    ]
    if not loop["pools_known"]:
        out.append("(No per-round pools in this run file: run with traces to fill them.)")
    complete = [q["id"] for q in loop["questions"] if q["complete_but_not_answered"]]
    unsupported = [q["id"] for q in loop["questions"] if q["answered_without_evidence"]]
    out += [
        f"Complete contexts not answered: {', '.join(complete) or 'none'}. Answered without "
        f"every essential group: {', '.join(unsupported) or 'none'}.",
        "",
        "| Question | Status | Rewrites | Yes probability by round | Essential recall by round |",
        "|---|---|---|---|---|",
    ]
    for q in loop["questions"]:
        ps = ", ".join(_num(p) for p in q["p_sufficient"])
        rs = ", ".join(_num(x) for x in q["essential_recall_by_round"]) or "-"
        out.append(f"| {q['id']} | {q['status']} | {q['rewrites']} | {ps} | {rs} |")
    out += ["", "## Routing"]
    for m in routing["misroutes"]:
        out.append(
            f"- {m['id']}: routed {m['route']}, gold {m['gold']}, confidence "
            f"{_num(m['confidence'])}"
        )
    out += [
        "",
        "| Fallback below | Misroutes covered | Correct routes moved to both |",
        "|---|---|---|",
    ]
    for threshold, v in routing["fallback"].items():
        out.append(
            f"| {threshold} | {', '.join(v['misroutes_covered']) or '-'} | "
            f"{', '.join(v['correct_moved']) or '-'} |"
        )
    out += [
        "",
        "## Graph tools",
        f"Calls {graph['calls']} ({graph['ran']} ran, {graph['repeated']} repeats skipped, "
        f"{graph['budget']} over budget); outline tokens mean "
        f"{_num(graph['outline_tokens_mean'], 0)}, max {graph['outline_tokens_max']}, "
        f"total {graph['outline_tokens_total']:,}; at most {graph['chunks_per_call_max']} "
        "chunks from one call.",
    ]
    return "\n".join(out)


# --- two runs compared ------------------------------------------------------------------------

AMOUNTS = {"cost_usd", "elapsed_s"}  # not fractions: shown as dollars per 1,000 and seconds


def _metric_names(a: Sequence[Mapping[str, Any]], b: Sequence[Mapping[str, Any]]) -> list[str]:
    def numeric(records: Sequence[Mapping[str, Any]]) -> set[str]:
        return {
            k
            for r in records
            for k, v in r["metrics"].items()
            if isinstance(v, int | float) and not isinstance(v, bool)
        }

    names = numeric(a) & numeric(b)
    return sorted(names - AMOUNTS) + sorted(names & AMOUNTS)


def _node_stats(questions: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, float | None]]:
    times: dict[str, list[float]] = defaultdict(list)
    costs: dict[str, float] = defaultdict(float)
    for q in questions:
        for step in q["answer"]["steps"]:
            times[step["node"]].append(step["elapsed_ms"] / 1000)
            costs[step["node"]] += step.get("cost_usd") or 0.0
    n = len(questions) or 1
    return {
        node: {
            "p50_s": _percentile(t, 0.5),
            "p95_s": _percentile(t, 0.95),
            "visits_per_q": len(t) / n,
            "cost_per_q": costs[node] / n,
        }
        for node, t in times.items()
    }


def run_totals(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    answers = [q["answer"] for q in questions]
    costs = [a["cost_usd"] for a in answers if a["cost_usd"] is not None]
    times = [a["elapsed_ms"] / 1000 for a in answers]
    tokens = [a.get("context_tokens") for a in answers if a["status"] != "refused"]
    return {
        "statuses": dict(Counter(a["status"] for a in answers)),
        "per_1000_usd": 1000 * _mean(costs) if costs else None,
        "p50_s": _percentile(times, 0.5),
        "p95_s": _percentile(times, 0.95),
        "rewrites_mean": _mean([a["rewrites"] for a in answers]),
        "tool_calls_mean": _mean([len(a["tool_calls"]) for a in answers]),
        "context_tokens_mean": _mean(tokens),
        "nodes": _node_stats(questions),
    }


def compare_agent_runs(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    """``b - a`` per metric, paired by question, overall and per category."""
    if a["split"] != b["split"]:
        raise ValueError("compare runs on the same split")
    qa = {q["id"]: q for q in a["questions"]}
    qb = {q["id"]: q for q in b["questions"]}
    if set(qa) != set(qb):
        raise ValueError("the two runs cover different questions")
    metrics = _metric_names(a["questions"], b["questions"])
    slices = {"all": sorted(qa)}
    for category in sorted({q["category"] for q in qa.values()}):
        slices[category] = sorted(i for i, q in qa.items() if q["category"] == category)
    out: dict[str, Any] = {}
    for name, ids in slices.items():
        rows = {}
        for metric in metrics:
            pa = {i: qa[i]["metrics"].get(metric) for i in ids}
            pb = {i: qb[i]["metrics"].get(metric) for i in ids}
            both = [i for i in ids if pa[i] is not None and pb[i] is not None]
            if not both:
                continue
            d = paired_difference(
                {i: float(pa[i]) for i in both}, {i: float(pb[i]) for i in both}, metric
            )
            rows[metric] = {
                "n": d.n,
                "a": d.mean_a,
                "b": d.mean_b,
                "diff": d.diff,
                "low": d.low,
                "high": d.high,
                "clear": d.clear,
            }
        out[name] = {"n": len(ids), "metrics": rows}
    return {
        "split": a["split"],
        "slices": out,
        "a": run_totals(a["questions"]),
        "b": run_totals(b["questions"]),
    }


def _value(metric: str, value: float) -> str:
    if metric == "cost_usd":
        return f"${1000 * value:.2f}/1k"
    if metric == "elapsed_s":
        return f"{value:.1f}s"
    return f"{100 * value:.1f}"


def format_comparison(comparison: Mapping[str, Any], name_a: str, name_b: str) -> str:
    out = [
        f"{name_b} minus {name_a} on {comparison['split']} (paired bootstrap, 95% interval; "
        "* = interval excludes 0)"
    ]
    for slice_name, s in comparison["slices"].items():
        out.append(f"{slice_name} (n={s['n']}):")
        for metric, d in s["metrics"].items():
            scale = 1000 if metric == "cost_usd" else 1 if metric == "elapsed_s" else 100
            out.append(
                f"  {metric:<18} {_value(metric, d['a']):>10} -> {_value(metric, d['b']):>10}  "
                f"diff {d['diff'] * scale:+7.2f} [{d['low'] * scale:+7.2f}, "
                f"{d['high'] * scale:+7.2f}] (n={d['n']}){' *' if d['clear'] else ''}"
            )
    a, b = comparison["a"], comparison["b"]
    out += [
        "",
        f"statuses: {a['statuses']} -> {b['statuses']}",
        f"cost per 1,000 questions: ${_num(a['per_1000_usd'])} -> ${_num(b['per_1000_usd'])}",
        f"time p50 {_num(a['p50_s'], 1)} -> {_num(b['p50_s'], 1)} s, p95 {_num(a['p95_s'], 1)}"
        f" -> {_num(b['p95_s'], 1)} s",
        f"rewrites per question {_num(a['rewrites_mean'])} -> {_num(b['rewrites_mean'])}; tool "
        f"calls {_num(a['tool_calls_mean'])} -> {_num(b['tool_calls_mean'])}; context tokens "
        f"{_num(a['context_tokens_mean'], 0)} -> {_num(b['context_tokens_mean'], 0)}",
        "",
        "| Node | Visits/q | p50 s | p95 s | Cost/q |",
        "|---|---|---|---|---|",
    ]
    for node in sorted(set(a["nodes"]) | set(b["nodes"])):
        na, nb = a["nodes"].get(node, {}), b["nodes"].get(node, {})

        def pair(key: str, digits: int, na: Mapping = na, nb: Mapping = nb) -> str:
            return f"{_num(na.get(key), digits)} -> {_num(nb.get(key), digits)}"

        out.append(
            f"| {node} | {pair('visits_per_q', 2)} | {pair('p50_s', 2)} | {pair('p95_s', 2)} | "
            f"{pair('cost_per_q', 4)} |"
        )
    return "\n".join(out)


# --- many runs in one table, and the noise between repeats (8.4) ------------------------------

TABLE_METRICS = (
    "correctness",
    "correct",
    "faithfulness",
    "claims_cited",
    "pool_recall",
    "essential_cited",
    "citation_gold_overlap",
    "route_correct",
)


def _metric_mean(questions: Sequence[Mapping[str, Any]], metric: str) -> float | None:
    from codegraph.evaluation.agent_eval import _mean

    return _mean([q["metrics"].get(metric) for q in questions])


def run_row(name: str, run: Mapping[str, Any]) -> dict[str, Any]:
    """One run in a few numbers: the headline metrics, overall and per category."""
    questions = run["questions"]
    totals = run_totals(questions)
    categories = sorted({q["category"] for q in questions})
    return {
        "name": name,
        "system": run.get("system", "agent"),
        "n": len(questions),
        **{m: _metric_mean(questions, m) for m in TABLE_METRICS},
        "statuses": totals["statuses"],
        "rewrites_mean": totals["rewrites_mean"],
        "tool_calls_mean": totals["tool_calls_mean"],
        "context_tokens_mean": totals["context_tokens_mean"],
        "per_1000_usd": totals["per_1000_usd"],
        "p50_s": totals["p50_s"],
        "p95_s": totals["p95_s"],
        "by_category": {
            c: _metric_mean([q for q in questions if q["category"] == c], "correctness")
            for c in categories
        },
    }


def format_table(rows: Sequence[Mapping[str, Any]]) -> str:
    categories = sorted({c for r in rows for c in r["by_category"]})
    header = [
        "Run", "n", "Correctness", "Correct", "Faithfulness", "Claims cited",
        "Essential in context", "Essential cited", "Route", "Rewrites", "Tool calls",
        "Context tokens", "$/1k", "p50 s", "p95 s", *(f"{c} corr." for c in categories),
    ]  # fmt: skip
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for r in rows:
        cells = [
            r["name"], str(r["n"]), _pct(r["correctness"]), _pct(r["correct"]),
            _pct(r["faithfulness"]), _pct(r["claims_cited"]), _pct(r["pool_recall"]),
            _pct(r["essential_cited"]), _pct(r["route_correct"]), _num(r["rewrites_mean"]),
            _num(r["tool_calls_mean"]), _num(r["context_tokens_mean"], 0),
            _num(r["per_1000_usd"]), _num(r["p50_s"], 1), _num(r["p95_s"], 1),
            *(_pct(r["by_category"].get(c)) for c in categories),
        ]  # fmt: skip
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out).replace("%", "")


def repeat_noise(
    runs: Mapping[str, Mapping[str, Any]], metrics: Sequence[str] = TABLE_METRICS
) -> dict[str, Any]:
    """How much repeats of one configuration differ: each metric's run means and their spread,
    and per question how often the correctness label differs between repeats."""
    names = list(runs)
    if len(names) < 2:
        raise ValueError("noise needs two or more runs of the same configuration")
    by_run = {n: {q["id"]: q for q in runs[n]["questions"]} for n in names}
    ids = sorted(set.intersection(*(set(b) for b in by_run.values())))
    out: dict[str, Any] = {"runs": names, "n": len(ids), "metrics": {}}
    for metric in (*metrics, "cost_usd", "elapsed_s"):
        means = [_metric_mean([by_run[n][i] for i in ids], metric) for n in names]
        kept = [m for m in means if m is not None]
        out["metrics"][metric] = {
            "means": means,
            "spread": max(kept) - min(kept) if kept else None,
        }
    flips = []
    for i in ids:
        labels = {
            ((by_run[n][i].get("judge") or {}).get("correctness") or {}).get("label") for n in names
        }
        labels.discard(None)
        flips.append(len(labels) > 1)
    out["label_differs"] = sum(flips) / len(flips) if flips else None
    out["questions_with_label_change"] = [i for i, f in zip(ids, flips, strict=True) if f]
    return out


def format_noise(noise: Mapping[str, Any]) -> str:
    out = [
        f"Repeats: {', '.join(noise['runs'])} ({noise['n']} questions)",
        "| Metric | Run means | Spread |",
        "|---|---|---|",
    ]
    for metric, v in noise["metrics"].items():
        if metric == "cost_usd":
            means = ", ".join(_num(None if m is None else 1000 * m) for m in v["means"])
            spread = _num(None if v["spread"] is None else 1000 * v["spread"])
            out.append(f"| $/1k | {means} | {spread} |")
        elif metric == "elapsed_s":
            out.append(
                f"| mean s | {', '.join(_num(m, 1) for m in v['means'])} | {_num(v['spread'], 1)} |"
            )
        else:
            out.append(
                f"| {metric} | {', '.join(_pct(m) for m in v['means'])} | {_pct(v['spread'])} |"
            )
    out.append(
        f"Correctness label differs between repeats on {_pct(noise['label_differs'])} of "
        f"questions: {', '.join(noise['questions_with_label_change']) or 'none'}"
    )
    return "\n".join(out)
