# Architecture

How each part works today, and why. The measurements are in [results.md](results.md), the commands in [commands.md](commands.md), and the full history of decisions in [the plan](HLevelP.md) and [the stage files](stages/).

```mermaid
flowchart LR
  subgraph before["Prepared before any question"]
    SRC[FastAPI source] --> CH[Chunker]
    SRC --> GB[Graph builder]
    CH --> Q[(Qdrant index)]
    GB --> CG[(Code graph)]
  end
  subgraph question["For every question"]
    UI[NiceGUI UI] --> API[FastAPI service] --> AG[LangGraph agent]
  end
  AG -->|text search| Q
  AG -->|graph tools| CG
  AG --> M["Jev, Claude Haiku, Voyage"]
  API --> DB[(Postgres or SQLite)]
  AG -.->|traces| LF[Langfuse]
```

## Two graphs
**The LangGraph graph** is the agent's workflow: its nodes are steps. **The code graph** is a map of FastAPI: its nodes are modules, classes and functions, its edges imports, calls and inheritance. They meet in four of the agent's steps: `route` looks up names in the code graph, `graph_search` queries it, `merge` uses it to keep code that links two important pieces, and `generate` checks in it whether the names in the question exist.

## Chunks
`codegraph.ingestion` cuts the library, its tests, the docs' example apps and the English docs with tree-sitter.

| Kind | Holds |
|---|---|
| `function`, `method` | The exact source, decorators included |
| `class`, `module` | An outline: docstring, fields or constants, with each definition as a one-line stub |
| `doc_section` | A Markdown section, cut at its headings |

- **Names.** `qualified_name` follows Python's `__qualname__`: `fastapi.routing.APIRouter.get`. A name defined twice gets `@2`. The code graph uses the same names, so a node leads straight to its source.
- **Size.** A chunk over 1,500 tokens (estimated as characters / 4) is split at syntax boundaries. Its parts share the name, and `chunk_id` adds `#part2`.
- **Header.** Each chunk has a few lines that say where it comes from. They are stored apart from the source, so search can be measured with and without them:

  ```
  # fastapi/security/utils.py:1-7
  # function get_authorization_scheme_param in module fastapi.security.utils
  # def get_authorization_scheme_param(authorization_header_value) -> tuple[str, str]
  ```
- **Checked** against Python's own `ast`: every definition, line range and ID.

## Text search
One Qdrant collection holds one point per chunk with four vectors: `voyage-code-4` embeddings (1,024 dimensions) and BM25, each with and without the header. A search:

1. takes the top 100 by meaning and the top 100 by words. The BM25 tokenizer keeps `solve_dependencies` whole and also splits it;
2. merges them with reciprocal rank fusion (k = 60), in our code, so results can be weighted by kind;
3. reranks the best 50 with Voyage `rerank-3`, and keeps 10.

Tests outnumber library chunks nine to one, and are searched without special treatment: hiding them lost questions that only a test answers.

## Code graph
`codegraph.graph` builds a NetworkX graph from the same Python files in about 3 seconds, with fixed rules and no AI model:

1. **Definitions:** a node for every module, class, function and method (CONTAINS).
2. **Imports:** each one followed through re-exports to where the name is defined (IMPORTS). Code outside the repo becomes an external node.
3. **References:** CALLS, INHERITS, and REFERENCES for `Depends(...)` and `Security(...)`, which FastAPI calls on your behalf.

Every edge keeps its source line, the rule that found it and a confidence level:

| Confidence | How the call was resolved |
|---|---|
| high | Through definitions and imports, `self.method()`, `super().method()` |
| medium | The object's type is known in one step: `client = TestClient(app)`, `request: Request` |
| low | The type is unknown, but one class in the repo has a method of that name |

A call that cannot be resolved is recorded as unresolved, with a reason, not guessed.

**Seven tools** read the graph: `find_entity`, `get_callers`, `get_callees`, `get_subclasses`, `get_bases`, `get_impact` and `get_path`. They take a name as a person writes it, resolve it with fixed rules, use medium confidence and above, and return an outline for the model plus the source chunks.

## Decisions
`codegraph.decider` makes three kinds of decision behind one interface: which search to use, whether the code found is enough, and whether each sentence of an answer is supported. **Jev** (TypeSafe), a model that only decides, goes first. **Claude Haiku 5.5** takes over when it fails. Haiku also does what needs language: taking names out of the question and rewriting a search.

## The agent
`codegraph.agent` is a LangGraph workflow of eight nodes:

```mermaid
flowchart LR
  route --> hybrid_search & graph_search
  hybrid_search & graph_search --> merge --> grade_context
  grade_context -->|enough, or already retried| generate
  grade_context -->|not enough| rewrite_query
  rewrite_query --> hybrid_search
  rewrite_query -.->|if it names a starting point| graph_search
  generate --> grounding_check --> answer
  grounding_check -->|revise once| generate
  generate -->|nothing relevant| refusal
```

