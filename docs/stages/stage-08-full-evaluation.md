# Stage 8: Full evaluation and experiments

**Status:** Done (8.1 to 8.13 and 8.15; 8.14 skipped as agreed). Results below, merged.

## Goal
- **End-to-end metrics:** correctness, faithfulness, citation accuracy, and agent path metrics (route accuracy, tool use, number of loops)
- **Experiment D:** the full agent with graph tools, compared with A, B and C, **reported per question category**
- **Jev against the LLM decider:** accuracy, p50 and p95 latency, cost per 1,000 queries, and whether falling back to both routes on low confidence helps. Stage 6 measured the decisions on their own (`evals/fastapi-0124309/results/decider/`): on test Jev routed 86% right and, at confidence 0.7 and up, 94.6% right on 74% of questions; its errors mostly send multi-hop questions to `lookup`. Start the fallback threshold near 0.7, chosen on dev
- **The test policy end to end (from Stage 6):** the agent's default searches everything; compare it with applying the decided policy and with the 0.85 soft test weight. In Stage 6 the decided filter raised C's recall@10 on dev (75.5 to 79.9) and lowered it on test (78.9 to 77.2), always through questions answered from the tests that do not ask about them
- **The sufficiency threshold in the loop (from Stage 6):** 0.90 (Jev) kept false "sufficient" at 8.7% on test with the grader alone; measure how often the loop rewrites, and whether it helps
- **Optional:** Jev as a reranker compared with Voyage rerank-3
- **Optional (moved from Stage 3):** the local Qwen3-Embedding-0.6B and Qwen3-Reranker-0.6B against voyage-code-4 and rerank-3, through the same `Embeddings` and reranker interfaces (they need `torch`)
- **From Stage 3:** retrieval's baseline is C (hybrid, rerank-3 over the top 50, header on): recall@10 78.9 on the test split. Compare a **test-chunk weight of 0.85** against no weighting end to end: in Stage 3 it cut test chunks in the top 10 of other questions from 27% to 10% at no measured cost, but its recall gain (+1.0) was within noise, and answer quality may show what recall does not
- **Checking the LLM judge:** compare it with your own grading on about 20 answers and report how often you agree
- **CI regression gate:** a pull request fails if scores fall below a threshold

## What Stage 7 leaves for this stage
- **The agent:** `codegraph.agent.graph.build_agent(settings, langfuse=..., components=..., options=...)` and `Agent.run(question, options)`, which returns `AgentAnswer`: the answer, status (`answered`, `partial`, `refused`), checked citations, grounded, unsupported sentences, route with reason and confidence, test policy, node path, rewrites, queries, tool calls, chunk ids, per-node `steps` (calls, usage, cost), per-round `grades` (yes probability, threshold, labels), cost, time and trace URL.
- **Per-run options for the experiments** (`AgentOptions`, passed as LangGraph's `Runtime` context, no rebuild): `max_rewrites`, `apply_test_policy` (the decided filter, off by default), `route_fallback_confidence` (search `both` below it, off). Built-time settings: `AGENT_SUFFICIENT_THRESHOLDS`, `AGENT_SUPPORTED_THRESHOLD`, `AGENT_HYBRID_TOP_K`, `AGENT_MAX_CONTEXT_CHUNKS`, the planner's budget, `ANSWER_LLM_*` (Sonnet 5.5, or Opus 5.5 for the cost question).
- **The runner:** `uv run codegraph eval agent --split dev|test [--tag T] [--no-cache]` (a Langfuse experiment on `fastapi-0124309-v1`; run files in `evals/fastapi-0124309/results/agent/`; every trace read back and checked against the trace contract). Its per-question scores are path metrics only; this stage adds correctness, faithfulness and citation accuracy judges on the same run files.
- **Dev results to start from** (answer prompt v2, uncached): route accuracy 85.0; essential gold groups in the final context 82.8, cited 85.8; grounded 100; 0 citations outside the context; p50 13.9 s, $0.036 per question. The test split has not been run.
- **The open questions Stage 7 found:**
  - **The sufficiency threshold in the loop.** Six answerable dev questions ended `partial` with every essential group in their context (yes probabilities 0.70 to 0.89 in every round), and 12 of 20 used both rewrites. Recomputed from the recorded grades, 28 rewrites become 13 at 0.85 and 10 at 0.80. But rewrites also found missing evidence (explanation-002: 1 of 2 groups after the first search, 2 of 2 after one rewrite). Stage 6's 0.90 was tuned on 10-chunk pools graded alone; the loop grades up to 20.
  - **The route fallback.** 3 of 20 dev questions were routed `lookup` when gold is `structural` or `both`. One of them (structural-014) was also graded sufficient at 0.91 with no essential gold chunk in its context.
  - **Unanswerable questions.** One of 3 on dev ended `partial` rather than `refused`, because related tutorial code was graded relevant, though its answer said the feature does not exist. The judges should score what the answer says, not only its status.
  - **Cost outliers.** The costliest questions are structural and multi-hop ones with long graph outlines and both rewrites ($0.07 to $0.14).

## Done when
The final results tables are complete, with experiments recorded in Langfuse.

## Results (8.15)
Every number here comes from a committed run file in `evals/fastapi-0124309/results/agent/` (reports in `results/agent/reports/`), judged by `judge-v1` (8.2, checked against hand grades in 8.3), and each run is a Langfuse experiment on `fastapi-0124309-v1` with its scores on its traces. Every run met the trace contract. Intervals are paired bootstrap 95%; "clear" means the interval excludes zero.

### The final configuration, D\*
The agent's defaults since 8.12 (and the answer model since the user's decision of 2026-12-16):

| Part | Stage 7 | D\* | Decided in |
|---|---|---|---|
| Rewrites at most | 2 | **1** (threshold 0.90 kept) | 8.8 |
| Answer model | Sonnet 5.5 | **Haiku 5.5** (Sonnet 5.5 the high-faithfulness option) | 8.5, 8.7, 8.12 |
| Answer context | the whole pool | **long test chunks cut to windows, graph outlines at 12 entries** | 8.6 |
| Query rewrite | Haiku, effort medium | **Haiku, effort low, no thinking** | 8.7 |
| Graph planner | no prompt cache | **prompt cache on** | 8.11 |
| Decider, route fallback, test filter and weight, rerank depth, entity extraction | Jev, none, off, 50, on | unchanged (each tried and rejected) | 8.9 to 8.11 |

### Experiment D against A, B and C, per category
*Dev, 20 questions, Sonnet answering every system* (8.4; A dense, B hybrid, C hybrid and rerank-3, each one search then the agent's answer step; D the Stage 7 agent):

| System | All | explanation | lookup | multi_hop | structural | Essential in context | $/1k | p50 s |
|---|---|---|---|---|---|---|---|---|
| A | 69.8 | 53.3 | 91.7 | 70.0 | 60.0 | 52.5 | 27.59 | 4.4 |
| B | 74.5 | 83.3 | 100.0 | 43.3 | 60.0 | 52.9 | 19.88 | 4.1 |
| C | 85.7 | 90.0 | 91.7 | 70.0 | 86.7 | 75.5 | 26.54 | 4.9 |
| D (Stage 7) | 93.4 | 95.0 | 100.0 | 73.3 | 100.0 | 82.8 | 38.40 | 13.9 |
| **D\*** (Sonnet) | 89.4 | 95.0 | 100.0 | 53.3 | 100.0 | 81.9 | 25.47 | 4.9 |
| **D\*** (Haiku, the default) | 89.2 | 95.0 | 91.7 | 65.0 | 100.0 | 86.3 | 2.53 | 6.3 |

*Test, 50 held-out questions, Haiku answering both* (8.12; correctness, essential groups in context):

| System | All | explanation | lookup | multi_hop | structural | Essential in context | Route | $/1k | p50 / p95 s |
|---|---|---|---|---|---|---|---|---|---|
| C | 84.9 | 84.6 | 100.0 | 68.1 | 84.5 | 78.9 | 54.0 (fixed) | 1.82 | 4.6 / 6.5 |
| **D\*** | **91.6** | 97.4 | 100.0 | **78.6** | 88.2 | **86.5** | 86.0 | 3.31 | 7.5 / 15.7 |
| D\* minus C | **+6.7 [+0.9, +13.6]** | +12.8 | 0 | **+10.6 [+2.8, +20.0]** | +3.6 | **+7.6 (clear)** | +32 | +1.49 | +3.9 s |

D\* on test also: fully correct 76.0, faithfulness (mean) 87.4, claims cited 83.8, essential groups cited 86.5, citations on gold lines 55.0, 0.68 rewrites and 1.72 tool calls a question, one of two unanswerable questions refused (C: none).

**Correction (2026-12-24, Stage 13.1): the cost and latency of the D\* runs come from partly cached runs.** Correctness and evidence are not affected. Stage 7's dev run and the dev baselines paid for every call; the later runs reused routes, searches, grades and rewrites from `data/cache` (95 of 101 such steps on dev with Haiku, 122 of 243 on test, 3 of 50 for C on test). Estimated with nothing cached (`uv run python scripts/estimate_uncached.py`, from the paid steps' means):

| Run | $/1k recorded | $/1k estimated | p50 recorded | p50 estimated |
|---|---|---|---|---|
| D, Stage 7 (dev, Sonnet) | 38.40 | 38.40 | 13.9 s | 13.9 s |
| D\* (dev, Sonnet) | 25.47 | about 27.70 | 4.9 s | about 8.8 s |
| D\* (dev, Haiku) | 2.53 | about 4.70 | 6.3 s | about 10.2 s |
| C (test, Haiku) | 1.82 | about 1.90 | 4.6 s | 4.6 s |
| D\* (test, Haiku) | 3.31 | about 4.40 | 7.5 s | about 9.6 s |

So against Stage 7, D\* with Haiku is about 8 times cheaper and a quarter faster, not 15 times and half; with Sonnet, about 28% cheaper, not 34%. Against C it costs about $2.50 more per 1,000 questions and 5 s more a question. The findings below keep the recorded numbers.

