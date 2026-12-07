# Stage 7: The LangGraph agent

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
The agent connects everything:
`route → hybrid / graph / both → grade_context → rewrite_query (at most 2 loops) → generate (with required file:line citations, and a refusal when the context is insufficient) → grounding_check`

Every node is a Langfuse span carrying its decision, confidence, chunk IDs, tokens and cost.

## Done when
The agent answers all question types end to end with complete traces.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
