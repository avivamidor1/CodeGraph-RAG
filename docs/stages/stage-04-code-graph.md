# Stage 4: Building and validating the code graph

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
The three-pass builder (definitions, imports, references) with resolution rules, confidence levels on edges, External nodes for code outside the repo, and REFERENCES edges for `Depends`. The graph is saved to a file and sits behind the `GraphStore` interface (NetworkX).

**Validation:** edge precision on 50 hand-checked edges, and the unresolved-call rate broken down by reason. Optionally, upgrade low-confidence resolution with **Jedi** and report precision before and after.

## Done when
The graph's quality is measured and documented.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
