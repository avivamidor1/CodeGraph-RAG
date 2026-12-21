# Fix 1: graph chunks lost at the merge, and the verified evaluation set

**Status:** done (2026-12-21) on branch `fix-graph-merge` (from `main` after Stage 10), not merged: the user reviews it. F1.8 (the user's follow-up) made bridge pinning strict (D9); the gate needs fresh runs for it (see F1.8), not yet run. Done-when 1, 2 and 4 are met; 3 is met on pool recall and the v1 gate but **not on verified-set correctness as written** (85.8 against 90.4; the drop sits on questions whose context did not change, see Results). Approved by the user on 2026-12-21: the two fixes (relevance-ranked merge, bridge pinning) and the verified FastAPI evaluation set. Stage 11 is skipped for now (the user's decision, 2026-12-21). This is not a stage: it fixes a defect found after Stage 10, so its sub-tasks are numbered F1.1, F1.2, ...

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
| D9 | **Strict bridge ends** (F1.8, 2026-12-21). A bridge is pinned only when both chunks it connects are *strong*: graded `relevant` by the last grade, or within the first `AGENT_HYBRID_TOP_K` (10) of the merge's order (`strong_chunks`). Recorded as `AgentConfig.bridge_endpoint_depth`, set from `AGENT_HYBRID_TOP_K`. The looser rule of F1.5 (any kept chunk may be an end) is no longer the agent's. | The depth is not a new threshold: it is the number of results the hybrid search itself returns as its answer set, the depth Stage 3 measured recall at. The grader's `relevant` label is the other existing signal of strength. Evidence in F1.8. |
| D8 | **Scope: library code only.** A new code metric for every run, `citations_library`, the share of an answer's citations into library files (`fastapi/`). On the verified set, `essential_cited` measures citation coverage of the source symbols, `citations_in_gold` the share of citations inside them, and the judge's faithfulness checks each sentence against its cited lines. The judge (judge-v1) stays frozen. | The set says docs and tests are not acceptable evidence; the agent may still read them, so the metric shows how much of its evidence is in scope. |

## Budget and ledger
**$1.00** for this fix (no Sonnet; Haiku answers and the Haiku judge as in D\*). Every run is priced before it starts.

