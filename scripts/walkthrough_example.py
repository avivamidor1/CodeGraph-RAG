"""Put one recorded question into docs/project-walkthrough.html, chapter 5 (Stage 13.3).

The release run's file holds the answer, the tool calls and the grades; what each step decided
is only in the run's trace, in the local Langfuse. This reads both, keeps what the chapter
shows, and writes it between the page's ``<script id="example">`` tags, so nothing there is
typed by hand. Read only: no model is called and the trace is not changed.

Run it with ``uv run python scripts/walkthrough_example.py`` (the local Langfuse must be up).
"""

import json
import re
from pathlib import Path
from typing import Any

from codegraph.evaluation.agent_eval import _get, fetch_observations
from codegraph.tracing import get_langfuse

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evals" / "fastapi-0124309"
RUN = DATA / "release" / "results" / "release-v1-dstar-fix1.json"
PAGE = ROOT / "docs" / "project-walkthrough.html"
QUESTION, SOURCE = "multi_hop-014", "v1"
SLOT = re.compile(r'(<script type="application/json" id="example">)(.*?)(</script>)', re.S)


def parsed(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) and value[:1] in "{[" else value


def spans(trace_id: str) -> list[tuple[str, int, dict, dict, list[dict]]]:
    """Each node visit in order: name, round, input, decision, and its reranked list."""
    found = fetch_observations(get_langfuse(), trace_id)
    found.sort(key=lambda o: str(_get(o, "startTime", "start_time")))
    parent = {_get(o, "id"): _get(o, "parentObservationId", "parent_observation_id") for o in found}

    def inside(o: Any, node_id: str) -> bool:
        at = _get(o, "id")
        while at is not None:
            if at == node_id:
                return True
            at = parent.get(at)
        return False

    visits = []
    for o in found:
        name = str(_get(o, "name"))
        if not name.startswith("agent.") or name == "agent.run":
            continue
        ranked = next(
            (
                parsed(_get(r, "output"))["top"]
                for r in found
                if _get(r, "name") == "rerank" and inside(r, _get(o, "id"))
            ),
            [],
        )
        meta, out = parsed(_get(o, "metadata")) or {}, parsed(_get(o, "output"))
        visits.append(
            (
                name.removeprefix("agent."),
                int(meta.get("round", 0)),
                parsed(_get(o, "input")) or {},
                {**out["decision"], "chunk_ids": out.get("chunk_ids") or []},
                ranked,
            )
        )
    return visits


def example() -> dict:
    run = json.loads(RUN.read_text(encoding="utf-8"))
    question = next(q for q in run["questions"] if (q["id"], q["source"]) == (QUESTION, SOURCE))
    answer = question["answer"]
    items = (DATA / "v1.jsonl").read_text(encoding="utf-8").splitlines()
    gold = next(i for i in map(json.loads, items) if i["id"] == QUESTION)
    outlines = {
        (t["round"], t["tool"], json.dumps(t["arguments"])): t for t in answer["tool_calls"]
    }
    steps = {(s["node"], s["round"], i): s for i, s in enumerate(answer["steps"])}
    visits = []
    for node, round_, given, decision, ranked in spans(answer["trace_id"]):
        key = next(k for k in steps if k[:2] == (node, round_))
        step = steps.pop(key)
        cached = [c for c in step["calls"] if c.get("cached")]
        visit: dict[str, Any] = {
            "node": node,
            "round": round_,
            "ms": round(step["elapsed_ms"]),
            "usd": step["cost_usd"],
            "cached": bool(cached) and len(cached) == len(step["calls"]),
        }
        if node == "route":
            visit |= {k: decision[k] for k in ("route", "probabilities", "entities")}
        elif node == "hybrid_search":
            order = decision["chunk_ids"]
            ranks = {r["chunk_id"]: r for r in ranked}
            visit |= {
                "query": decision["query"],
                "found": [[c, ranks[c]["score"], ranks[c]["fused_rank"]] for c in order],
            }
        elif node == "graph_search":
            calls = []
            for call in decision["calls"]:
                shown = outlines[(call["round"], call["tool"], json.dumps(call["arguments"]))]
                calls.append(
                    {
                        "tool": call["tool"],
                        "arguments": call["arguments"],
                        "chunks": len(call["chunk_ids"]),
                        "outline": shown["outline"].splitlines()[:8],
                    }
                )
            visit |= {"calls": calls, "found": decision["chunk_ids"]}
        elif node == "merge":
            visit |= {
                "kept": decision["chunk_ids"],
                "cut": decision["cut"],
                "both": decision["found_by_both"],
                "bridges": decision["bridges"],
            }
        elif node == "grade_context":
            visit |= {"grades": decision["grades"], "p": decision["p_sufficient"]}
        elif node == "rewrite_query":
            visit |= {"query": decision["query"], "entity": decision["entity"]}
        elif node == "generate":
            visit |= {"status": decision["status"], "tokens": decision["context_tokens"]}
        elif node == "grounding_check":
            visit |= {
                "answer": given["answer"],
                "outside": decision["outside_context"],
                "sentences": [[s["text"], s["p_supported"]] for s in decision["sentences"]],
            }
        visits.append(visit)
    return {
        "id": QUESTION,
        "trace": answer["trace_id"],
        "question": answer["question"],
        "status": answer["status"],
        "ms": round(answer["elapsed_ms"]),
        "usd": answer["cost_usd"],
        "gold": [g["any_of"][0] for g in gold["gold"] if g["role"] == "essential"],
        "correctness": question["judge"]["correctness"]["score"],
        "visits": visits,
    }


def main() -> None:
    data = json.dumps(example(), ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    page = PAGE.read_text(encoding="utf-8")
    new, count = SLOT.subn(lambda m: f"{m[1]}\n{data}\n{m[3]}", page)
    if count != 1:
        raise SystemExit(f'expected one <script id="example"> in {PAGE.name}, found {count}')
    PAGE.write_text(new, encoding="utf-8")
    print(f"{QUESTION}: {len(data):,} characters written to {PAGE.name}")


if __name__ == "__main__":
    main()