**Measured later the same day:** today's agent (D\* with Fix 1) on the 50 test questions with nothing cached, `agent-v2-test-dstar-uncached`: **$5.05 per 1,000 questions, p50 8.8 s, p95 21.2 s** ($0.253 in all, not judged). The estimate for test was $0.65 low on cost and 0.8 s high on the median.

### Findings
- **The agent beats one search on held-out questions,** with the same answer model and answer step: +6.7 correctness (clear), carried by multi-hop (+10.6, clear: 16.7 points more of the essential evidence found) and explanation; lookup is solved by both. It costs $1.49 more per 1,000 questions and 3.9 s more a question, spent on the graph and the rewrite. Dev (8.4, Sonnet) showed the same direction (+7.75), which 20 questions could not make clear.
- **Cost and latency fell by an order of magnitude** from Stage 7's agent: $38.40 per 1,000 questions (Sonnet, two rewrites) to $25.47 with the same answer model (one rewrite, trimmed context, cheaper rewrite, cached planner: −34%, clear) and $2.53 with Haiku answering; p50 13.9 s to 4.9 s (Sonnet) or 6.3 s (Haiku). Correctness on dev: 93.4, 89.4 and 89.2, differences that 20 questions cannot separate from run-to-run variation (below).
- **Haiku answers as correctly as Sonnet but less faithfully.** On identical contexts (8.5) −4.8, not clear; live with one rewrite (8.8) +0.4; in D\* (8.12) −0.2. Faithfulness to the cited lines is lower every time (−3.9, −8.7 clear, −5.3). The user chose Haiku for its cost; Sonnet is one setting away.
- **The loop: the first rewrite pays, the second does not** (8.8, simulated exactly on recorded rounds and checked live): none −11.0 (clear), one +1.5 against two and 2.5 s faster. Lower sufficiency thresholds stop too early; a no-new-relevant stop rule and an early refusal were rejected.
- **Context: trim the text, keep the chunks** (8.6). Cutting long test chunks and graph outlines removed 14% of the context at no loss; dropping chunks the grader called only `partial` lost 2 to 6 points, so the grader's `partial` is not a safe filter.
- **Tried and kept as they were:** the Haiku decider (+1.7, one question, at +42% cost and +5.7 s; 8.9), a route fallback (the widened routes kept their scores; 8.9), the decided test filter and a 0.85 test weight (both lost an unanswerable question's refusal and cost more; 8.10), rerank depth 25 (−10.0, clear; 8.11), dropping entity extraction (the planner lost multi-hop evidence; 8.9), answer effort low (−3.9; 8.7).
- **Noise is large next to 20 questions** (8.9): a repeat of the same configuration moved a question's correctness 7.2 points on average (net −0.6), and multi-hop retrieval varies from run to run (8.12: the same configuration found multi_hop-009's evidence once and missed it once). Decisions in this stage were therefore made on clear intervals, on mechanisms (evidence in context, cost, time) and on the test split, not on dev differences of a few points.
- **The judge** (8.3): correctness labels agree with blind hand grades 95.8% (kappa 0.90), key points 93.8%; sentence-level faithfulness only 83.2% (kappa 0.34), so faithfulness is read as a mean. `judge-v1` is frozen.

### Goals of the stage, answered
| Goal | Where | Outcome |
|---|---|---|
| End-to-end metrics | 8.1, 8.2 | Correctness, faithfulness, citation scores per run and per Langfuse trace; path metrics per question |
| D against A, B, C per category | 8.4, 8.12 | Tables above |
| Jev against the LLM decider; route fallback | 8.9 | Jev kept; no fallback |
| The test policy end to end | 8.10 | Not applied |
| The sufficiency threshold and the loop | 8.8 | 0.90, one rewrite |
| The 0.85 test-chunk weight | 8.10 | Rejected (−13.2) |
| Checking the judge | 8.3 | 24 blind hand grades; judge-v1 frozen |
| CI regression gate | 8.13 | `codegraph eval gate` in CI |
| Optional: Jev as a reranker; local Qwen3 embeddings and reranker | 8.14 | **Skipped, as agreed:** rerank is under 6% of the cost and 0.4 s a search, the reranker's top 50 was not where answers failed (8.11: cutting it to 25 lost 10 points, so it earns its depth), and the local models need `torch` and a GPU-less latency study the budget did not cover |

### Open issues and follow-ups
- **Multi-hop stays the weakest category** (78.6 on test): misroutes to `lookup` (route accuracy 86%) and multi-hop retrieval that varies between runs. A fallback did not help (8.9); better planning for chains is the lever, not more rewrites.
- **Haiku's lower faithfulness** is the accepted cost of the default; Sonnet is the documented option.
- **The gated run predates 8.13's settings record,** so the gate warns that its settings are unchecked until the next committed run.
- **Langfuse housekeeping:** the 293 duplicate judge-v2 scores from 8.3 were deleted (approved); the server processes deletions slowly and 62 were still visible at the end of the stage. The first 8.12 dev run of D\* (lost to a JSON bug before its file was written) left an experiment in Langfuse with no run file. Its traces are harmless but are not part of any result.
- **Infrastructure (8.11):** after Docker restarted, an older Langfuse stack's Redis took port 6379; it was stopped with its restart policy off, and this project's Langfuse Redis was started on its own network.

### Spend
$2.79 of the $3.50 cap for 8.4 to 8.15 (ledger below), plus about $1.25 before the cap. Sonnet was used for 8.4's baselines and the one final comparison; every other dev experiment answered with Haiku.

## What the dev run shows (read before planning)
Read from `results/agent/agent-v2-dev.json` and its 20 Langfuse traces (per-chunk grade labels from the `agent.grade_context` spans, per-round pools from `agent.merge`, latencies from every observation). All 20 questions ran one after another (262 s of wall time).

**Where the money goes ($0.768 for 20 questions):**

| Part | Cost share | Notes |
|---|---|---|
| Sonnet 5.5, the answer (`generate`) | **87.7%** | 280k input tokens against 11k output: input is about 83% of Sonnet's bill, so **the answer's context size is the main cost lever** |
| Voyage rerank-3 | 5.7% | about 18k tokens per call (50 candidates with headers); every rewrite reranks again |
| Jev (route, grade, grounding) | 3.6% | 652k input tokens at Jev's price |
| Haiku 5.5 (rewrites, graph planner, entities) | 3.0% | the planner reads about 6.6k tokens per call (system prompt, seven tool schemas, outlines), with no prompt caching |

**What the answer's context holds:** the final pools hold 260 chunk slots on the 18 answered or partial questions. Chunks graded `partial` are 145 of them and **53% of the context's tokens, but only 21 of the 145 were cited**; chunks graded `relevant` are 115, and 85 were cited. **Essential gold chunks were graded `relevant` 38 times out of 40.** Test chunks are 39% of the context's tokens and 19% of the cited tokens (large `test_openapi_schema` JSON chunks of about 1,400 tokens show up often). Only 40% of the context's tokens are in a chunk the answer cites.

**What the loop buys:** 28 rewrites (12 of 20 questions used both). Of the 22 rewrites on answerable questions, **3 added an essential gold group, all in the first round**; one second round lost one (multi_hop-008, 0.75 to 0.50, cut by the 20-chunk cap). The yes probability barely moves between rounds (for example 0.86, 0.87, 0.86), so 6 complete contexts stayed `partial`. Three contexts were called sufficient without all their evidence (structural-014 at 0.91 with no essential group, explanation-008 at 0.90 with one of three, multi_hop-003 at 0.90 after both rewrites with one of two).

**Where the time goes (summed node time, p50 per call):**

| Step | Share of time | p50 | Notes |
|---|---|---|---|
| `generate` (Sonnet, effort medium) | 33% | 3.7 s | 24 calls, 4 of them revisions that resend the whole context |
| `rewrite_query` (Haiku, effort medium, adaptive thinking) | **27%** | 2.5 s | about 260 output tokens per rewrite, mostly thinking, for a one-line query |
| `hybrid_search` | 17% | 0.76 s | embed 0.27 s, rerank 0.41 s |
| `graph_search` | 14% | 3.0 s | two planner rounds of 1.5 s each |
| `route` | 7% | 0.2 s | Jev 0.18 s, but **entity extraction (Haiku) adds 2.2 s p50** on every graph route, before the planner, which can resolve names itself |
| `grade_context`, `grounding_check` (Jev) | 7% | 0.24 s | |

**Routing:** the 3 misroutes had confidence 0.56, 0.37 and 0.24. At a fallback of 0.6 all three go to `both`, and so do two correctly routed structural questions (0.46, 0.52); at 0.7 three correctly routed explanation questions (0.61 to 0.68) join them.

**Checked and set aside:** prompt caching for the answer. A cache write costs 1.25 times the input price on every first answer, and only 4 of 22 answers were revised (a cached read is 0.05 times), so it would cost more than it saves.

## Agreed changes to the proposal
- **The judge is Haiku 5.5**, not Opus 5.5 (8.2): the hand check in 8.3 decides whether it is good enough.
- **8.6 also caps graph outlines.**
- **8.14 is skipped** (Jev as a reranker, the local Qwen models), with the reason written in the results.
- **A $2.00 budget for the rest of the stage** (2026-12-15, after the API credit ran out mid-8.4): see Budget below.

## Budget (decided 2026-12-15)
- **The rest of Stage 8 is capped at $3.50 of API spend** (Anthropic, Voyage, Jev), counted from 8.4's remaining work: $2.00 at first, raised by $1.50 after 8.8 (2026-12-15) so that 8.9 to 8.11 can run their live dev runs (Jev against the Haiku decider, the route fallback, the test policy) with 8.12 still fully funded. What Stage 8 spent before (the Haiku dev run, key points, judging and the judge check, and 8.4's runs A and B: about $1.25) is outside the cap.
- **Haiku 5.5 answers in every dev experiment and ablation** (`ANSWER_LLM_MODEL=claude-haiku-5-5 ANSWER_LLM_FALLBACKS=none`; about $0.002 per question against $0.036 for Sonnet). **Sonnet is kept for the final comparison only** (8.12), plus 8.4's baseline C, which must match A, B and D, already run with Sonnet.
- **Every run's cost is estimated before it starts and recorded after it ends** in the ledger below; nothing starts that would take the total past $3.50, and 8.12's reserve is not spent on 8.9 to 8.11. Judging is Haiku (about $0.001 per answer).
- **What this costs the evaluation:** decisions in 8.5 to 8.11 are made on Haiku's answers, which are weaker (8.3: correctness 78.4 against 93.4 for Sonnet, though that run also had no rewrites), so an effect measured with Haiku may be smaller or larger with Sonnet. The final Sonnet run checks the chosen configuration, not every alternative. No repeats of D: run-to-run noise is estimated from bootstrap intervals, not measured. Opus 5.5 is not tried.