| Run | Estimate | Actual |
|---|---|---|
| Verified set, baseline (D\* before the fix, F1.3), agent and judge | $0.09 | $0.157 ($0.124 + $0.033): the set's questions rewrite more and carry longer contexts than v1's |
| Replay fixture: rerank-3 scores for the two traces' chunks (F1.5) | – | $0.0004 |
| Verified set, fixed, agent and judge | $0.09 (re-estimated $0.17 after F1.3) | $0.107 ($0.075 + $0.032; more cache hits than the baseline) |
| Verified set, rerank only (ablation), agent and judge | $0.09 (cut to the 4 graph-route questions, $0.04) | $0.032 ($0.025 + $0.007) |
| v1 test split, fixed (the gate's run), agent and judge | $0.25 | $0.206 ($0.148 + $0.058) |
| Conversation set, fixed (the gate's run), agent, condenser and judge | $0.20 (dry run: $0.216, at most $0.336) | $0.236 ($0.196 + $0.004 + $0.036) |
| F1.8: dev replay (rerank, priced first at $0.004) and three Jev grades | – | $0.006 ($0.0041 + $0.0019) |
| **Total** | **$1.00** | **$0.744** |

The investigation before this fix spent $0.0009 (one rerank of run 1's pools), outside this budget.

## Sub-tasks
| # | Sub-task | Details | Effort |
|---|---|---|---|
| F1.1 ✅ | **Design** | This file: root cause, decisions, budget, sub-tasks. Branch `fix-graph-merge`. | medium |
| F1.2 ✅ | **The verified set** | Copy the file verbatim into `evals/fastapi-0124309/verified/`. `codegraph.evaluation.verified`: read the file (a strict schema of its fields), convert it (D6, D7), build and freeze the items, write the key points. Schema additions in `codegraph.evaluation.dataset`. `--dataset {v1,verified}` on `eval build`, `upload`, `agent`, `judge`, `agent-report`, `agent-compare`; a gated run may name its `dataset`. The `citations_library` metric (D8). Tests: the file round-trips unchanged, every field maps, symbols resolve on a fixture, key points verbatim, v1 unchanged, gate reads the set. | high |
| F1.3 ✅ | **Baseline on the verified set** | Upload it to Langfuse; run the current agent (D\*) on it, judge it, commit the run file. | medium |
| F1.4 ✅ | **Relevance-ranked merge** (D1, D3) | `make_merge` gets the reranker; graph-only new chunks scored for the round's query; the order inside the new group by score; Voyage cost counted on the merge node; fallback on error. Settings and `AgentConfig`. Tests: a relevant graph chunk found late is kept; groups `relevant` and `partial` unchanged; off equals the old merge; reranker failure falls back. | high |
| F1.5 ✅ | **Bridge pinning** (D2) | Find and pin bridges after ordering, with the code graph and the chunk store; record them in the merge's decision. Tests: A→S→B pinned; the part holding the S→B site chosen, added from the chunk store when the pool lacks it; no pin without both endpoints kept or below medium confidence; the cap respected; endpoints never displaced; the replay of the two traces keeps both chunks. | high |
| F1.6 ✅ | **Evaluation** | Price, then run: the verified set fixed and rerank-only, compared with F1.3 (`eval agent-compare`); the v1 test split and the conversation set with the fix, judged; `gate.yaml` names the new runs and the verified run. Ledger filled. | medium |
| F1.8 ✅ | **Bridge pinning re-evaluated** (the user, 2026-12-21; D9) | On the v1 dev split, not the verified set: replay every recorded merge of the graph-route questions in the committed dev runs with rerank only, rerank with the F1.5 pins, and rerank with strict pins; compare the essential evidence kept and whether pins are gold; grade the kept sets that hold a pin. Budget: what is left of the $1.00. Decide between strict pins and no pins. | high |
| F1.7 ✅ | **Close** | Results here, `docs/HLevelP.md`, `CLAUDE.md`, `evals/README.md`. The branch is left for the user's review (no push or merge without the user). | medium |

## Results
**F1.3, the baseline** (`verified/results/agent/agent-v2-test-verified-baseline.json`, D\* as on `main`, Haiku answering, judged): correctness 90.4, correct 14 of 20, faithfulness 89.4, pool recall of the source symbols 72.0, symbols cited 67.8, citations into library code 69.7, inside the source symbols 48.3; statuses 4 answered and 16 partial; $0.124 for the 20 questions. Only 4 questions took a graph route (F01, F04, F09, F11); the fix can change only questions whose merge cuts chunks, which in practice means those.

**F1.4 and F1.5** (one commit: both change the same merge function, `make_merge` in `codegraph.agent.retrieve`). `pool_order` takes the round's scores; `new_chunk_scores` reranks the graph-only new chunks for the round's query (the merge records `reranked` and pays the Voyage cost); `find_bridges` and `pin_bridges` add up to `AGENT_BRIDGE_PINS` bridges (recorded as `bridges`, each with its two call lines). Settings `AGENT_MERGE_RERANK` (true) and `AGENT_BRIDGE_PINS` (2), fields of `AgentConfig`. Tests in `tests/test_agent_merge.py`, including a replay of every merge in the two traces (`tests/fixtures/agent/merge-body-validation.json`: the recorded lists and grades, rerank-3 scores from the cache, the code graph's edges among the chunks). With both fixes off the replay gives each recorded merge exactly. With them on, run 1 keeps `solve_dependencies#part1` (the bridge from `app`'s call at `routing.py:529` to `request_body_to_args` at `utils.py:797`) and `ModelField.validate` (by score) in both rounds, and run 2 keeps `ModelField.validate` in its first round. Run 2 never found `solve_dependencies`, and no merge can keep a chunk that no search found. As intended (D3), the committed gate now fails until the fresh runs of F1.6. Building the fixture cost $0.0004 (rerank).

**F1.6, the evaluation.** Run files: `verified/results/agent/agent-v2-test-verified-fix1.json` and `-rerank-only.json` (the 4 graph-route questions with `AGENT_BRIDGE_PINS=0`), `results/agent/agent-v2-test-dstar-fix1.json` (v1 test), `results/conversation/conversation-v1-dev-fix1.json`. `gate.yaml` names the three fixed runs (v1 test and conversation with their 8.12 and 10.8 thresholds; the verified run with thresholds at its values minus a noise margin) and the gate passes. Run files are renamed `agent-v2-test-verified-*` so that a name is gated once (the gate now refuses a repeated name).

*v1 test split (50 questions), fixed against 8.12's D\* (`eval agent-compare`, paired bootstrap):*

| | D\* (8.12) | D\* + Fix 1 | Difference [95% interval] |
|---|---|---|---|
| Correctness | 91.6 | 91.5 | −0.1 [−4.5, +4.1] |
| Correct | 76.0 | 76.0 | 0 |
| Essential evidence in context (pool recall) | 86.5 | 89.4 | **+2.9 [0.0, +6.3]** |
| Essential groups cited | 86.5 | 89.4 | **+2.9 [0.0, +6.3]** |
| Faithfulness (mean) | 87.4 | 84.9 | −2.5 [−5.6, +0.4] |
| Multi-hop pool recall (n = 12) | 63.2 | 77.1 | **+13.9 [+4.9, +24.3]** |
| Multi-hop correctness | 78.6 | 83.1 | +4.4 [−8.3, +17.2] |
| Structural correctness (n = 11) | 88.2 | 84.5 | −3.6 [−10.9, 0.0] |
| Cost per 1,000 questions | $3.31 | $2.96 | lower because more decisions came from the cache, not because of the fix |

Five multi-hop questions gained an essential group (001, 002, 005, 012, 015; correctness +33, 0, 0, +20, +50 points). One question lost one: structural-006 lost `get_dependant` (correctness 100 to 60). Its trace shows the planner made a broader second call (16 chunks against 11), so this round's new chunks filled the cap and `get_dependant`, graded `partial` in round 0, was cut by the existing rule that ranks new chunks before partial ones (follow-up 1). No bridge was pinned there, and the scores only reorder the new group, so the old merge would have cut it on the same inputs. The other changes in correctness are on lookup-route questions whose contexts were the same in both runs.

*Verified set (20 questions):*

| | Baseline (F1.3) | Fix 1 | Rerank only (4 graph-route questions) |
|---|---|---|---|
| Correctness | 90.4 | 85.8 | – |
| Correct | 14 of 20 | 12 of 20 | – |
| Source symbols in context | 72.0 | 73.2 | – |
| Source symbols cited | 67.8 | 73.2 | – |
| Grounded | 90.0 | 100.0 | – |
| Faithfulness | 89.4 | 88.2 | – |
| Citations into library code | 69.7 | 68.7 | – |
| The 4 graph-route questions: correctness / pool recall | 87.5 / 87.5 | 87.5 / 93.8 | 93.8 / 93.8 |

The correctness drop is not the fix's: the 16 lookup-route questions had **the same final context** in both runs (the merge never cut on them), yet five of them moved by 25 to 33 points (F03, F08, F12, F15, F16): the answer model and the judge vary on identical input. On the 4 questions where the fix changed the context, correctness was the same (F01 75, F04 75, F09 100, F11 100) and F01 now holds `solve_dependencies#part1` (pool recall 50 to 75). With 20 questions and this much noise, the set cannot show a correctness effect of this size either way.

*The bridges in practice.* On the verified set the fixed run pinned 6 bridges over 4 merges. The grader called them `partial` 4 times, `relevant` once and `irrelevant` once. Every weak pin had an endpoint near the bottom of the kept list (15th to 18th of 20), while in the original trace both endpoints were near the top (1st and 4th). The rerank-only ablation scored at least as well on those 4 questions. The bridge rule is kept as approved (the verified set is held out and is not tuned on); tightening it is follow-up 5.

*Conversation set:* every gate threshold holds (pass-through 10/11, entities kept 19/22 against 20/22 before, follow-up correctness 86.8 against 86.7, gap +6.1 against +6.3). The condenser did not change; its entity retention moves by one dialogue between runs.

**F1.8, bridge pinning re-evaluated** (the user asked, 2026-12-21: keep the relevance ranking, re-evaluate the bridges on v1 dev, stay within the remaining $0.26, no new full runs, no tuning). No answers were generated or judged: the comparison is on what reaches the grader.

*Method.* The traces of the committed dev runs with the default retrieval (`agent-v2-dev`, `-dstar-haiku`, `-dstar-sonnet`, `-haiku-r0`, `-haiku-rw1`, `-rw1-pcache-c4`, `-rw1-llm`, `-rw1-fb0.6`, `-rw1-noent`) hold, for each graph-route question and round, the hybrid list, each graph call's chunks and the grades. Each is an independent sample of the planner on the same questions: 59 traces, 113 merges, 10 dev questions. Every merge was replayed one step at a time from its recorded state (as the replay test does), with the real chunk store and code graph and rerank-3 scores for the round's query, under three policies: rerank only (`AGENT_BRIDGE_PINS=0`), rerank with the F1.5 pins, rerank with strict pins (D9). The strict rule was fixed before the replay, from existing settings, not fitted to it. Cost: $0.0041 of rerank (82k uncached tokens, priced first: $0.004) and $0.0019 for three Jev grades.

*Results.*

| | Rerank only | Rerank + F1.5 pins | Rerank + strict pins |
|---|---|---|---|
| Dev merges that cut any chunk | 16 of 113 | 16 of 113 | 16 of 113 |
| Essential groups kept, over the 113 merges | 357 / 396 | 357 / 396 | 357 / 396 |
| Bridges pinned | 0 | 1 (`is_scalar_field`, multi_hop-008: not gold, its ends 11th and 13th; graded `partial`) | 0 |

On dev the bridges add no essential evidence under either rule, and strict pinning behaves exactly as rerank only on all 113 merges. The other evidence, gathered without new runs:

- **Every pin of the F1.5 rule seen so far is not gold.** 16 pins: 8 in the committed v1 test run, 1 in the conversation run, 6 on the verified set, 1 in the dev replay. None is an essential or supporting gold chunk of its question. Graded: on the verified set 4 `partial`, 1 `relevant`, 1 `irrelevant`; on dev the one pin `partial`. Each had one end outside the first 10 of its merge (12th to 18th on v1 test, 15th to 18th on the verified set, 11th and 13th on dev), so the strict rule takes none of them unless that end was graded relevant. The multi-hop gains of F1.6 on v1 test therefore came from the ranking, not the pins.
- **The original case passes the strict rule and needs it.** In run 1's first round, `solve_dependencies#part1` connects `request_body_to_args` (1st) and the request handler's `app` (4th): the strict rule pins it, the grader calls it `relevant`, and the round's sufficiency rises to 0.81 (0.57 in the trace). Rerank only cuts it in that round (it ranks 21st: its text does not look like the question). In run 1's second round the ranking keeps it without a pin (the rewritten query names `request_body_to_args`). `ModelField.validate` is kept by the ranking in both rounds.

*Decision: keep bridge pinning with the strict rule* (D9). Measured on dev, it changes nothing where the looser rule pinned noise, and it keeps the one essential connector this fix was written for, which ranking alone loses. Removing it would also be defensible on dev alone, which never needed it; the deciding evidence is the run 1 case, where it is the only mechanism that keeps the call chain, at no model cost (the code graph is read in memory). It is the smaller risk: about 30 lines over F1.5, inert unless both ends are strong. The limitation is plain: its benefit rests on one observed case; if later traces show no strict pin that adds evidence, remove it (`AGENT_BRIDGE_PINS=0`).

*The gate.* `bridge_endpoint_depth` is a new field of `AgentConfig`, so the three gated runs of F1.6 no longer match the code, and `codegraph eval gate` fails on this branch, as D3 intends. They need fresh runs: v1 test (about $0.21), the conversation set ($0.22 by its dry run), the verified set (about $0.11), about $0.54 in all, more than the $0.26 left. They were not run: the user decides on the budget. Checked against each merge's order and its last grade in the F1.6 traces, the strict rule rejects all 15 pins of the gated runs (8 v1 test, 1 conversation, 6 verified): in each, one end was past the 10th place and not graded `relevant`. So the strict code differs from the gated runs only in those 15 pins, none of them gold; the fresh runs are still required by the gate, and are the user's call.

## Follow-ups (not in this fix)
- Chunks graded `partial` lose their place to new, ungraded chunks; chunks pruned as irrelevant come back when found again.
- Repeated graph calls are detected by the text of their arguments, not the node they resolve to.
- The graph planner is not cached, so the tools it picks, and what is found, vary between runs.
- A callee becomes its first part only (`graph/context.py`); bridge pinning covers the case where the next call is in a later part, the tools do not.
- **Fresh gated runs for the strict rule** (F1.8): settled by Eval 1. Its release run (on branch `eval-unified-release`, which includes this branch) covers the strict rule and passes the gate that replaced the three runs; on `fix-graph-merge` alone the gate still fails.
- **Revisit bridge pinning** if later traces show no strict pin that adds evidence: its benefit rests on one case.
- The verified set's 20 questions are too few to measure correctness effects of a few points (5 of 16 unchanged-context questions moved by 25 to 33 points between two runs). Repeats, or a larger verified set, would be needed for that.
