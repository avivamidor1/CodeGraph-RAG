# Stage 3: Hybrid retrieval and retrieval evaluation

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
Index the chunks in Qdrant (voyage-code-4 dense vectors, plus BM25 as sparse vectors or in memory), then add RRF fusion, the Voyage rerank-3 reranker and metadata filters, all as LangChain components and traced in Langfuse. Build the retrieval evaluation harness (recall@k and MRR, per category).

**Experiments:** A (vector only), B (hybrid), C (hybrid plus reranker), and **the context header on versus off**. Optional: voyage-code-4 versus the local Qwen3-Embedding-0.6B.

## Done when
A first results table exists.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