Planned spend (estimates; updated as runs finish):

| Item | Estimate | Actual |
|---|---|---|
| 8.4: judge A and B, run and judge C (Sonnet, to match A, B and D) | $0.50 | $0.62 (C $0.53, judging $0.09) |
| 8.5: the Haiku replay of `agent-v2-dev`, judged | (in the line below) | $0.07 (replay $0.05, judging $0.02; first estimate $0.022, see 8.5) |
| 8.6: three Haiku replays of `agent-v2-dev` with context policies, judged | (in the line below; estimated $0.13 plus judging) | $0.16 (replays $0.10, judging $0.06) |
| 8.7: a Haiku low-effort replay, judged; the rewrite check (Voyage searches) and entity check | (in the line below; estimated $0.08 to $0.12) | $0.10 (replay $0.04, judging $0.02, Voyage about $0.04, Haiku writer $0.004) |
| 8.8: 36 replayed answers for the loop simulation and one live Haiku dev run, judged | (in the line below; estimated $0.15 to $0.25) | $0.20 (replays $0.075, their judging $0.045, the live run $0.063, its judging $0.018) |
| 8.5 to 8.8: replays and one live run with Haiku answering, judged (sum of the four lines above) | $0.60 | $0.53 |
| 8.9: a dev run with the Haiku decider and one with the chosen route fallback, entity-free graph routes, judged | $0.40 (estimated $0.21) | $0.24 (runs $0.196, judging $0.046) |
| 8.10: two dev runs (the decided test filter, the 0.85 test weight), judged | $0.25 (estimated $0.18) | $0.20 (runs $0.155, judging $0.043; a first weight run failed at its first search, under $0.01) |
| 8.11: rerank depth 25, planner prompt caching, concurrency (one or two dev runs) | $0.20 (estimated $0.18) | $0.16 (runs $0.117, judging $0.041) |
| 8.12: D* on dev with Haiku (a check; a first run's file was lost to a bug, about $0.05), C and D* on test with Haiku answering, judged | $0.45 | $0.51 (dev check $0.05 + $0.05 rerun + $0.02 judging; test C $0.09 + $0.06, D* $0.17 + $0.06) |
| 8.12: D* on dev with Sonnet answering, judged | $0.55 | $0.53 (run $0.51, judging $0.02) |
| 8.13: the gate (reads committed files) | $0 | $0 |
| Contingency (reruns, an estimate that runs over) | $0.50 | |
| **Total** | **$3.50** | **$2.79 so far; $0.71 left** |

## How decisions are made
- **Tune on dev, report on test, once.** Every choice below is made on the 20 dev questions (or on dev and Stage 6's labeled sets); the test split runs only in 8.12, with everything fixed.
- **Dev is small, so the rule is written in advance.** A cheaper or faster setting replaces the default when dev correctness does not drop by more than the noise measured in 8.4 (the default run twice) and no category loses more than one question's worth; a setting that costs more must win on correctness by more than that noise. Comparisons are paired by question, with a bootstrap interval, and reported per category.
- **Correctness is the quality measure for decisions** (8.3: the judge's labels agree with hand grades on 95.8% of answers, kappa 0.90). Faithfulness is compared only as a mean and only for large differences (its sentence verdicts agree with hand grades at kappa 0.34, and with the judge's own repeat at 0.55 to 0.70); `faithful` is reported but not used, since the judge almost never says "unsupported".
- **Change one thing at a time where the data allows**, through the replay harness (8.5) for the answer step, and with full runs only for steps that change what is retrieved.

## Sub-tasks
| # | Sub-task | Details | Effort |
|---|---|---|---|
| 8.1 ✅ | Run-file groundwork and comparisons | Add to `AgentAnswer` and the run file what this stage's analyses need and today live only in traces: each grade's per-chunk labels, each round's pool (chunk ids after `merge`), the answer's context tokens, and per-node time and tokens. `codegraph eval agent-compare RUN_A RUN_B`: paired differences per metric and per category with a bootstrap interval, cost per 1,000 questions, p50 and p95 latency per node. Store the analysis above as a script (`codegraph eval agent-report RUN`) so it can be rerun on every later run. Fix CLAUDE.md's Stage 7 row (merged). | medium |
| 8.2 ✅ | Answer judges | `codegraph eval judge RUN` adds scores to an existing run file (no agent rerun) and attaches them to the run's Langfuse traces as scores. **Correctness** (judge model, against the reference answer and gold): the reference's key points found, any contradicted, a label correct / partly correct / incorrect; for unanswerable questions, whether the answer says FastAPI does not provide it, whatever its status. **Faithfulness**: each sentence against only the lines it cites (independent of Jev's grounding check, which reads the whole context). **Citation accuracy** in code: each citation's overlap with gold lines (precision), essential groups cited (exists), and the narrowness of ranges. Judge model in configuration (`JUDGE_LLM_MODEL`, **Haiku 5.5**: cheap, not the answerer, and 8.3 checks it against hand grades before it is frozen; the project has no other provider configured, and the setting can point elsewhere later), versioned prompts (`JUDGE_PROMPT_VERSION`), cached; tests on recorded responses. Then score the existing v2 dev run. | high |
| 8.3 ✅ | Checking the judge (needs you) | Pick 24 answers across categories and statuses (the v2 dev run plus weaker answers from 8.4's baselines so the set holds real errors). You grade them blind in a YAML sheet with the same rubric (about an hour). Report agreement (exact share and Cohen's kappa) for correctness and faithfulness, and read every disagreement. Revise the judge's prompt at most once, on 12 of the answers, and report agreement on the other 12 before and after; then freeze it. | high |
| 8.4 ✅ | Baselines A, B, C and the agent D on dev | A pipeline runner without the agent (`codegraph eval pipeline --config NAME`): configuration A, B or C's top 10, then the agent's own answer and grounding steps with one revision (no route, grade or loop). A, B and C on dev with **Sonnet** answering, like the default D (`agent-v2-dev`), so the four compare directly; judged, reported per category. **Budget (2026-12-15): no Sonnet repeats of D and no Sonnet ablations.** Noise comes from the paired bootstrap intervals of `agent-compare` instead. The ablations are built as per-run options (`--option force_route=lookup`, `max_rewrites=0`, `grade=false`, `revise=false`) and run with Haiku answering in later sub-tasks. `eval agent-table` puts runs side by side. | high |
| 8.5 ✅ | The replay harness for the answer step | `codegraph eval replay --from RUN --variant NAME`: rerun only `generate` and `grounding_check` on each question's recorded final pool, with variants from `evals/fastapi-0124309/answer-variants.yaml` (context policy, answer model, effort, thinking). Costs one answer per question and keeps retrieval fixed, so a change in scores is the answer step's. Also replays an earlier round's pool, which simulates stopping the loop sooner (8.8). Each replay is a Langfuse experiment, judged by 8.2. | medium |
| 8.6 ✅ | The answer's context volume | On replay, compare: the whole pool (today); `relevant` chunks only; `relevant` plus `partial` up to a token budget (about 6k and 10k); long test chunks cut to a numbered window around what the grader matched; and **graph outlines capped or trimmed** (on dev one `get_callees` outline listed 30 nodes in about 1,460 tokens, and the planner repeated near-identical calls across rounds, each outline going to the answer). Measure correctness, faithfulness, citation accuracy, input tokens and cost. From the dev data, `relevant` only would remove about half of the context's tokens and 2 of 40 essential chunks; the replay shows whether the answers suffer. Also look at the 20-chunk merge cap that cut an essential group (multi_hop-008). | high |
| 8.7 ✅ | Model and effort choices | On replay with 8.6's context policy: the answer on Haiku 5.5 and Sonnet 5.5 (Opus 5.5 dropped: it does not fit the budget; Sonnet is compared only from runs already paid for, `agent-v2-dev` against `agent-v2-dev-haiku-r0` and 8.4's), and a split by route (a cheaper model for `lookup`, Sonnet for `both`) if the per-category results suggest it. Cost per 1,000 questions, latency, correctness, revision rate. The HLevelP rule applies: Opus only if it wins by more than the noise. Separately, the rewrite and entity steps: Haiku at effort low and thinking off, judged offline on the recorded rewrite inputs (each rewritten query run through hybrid search: new essential groups found), since a rewrite takes 2.5 s to write one line. Opus's prices go into `LLM_PRICES_PER_MTOK` first. | high |
| 8.8 ✅ | The loop: sufficiency threshold, rewrites and a stop rule | The open question from Stage 7, settled with the data above. Compare thresholds 0.80, 0.85 and 0.90 with at most 0, 1 or 2 rewrites, and a stop rule (stop when a round adds no newly `relevant` chunk). Stopping earlier is simulated by replaying the earlier round's pool (8.5); the chosen setting gets one full dev run. Measured: rewrites per question, correctness, essential groups in context, cost, time. Also an early refusal (nothing `relevant` and a low yes probability after the first search), checked against Stage 6's unanswerable contexts, since the 2 refusals took both rewrites (7 s) to refuse, and multi_hop-016 (unanswerable) ended `partial`. | high |
| 8.9 ✅ | Jev against the Haiku decider, and the route fallback | Full dev runs with `DECIDER_BACKEND=jev` and `llm`: route accuracy, sufficiency, decisions' p50 and p95 latency, cost per 1,000 queries, and end-to-end correctness. The route fallback swept at 0.5, 0.6 and 0.7 on every recorded dev and test route decision (cached, free), then end to end at the chosen value. On dev, 0.6 sends all 3 misroutes to `both` and moves 2 correct ones. Also graph routes without Haiku's entity extraction (the planner resolves names with `find_entity`): graph recall against the hand plans, and 2.2 s saved per graph route if recall holds. | high |
| 8.10 ✅ | The test policy and the test-chunk weight end to end | Three settings on dev: search everything (default), the decided filter (`AGENT_APPLY_TEST_POLICY`), and the 0.85 soft weight on test chunks. Besides quality, the weight may shrink the answer's context, where test chunks are 39% of the tokens and 19% of what is cited. | medium |
| 8.11 ✅ | Cheaper and faster retrieval steps | Rerank depth 25 against 50 inside the agent (Stage 3 measured recall; rerank is 5.7% of cost and 0.41 s per search), prompt caching on the graph planner's fixed prefix (6.6k tokens per call), and running the eval's questions concurrently (wall time only, not per-question latency). Each kept only under the decision rule. | medium |
| 8.12 ✅ | The final configuration and the test split | Fix D* from 8.6 to 8.11. **Within the budget:** on the test split with Haiku answering, C and D* (and the cheaper ablations if money is left), judged; then the one Sonnet comparison, D* on dev with Sonnet answering against `agent-v2-dev` (Stage 7's D) and 8.4's C. Tables per question category: correctness, faithfulness (mean), citation accuracy, route accuracy, tool calls, loops, cost per 1,000 questions, p50 and p95 latency, each table saying which model answered. Recorded as Langfuse experiments. | high |
| 8.13 ✅ | CI regression gate | CI has no secrets and no Langfuse, so the gate reads committed results: `codegraph eval gate` checks the newest committed run files against thresholds in `evals/fastapi-0124309/gate.yaml` (set from 8.12, minus the noise margin), and fails when a run's prompt versions or configuration hash do not match the code, so a pull request that changes the agent must commit a fresh run. Added as a CI step, with unit tests for both failures. | medium |
| 8.14 | Optional experiments (decide after 8.12) | Jev as a reranker against rerank-3, and the local Qwen3-Embedding-0.6B and Qwen3-Reranker-0.6B (they need `torch`). The dev data gives them little to win: rerank is 5.7% of cost and its recall is not the bottleneck. **Agreed: skipped**; the results say why. | - |
| 8.15 ✅ | Results and documentation | The final tables and findings in this file; the decisions in `docs/HLevelP.md` and CLAUDE.md (new defaults, the judge, the gate); `.env.example` for new settings. | medium |

## Progress notes
**8.1 (done).** The run file now keeps, for each grading round, the pool that was graded (`pool`, before pruning) and each chunk's label (`labels`), and the answer's rendered context size (`context_tokens`, also on each draft); per-node time, tokens and cost were already in `steps`. Two commands read run files (`codegraph.evaluation.agent_report`):
- `uv run codegraph eval agent-report RUN [--json PATH]`: cost by model and node, time by node (share, p50, p95), the answer's context by last label and by source kind against what was cited, essential groups in the pool after each round (rewrites that added one, rounds that lost one), complete contexts not answered and answers without all their evidence, misroutes and a route-fallback what-if at 0.5 to 0.8, and graph-outline sizes. A run file from before 8.1 is filled from its Langfuse traces in memory (`agent.merge`, `agent.grade_context`, `agent.generate` spans); `--no-traces` skips that.
- `uv run codegraph eval agent-compare A B`: `b - a` for every per-question metric both runs have (judge scores from 8.2 included), paired by question with Stage 3's bootstrap interval, overall and per category, plus statuses, cost per 1,000 questions, p50 and p95, rewrites, tool calls, context tokens and per-node time and cost. A run file is named by path or by name (`agent-v2-dev`).

The report reproduces every number in "What the dev run shows" from `agent-v2-dev.json` and its traces, and found a third answer called sufficient without all its evidence (multi_hop-003). It is saved in `results/agent/reports/agent-v2-dev.{md,json}`, so the analysis does not depend on Langfuse keeping the traces. `agent-compare agent-v1-dev agent-v2-dev` shows how little 20 questions can separate: the only differences whose interval excludes zero are structural cost and time (v2 cheaper and faster) and lookup's citations in gold, while grounding's +11.1 overall has an interval of [0, +27.8].

**8.2 (done).** `codegraph.evaluation.judge` (prompts in `judge_prompts`, `JUDGE_PROMPT_VERSION` = `judge-v1`), on Haiku 5.5 with structured output (`JUDGE_LLM_*`, effort medium, adaptive thinking), cached in `data/cache/judge.sqlite`. `uv run codegraph eval judge RUN` judges a saved run in place: each question gets `judge` (verdicts and reasons) and seven metrics, the summary gains a judged line and a per-category table, and the scores go on the agent's own Langfuse traces (fixed score ids, so judging again replaces them; each question's judging is its own `judge` trace).
- **Correctness** grades each answer against the question's **key points**: `evals/fastapi-0124309/judge/key-points-v1.yaml`, proposed by the judge model from the reference answers (`eval judge-points`, $0.01 for 70) and reviewed by hand. The first proposals turned the references' citations into points ("HTTPBasic is defined at fastapi/security/http.py line 107"); the prompt now says citations are not facts to grade, and the second proposals had one such point left, a file the reference names in words. The review then changed 15 questions: file names only cited, never stated (5); roles (structural-001's self-call and structural-004's `get_swagger_ui_html` are among the callers the question counts, structural-007's four call sites are the "where" it asks for, explanation-002's `auto_error=False` is half of "what happens when there is none", multi_hop-003 and -004); and mechanisms that had lost their function names (multi_hop-008, -009, -014). Every entry records the reference's hash, so a changed reference makes it stale. `correctness` is the share of essential points covered; the label is correct, partly correct or incorrect (an essential point contradicted, or none covered); a refusal is scored by rule, without a call.
- **Faithfulness** checks each sentence against the lines it cites, read from the clone (up to 400 lines per citation). Two changes came from the first dev run. Answers often open with an uncited summary that the following sentences cite, and "unsupported when it cites nothing" scored that style (faithfulness 73.1, no answer fully faithful) rather than invented claims, so an uncited sentence is now judged against all the answer's cited lines and `claims_cited` reports the share of claims citing their own lines (78.7 on dev). And `faithful` now means no claim is unsupported: "partly" is common for a citation slightly narrower than its sentence (24 of 178 dev claims, against 1 unsupported). The cap was 120 lines at first, which hid the evidence of a 316-line citation.
- **Citation accuracy** in code: `citation_gold_overlap` (citations overlapping a line the reference cites) and the median citation width, beside Stage 7's `citations_in_gold` and `essential_cited`; `citation_support` is the judge's per-citation verdict.
- **Tests** use a scripted model (scoring rules, refusals, malformed judgments as errors, the cache, Langfuse scores, the summary), plus the real model on recorded responses (`tests/fixtures/judge/recorded-v1.json`, `CODEGRAPH_RECORD_JUDGE=1` to record again): a right answer is judged correct and one saying 400 instead of 422 incorrect, with the 422 point contradicted.

*The v2 dev run, judged* (36 requests, $0.025, about $1.30 per 1,000 answers):

| Category | n | Correctness | Correct | Faithfulness | No unsupported claim | Claims cited | On gold lines |
|---|---|---|---|---|---|---|---|
| explanation | 5 | 95.0 | 80.0 | 94.1 | 100.0 | 76.9 | 41.5 |
| lookup | 6 | 100.0 | 100.0 | 92.6 | 100.0 | 73.5 | 39.0 |
| multi_hop | 4 | 73.3 | 25.0 | 96.0 | 100.0 | 83.6 | 49.8 |
| structural | 5 | 100.0 | 80.0 | 88.5 | 80.0 | 80.6 | 67.2 |
| **all** | 20 | **93.4** | **75.0** | **92.6** | **94.4** | **78.7** | **49.9** |

Both unanswerable refusals are correct by rule, and multi_hop-016 (unanswerable, ended `partial`) is judged correct: its answer says there is no `enable_jwt`, as Stage 7 expected the judges to see. Correctness and pool recall disagree in an instructive place: structural-014 has no gold chunk in its pool but is judged correct, since the tutorial's docs and code held the answer. Multi-hop is where answers fall short (one of four fully correct: missing steps in the chain, not wrong ones). The one unsupported claim cites a whole 693-line file (`fastapi/security/oauth2.py:1-693`), past the cap. **For 8.3:** structural-016 is labelled partly correct for an "error" that is not one (the answer names a third test only to say it does not fit), even after a prompt line about that case; the hand grades will show how often Haiku does this.

**8.3 (done).** `uv run codegraph eval judge-check --prepare --run A --run B` picks the answers and writes the packet, the sheet and the key into `evals/fastapi-0124309/judge/check-v1/`; `eval judge-check` compares the filled sheet with the judge's verdicts in the run files (`--json` keeps the comparison; `--repeat` judges the same answers again, uncached, and compares the judge with itself). Code in `codegraph.evaluation.judge_check`.

*The answers.* 8.4's baselines did not exist yet, so the weaker answers came from the agent with Haiku 5.5 writing the answer and no rewrites (`ANSWER_LLM_MODEL=claude-haiku-5-5 AGENT_MAX_REWRITES=0`, run file `agent-v2-dev-haiku-r0.json`; judged: correctness 78.4 and 65% fully correct, against 93.4 and 75% for the default, at $0.002 and 5.2 s per question p50 against $0.036 and 13.9 s, an early data point for 8.7). The selection was fixed before any grading: of the dev questions both runs answered without refusing, three per category by a seeded shuffle, both answers of each, for 24 answers, shuffled and labelled A01 to A24 with nothing showing their run. Both answers of a question are in the same half: 6 questions (12 answers) to tune the judge, 6 held out. Faithfulness was graded on one answer per question (12 answers, 95 sentences), alternating runs. The user graded all of it blind with the judge's rubric; one supporting point (A23 K4) was missing from the filled sheet and is left out (supporting points do not change the score), and the comparison now warns about such gaps and stops on a missing essential point.

*Agreement, human against judge-v1* (in `check-v1/comparison-judge-v1.txt`):

| Half | Key points (n, agree, kappa) | Label (agree, kappa) | Correctness MAE | Sentences (n, agree, kappa) |
|---|---|---|---|---|
| tune | 47, 91.5%, 0.63 | 91.7%, 0.76 | 0.056 | 58, 81.0%, 0.12 |
| held | 50, 96.0%, 0.88 | 100%, 1.00 | 0.000 | 37, 86.5%, 0.57 |
| all | 97, 93.8%, 0.78 | 95.8%, 0.90 | 0.028 | 95, 83.2%, 0.34 |

*The revision, tried and not kept.* On the tuning half the judge was generous with key points (in 3 of its 4 point disagreements it found covered what the grader found missing, most clearly a hedged "the context shows no `enable_jwt`... does not appear to have" counted as stating that FastAPI has none) and literal-minded with sentences ("partly" because a function name or a quoted literal was not in the cited lines, though the lines were plainly that code). judge-v2 added one sentence to each prompt: a point the answer only implies, or states as uncertain or as not found, is missing; and a sentence is judged on what it says, not its wording (the lines need not repeat its words, quote a literal it describes, or include the line naming the function they belong to). The rule, set before re-judging: keep v2 only if held-out agreement drops on neither key points nor sentences. v2 lifted the tuning half (labels 100%, sentences 86.2%, kappa 0.32) but on the held-out half left key points the same (96.0%, kappa 0.88) and lowered sentences (86.5% to 78.4%, kappa 0.57 to 0.27; `check-v1/comparison-judge-v2.txt`), with at least one new held-out disagreement that goes against its own new sentence. So **judge-v1 is frozen**; the run files were re-judged from v1's cached verdicts and reproduce its comparison exactly.

*The judge against itself* (`--repeat`, twice): key points 98.0% and 100% (kappa 0.92 and 1.00), labels 100% both times, sentences 87.4% and 91.6% (kappa 0.55 and 0.70). Human–judge agreement on key points (93.8%) and sentences (83.2%) is a few points under the judge's own ceiling.

*What this means for the scores.*
- **Correctness is trustworthy** for comparing configurations: labels 95.8% (100% held out), mean absolute difference 0.028. It leans generous: 5 of the 6 key-point disagreements are the judge finding covered what the grader found missing.
- **Faithfulness as a mean is calibrated** (0.925 judge against 0.919 human over the 12 graded answers), but sentence verdicts are noisy, so only large differences mean anything.
- **`faithful` is optimistic**: the grader marked 3 of 95 sentences unsupported (3 of 12 answers), the judge none, so it called all 12 answers faithful. It stays in the reports and is not used for decisions.
- The absence claim in an unanswerable answer ("the context shows no `enable_jwt`") was "unsupported" for the grader and "supported" for the judge; the agent's own grounding check leaves only the "Not found in the context:" sentence out. Worth keeping in mind for unanswerable questions, not changed.
- The v2 run wrote a second set of scores (its own score ids) onto the dev runs' Langfuse traces beside v1's; they carry `judge_prompt_version: judge-v2` in their metadata.

**8.4 (done).** `uv run codegraph eval pipeline --config NAME` runs a baseline: `codegraph.agent.graph.Pipeline`, a second LangGraph workflow made of the agent's own nodes (hybrid search with the named retrieval configuration's top 10, then `generate` and `grounding_check` with one revision; no route, grade or loop, every answer `answered` through the state's `fixed_status`). It returns `AgentAnswer` and traces like the agent, so the runner, the trace check, the judge and the reports work on it unchanged; its run file is `pipeline-<config>-v2-<split>.json`. The ablations are per-run options (`AgentOptions.force_route`, `grade`, `revise`, beside `max_rewrites`), set with `eval agent --option KEY=VALUE`; each was run once on one question. `eval agent-table RUN...` puts runs side by side (`--noise RUN...` for repeats of one configuration). The first attempt stopped when the Anthropic credit ran out after A and B; the runner now skips runs already written and stops at the first failure.

*Dev, Sonnet answering* (`results/agent/reports/8.4-dev-baselines.md`; every trace met the contract):

| System | Correctness | Correct | Faithfulness | Essential in context | Essential cited | $/1,000 | p50 s | p95 s | Explanation | Lookup | Multi-hop | Structural |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A, dense | 69.8 | 55.0 | 84.5 | 52.5 | 55.4 | 27.59 | 4.4 | 9.7 | 53.3 | 91.7 | 70.0 | 60.0 |
| B, hybrid | 74.5 | 65.0 | 90.1 | 52.9 | 55.9 | 19.88 | 4.1 | 5.6 | 83.3 | 100.0 | 43.3 | 60.0 |
| C, hybrid + rerank-3 | 85.7 | 70.0 | 89.5 | 75.5 | 78.4 | 26.54 | 4.9 | 8.7 | 90.0 | 91.7 | 70.0 | 86.7 |
| **D, the agent** | **93.4** | **75.0** | **92.6** | **82.8** | **85.8** | 38.40 | 13.9 | 22.2 | 95.0 | 100.0 | 73.3 | 100.0 |

(Correctness by category in the last four columns. Route accuracy is left out: the baselines always search as `lookup`.)

- **The reranker is the largest single step** (B to C: correctness +11.2, essential evidence in context +22.6), as Stage 3 found for recall.
- **D against C** (`agent-compare`, paired over 20 questions): essential evidence in context +7.35 [+1.5, +14.7] and cited +7.35, both clear; correctness +7.75 [−0.1, +17.1], just short of clear; fully correct +5.0 [−10, +20]. The gain is largest on structural questions (correctness 86.7 to 100, faithfulness +5.1, clear), where the graph tools work. It costs 45% more ($26.54 to $38.40 per 1,000) and is about 2.5 times slower (mean 5.2 to 13.1 s), both clear. On 20 questions D's advantage over C is likely but not proven; 8.12's test split decides.
- **D against A**: correctness +23.6 [+8.0, +41.1], essential in context +30.4, faithfulness +8.2, all clear.
- **Multi-hop is weak everywhere**: one in four fully correct for C and D alike. D finds more of the evidence (+16.7 in context over C) but its answers still miss steps; this is where 8.6 to 8.9 should look.
- **B's context is the smallest** (4,474 tokens a question against 5,544 for C), so it is the cheapest: the reranker picks longer chunks.
- **No noise floor from repeats** (dropped for the budget): differences are read with the bootstrap intervals above, which cover question sampling but not the answer model's run-to-run variation.

**8.5 (done).** `uv run codegraph eval replay --from RUN --variant NAME [--round N] [--dry-run]` (`codegraph.evaluation.replay`) reruns only `generate` and `grounding_check` (one revision) on each question's recorded context: the same chunks in the same order rebuilt from the chunk store (header on, as hybrid search gives them), the graph tools' outlines, and the status the run had. `--round N` takes the pool after grading round N instead (irrelevant chunks pruned, tool calls up to that round, the status that round's grade gives), for 8.8. Variants are in `evals/fastapi-0124309/answer-variants.yaml` (`ANSWER_LLM_*` settings and a context policy, added in 8.6). The output is an ordinary run file, `replay-<variant>-<from>.json`, whose cost is the answer step's alone, traced as a Langfuse experiment (`replay <variant>`).
- **The contexts are the recorded ones:** `--dry-run` calls no model, rebuilds every context and compares its size with the run's record: 20 of 20 on C, 17 of 17 on the Haiku run (graph outlines included), and 18 of 18 on `agent-v2-dev` against the sizes 8.1 read from its traces.
- **The cost estimate** printed before every replay was first $0.022 against an actual $0.051: real input tokens are about 1.6 times the characters / 4 estimate, one answer in five is revised (the context is sent again), Haiku writes about 970 output tokens with its thinking, and Jev's grounding check costs about $0.0004. Calibrated on that run, it now estimates $0.051; later runs will show how well it travels.
- **The trace check** no longer expects tool observations for graph calls that a replay carries without running (`graph_search` not in its path); every replay trace met the contract.

*Haiku against Sonnet on identical contexts* (`agent-v2-dev` against `replay-haiku-agent-v2-dev`, dev, paired):

| | Sonnet 5.5 | Haiku 5.5 | Difference (95% interval) |
|---|---|---|---|
| Correctness | 93.4 | 88.6 | −4.8 [−12.3, +1.0] |
| Fully correct | 75.0 | 70.0 | −5.0 [−20, +10] |
| Faithfulness | 92.6 | 88.7 | −3.9 [−10.0, +1.5] |
| Claims cited | 78.7 | 83.1 | +4.4 [−2.2, +10.9] |
| Answer step cost (20 questions) | $0.682 | $0.050 | about 13.5 times cheaper |
| Answer step p50 | about 3.8 s a call | 4.9 s a question | |

- The loss is concentrated in **multi-hop** (correctness 73.3 to 61.7, fully correct 1 of 4 to 0, faithfulness −9.8, clear); explanation is unchanged and lookup loses one answer. On 20 questions the overall difference is not clear. For 8.7 this makes Haiku the cost option to weigh: with it the agent's cost per question would fall from about $0.038 to about $0.007.
- **A lead for 8.8:** Haiku on the agent's full contexts (88.6) scores 10 points above the earlier Haiku run without rewrites (`agent-v2-dev-haiku-r0`, 78.4, its own searches, the same answer model). That run differs in more than the loop (its route and graph calls were fresh), so this is not yet the loop's effect, but it is larger than 8.1's recall numbers suggested.

**8.6 (done).** Context policies for the replay (`ContextPolicy` in `codegraph.evaluation.replay`, the `context:` field of a variant): `chunks: relevant` keeps the chunks the last grade labelled relevant (a pool with none stays whole), `budget_tokens` adds `partial` chunks in pool order up to a budget of chunk tokens, `test_max_lines` cuts longer test chunks to windows (±`test_window` lines, default 3) around the lines holding one of the question's terms (its BM25 tokens of five characters or more; the test's first lines always stay; the shown lines keep their file numbers and each gap becomes one `...` line), and `outline_max_entries` keeps that many entries of each graph outline and lists the rest by name. `--dry-run` now also reports the chunks kept and the essential gold groups kept, for free. `agent-v2-dev` predates 8.1, so the replay reads its labels from its Langfuse traces, as `agent-report` does.

*The grader's match* was planned as the centre of the test windows, but the grader records only a label per chunk, not the lines it matched, so the windows centre on the question's terms instead.

*Free dry runs first* (18 answered contexts, 158k tokens): relevant only keeps 126 of 271 chunks (−51% of the context) and loses 2 of 37 essential groups; a 4,000-token budget also loses 2 and saves less, so it was not run; 8,000 tokens keeps 228 chunks (−23%) and loses 1; trimming (tests over 30 lines, outlines at 12 entries) keeps every chunk and every group (−14%; tests are 39% of the chunk tokens and 19% of the cited ones).

*The rule, set before the replays:* keep the policy that cuts the most tokens while its correctness stays within 2 points of the full context on the same answer model (Haiku, `replay-haiku-agent-v2-dev`, 88.6).

*Haiku replays of `agent-v2-dev`, judged* (report in `results/agent/reports/8.6-context-policies.md`):

| Policy | Context tokens (mean) | Correctness | Fully correct | Faithfulness | Claims cited | Essential cited | Answer step $/1k | p95 s |
|---|---|---|---|---|---|---|---|---|
| all (8.5) | 8,804 | 88.6 | 70 | 88.7 | 83.1 | 82.8 | 2.53 | 11.5 |
| relevant only | 4,311 | 83.0 (−5.6 [−12.5, +1.1]) | 60 | 86.9 | 79.0 | 81.4 | 1.30 | 7.0 |
| relevant + partial to 8k | 6,772 | 86.3 (−2.3 [−7.8, +3.3]) | 70 | 88.7 | 81.5 | 81.4 | 1.75 | 6.0 |
| **trim** (tests, outlines) | 7,601 | **91.9** (+3.3 [0, +8.3]) | 75 | 88.2 | 78.0 | 82.8 | 1.87 | 6.1 |

- **Trim is the policy for D\*:** 14% less context and 26% less answer cost at no loss (its gain comes from multi_hop-009, 50 to 75, and is not clear on 20 questions). Removing whole `partial` chunks costs answers: relevant only loses explanation (95 to 83) and structural answers, and the budget loses explanation and multi-hop points, though the grader called those chunks only partly relevant. With Haiku the saving is small in dollars ($0.0007 per question); with Sonnet answering it is about 13 times larger.
- **Claims cited** falls with every policy (−1.6 to −5.1, none clear): answers on less context cite a little less of what they claim. Faithfulness is unchanged.
- **The policy runs only in the replay.** It moves into the agent's answer step when D\* is fixed (8.12), so the live agent and the replay render the same context.

*The 20-chunk merge cap (multi_hop-008).* From its trace: `add_param_to_fields` (essential) was found in round 1 and graded `partial`; in round 2 the merge ranked that round's 5 new chunks above partial ones (`pool_order`: relevant, new, partial, other) and the pool was full, so the cap cut it, with three test chunks. The answer then missed that step (correctness 66.7). The cause is the grader underrating an essential chunk together with new-before-partial ordering; on dev it cut an essential group once in 20 questions. A replay cannot test a fix (the pool is recorded after the merge), so it goes to 8.8 with the loop: partial before new, or a cap of 24 (trim frees about as many tokens as four more chunks take).

**8.7 (done).** Model and effort choices, mostly from runs already paid for.

*The answer model.* Sonnet against Haiku on identical contexts is 8.5's comparison: 93.4 against 88.6 correctness at about 13.5 times the answer step's cost. Opus was dropped (budget). Two splits were computed for free by mixing, question by question, the Sonnet answers of `agent-v2-dev` with the Haiku answers of `replay-haiku-agent-v2-dev` (same contexts):

| Answer model | Sonnet answers | Correctness | Answer step per question |
|---|---|---|---|
| Haiku for all | 0 of 20 | 88.6 | $0.0025 |
| Sonnet when the route is `both` (planned split) | 2 | 90.2 | $0.0069 |
| Sonnet when the route is `both` or `structural` | 6 | 90.2 | $0.0126 |
| Sonnet when the status is `partial` (found after looking) | 9 | 94.4 | $0.0214 |
| Sonnet for all | 20 | 93.4 | $0.0341 |

- **A route split does little:** most multi-hop questions are routed `lookup` (the misroutes 8.1 found), so `both` rarely reaches the questions where Haiku loses.
- **Every Haiku loss is on a `partial` answer** (lookup-011, multi_hop-008, multi_hop-016; multi_hop-003 gains), so Sonnet for partial answers only would match Sonnet at about 60% of its cost. This rule was chosen after seeing these 20 questions, so it is a hypothesis: 8.12 checks it on test if the budget allows, and it is not adopted on this evidence.

*Answer effort.* `haiku-trim-low` (Haiku at effort low on 8.6's trimmed contexts) against `haiku-trim`: correctness 88.0 against 91.9 (−3.9 [−8.5, 0]), explanation −11.7, faithfulness −6.0, at the same cost (the answers' thinking is short anyway) and 1.6 s faster per question (clear). By 8.6's rule (within 2 points) the answer stays at **effort medium**.

*The rewrite step* (`uv run codegraph eval rewrites --from RUN [--effort low] [--thinking disabled]`, `codegraph.evaluation.rewrite_check`): each of `agent-v2-dev`'s 28 rewrites is rebuilt from the run file (question, queries tried, graded pool with labels), written again uncached, and both the recorded and the new query go through the agent's hybrid search (top 10, no filter); a query scores the essential gold groups it adds to the pool it started from (report in `results/agent/reports/8.7-rewrites-low.md`):

| Writer | Rewrites | Essential groups added | Rewrites adding one | p50 latency |
|---|---|---|---|---|
| recorded (Haiku, effort medium, adaptive thinking) | 28 | 5 | 3 | 2.5 s |
| Haiku, effort low, thinking off | 28 | 4 | 3 | 1.3 s |

- **Low effort halves the rewrite's time** and finds about as much (one group fewer, on multi_hop-008, where it found another; a single rewrite is a sample, and no medium repeat was paid for to measure that spread). It is the candidate for D\*, confirmed only by a live run (8.12). It needs its own setting: the writer shares `DECIDER_LLM_*` with the Haiku decider, whose decisions 6.7 kept at medium.
- **Rewrites rarely add evidence:** 3 of 28 added an essential group whichever writer wrote them. That is the question for 8.8: the loop costs about 2.5 s a rewrite plus a search and a grade per round.

*Entity extraction* at effort low with thinking off (20 dev questions, against the cached medium answers): the same entities on only 8 of 20 questions (it adds names like `lifespan` and `get_db` and rewrites descriptions), at 1.2 s against 2.1 s. Entities choose the graph tools' starting points, so a change this large needs a live run to judge; **entity extraction stays at medium**.

**8.8 (done).** The loop, simulated on `agent-v2-dev`'s recorded rounds (`codegraph.evaluation.loop_sim`, `uv run codegraph eval loop-sim --from RUN --replays ...`). A setting that stops no later than the run did is exact to simulate: the loop would have stopped after an earlier grading round, with that round's pool and the status its grade gives under the setting, so its answer is the replay of that pool (`eval replay --round N --threshold T`, new in 8.8: the round's status from its `p_sufficient` against T). Thresholds above the run's 0.90 would search longer and cannot be simulated. The grid: thresholds 0.80, 0.85, 0.90; at most 0, 1 or 2 rewrites; the stop rule (stop after a round whose grade found no newly relevant chunk); an early refusal (after round 0, nothing relevant and `p_sufficient` below 0.5). Of the 30 settings' answers, 36 were not yet replayed (`--needed` lists them, each distinct question, round and status once); they were replayed with Haiku on 8.6's trimmed contexts and judged; the run's own end is `replay-haiku-trim-agent-v2-dev`. The loop's saved cost and time come from the run's steps after the stop round (a round's parallel searches count the slower). Full table in `results/agent/reports/8.8-loop-sim.md`.

| Setting (Haiku answers, trimmed contexts) | Correctness | Essential in context | Rewrites/q | Answered / partial / refused | Loop time saved/q |
|---|---|---|---|---|---|
| 0.90, 2 rewrites (the run) | 91.9 | 82.8 | 1.40 | 9 / 9 / 2 | - |
| **0.90, 1 rewrite** | **93.4** | **84.3** | 0.80 | 8 / 10 / 2 | 2.5 s |
| 0.90, 1 rewrite, early refusal 0.5 | 93.4 | 84.3 | 0.70 | 8 / 10 / 2 | 2.8 s |
| 0.90, 2 rewrites, stop rule | 90.3 | 82.8 | 1.25 | 9 / 9 / 2 | 0.5 s |
| 0.90, no rewrite | 80.9 | 72.5 | 0 | 4 / 14 / 2 | 5.7 s |
| 0.85, 2 rewrites | 90.3 | 75.5 | 0.65 | 15 / 3 / 2 | 3.0 s |
| 0.85, 1 rewrite | 88.6 | 75.5 | 0.40 | 15 / 3 / 2 | 4.0 s |
| 0.80, 2 rewrites | 90.3 | 75.5 | 0.50 | 16 / 2 / 2 | 3.7 s |

- **The first rewrite pays, the second does not.** No rewrite against two: −11.0 [−21.0, −2.7], clear; one against two: +1.5 [−5.0, +9.2] and 2.5 s saved per question [1.6, 3.5]. One rewrite also keeps more evidence: the second round is where the 20-chunk cap cut multi_hop-008's `add_param_to_fields` (8.6), so with one rewrite that cut does not happen. Per question, one rewrite wins on lookup-011 and multi_hop-008 and loses on multi_hop-003 and multi_hop-016.
- **Lower thresholds stop too early:** at 0.85 or 0.80 most questions stop after round 0 called answered, and essential groups in context fall from 82.8 to 75.5. **The threshold stays 0.90** (6.4's choice for Jev).
- **The stop rule never helps:** it stops rounds that would still have found evidence (−1.6 correctness with two rewrites, nothing with one).
- **Early refusal** refuses dev's two unanswerable questions (lookup-019, lookup-020) after round 0 instead of after two rewrites (about 7 s each), with no other change on dev. On Stage 6's graded C contexts (`results/decider/jev-*.json`, the `retrieved` sets) it refuses 3 of 5 unanswerable questions and 0 of 65 answerable ones, but 4 of 64 contexts with an essential group removed (6%): when the first search misses, a rewrite could still find the evidence, and a wrong refusal scores zero. It saves 0.3 s per question on dev for that risk, so **it is not adopted**.

*The live check* (`agent-v2-dev-haiku-rw1`: the agent with `--option max_rewrites=1`, Haiku answering, untrimmed contexts, judged; $0.063 for the run): correctness 93.8, 85% fully correct, essential in context 86.3, $3.13 per 1,000 questions, p50 6.0 s. The simulation predicted 93.4.

| `agent-v2-dev-haiku-rw1` minus | Correctness | Essential in context | Faithfulness | Cost per 1,000 | Time per question |
|---|---|---|---|---|---|
| `agent-v2-dev-haiku-r0` (Haiku, no rewrite) | +15.4 [+3.3, +29.6] | +15.2 [+3.4, +29.4] | −0.7 | +$1.15 | +1.6 s |
| `agent-v2-dev` (Stage 7's D: Sonnet, two rewrites) | +0.4 [−6.3, +6.3] | +3.4 [0, +8.3] | **−8.7 [−16.3, −1.6]** | −$35.28 | −6.2 s |

- The loop is worth its cost: the live runs agree with the simulation that one rewrite adds about 12 to 15 points over none.
- Haiku with one rewrite matches Stage 7's Sonnet agent on correctness at a twelfth of the cost and half the time, but its answers are **clearly less faithful** to the lines they cite (−8.7): Haiku states more than its citations hold. Faithfulness is read as a mean (8.3), and this gap is what the one Sonnet comparison in 8.12 has to weigh against the cost.
- **For D\*:** at most one rewrite at threshold 0.90 (with 8.6's trim and 8.7's low-effort rewrite); the agent's defaults change when D\* is fixed in 8.12.

**8.9 (done).** Live dev runs, each against `agent-v2-dev-haiku-rw1` (8.8: Jev deciding, Haiku answering, at most one rewrite) with one thing changed; report in `results/agent/reports/8.9-decider-fallback.md`.

| Run | Correctness | Fully correct | Faithfulness | Essential in context | Rewrites/q | $/1k | p50 / p95 s |
|---|---|---|---|---|---|---|---|
| Jev decider (`agent-v2-dev-haiku-rw1`) | 93.8 | 85 | 84.0 | 86.3 | 0.75 | 3.13 | 6.0 / 13.9 |
| Haiku decider (`-llm`, `DECIDER_BACKEND=llm`) | 95.5 (+1.7 [0, +5.0]) | 90 | 87.9 | 90.7 | 0.35 | 4.43 (+42%, clear) | 8.7 / 28.4 (+5.7 s, clear) |
| Jev, route fallback 0.6 (`-fb0.6`) | 93.4 (−0.4 [−6.3, +6.3]) | 80 | 88.0 | 92.2 (+5.9 [0, +17.6]) | 0.80 | 3.64 | 7.3 / 15.7 |

*Jev against the Haiku decider.* The Haiku decider changed four questions: it routed multi_hop-008 to `both` (answered, 0.67 to 1.0), refused the unanswerable multi_hop-016 (right either way), and routed explanation-008 and structural-014 differently without changing their scores. It rewrites half as often (0.35 against 0.75 a question: its sufficiency threshold is 0.80, 6.4's choice for Haiku, against Jev's 0.90). Its decisions are much slower: grading p50 1.6 s (p95 5.9 s) and the grounding check p50 3.8 s (p95 6.0 s), against Jev's 0.27 s and 0.22 s uncached (Stage 6; Jev's calls in these runs were mostly cache hits), so a question takes 5.7 s longer and costs 42% more. Route accuracy is 85.0 for both. By the rule (a gain must be clear to pay for a clear cost), **Jev stays the primary decider**; the +1.7 is one question.

*The route fallback.* The sweep on recorded route decisions (free): on the agent's dev runs a floor of 0.6 sends all three misroutes (structural-014, multi_hop-003, multi_hop-008, all routed `lookup` with confidence 0.24 to 0.56) to `both`, and widens two correct `structural` routes; on Stage 6's decisions (`results/decider/jev-*.json`) 0.6 sends 1 of 2 dev and 3 of 6 test misroutes to `both` and widens 3 and 5 correct routes, 0.7 sends 2 and 4 and widens 4 and 5. Live at 0.6, the five widened questions kept exactly their correctness: the graph search added structural-014's missing evidence, but multi_hop-003 and multi_hop-008 still had half their essential groups. Cost +$0.52 per 1,000 and +0.4 s, neither clear. **No fallback is adopted** (`AGENT_ROUTE_FALLBACK_CONFIDENCE` stays unset): the misroutes it fixes cost nothing in correctness here.

*A noise floor, at last.* The fallback run left 15 questions' routes unchanged, so on them it repeats `agent-v2-dev-haiku-rw1` (the decisions cached, the planner and the answer fresh): 3 of 15 answers scored differently (lookup-011 +50, explanation-008 −25, multi_hop-016 −33), a mean difference of −0.6 and a mean absolute difference of 7.2 points a question. Differences of 2 points or so on 20 questions are noise.

*Graph routes without entity extraction* (`--option extract_entities=false`, new in 8.9: the planner gets the question alone and resolves names with its tools; run on the 6 dev questions routed to the graph, $0.034): the four structural questions are unchanged (graph recall against Stage 5's hand plans the same on all four), but on multi_hop-009 the planner made 8 calls instead of 4 and lost an essential group (0.67 correctness), and multi_hop-016's answer lost points. None of the six got faster: the 2 s the extraction takes (8.7, uncached) went into the planner's extra calls. **Entity extraction stays.**

**8.10 (done).** The test chunks end to end: two live dev runs against `agent-v2-dev-haiku-rw1` (search everything, unweighted), each changing one thing: `--option apply_test_policy=true` (the router's decided policy as a filter) and `--option test_weight=0.85` (new in 8.10: hybrid search scores test chunks times the weight, Stage 3's soft weight; `--option` now parses it as a number). Report in `results/agent/reports/8.10-test-policy.md`.

| Run | Correctness | Fully correct | Faithfulness | Essential in context | Context tokens | $/1k | p50 s |
|---|---|---|---|---|---|---|---|
| Everything, unweighted (`agent-v2-dev-haiku-rw1`) | 93.8 | 85 | 84.0 | 86.3 | 7,785 | 3.13 | 6.0 |
| The decided filter (`-policy`) | 86.1 (−7.8 [−17.1, 0]) | 70 | 85.6 | 85.8 | 7,014 | 3.88 | 9.6 |
| Test chunks at 0.85 (`-tw0.85`) | 80.7 (−13.2 [−24.0, −3.3]) | 65 | 88.1 | 86.3 | 7,291 | 3.84 | 8.6 |

- **Neither helps; the defaults stay** (no filter, test chunks unweighted), as Stage 6 found on retrieval alone. Both runs cost more and took longer (+$0.7 per 1,000 and about +1 s a question, clear), and their contexts shrank only 6 to 10%.
- **What the losses are made of.** Two are real: the unanswerable lookup-020 is no longer refused under either setting (the reweighted pools held `partial` chunks, so it was answered `partial`, judged half right), and with the weight explanation-002 lost half its essential groups. The rest (lookup-011, multi_hop-008 and -016, explanation-008) changed with the same evidence in context, which is the answer noise 8.9 measured (7.2 points a question); the −13.2 is therefore larger than the weight's true effect, but its sign is not in doubt with the real losses above.

**8.11 (done).** Three changes to the retrieval steps, each against `agent-v2-dev-haiku-rw1`; report in `results/agent/reports/8.11-retrieval-steps.md`. New: `--option rerank_depth=N`; `AGENT_PLANNER_CACHE` (the graph planner's system prompt carries Anthropic's `cache_control`, which caches the tool definitions and the system prompt before it; off by default until D\* is fixed); `--concurrency N` on `eval agent` and `eval pipeline` (the questions run in worker threads: Langfuse's experiment runner awaits a synchronous task in its event loop, so its `max_concurrency` alone ran them one by one; the hybrid search holds a lock around the search and the Voyage counters it reads each question's cost from, and the SQLite caches hold one around their connection).

| Run | Correctness | Essential in context | Planner input tokens (uncached / cache read / written) | $/1k | Run wall time |
|---|---|---|---|---|---|
| Rerank 50, one at a time (`agent-v2-dev-haiku-rw1`) | 93.8 | 86.3 | 132,059 / 0 / 0 | 3.13 | 138 s |
| Rerank 25 (`-rd25`) | 83.8 (−10.0 [−20.0, −1.7]) | 81.4 | 132,675 / 0 / 0 | 3.48 | 156 s |
| Planner cache, 4 at a time (`-pcache-c4`) | 89.2 (−4.6 [−12.5, 0]) | 86.3 | 11,997 / 125,118 / 5,958 | 2.34 | 36.5 s |

- **Rerank depth stays 50.** At 25, three questions lost evidence the reranker would have lifted from ranks 26 to 50 (explanation-002 and -008 lost essential groups; the unanswerable lookup-020 lost its refusal, as with 8.10's weight), and it saved nothing: rerank-3 is priced per token and the cost fell by $0.0001 a question.
- **The planner's prompt cache works and is kept for D\*.** The fixed prefix (about 6,000 tokens: the seven tools' definitions and the system prompt) was written once and read on 21 of 22 planner calls, so the graph search's cost fell from $0.0008 to $0.0003 a question (−63%) and the run's from $3.13 to $2.34 per 1,000 (−$0.78, clear; part of that is hybrid searches whose Voyage calls were cached from the earlier runs, so the planner's share is about $0.5). The two questions that scored lower changed for other reasons: explanation-008 is routed `lookup` (no planner call), and multi_hop-016 made the same tool calls; both are the questions 8.9's noise measurement saw flip.
- **Concurrency is kept for evaluation runs** (`--concurrency 4`): the 20 questions took 36.5 s instead of 138 s (3.8 times faster), and each question's own time did not grow (their sum 122.5 s against 137.9 s). Per-question latency is still reported per question, so the numbers stay comparable; runs that measure latency for a decision keep `--concurrency 1`.
- **Infrastructure note.** Docker had stopped overnight; on restart a second, older Langfuse stack's Redis (`langfuse-redis-1`) took host port 6379 first and this project's Langfuse (`job-agent-langfuse`) lost its own Redis, so every API call timed out. With the user's approval its restart policy was set to `no` and it was stopped, and `job-agent-langfuse-redis-1` was started and attached to its network as `redis`.

**8.12 (done).** *D\*, the final configuration*, is now the agent's default (8.6 to 8.11's choices; every other setting as in Stage 7):

| Setting | Stage 7 | D\* | From |
|---|---|---|---|
| Rewrites at most (`AGENT_MAX_REWRITES`) | 2 | **1** | 8.8 |
| Sufficiency threshold (Jev) | 0.90 | 0.90 | 8.8 |
| Answer context: long test chunks (`AGENT_CONTEXT_TEST_MAX_LINES`, `_TEST_WINDOW`) | whole | **cut to windows: over 30 lines, ±3 around the question's terms** | 8.6 |
| Answer context: graph outlines (`AGENT_CONTEXT_OUTLINE_MAX_ENTRIES`) | whole | **12 entries, the rest by name** | 8.6 |
| Query rewrite (`WRITER_REWRITE_EFFORT`, `_THINKING`) | Haiku, medium, adaptive | **Haiku, low, no thinking** (its own query writer; entity extraction keeps `DECIDER_LLM_*`) | 8.7 |
| Planner prompt cache (`AGENT_PLANNER_CACHE`) | off | **on** | 8.11 |
| Decider, route fallback, test policy, test weight, rerank depth, entities | Jev, none, off, 1.0, 50, on | unchanged | 8.9 to 8.11 |
| Answer model (`ANSWER_LLM_MODEL`, `ANSWER_LLM_FALLBACKS`) | Sonnet 5.5, server-side fallback | **Haiku 5.5, no fallback** (the user's decision, 2026-12-16; Sonnet 5.5 the high-faithfulness option) | 8.7, 8.12 |

The trim moved from the replay into the agent (`codegraph.agent.context`, used by both, and `SourceLines` shows a chunk's `line_windows` itself), and applies in `generate` for the agent and the pipeline baselines alike, so C on test has the same answer step. A bug found on the way: the run file's configuration could not hold the new `ContextTrim` (the first dev check ran and was lost at the write); `jsonable` now handles dataclasses, with a test.

*The test split* (50 questions, Haiku answering, judged; `pipeline-c-rerank50-v2-test-haiku` and `agent-v2-test-dstar-haiku`; report in `results/agent/reports/8.12-final.md`):

| Category | n | C correctness | D\* correctness | Difference | C essential in context | D\* essential in context |
|---|---|---|---|---|---|---|
| explanation | 13 | 84.6 | 97.4 | +12.8 [−5.1, +35.9] | 83.3 | 86.4 |
| lookup | 14 | 100.0 | 100.0 | 0 | 100.0 | 100.0 |
| multi_hop | 12 | 68.1 | 78.6 | **+10.6 [+2.8, +20.0]** | 46.5 | 63.2 (+16.7, clear) |
| structural | 11 | 84.5 | 88.2 | +3.6 [−5.5, +16.4] | 82.9 | 94.7 |
| **all** | **50** | **84.9** | **91.6** | **+6.7 [+0.9, +13.6]** | **78.9** | **86.5 (+7.6, clear)** |

| All 50 | C | D\* |
|---|---|---|
| Fully correct | 74.0 | 76.0 |
| Faithfulness (mean) | 86.2 | 87.4 |
| Claims cited | 80.6 | 83.8 |
| Essential groups cited | 78.2 | 86.5 (+8.3, clear) |
| Citations on gold lines | 53.4 | 55.0 |
| Route accuracy | 54.0 (fixed `lookup`) | 86.0 |
| Rewrites / tool calls a question | 0 / 0 | 0.68 / 1.72 |
| Answer context (tokens) | 4,748 | 6,667 |
| Cost per 1,000 questions | $1.82 | $3.31 |
| p50 / p95 latency | 4.6 / 6.5 s | 7.5 / 15.7 s |
| Unanswerable questions refused | 0 of 2 | 1 of 2 |

- **The agent beats the one-search pipeline on held-out questions**, with the same answer model and answer step: +6.7 correctness overall (clear), carried by multi-hop (+10.6, clear: it finds 16.7 points more of the essential evidence) and explanation; lookup is solved by both. It costs $1.49 more per 1,000 questions and 3.9 s more a question (both clear), most of it on the structural and multi-hop questions that use the graph and the rewrite.
- **Test agrees with dev** (8.4 on dev with Sonnet: D over C +7.75, not clear on 20 questions): on 50 questions the gain is clear.

*The one Sonnet comparison* (dev, 20 questions, judged; `agent-v2-dev-dstar-sonnet`):

| Dev | C (8.4, Sonnet) | D, Stage 7 (Sonnet) | D\* (Sonnet) | D\* (Haiku) |
|---|---|---|---|---|
| Correctness | 85.7 | 93.4 | 89.4 | 89.2 |
| Fully correct | 70 | 75 | 80 | 75 |
| Faithfulness (mean) | 89.5 | 92.6 | 92.3 | 87.0 |
| Essential in context | 75.5 | 82.8 | 81.9 | 86.3 |
| Cost per 1,000 questions | $26.54 | $38.40 | $25.47 | $2.53 |
| p50 / p95 latency | 4.9 / 8.7 s | 13.9 / 22.2 s | 4.9 / 12.4 s | 6.3 / 14.3 s |

- **D\* against Stage 7's D, both Sonnet:** correctness −4.0 [−12.3, +2.0] (not clear), faithfulness the same, **34% cheaper and twice as fast** (−$12.93 per 1,000 and −7.0 s a question, both clear). The correctness gap is three multi-hop questions whose searches found less this time (multi_hop-009's essential groups in context 0.75 to 0.25, multi_hop-008 0.5 to 0.25), not the answer step: the same configuration with Haiku answering found multi_hop-009's evidence and scored it 1.0. Multi-hop retrieval varies from run to run, and 20 questions cannot separate that from a change.
- **Sonnet against Haiku in D\*:** the same correctness (89.4 against 89.2, +0.2 [−13.0, +10.3]), Sonnet more faithful (+5.3 [−0.6, +12.0]; 8.8 measured +8.7, clear), at ten times the cost ($25.47 against $2.53 per 1,000) and 0.8 s faster.
- **The answer model is a cost decision, not settled by the data:** Haiku matches Sonnet on correctness wherever they were compared (8.5, 8.8, here) but is clearly less faithful to its citations; Sonnet costs ten times as much. **Decided (the user, 2026-12-16): Haiku 5.5 is the default answer model** (`ANSWER_LLM_MODEL=claude-haiku-5-5`, `ANSWER_LLM_FALLBACKS=none`, in the settings and `.env.example`); Sonnet 5.5 is documented as the high-faithfulness option (`ANSWER_LLM_MODEL=claude-sonnet-5-5 ANSWER_LLM_FALLBACKS=default`). D\*'s test numbers above are therefore the default agent's.
- Every run met the trace contract (100%), and each is a Langfuse experiment with its scores.

**8.13 (done).** `uv run codegraph eval gate` (`codegraph.evaluation.gate`) checks the committed run files named in `evals/fastapi-0124309/gate.yaml`, reading files only (no secrets, no services), and is a CI step after the unit tests. For each run:
- **It is a run of this code.** Its prompt versions (agent, decider), its configuration (`AgentConfig` and `AgentOptions` as the settings give them) and, from 8.13, the settings a run depends on beyond those (`recorded_settings`: the decider backend and models, every model's effort and thinking, the rewrite's own effort, the answer's fallback, the embedding and reranker models, the retrieval configuration), now recorded in every run file's `config.settings`, must equal the code's, key by key; it was scored on the frozen dataset (the manifest's hash), the whole split, by the current judge (`judge-v1`) on the committed key points (their digest), with no question the judge failed on. A pull request that changes the agent therefore fails the gate until it commits a fresh run and names it here. A run from before 8.13 has no `settings` block: that is a warning, not a failure (the gated run, `agent-v2-test-dstar-haiku`, is one; the next committed run will carry it).
- **It is good enough.** Thresholds on the run's numbers, 8.12's test results minus a noise margin of about 5 to 7 points (8.9's repeat moved a question 7.2 points; multi-hop retrieval varies between runs): correctness ≥ 0.86 (measured 0.916), faithfulness ≥ 0.82 (0.874), essential groups in context and cited ≥ 0.80 (0.865), route accuracy ≥ 0.80 (0.86), the trace contract met on every question, cost ≤ $5.00 per 1,000 questions ($3.31).

It passes on the committed run (configuration hash `de168aa7cf46`, run and code the same), also in a clean copy with no `.env` and an empty environment, as CI runs it, and fails with the differing keys named when the configuration changes (for example `AGENT_MAX_REWRITES=2`: `config.options.max_rewrites: 1 in the run, 2 in the code`). Unit tests cover a passing run, every kind of mismatch (prompt version, configuration, a setting outside `AgentConfig`, a field the run lacks, dataset, split size, judge version, judge failures, an unjudged run), a threshold missed, a missing run file, and the committed gate on the committed runs with the code's defaults. No API was called ($0).

