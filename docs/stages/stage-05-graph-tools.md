# Stage 5: Graph retrieval tools

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
Entity resolution (exact name match first, with hybrid search as a fallback to find starting nodes). The traversal tools `get_callers`, `get_callees`, `get_impact` and `get_path`, each limited in depth. Node IDs are turned back into chunks, and an outline of the path is built for the LLM. The tools are exposed as LangChain tools.

## What Stage 4 leaves for this stage
- **The graph:** `data/graph/fastapi-0124309.graph.json`, built by `uv run codegraph graph build` (builder version 3), loaded with `codegraph.graph.show.load_graph(settings)`, which refuses a graph built from other chunks.
- **The `GraphStore` interface** (`codegraph.graph.store`): `node(id)`, `find_nodes(name)` (exact qualified name, else every node with that short name: the start of entity resolution), `nodes(kind)`, `edges(type)`, `out_edges` and `in_edges` filtered by edge types and a minimum confidence, `chunk_ids(id)` (every `#partN` of a node, the way back to chunks), and `fingerprint`. Traversals are this stage's to write; the NetworkX graph is `store.graph` if an algorithm needs it.
- **Each edge's sites:** line, rule, confidence, and for CALLS a context (`body`, `decorator`, `signature`, `class_body`, `module`). Calls in signatures are mostly `Doc(...)` and `Depends(...)`; callers and callees should usually count `body`, `decorator` and `module` sites only.
- **Confidence filter default: medium.** High and medium were all correct in Stage 4's sample (19/19 CALLS); low was 9 of 10, and its error is the name-only fallback's kind (a file's `read` sent to `UploadFile.read`). Expose the filter so the agent can ask for low when medium finds nothing.
- **Known gaps:** about 14% of library calls are unresolved (two-step chains such as `request.scope.get`, values from calls or unpacking, stored callables such as `dependant.call`); a method found on an External base is assumed to exist there; External nodes have no bases, so MROs stop at them.

## Done when
The tools return correct, traced results on the structural questions from the dataset.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
