# Fix 1: graph chunks lost at the merge, and the verified evaluation set

**Status:** in progress on branch `fix-graph-merge` (from `main` after Stage 10). Approved by the user on 2026-12-21: the two fixes (relevance-ranked merge, bridge pinning) and the verified FastAPI evaluation set. Stage 11 is skipped for now (the user's decision, 2026-12-21). This is not a stage: it fixes a defect found after Stage 10, so its sub-tasks are numbered F1.1, F1.2, ...

## Goal
Graph search finds the functions that connect a question's pieces of code, but the agent's merge can cut them before the grader or the answer model sees them. The goal is to stop losing those chunks, measured on a new, independently verified evaluation set, without other changes to the agent.

**Done when:**
1. The two traces that showed the defect replay with `solve_dependencies#part1` and `ModelField.validate` kept in the final context (a unit test on the recorded merge inputs).
2. The verified set (20 questions, `evals/fastapi-0124309/verified/`) is part of the evaluation workflow: `eval build`, `eval upload`, `eval agent`, `eval judge` and `eval gate` take `--dataset verified`, and the gate checks a committed run on it.
3. On the verified set, the fixed agent's correctness is not lower than the baseline's (same code with both fixes off), and its pool recall of the source symbols is higher. On the v1 test split, the gated thresholds still hold.
4. The spend stays inside the budget below, every run priced first and recorded in the ledger.

## Root cause (the investigation, 2026-12-21)
Two traces of "How does FastAPI parse and validate an incoming JSON request body against a Pydantic model before passing it to an endpoint?": `af1cbfe7f712dc551b030caf30f60ea0` (run 1) and `a331989bb61f21a5b8d3e40ee2112d0d` (run 2). Replaying every recorded merge with `pool_order` and `merge_pool` reproduced the traces exactly (4 of 4).

1. **Graph chunks are ranked by discovery order.** `graph_search` numbers its chunks in the order the tool calls returned them, across all calls of the round (`retrieve.py`, the `found` loop). `pool_order` interleaves that number with the hybrid search's rerank positions, and `make_merge` keeps the first `AGENT_MAX_CONTEXT_CHUNKS` (20). The hybrid search fills 10 places, so the graph has about 10 places for its 24 to 65 chunks. Helpers found first (`lenient_issubclass`, `_is_coroutine_callable` and others, which the grader then called irrelevant) took them. `solve_dependencies#part1` (13th, then 23rd) and `ModelField.validate` (30th, then 13th) were cut in both rounds of run 1.
2. **The cut is final and comes before grading.** `PoolUpdate(order=keep)` deletes the cut chunks from the pool. The grade then drops irrelevant chunks, so the answers had 13 and 16 chunks under a cap of 20.
3. **Planner variance decides what is found.** The route decision and entity extraction came from the cache in run 2, but the graph planner (Haiku, not cached) chose other tools. Run 2 never reached `solve_dependencies`. It kept `ModelField.validate` only because a narrow call returned 3 chunks, which put it inside the cut.

What works: the hybrid search finds `request_body_to_args` and the request handler (its top 50 holds neither missing chunk, so only the code graph can bring them in). The graph tools find both and choose the right part (`solve_dependencies#part1`, lines 668–805, holds the call at `fastapi/dependencies/utils.py:797`). The grader saw every chunk whole (no budget cut) and was right to call the context insufficient (0.57 to 0.72 against 0.90). The rewrite named `request_body_to_args`, and the planner then found `solve_dependencies` through it. The answer model receives the numbered source of every graph chunk that survives the merge, and it rightly refused to claim the line-797 call that it saw only in a graph outline.

A one-off rerank of run 1's pools (cost $0.0009) showed that relevance ranking alone keeps `ModelField.validate` (13th) but not `solve_dependencies#part1` (21st and 26th): its text does not look like the question. It is relevant because of where it sits: `get_request_handler`'s `app` calls it (`fastapi/routing.py:529`), and it calls `request_body_to_args` (line 797). Hence two fixes.

In the committed runs the defect is rare: the gated v1 test run lost no essential evidence this way; the dev Sonnet run lost two essential groups on `multi_hop-009`, judged incorrect. v1 has no question that follows the request body through `solve_dependencies`, which is why the gate did not see it.

## Decisions
| # | Decision | Why |
|---|---|---|
| D1 | **Relevance-ranked merge.** In `merge`, this round's new chunks are ordered by their rerank score for the round's query, from both routes. Hybrid chunks already carry it; graph-only chunks are scored with the same reranker (rerank-3), on the same text (`embedding_text` with the header), in one request per round, cached in `data/cache/`. Chunks graded `relevant` still come first and `partial` ones after the new ones, as before: only the order inside the "new" group changes. If the reranker fails, the merge falls back to today's order and records the error. | It uses the component that already orders the hybrid list, so both routes are on one scale. About $0.001 and 0.3–0.5 s a round when uncached. |
| D2 | **Bridge pinning.** After ordering, a cut chunk of a code-graph node N is pinned into the kept set when a kept chunk A holds the site of a call (`CALLS` or `REFERENCES`, at least medium confidence, the graph tools' default) from A's node to N, and N calls the node of another kept chunk B. The pinned part is the part of N that holds an N→B call site: a part already in the pool, or else that part from the chunk store. At most `AGENT_BRIDGE_PINS` (2) bridges per merge, earliest in the order first. Each takes the place of the last unpinned chunk, unless that chunk is an endpoint of a pinned bridge. | Deterministic, no model call: it reads the stored code graph. It keeps exactly the connecting code the answer needs to show a chain, and the site rule makes sure the kept text shows the call. The cap of 2 bounds what it can displace. |
| D3 | **Both fixes are configuration** (`AGENT_MERGE_RERANK`, `AGENT_BRIDGE_PINS`, fields of `AgentConfig`), on by default. | `AgentConfig` is in the gate's fingerprint, so the change correctly fails the gate until fresh runs are committed (a code-only change would not). Off reproduces the old merge, which gives the baseline and the ablation. |
| D4 | **Not in scope:** partial chunks ranked above new ones, keeping pruned chunks out, repeated tool calls detected by resolved node, the planner's variance, the answer prompt. | Found in the investigation, but separate decisions. Listed under "Follow-ups". |
| D5 | **The verified set is a second dataset folder with v1's layout,** `evals/fastapi-0124309/verified/`: the provided file byte for byte (`fastapi_code_rag_dataset.json`, the source, as `questions.yaml` is v1's), the built `v1.jsonl` of `EvalItem`s, `v1.manifest.json` (frozen: the items' sha256 and the source file's), `judge/key-points-v1.yaml`, and `results/`. `--dataset verified` selects it in the existing commands. No second runner, judge or gate. | One mechanism: everything after the build reads `EvalItem`s and key points exactly as for v1. |
| D6 | **Conversion, not rewriting.** Each item becomes an `EvalItem`: `question`, `category`, and `reference_answer` (= `expected_answer`) verbatim; each `sources` entry `path::Symbol` becomes one essential gold group naming `module.Symbol` (`fastapi/_compat/v2.py::ModelField.validate` is `fastapi._compat.v2.ModelField.validate`); `split: test` (it is never tuned on); `provenance: external`; `verified_by: dataset`. The `key_points` become the judge's key points verbatim, all `essential` (the set gives no roles; correctness is then the share covered, so a partial answer gets partial credit). The schema gains the set's categories (`end_to_end_flow`, `cross_file_flow`, `error_handling`), the `external` provenance and its ids (`F01`); v1's rules and file are unchanged. | The verified content stays as provided; the original file is kept and its hash recorded. |
| D7 | **Derived fields are documented as derived.** `gold_route` by category (`end_to_end_flow` and `cross_file_flow`: `both`; `lookup` and `error_handling`: `lookup`), so `route_correct` on this set is not a quality measure and is not gated. `entities` are left empty (not labeled). A source's equivalent chunks are its nested definitions (`get_request_handler.<locals>.app` for `get_request_handler`): their lines are the symbol's own, and the reference answers have no line citations to derive equivalents from as v1 does. | Needed by the existing metrics; nothing is invented. |
| D8 | **Scope: library code only.** A new code metric for every run, `citations_library`, the share of an answer's citations into library files (`fastapi/`). On the verified set, `essential_cited` measures citation coverage of the source symbols, `citations_in_gold` the share of citations inside them, and the judge's faithfulness checks each sentence against its cited lines. The judge (judge-v1) stays frozen. | The set says docs and tests are not acceptable evidence; the agent may still read them, so the metric shows how much of its evidence is in scope. |

## Budget and ledger
**$1.00** for this fix (no Sonnet; Haiku answers and the Haiku judge as in D\*). Every run is priced before it starts.

| Run | Estimate | Actual |
|---|---|---|
| Verified set, baseline (D\* before the fix, F1.3), agent and judge | $0.09 | $0.157 ($0.124 + $0.033): the set's questions rewrite more and carry longer contexts than v1's |
| Verified set, fixed, agent and judge | $0.09 | |
| Verified set, rerank only (ablation), agent and judge | $0.09 | |
| v1 test split, fixed (the gate's run), agent and judge | $0.25 | |
| Conversation set, fixed (the gate's run), agent and judge | $0.20 | |
| Reserve | $0.28 | |

## Sub-tasks
| # | Sub-task | Details | Effort |
|---|---|---|---|
| F1.1 ✅ | **Design** | This file: root cause, decisions, budget, sub-tasks. Branch `fix-graph-merge`. | medium |
| F1.2 ✅ | **The verified set** | Copy the file verbatim into `evals/fastapi-0124309/verified/`. `codegraph.evaluation.verified`: read the file (a strict schema of its fields), convert it (D6, D7), build and freeze the items, write the key points. Schema additions in `codegraph.evaluation.dataset`. `--dataset {v1,verified}` on `eval build`, `upload`, `agent`, `judge`, `agent-report`, `agent-compare`; a gated run may name its `dataset`. The `citations_library` metric (D8). Tests: the file round-trips unchanged, every field maps, symbols resolve on a fixture, key points verbatim, v1 unchanged, gate reads the set. | high |
| F1.3 ✅ | **Baseline on the verified set** | Upload it to Langfuse; run the current agent (D\*) on it, judge it, commit the run file. | medium |
| F1.4 | **Relevance-ranked merge** (D1, D3) | `make_merge` gets the reranker; graph-only new chunks scored for the round's query; the order inside the new group by score; Voyage cost counted on the merge node; fallback on error. Settings and `AgentConfig`. Tests: a relevant graph chunk found late is kept; groups `relevant` and `partial` unchanged; off equals the old merge; reranker failure falls back. | high |
| F1.5 | **Bridge pinning** (D2) | Find and pin bridges after ordering, with the code graph and the chunk store; record them in the merge's decision. Tests: A→S→B pinned; the part holding the S→B site chosen, added from the chunk store when the pool lacks it; no pin without both endpoints kept or below medium confidence; the cap respected; endpoints never displaced; the replay of the two traces keeps both chunks. | high |
| F1.6 | **Evaluation** | Price, then run: the verified set fixed and rerank-only, compared with F1.3 (`eval agent-compare`); the v1 test split and the conversation set with the fix, judged; `gate.yaml` names the new runs and the verified run. Ledger filled. | medium |
| F1.7 | **Close** | Results here, `docs/HLevelP.md`, `CLAUDE.md`, `evals/README.md`. Push the branch; the user reviews (no merge). | medium |

## Results
**F1.3, the baseline** (`verified/results/agent/agent-v2-test-dstar-baseline.json`, D\* as on `main`, Haiku answering, judged): correctness 90.4, correct 14 of 20, faithfulness 89.4, pool recall of the source symbols 72.0, symbols cited 67.8, citations into library code 69.7, inside the source symbols 48.3; statuses 4 answered and 16 partial; $0.124 for the 20 questions. Only 4 questions took a graph route (F01, F04, F09, F11); the fix can change only questions whose merge cuts chunks, which in practice means those.

## Follow-ups (not in this fix)
- Chunks graded `partial` lose their place to new, ungraded chunks; chunks pruned as irrelevant come back when found again.
- Repeated graph calls are detected by the text of their arguments, not the node they resolve to.
- The graph planner is not cached, so the tools it picks, and what is found, vary between runs.
- A callee becomes its first part only (`graph/context.py`); bridge pinning covers the case where the next call is in a later part, the tools do not.
