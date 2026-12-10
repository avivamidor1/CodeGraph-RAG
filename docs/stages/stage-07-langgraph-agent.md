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

## What Stage 6 leaves for this stage
- **The decisions:** `codegraph.decider.make_decider(settings, langfuse=...)` returns a `Decider` (Jev, falling back to Haiku): `plan(question)` gives `route` (`lookup`, `structural`, `both`) and `tests` (`include`, `exclude`, `only`), each with a confidence and, from Jev, label probabilities; `grade_context(question, documents)` grades each chunk (`relevant`, `partial`, `irrelevant`) and gives `sufficient` with its yes probability; `check_grounding(question, answer, documents)` gives a verdict per sentence (citations stay in their sentence). Documents are the `Document`s both routes return (a chunk found twice is graded once). Every result carries `meta`: backend, reported model, cost, time, cached, `fallback_from`.
- **The text steps:** `make_query_writer(settings, resolver=...)` (always Haiku): `extract_entities(question)` (names resolved on the code graph without search, as resolved, tie or not found; descriptions left for the graph tools' search) and `rewrite_query(question, grade, previous_queries)` (a new query, and an `entity` for graph tools when one is clear).
- **Thresholds from Stage 6's dev split:** sufficient when the yes probability is at least **0.90** for Jev (**0.80** for Haiku; at 0.5 both call most incomplete contexts sufficient); a sentence is supported at **0.50**. Use the probability, not the label, for sufficiency.
- **Not applied by default:** the test policy. It hid answers that sit in the tests on test questions that do not ask about them (C's recall@10 78.9 to 77.2 with Jev's choices), so the agent searches everything; record the decision in the trace, and Stage 8 compares applying it.
- **The rewrite loop should add, not replace:** on Stage 6's 7 dev misses, the rewritten query alone raised recall@10 from 0.405 to 0.446, but keeping both searches' top 10 raised it to 0.583.
- **Errors:** a `DeciderError` reaches the caller only when every backend failed; the agent should treat it as a failed step in the trace, not guess a decision. Haiku with adaptive thinking ran out of its 4,096 output tokens once on test, on a grounding check with a long context.
- **Tracing:** each decision is already a `decide.*` span (the writer's `write.*`) with a `generation` per model request; neither goes through LangChain models, so the LangChain handler will not record them twice.

## Done when
The agent answers all question types end to end with complete traces.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
