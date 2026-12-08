# Stage 3: Hybrid retrieval and retrieval evaluation

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
Index the chunks in Qdrant (voyage-code-4 dense vectors, plus BM25 as sparse vectors or in memory), then add RRF fusion, the Voyage rerank-3 reranker and metadata filters, all as LangChain components and traced in Langfuse. Build the retrieval evaluation harness (recall@k and MRR, per category).

**Experiments:** A (vector only), B (hybrid), C (hybrid plus reranker), **the context header on versus off**, and **how to handle test chunks** (below). Optional: voyage-code-4 versus the local Qwen3-Embedding-0.6B.

**Test chunks (planned in Stage 1).** The index holds 6,485 test chunks against 701 library chunks, and some single tests split into dozens of near-identical parts (`test_openapi`: 79 parts of OpenAPI JSON). Compare, per question category and split by "answer is in tests" versus not:
1. all chunks, no special handling (the baseline);
2. tests left out by default (`source_kind != test`), included only for questions about tests (with the gold label standing in for the Stage 6 filter decision);
3. separate quotas: the top results from library code and docs plus a small fixed number from tests (for example 8 + 2), reranked together;
4. test chunks' scores multiplied by a factor below 1 before fusion.

The winner becomes the default that Stage 6's filter decision starts from. If test noise still hurts after this, a fallback is to change chunking for repetitive tests (merge or cap near-identical parts, or embed only a skeleton).

## Done when
A first results table exists.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
