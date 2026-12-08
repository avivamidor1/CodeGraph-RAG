# Stage 6: The decision layer

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
The `Decider` interface with its **Jev** (TypeSafe, `langchain-typesafe`) and **Haiku structured-output** implementations, covering:
- the router (lookup, structural or both, with confidence)
- the context relevance grader
- metadata filter selection
- the grounding check

Haiku also handles entity extraction and query rewriting, because Jev does not generate text.

Metadata filter selection includes **when to include test chunks**, starting from the default that Stage 3's test-chunk experiment picked (3.8): **test chunks included, with no weighting**. On the test split, leaving tests out unless the question is about tests (the gold label used as a perfect filter) gained 1.2 points of recall@10 on the 41 questions not answered from tests and lost 19 on the 7 that are, three of which do not ask about tests at all. So the filter should leave tests out only when the question is clearly about library code, not whenever it is not about tests. A soft weight of 0.85 on test chunks cost nothing measurable and cut their share of the top 10 from 27% to 10%; Stage 8 compares it end to end.

**Measured on its own:** route accuracy, filter accuracy, agreement between the grader and hand labels, and latency and cost for each implementation.

## Done when
Both implementations pass the same tests and can be switched in configuration.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
