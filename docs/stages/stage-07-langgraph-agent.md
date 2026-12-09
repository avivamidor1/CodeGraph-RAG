# Stage 7: The LangGraph agent

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
The agent connects everything:
`route → hybrid / graph / both → grade_context → rewrite_query (at most 2 loops) → generate (with required file:line citations, and a refusal when the context is insufficient) → grounding_check`

Every node is a Langfuse span carrying its decision, confidence, chunk IDs, tokens and cost.

## What Stage 5 leaves for this stage
- **The graph tools:** `codegraph.graph.tools.GraphToolkit.from_settings(settings, langfuse=...)`, whose `tools()` are seven LangChain `StructuredTool`s (`find_entity`, `get_callers`, `get_callees`, `get_subclasses`, `get_bases`, `get_impact`, `get_path`), and whose `call(tool, **arguments)` runs one without LangChain. Each returns `content_and_artifact`: the outline (content) and the chunks as `Document`s (artifact) with the hybrid retriever's metadata keys plus `retrieval: "graph"` and `graph` (the facts that brought each chunk in), so the graph route's chunks can be merged with the hybrid route's and graded together. Code is not in the content; it is in the artifact, for the generate step.
- **Names:** the tools resolve names themselves, from a short name, a dotted name or a description; a tie or an unknown name comes back as content listing the candidates, not as an exception. Entity extraction from the question is Stage 6's.
- **Tracing:** every tool call is already one Langfuse observation of type `tool` (input: the arguments; output: the resolution, the result's nodes and counts, the chunk ids, the outline's size and the time). Langfuse's LangChain handler also records tool runs: this stage decides which of the two keeps the record, so each call is recorded once.
- **Measured in Stage 5** with hand-written plans: test essential recall 97.7 on the structural questions. What the agent's own planning loses (wrong tool, wrong name, missing filter) is this stage's and Stage 8's to measure.

## Done when
The agent answers all question types end to end with complete traces.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
