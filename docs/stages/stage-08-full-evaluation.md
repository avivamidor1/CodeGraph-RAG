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

## Done when
The final results tables are complete, with experiments recorded in Langfuse.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
