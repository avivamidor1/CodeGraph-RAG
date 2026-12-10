# Stage 8: Full evaluation and experiments

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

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

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
