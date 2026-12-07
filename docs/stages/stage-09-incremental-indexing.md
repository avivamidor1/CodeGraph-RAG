# Stage 9: Incremental indexing

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
Save the last indexed commit, then use `git diff` to find changed files. For each file, compare chunk hashes so that only changed chunks are embedded again, and delete or add chunks as needed. In the graph, rebuild the changed file's nodes, then re-resolve references in files that depend on it. Run it with `uv run codegraph index --update`, and optionally from a GitHub Action.

## Done when
A CI test shows an incremental update matches a full rebuild exactly, and the time and embedding savings are measured.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
