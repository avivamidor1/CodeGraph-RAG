# Stage 8: Full evaluation and experiments

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
- **End-to-end metrics:** correctness, faithfulness, citation accuracy, and agent path metrics (route accuracy, tool use, number of loops)
- **Experiment D:** the full agent with graph tools, compared with A, B and C, **reported per question category**
- **Jev against the LLM decider:** accuracy, p50 and p95 latency, cost per 1,000 queries, and whether falling back to both routes on low confidence helps
- **Optional:** Jev as a reranker compared with Voyage rerank-3
- **Checking the LLM judge:** compare it with your own grading on about 20 answers and report how often you agree
- **CI regression gate:** a pull request fails if scores fall below a threshold

## Done when
The final results tables are complete, with experiments recorded in Langfuse.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