| Node | What it does |
|---|---|
| `route` | Jev picks `lookup` (text), `structural` (graph) or `both`. For the last two, Haiku extracts names and the code graph resolves them |
| `hybrid_search` | The text search above |
| `graph_search` | Haiku plans up to 4 tool calls over 2 rounds. Our code runs them and skips repeats |
| `merge` | Keeps at most 20 chunks: relevant ones, then the round's new ones by rerank score, then partly relevant ones. Up to 2 cut chunks return if they link two strong ones in the code graph |
| `grade_context` | Jev labels each chunk and says how likely the set is to be enough. The bar is 0.90 (0.80 for Haiku). Irrelevant chunks are dropped |
| `rewrite_query` | Haiku writes one better search. Its results add to what was found |
| `generate` | Code looks up every code name in the question in the code graph, with no model, and tells Haiku which do not exist. Haiku answers from the chunks and cites `path:start-end` for each claim. Long tests and tool outlines are trimmed first |
| `grounding_check` | Jev checks each sentence against the chunks and the name lookup, and code checks that each citation lies in a chunk the model was shown |

**Status.** `answered` means the bar was reached. `partial` means it was not, but something relevant was found. The answer says what is missing only when a part of the question is still unanswered. `refused` is fixed text, written without a model. Which text depends on the name lookup: a name that may belong to another library is not denied.

**The name lookup** (`codegraph.graph.names`) reads the parameters, keys, attributes, decorators and modules that a question names. It says that one does not exist only when it can see the whole definition. A name that Starlette or Pydantic may define is reported as one that may come from there. `codegraph graph dependencies` can build a file with those libraries' names, which settles it. The 102-case release test ran with that file. The live site does not have it, and the 90 common questions of the headline were run without it ([what that changes](results.md#the-last-change-to-the-agent)).

**Failures.** When both decision models fail, a missing route runs both searches, a missing grade leads to a `partial` answer from everything found, and a missing check returns the answer marked as unchecked. If the search database, Voyage or the answer model fails, the run ends with an error.

**Answer model.** Haiku 5.5 by default. For answers that keep closer to their citations, at a much higher cost: `ANSWER_LLM_MODEL=claude-sonnet-5-5 ANSWER_LLM_FALLBACKS=default`.

**Tracing.** Each node is one Langfuse span with its decision, confidence, chunks, tokens and cost. The evaluation reads every trace back and fails if a step is missing.

## Moving to a new release
`codegraph index --update` reads the changed files from `git diff`, chunks only those, and embeds only text that no stored vector covers. A chunk that merely moved gets new vectors for its header, because the header names its lines. An unfinished update is marked, refused by searches, and resumed by running it again. The code graph is rebuilt in full, since a change in one file can alter what a call in another means. Details: [Stage 9](stages/stage-09-incremental-indexing.md).

## The service
**The API** (`codegraph.api`, FastAPI) owns every rule. A question passes the key and session, the index's state, a rate limit, the day's budget, the person's own budget and a free slot, in that order. $0.03 is held from the person's budget before the run and replaced by the real cost after it. Each run stays on one thread and finishes even if the reader leaves, so its cost is always counted. Progress is streamed as server-sent events.

**Follow-ups** are made complete before the unchanged agent sees them. Haiku lists the words that point back at the conversation; with none, the question goes through exactly as typed.

**The UI** (`ui/`, NiceGUI) is a separate project that knows only the committed [OpenAPI contract](../contracts/openapi-v1.json).

**What is served** is a bundle: one release's chunks, graph and source files, with a checksum for each. The API notices a new index and swaps it in without a restart.

**The public demo** runs on Railway: `ui` is public, `api` and `qdrant` are private, and app data is in Supabase Postgres. People ask for access by email, are approved by the admin, and sign in with single-use links. A nightly GitHub Action moves the site to new FastAPI releases: it prices the update, tests the result, switches, and switches back if the site does not come up. See [the runbook](serving.md) and [the Railway setup](../deploy/railway.md).

## Limits
- **Python only,** and measured on one repository.
- **Call resolution is approximate.** 14.3% of the library's calls are unresolved, mostly methods on objects of unknown type. A function or class passed around as a value has no edge when it is called.
- **One replica.** Rate limits and run slots live in one process.

## Where the code is
```
src/codegraph/
  ingestion/     cloning, parsing, chunking, incremental chunking
  retrieval/     BM25, embeddings, the Qdrant index and its update, search, reranking
  graph/         the code graph: builder, checks, tools
  decider/       the decision layer: Jev, Haiku, prompts
  agent/         the LangGraph workflow
  conversation/  follow-up questions
  evaluation/    datasets, runs, the judge, the gate
  api/           the service: access, budgets, streaming, storage
  serving/       bundles, first start, the nightly update
  config/        settings
ui/              the NiceGUI interface, a project of its own
evals/           datasets, labels and every run file
deploy/          the Railway setup, backups
```
