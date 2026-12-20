# CodeGraph RAG

Ask questions about a Python codebase and get answers grounded in the code, with `file:line` citations.

CodeGraph RAG combines two kinds of retrieval:

- **Hybrid search** over code chunks (one chunk per function, method or class, cut with tree-sitter): BM25 keyword search plus `voyage-code-4` embeddings, merged with reciprocal rank fusion and reranked with Voyage `rerank-3`.
- **A code knowledge graph** built by static analysis (no LLM): which function calls which, imports, inheritance. It answers structural questions that similarity search misses, such as *"who calls `solve_dependencies()`?"* or *"what breaks if I change `APIRoute`?"*.

A LangGraph agent routes each question, retrieves, checks that the context is relevant, and writes a cited answer. The routing and grading decisions use [Jev](https://docs.typesafe.ai), a decision model, with a Claude Haiku fallback. Every step is traced in Langfuse, and every design choice is measured against an evaluation dataset.

The target codebase is [FastAPI](https://github.com/fastapi/fastapi), pinned to release `0.165.2`.

> **Status:** Stages 0–9 of 13 done: foundations, parsing and chunking, the evaluation dataset, hybrid retrieval with its evaluation, the code graph with its validation, the graph retrieval tools, the decision layer, the LangGraph agent, the full evaluation, and incremental indexing, each measured. See [the plan](docs/HLevelP.md) and [progress](CLAUDE.md#progress).

## Stack

| Part | Choice |
|---|---|
| Parsing and chunking | tree-sitter |
| Vector store | Qdrant |
| Embeddings, reranker | Voyage `voyage-code-4`, `rerank-3` |
| Code graph | NetworkX |
| Orchestration | LangChain, LangGraph |
| Decisions (routing, grading, grounding) | Jev (TypeSafe), Claude Haiku 5.5 as the fallback |
| Answers | Claude Haiku 5.5 (Sonnet 5.5 as the more faithful option) |
| Tracing and evaluation | Langfuse (self-hosted) |
| Tooling | uv, ruff, pytest, GitHub Actions |

## Quick start

**Prerequisites:** [uv](https://docs.astral.sh/uv/), Docker, a running Langfuse instance, and API keys for Anthropic, Voyage AI and TypeSafe. uv installs Python 3.12 for you.

```bash
uv sync                          # install dependencies
cp .env.example .env             # then fill in the keys
docker compose up -d qdrant      # start Qdrant on localhost:6335
uv run codegraph doctor          # check every service
uv run codegraph repo clone      # fetch FastAPI at the pinned release
uv run codegraph chunk           # chunk it into data/chunks/
uv run codegraph index --dry-run # what embedding the chunks would cost (about $0.41, inside Voyage's free tokens)
uv run codegraph index           # embed and build the Qdrant collection
uv run codegraph graph build     # build the code graph into data/graph/ (about 3 seconds)
uv run codegraph ask "Which functions call solve_dependencies?"
```

**The demo stack** (Stage 10: Qdrant, the API and the UI in containers, with Langfuse on the host): write a serving bundle of a served collection, then bootstrap and start it.

```bash
uv run codegraph serve bundle --collection codegraph_serve   # into data/serve/
uv run codegraph serve init      # ./secrets from .env, the served index (priced first), checks
docker compose up -d --build     # then open http://127.0.0.1:8080
```

`codegraph doctor` makes one cheap call to each service and prints a pass, warn or fail line for each:

```
PASS  qdrant         v1.20.3 at http://localhost:6335, 2 collection(s)
PASS  qdrant-index   'codegraph_chunks': 10160 points, voyage-code-4 (1024 dims), commit 0124309
PASS  graph          9,151 nodes, 26,666 edges, from the current chunks
PASS  langfuse       keys accepted at http://localhost:3000
PASS  anthropic      key valid; models: claude-haiku-5-5 (Claude Haiku 5.5), claude-sonnet-5-5 (Claude Sonnet 5.5)
PASS  voyage-embed   voyage-code-4: 1024-dim vector (17 tokens)
PASS  voyage-rerank  rerank-3: top score 0.84
PASS  jev            model jev-1.14.0: route=structural (confidence 0.98)
```

## Commands

| Command | What it does |
|---|---|
| `uv run codegraph doctor` | Checks Qdrant (and that the index matches the chunks), the code graph (built from the current chunks), Langfuse, Anthropic, Voyage and Jev |
| `uv run codegraph repo clone` | Checks out the target repo at the pinned tag and verifies the commit |
| `uv run codegraph trace test` | Sends one test trace to Langfuse and prints its link |
| `uv run codegraph chunk` | Chunks the pinned repo into `data/chunks/` (traced in Langfuse; `--no-trace` to skip) |
| `uv run codegraph chunk --check` | Chunks, then validates the chunks against the repo and Python's own `ast` |
| `uv run codegraph index` | Embeds the chunks and builds the Qdrant collection (`--dry-run` prints the cost first; `--recreate` rebuilds; `--reference-bm25` builds only the collection for Qdrant's own BM25, a comparison row) |
| `uv run codegraph index --update --to REF --collection NAME` | Moves an index, its chunks and its code graph to a newer commit, embedding only what changed (see [Incremental indexing](#incremental-indexing)); `--dry-run` prints the plan and its cost, `--no-cache` measures real cost and time, `--refresh-bm25` re-encodes every sparse vector |
| `uv run codegraph index --rebuild --at REF --collection NAME` | A full chunk, index and graph build at a release, the reference an update is compared with (`--bm25-from C` uses another collection's BM25 averages); never the evaluation index |
| `uv run codegraph index --compare A B` | Compares two collections point by point: payloads, all four vectors (dense bit for bit unless `--dense-tolerance`), metadata, and the top 50 of the dev questions (`--queries none` to skip); exits 1 if they differ |
| `uv run codegraph graph build` | Builds the code graph into `data/graph/`: the graph, its stats and its unresolved calls (traced in Langfuse; `--no-trace` to skip). `--check` validates it file by file against Python's own `ast` and checks that a second build is byte-identical |
| `uv run codegraph graph show NAME` | A node's edges in and out, by type, with confidence, rule and the source line of each site (`--type`, `--min-confidence`); `NAME` is a qualified name or a short one such as `get` |
| `uv run codegraph graph query TOOL NAME` | Runs one graph tool (`find_entity`, `get_callers`, `get_callees`, `get_subclasses`, `get_bases`, `get_impact`, `get_path NAME --to TARGET`) and prints its outline and chunk ids; `--depth`, `--min-confidence`, `--context`, `--source-kind`, `--within`, `--limit`, `--no-references`, `--no-search`, `--no-trace` |
| `uv run codegraph graph sample` | Draws the stratified sample of 50 edges for hand labeling (seed 4); never overwrites a labeled sample |
| `uv run codegraph graph precision` | Edge precision from the labeled sample, scored against the current graph, with intervals |
| `uv run codegraph graph runtime-check` | Compares every library INHERITS edge and imported name with the running FastAPI, in a throwaway uv environment with FastAPI's own dependencies |
| `uv run codegraph graph unresolved` | Unresolved calls by source kind and reason, the most frequent ones, a review sample, and the Jedi decision |
| `uv run codegraph eval build` | Builds `evals/fastapi-0124309/v1.jsonl` from `questions.yaml` and the chunks (refuses to change a frozen version) |
| `uv run codegraph eval check` | Checks every question against the chunks and prints the mix; `--strict` also fails on unmet targets |
| `uv run codegraph eval split` | Assigns dev or test to questions without a split (stratified by category, seed 2) |
| `uv run codegraph eval freeze` | Records the items file's sha256 in `v1.manifest.json` after a strict check |
| `uv run codegraph eval upload` | Uploads the frozen version to Langfuse, reads it back and compares it item by item |
| `uv run codegraph eval generate` | Drafts candidate questions with Claude (`DATASET_LLM_MODEL`); `--dry-run` shows the seeds. Not used for v1 |
| `uv run codegraph eval retrieval --config NAME` | Runs a named configuration from `retrieval-configs.yaml` over a split (`--split dev`, the default, or `test`), scores it and saves the run; a Langfuse experiment on the dataset. `--no-cache` measures real latency and cost |
| `uv run codegraph eval graph-tools` | Runs the hand-written tool-call plans (`graph/tool-plans-v1.yaml`) on the structural questions of a split (`--split dev`, the default, or `test`), scores them next to configuration C, checks entity resolution, and saves the run; a Langfuse experiment on the dataset |
| `uv run codegraph eval decider-gold` | Derives the test-policy gold for the decision layer's filter from the frozen dataset (`--check` fails if the committed file differs) |
| `uv run codegraph eval decider-sets` | Builds and checks the context grader's and grounding check's labeled sets (`--fetch` retrieves C's rankings for the unanswerable questions once; `--check` validates every file and hand label) |
| `uv run codegraph eval decider --backend jev\|llm` | Runs one decision backend alone on every decision of a split (`--split dev`, the default, or `test`), scores it and saves the run; a Langfuse experiment on the dataset. `--filter-recall` also reruns configuration C with each chosen test policy; `--tag` names a repeat run; `--no-cache` measures real latency |
| `uv run codegraph ask "QUESTION"` | Answers a question with the agent: the answer with its citations (each checked against the context), status, grounding, route, the nodes it went through, its graph tool calls, cost and the Langfuse trace link. `--show-context`, `--json`, `--max-rewrites N`, `--no-trace` |
| `uv run codegraph eval agent` | Runs the agent on a split (`--split dev`, the default) as a Langfuse experiment, saves each answer with its path and cost, reads every trace back to check it against the trace contract, and prints the path metrics. `--question ID`, `--tag`, `--no-cache` (real cost and latency), `--no-trace` |
| `uv run codegraph eval decider-report` | Compares the backends' saved runs of a split, with label flips between repeated runs |
| `uv run codegraph eval retrieval-compare A B` | Paired differences between two saved runs per metric and category, with 95% bootstrap intervals |
| `uv run codegraph eval retrieval-misses --config NAME` | For each essential evidence group a run missed in its top 10: where it ranked in each list, and what filled the top 10 |
| `uv run codegraph eval retrieval-table` | A Markdown table of every saved run of a split, built from the run files alone |

All `eval` commands are traced in Langfuse; pass `--no-trace` to skip.

## Chunking

`uv run codegraph chunk` turns the pinned repo into about 10,000 chunks in about a second and writes two files:

- `data/chunks/fastapi-0124309.jsonl`: one chunk per line;
- `data/chunks/fastapi-0124309.stats.json`: counts and token sizes.

Both are byte-identical from run to run. What gets indexed is set by `INDEX_INCLUDE` and `INDEX_EXCLUDE`: by default the library (`fastapi/`), its tests, the docs' example apps (`docs_src/`) and the English docs.

| Chunk kind | What it holds |
|---|---|
| `function`, `method` | The definition's exact source lines, decorators included |
| `class` | A **skeleton**: the class's own lines (docstring, fields) with each method shown as a one-line stub. Methods have chunks of their own |
| `module` | A skeleton of the whole file: docstring, imports, constants, with each top-level function or class as a stub |
| `doc_section` | A Markdown section split at H1–H3 headings, with the example files it includes in `references` |

**IDs.** `qualified_name` follows Python's own `__qualname__`: `fastapi.routing.APIRouter.add_api_route`, or `fastapi.routing.get_request_handler.<locals>.app` for a nested function. A name defined twice in one scope gets `@2`. A doc section is its page plus its anchor, `docs/en/docs/tutorial/body.md#request-body`. `chunk_id` is the same, plus `#part2` for the parts of a split chunk.

**Size.** A chunk over `CHUNK_MAX_TOKENS` (1,500, estimated as characters / 4) is split into parts at the shallowest syntax boundaries: between signature and body first, then between parameters or statements, and only then inside one statement. Every part keeps an exact `file:line` range.

**Metadata.** Every chunk has its file and 1-based line range, `source_kind` (`library`, `test`, `example`, `doc`), and, for code, the signature, a short signature, decorators, docstring, `is_async`, `is_test` and `is_private`. It also has a `content_hash` of its source.

**Context header.** Each chunk has a header that is embedded in front of its source. It is stored separately, so retrieval can be compared with and without it:

```
# fastapi/routing.py:4588-4721 (part 2 of 3)
# method APIRouter.post in module fastapi.routing
# def post(self, path, *, response_model, status_code, tags, ...)
# summary: Add a *path operation* using an HTTP POST operation.
```

`--check` runs nine checks: exact line ranges, skeleton lines, unique IDs, contiguous parts, every definition found by Python's `ast` (name, start and end line), module and doc coverage, the size budget, and a second run for determinism. On the pinned repo all of them pass, covering 7,240 definitions and 10,160 chunks.

## Evaluation dataset

Every later stage is measured on [evals/fastapi-0124309](evals/fastapi-0124309), version 1, frozen. Its guide and dataset card is [evals/README.md](evals/README.md).

| Category | Questions | Dev | Test | Example |
|---|---|---|---|---|
| lookup | 20 | 6 | 14 | *What status code and body does FastAPI send by default when a request fails validation?* |
| explanation | 18 | 5 | 13 | How and why something works, from code and docs together |
| structural | 16 | 5 | 11 | Callers, callees, subclasses, impact of a change |
| multi_hop | 16 | 4 | 12 | Chains of 2–4 pieces of evidence across files |
| **Total** | **70** | **20** | **50** | |

- **Gold** is a list of evidence groups, each essential or supporting, naming chunks by `qualified_name` (or a `#partN` chunk ID) with equivalent alternatives in `any_of`. Every reference answer cites `file:line` ranges inside its gold.
- **8** questions are answered from the tests and **5** are unanswerable (false premises, to measure refusals). Questions span 22 library modules; the top one, `fastapi.routing`, is the subject of 14%.
- All 70 are hand-written and checked against the source with `grep` and `ast`, never with the code graph they will measure.
- Prompts and settings are tuned on **dev** only; reported numbers and the CI gate use **test**.
- `v1.jsonl` is frozen by its sha256 in `v1.manifest.json`; fixes go into a v2. The same version is the Langfuse dataset `fastapi-0124309-v1`, whose metadata holds that hash.

## Retrieval

`uv run codegraph index` puts every chunk into one Qdrant collection with four vectors: `voyage-code-4` embeddings and BM25 sparse vectors, each of the header plus the source and of the source alone, so the context header is a switch at query time. A search then runs:

1. **Candidates:** the top 100 by dense vectors and the top 100 by BM25, from one Qdrant call, with any metadata filter (source kind, chunk kind, module, file) applied inside each search. BM25 uses a tokenizer made for code, which keeps `solve_dependencies` whole and also splits it into `solve` and `dependencies`; Qdrant applies the IDF.
2. **Fusion:** reciprocal rank fusion (k = 60), done in Python so test chunks can be weighted (Qdrant's own RRF gives the same scores, which a test checks).
3. **Reranking:** Voyage `rerank-3` scores the top 50 and reorders them.

Embeddings and rerank scores are cached on disk, so a re-run costs nothing. Each step is a span under one `retrieve` observation in Langfuse. The default configuration, chosen on the dev split, is hybrid plus reranking over the top 50 with the header on and no special handling of test chunks.

**Results on the 48 answerable test questions** (recall@10 is the share of a question's essential evidence found in the top 10; complete@10, the share of questions with all of it there):

| Configuration | recall@10 | complete@10 | MRR@20 | multi-hop recall@10 | p50 latency |
|---|---|---|---|---|---|
| BM25 alone | 44.6 | 29.2 | 36.5 | 12.5 | 26 ms |
| A: dense vectors | 62.1 | 39.6 | 49.9 | 41.7 | 270 ms |
| B: hybrid (dense + BM25, RRF) | 60.9 | 47.9 | 44.2 | 24.3 | 278 ms |
| **C: B + rerank-3 over the top 50** | **78.9** | **60.4** | **72.3** | **46.5** | 789 ms |

- The reranker is the step that matters: +18.0 recall@10 over B (95% interval +8.9 to +27.4). Adding BM25 to dense vectors does not help on its own (−1.1, within noise), but it widens the pool the reranker sorts.
- The context header clearly helps BM25 (+6.8) and the reranker's MRR (+7.9).
- Our code-aware BM25 is no better than Qdrant's stemmed BM25 on these questions (−0.5): a measured non-result.
- Test chunks are 64% of the index but 27% of the top 10 for questions not answered from tests. Hiding them unless a question is about tests costs 19 points on the questions answered from the tests, so they stay in.
- Multi-hop questions stay weak: the middle links of a chain are rarely named in the question. That is the code graph's job (Stages 4–5).

The full tables, the dev choices and the analysis of misses are in [the Stage 3 file](docs/stages/stage-03-hybrid-retrieval.md#results-first-table-37); every run file is in [evals/fastapi-0124309/results/retrieval](evals/fastapi-0124309/results/retrieval), and `uv run codegraph eval retrieval-table --split test` rebuilds the table from them.

## Code graph

`uv run codegraph graph build` turns the same Python files the chunks come from (library, tests and docs examples) into a NetworkX graph in about 3 seconds, by deterministic static analysis: no LLM, no running code. Node IDs are the chunker's qualified names (`fastapi.routing.APIRouter.get`), so a node leads straight back to its chunks. It is built in three passes:

1. **Definitions:** a node per module, class, function and method, with CONTAINS edges. Each file is parsed once with the chunker's own tree-sitter walk.
2. **Imports:** every import form (relative, aliased, star with `__all__`, inside functions, under `TYPE_CHECKING`, in `try/except ImportError`), with re-export chains followed to the definition: `from fastapi import Depends` leads to `fastapi.param_functions.Depends`. Code outside the repo becomes an External node named as imported (`starlette.routing.Route`).
3. **References:** INHERITS (with a C3 method resolution order per class), CALLS from the scope each call runs in, and REFERENCES for every `Depends(...)` and `Security(...)`, in all their forms: a default, `Annotated[...]`, an alias, `Depends()` with no argument, `dependencies=[...]`, and callable instances such as `Depends(oauth2_scheme)`.

Every edge records the sites that produced it, each with its line, the rule that resolved it and a confidence level:

- **high:** through definitions and imports, `self.m` and `cls.m` along the class's MRO, `super().m`.
- **medium:** the receiver's type inferred in one step, from a constructor (`client = TestClient(app)`) or an annotation (`request: Request`).
- **low:** the receiver's type is unknown, but exactly one class in the repo defines the method, and no builtin type has a method of that name.

A call nothing resolves is recorded with one of four reasons: `dynamic_callable` (a callable stored in a variable), `ambiguous_method`, `unknown_receiver` or `unbound_name`. Builtins are counted but get no edges.

**On FastAPI:** 9,151 nodes and 26,666 edges: 7,240 CONTAINS, 5,598 IMPORTS, 12,516 CALLS (8,085 high, 4,391 medium, 40 low), 854 INHERITS and 458 REFERENCES. Of the 23,228 calls, 17,302 resolve, 1,670 are builtins and 4,256 are unresolved; `--check` accounts for every one of them, file by file, against Python's own `ast`.

**How good is it?**

| Measure | Result |
|---|---|
| Edge precision on 50 hand-checked edges (stratified by type and confidence; 2 later removed by a fix) | **47 of 48 correct.** High 10/10, medium 9/9, INHERITS 5/5, IMPORTS 5/5, REFERENCES 9/9, low 9/10 |
| Library INHERITS edges against the running code | **124 of 124** classes agree |
| Library imports against the running code | **805 of 805** imported names agree |
| Unresolved calls, library code | 14.3% of non-builtin calls (12.2% without calls through stored callables) |
| Unresolved calls, tests | 21.9%, mostly two steps from a known type (`response = client.get(...)`, then `response.json()`) |

Measuring found three builder errors, each fixed and measured again: annotations such as `Any` and `ModuleType` were used as types, inventing members like `typing.Any.keys` (32 edges removed); the name-only fallback sent a dict's `keys()` to the one class in the repo with a `keys` method; and in `path = path.rstrip("/")` the right side saw the assignment being made instead of the parameter. Low confidence stays the weak level, as its name says: graph tools should default to medium and above. Resolving more calls with Jedi was planned only if the library's unresolved share passed 15%; at 12.2% it was skipped.

The labeled sample, the runtime check and every result file are in [evals/fastapi-0124309/graph](evals/fastapi-0124309/graph); the method and the full numbers are in [the Stage 4 file](docs/stages/stage-04-code-graph.md).

## Graph tools

Seven LangChain tools read the code graph, each taking a name as a person writes it:

| Tool | Answers | Follows |
|---|---|---|
| `find_entity` | Which code does this name or description mean? | Entity resolution only |
| `get_callers` / `get_callees` | Who calls X, what X calls | CALLS, and `Depends`/`Security` declarations (FastAPI calls a dependency on its declarer's behalf) |
| `get_subclasses` / `get_bases` | What inherits from X, what X inherits from | INHERITS, Starlette and other outside classes included |
| `get_impact` | What could break if X changes | Callers, dependency users and subclasses together, two steps |
| `get_path` | How does A reach B | Calls, dependencies, a function's own inner definitions (a returned decorator) and a class's `__init__`; the 3 shortest chains |

A name is resolved without an LLM: the exact qualified name, then re-exports read from the graph's imports (`fastapi.Depends` is `fastapi.param_functions.Depends`), then a dotted suffix (`APIRouter.get`), then the short name, and for a description, hybrid search. Several matches are ranked by fixed rules (library first, the public API first, inside the tool's `within` scope first); a true tie (`get` is both `FastAPI.get` and `APIRouter.get`) is returned as a choice, not guessed. Every traversal is limited in depth, defaults to medium confidence and above, and says how many more results exist at low confidence. A call in a definition's signature or decorators (`Security(...)`, `@app.get(...)`) counts as that definition's, although Python runs it in the enclosing scope.

Each tool returns LangChain's `content_and_artifact`: a short outline for the LLM (each result with its `file:line`, the confidence and the source line of the call; tests summed by module; capped at 1,500 tokens) and the chunks as `Document`s with the same metadata as hybrid search, each turned into the part of a split definition that holds the call. Every call is one Langfuse `tool` observation.

```text
get_callers('Security')
  start → fastapi.param_functions.Security (function, fastapi/param_functions.py:2517-2605), by short name; also matched: fastapi.params.Security
  depth 1; min_confidence=medium, contexts=['signature'], within=docs_src.security. 4 callers; 48 more found outside the filters.
  docs_src.security.tutorial005.get_current_active_user  docs_src/security/tutorial005.py:144  calls it in its signature [high, scope]: current_user: Annotated[User, Security(get_current_user, scopes=["me"])],
  ...
```

**Results** on the structural questions, with the calls a good planner would make written by hand before any tool existed (planning is measured with the agent in Stage 8):

| Split | Questions | Essential recall | Complete | Precision | Hybrid C, recall@10 | Hybrid C, at the graph's result size |
|---|---|---|---|---|---|---|
| dev | 4 | 100.0 | 4 of 4 | 100.0 | 68.8 | 56.2 |
| **test** | **11** | **97.7** | **10 of 11** | **91.8** | **82.9** | **73.2** |

The tools pull ahead where the answer is a whole set across many files (the 10 library callers of `jsonable_encoder`: hybrid search finds 2 in its top 10). The one test miss is a test that passes `HTTPDigest` as a value and builds it later, the graph's known gap for callables used as values; the same gap stops `get_path` from `FastAPI.get` to `APIRoute` at `route_class(...)`. Entity resolution alone finds all 24 dataset entities from their last two dotted parts and all 13 from their public re-export; 5 short names are true ties. Outlines have a median of about 160 tokens, and a call takes under 2 ms, except the first `get_path` (about 0.3 s, building its hop graph) and the search fallback. Details in [the Stage 5 file](docs/stages/stage-05-graph-tools.md#results); the run files are in [evals/fastapi-0124309/results/graph-tools](evals/fastapi-0124309/results/graph-tools).

## Decision layer

The agent's decisions come from a `Decider` with two backends behind one interface: [Jev](https://docs.typesafe.ai) (TypeSafe's decision model, through `typesafe-sdk`) as the primary, and Claude Haiku 5.5 with structured output as the fallback when Jev fails. Both see the same label descriptions, return the same models and run in one frame that adds the cache, cost, Langfuse tracing and the fallback.

| Decision | Jev asks | Returns |
|---|---|---|
| `plan(question)` | two `Choice` questions | the route (`lookup`, `structural`, `both`) and the test policy (`include`, `exclude`, `only`), each with a confidence |
| `grade_context(question, chunks)` | a `Choice` per chunk and a `Noul` | each chunk `relevant`, `partial` or `irrelevant`, and whether the chunks suffice |
| `check_grounding(question, answer, chunks)` | a `Noul` per sentence | whether each sentence of an answer is supported by the chunks |

Jev writes no text, so entity extraction and query rewriting are always Haiku's (`QueryWriter`); extracted names are resolved on the code graph without search, and a name the question does not write is dropped. Chunks are sent as JSON state within a 24,000-token budget, cut evenly when over it.

**Results** on the test split, both backends alone, thresholds tuned on dev (labeled sets: hand grades on C's top 5 for all 70 questions, 134 context sets built from gold, and a false variant of each of the 65 reference answers):

| | Jev | Haiku |
|---|---|---|
| Route accuracy | **86.0** | 84.0 |
| Test policy safe (never hides the answer) | 92.0 | 94.0 |
| Chunk grades, Cohen's kappa against hand labels | **0.54** | 0.52 |
| Sufficiency accuracy / insufficient contexts called sufficient | 78.6 / **8.7** | 79.6 / 23.2 |
| False claims caught / true answers flagged | 97.9 / **4.2** | **100** / 8.5 |
| Latency p50 (plan, grade, grounding) | **0.2 s each** | 2.1 s, 4.2 s, 3.0 s |
| Cost per 1,000 questions (one of each decision) | **$0.41** | $1.89 |

Grounding is strong on both; sufficiency is the weak decision (at 0.5 Jev calls 75% of incomplete contexts sufficient, so the agent uses the dev-tuned 0.90). Every unsafe test policy was a question answered from the tests without asking about them, which the question alone cannot show: Jev's filter lowered configuration C's recall@10 on test from 78.9 to 77.2, so the agent searches everything by default and Stage 8 compares the filter end to end. Details in [the Stage 6 file](docs/stages/stage-06-decision-layer.md#results); run files in [evals/fastapi-0124309/results/decider](evals/fastapi-0124309/results/decider).

## Agent

The agent (`codegraph.agent`) is a LangGraph workflow. (The *LangGraph graph* is the agent's workflow; the *code graph* is the NetworkX graph of the repo.)

```
route ──> hybrid_search ─┐
     └──> graph_search ──┴─> merge ─> grade_context ─> generate ─> grounding_check ─> answer
                                          │    ▲           ▲               │
                                          ▼    │           └── revise once ┘
                                      rewrite_query (at most 2)
```

- **route:** Jev picks `lookup`, `structural` or `both`. For the graph routes, Haiku pulls the code names out of the question and the code graph resolves them. `both` runs the two searches in parallel.
- **hybrid_search:** configuration C's top 10. **graph_search:** Haiku plans up to 4 graph tool calls over 2 rounds. Our code runs them; refused arguments go back to Haiku to correct, and repeats are skipped.
- **merge** keeps at most 20 chunks: relevant ones first, then the round's new ones, then partial ones.
- **grade_context:** Jev grades each chunk and decides whether the context suffices, at 0.90 (0.80 if it fell back to Haiku). If not, **rewrite_query** has Haiku write a query for what is missing, and the next round *adds* to the context rather than replacing it.
- **generate:** Sonnet 5.5 answers from the chunks, shown with their file line numbers, and the graph tools' outlines. It cites every claim as `path:start-end`, and each citation is checked to fall inside a chunk it was given. The answer is `answered`, `partial` (still not sufficient, but something relevant was found: it says what is missing) or `refused`, a fixed sentence written without a model call.
- **grounding_check:** Jev checks every sentence. An answer with an unsupported sentence, or a citation outside the context, is revised once, then checked again; one still ungrounded is returned marked as such.

When every decider backend fails, the agent takes the conservative path and marks it in the trace: a failed plan searches both routes, a failed grade answers from the ungraded context, and a failed grounding check returns the answer unchecked. Each node is one Langfuse span under the question's `agent.run` root. Each span carries the node's decision, confidence, chunk ids, tokens, every model call and the cost. Each model and tool call is recorded once.

**Results** on the 20 dev questions (path metrics only; correctness and faithfulness are judged in Stage 8; test not run). Answer prompt v2 came from reading the v1 run's failures:

| | v1 | **v2** |
|---|---|---|
| Traces meeting the trace contract (read back from Langfuse) | 20 of 20 | **20 of 20** |
| Route accuracy | 85.0 | **85.0** |
| Essential gold groups in the final context / cited by the answer | 82.8 / 84.3 | **82.8 / 85.8** |
| Grounded answers | 88.9 | **100** |
| Citations outside the context | 0 of 165 | **0 of 154** |
| Unanswerable refused; answerable not refused | 2 of 3; 17 of 17 | **2 of 3; 17 of 17** |
| Time p50 / p95 | 13.0 s / 25.4 s | **13.9 s / 22.2 s** |
| Cost per question, p50 (all 20) | $0.036 ($0.87) | **$0.036 ($0.77)** |

By category in v2, the essential groups in the context are: lookup 100, explanation 86.7, structural 80.0, multi-hop 58.3. The misses are mostly routing: 3 structural or multi-hop questions were routed `lookup`, Stage 6's pattern, which Stage 8's fallback to `both` addresses.

The clearest open question is the sufficiency threshold. Six answerable questions ended `partial` with every essential group already in their context, at probabilities of 0.70 to 0.89. 12 of 20 questions used both rewrites, and at 0.85 the run's 28 rewrites would have been 13. Stage 8 chooses it end to end. Details in [the Stage 7 file](docs/stages/stage-07-langgraph-agent.md#progress-notes); the run files are in [evals/fastapi-0124309/results/agent](evals/fastapi-0124309/results/agent).

## Incremental indexing

When the target repo moves to a new release, `codegraph index --update --to REF --collection NAME` updates the index instead of rebuilding it (`codegraph.incremental`):

1. **Base.** It reads the commit the collection was built from (its fingerprint).
2. **Target.** It fetches the release into its own worktree, `data/repos/<repo>@<commit7>`; the pinned clone never moves.
3. **Chunks.** `git diff` lists the changed files; only those are chunked again (plus doc pages whose include lines could now point elsewhere), and the rest are carried over.
4. **Plan.** Each chunk is compared with the stored one by the text behind each vector, so a chunk that only moved down its file re-embeds just its header vector. Before anything is embedded, every needed text is looked up among the vectors already stored: a function moved to another file keeps its vector.
5. **BM25.** The average lengths are kept as a stored pivot and refreshed only when they drift more than 1% (`BM25_REFRESH_DRIFT`).
6. **Write.** The changes are written in a crash-safe order under an "update in progress" marker that searches refuse. New points go in before removed ones are deleted, and an interrupted run resumes. The update ends by making Qdrant vacuum stale vectors, which its BM25 IDF would otherwise keep counting.
7. **Graph.** The code graph is rebuilt in full (about 3.5 s) and its diff against the old graph is written next to it.

**Results** on FastAPI's four releases after 0.165.2, each run cold (no embedding cache, as on a fresh machine) and compared with a full rebuild at the same release:

| Update | Sent to Voyage | Share of a full build's tokens | Cost | Time | Equal to a full rebuild |
|---|---|---|---|---|---|
| 0.165.2 → 0.166.0 | 1,157 texts | 13.6% | $0.056 | 26.7 s | yes, bit for bit |
| 0.166.0 → 0.167.0 | 897 | 11.7% | $0.048 | 22.6 s | yes |
| 0.167.0 → 0.168.0 | 719 | 8.6% | $0.036 | 19.7 s | yes |
| 0.168.0 → 0.168.1 | 608 | 7.9% | $0.033 | 16.2 s | yes |
| 0.165.2 → 0.168.1 in one jump | 1,302 | 14.9% | $0.061 | 22.1 s | yes |

A cold full build sends 19,431 texts (3.44M tokens, $0.41) and takes about 105 s. "Equal" means the same points and payloads, every vector the same (dense ones bit for bit), the same top 50 for the dev questions, and byte-identical chunks and graph files. The CI tests check the same on a small fixture repo. With every vector already in the local cache, a full rebuild takes about 19 s, so the update's saving is for machines without the cache, and it grows with the repo.

Most of what an update embeds is the headers of chunks that only moved, because the context header holds the chunk's line range. Removing it would cut that 3–5×, but it did not help retrieval and leaned worse for the default configuration, so it stays. Details in [the Stage 9 file](docs/stages/stage-09-incremental-indexing.md#results); measured with `scripts/measure_incremental.py`.

**Not yet automated:** updates are run by hand. Scheduled or automated updates (a GitHub Action, or a cron job on each new release) are planned for the move to production; see [the Stage 9 file](docs/stages/stage-09-incremental-indexing.md#for-later-automated-updates-the-users-decision-2026-12-18).

## Configuration

All settings are environment variables, read from `.env`; [.env.example](.env.example) lists every one. Model and provider choices (embedding model, reranker, decision backend, Claude models) are settings, so experiments can switch them without code changes.

Qdrant runs on host port **6335** (not the default 6333), so it doesn't clash with other local Qdrant instances.

## Development

```bash
uv run pytest                    # unit tests (no keys or network needed)
uv run ruff check .              # lint
uv run ruff format .             # format
```

CI runs lint, the format check and the unit tests on every pull request. Tests that call real services are marked `integration`, and tests that need the cloned FastAPI repo are marked `repo`. CI skips both (`pytest -m "not integration and not repo"`).

## Project layout

```
src/codegraph/
  config/       settings and secrets
  ingestion/    repo cloning and release worktrees, file discovery, tree-sitter parsing,
                chunking, checks, incremental chunking
  graph/        the code graph: schema and NetworkX store, the three passes, build and checks,
                precision sampling, the runtime check, the unresolved report; and the graph
                tools: entity resolution, traversals, paths, outlines, the LangChain tools
  retrieval/    BM25, embeddings, the Qdrant index, hybrid search, reranking, filters; the index
                update and the collection comparison (Stage 9)
  decider/      the decision layer: models, prompts, state, the frame (cache, tracing, fallback),
                the Jev and Haiku backends, and the query writer
  agent/        the LangGraph agent: state, the traced node frame, route and searches, the
                grading loop, the answer with its citations, the grounding check, the compiled
                workflow and AgentAnswer
  evaluation/   evaluation harness and experiments
  api/, ui/     FastAPI backend and Streamlit UI
  incremental.py  `index --update` and `index --rebuild`, end to end
  cli.py, doctor.py, tracing.py
scripts/        measure_incremental.py (Stage 9.7's measurements)
docs/
  HLevelP.md    high-level plan and decisions
  stages/       one file per stage, with its sub-tasks
evals/          evaluation datasets, their labeling guide, retrieval configurations and run files,
                the code graph's labeled edge sample and validation results, the graph
                tools' plans and run files, the decision layer's labels and run files, and
                the agent's run files
```
