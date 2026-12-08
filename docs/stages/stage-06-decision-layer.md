# Stage 6: The decision layer

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
The `Decider` interface with its **Jev** (TypeSafe, `langchain-typesafe`) and **Haiku structured-output** implementations, covering:
- the router (lookup, structural or both, with confidence)
- the context relevance grader
- metadata filter selection
- the grounding check

Haiku also handles entity extraction and query rewriting, because Jev does not generate text.

Metadata filter selection includes **when to include test chunks**, starting from the default that Stage 3's test-chunk experiment picks.

**Measured on its own:** route accuracy, filter accuracy, agreement between the grader and hand labels, and latency and cost for each implementation.

## Done when
Both implementations pass the same tests and can be switched in configuration.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
