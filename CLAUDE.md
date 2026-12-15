# CodeGraph RAG

A portfolio RAG project: ask questions about a Python codebase (FastAPI, pinned to a commit) and get answers with `file:line` citations. It combines hybrid search over code chunks with a code knowledge graph, runs as a LangGraph agent, and is traced and evaluated in Langfuse. The goal is to show measured, well-reasoned engineering, not just a working demo.

## Where things are
- [docs/HLevelP.md](docs/HLevelP.md): the high-level plan. **Source of truth for decisions and stages.**
- [evals/README.md](evals/README.md): the evaluation dataset's labeling guide. Every question follows it.
- [docs/stages/](docs/stages/): one file per stage, `stage-NN-<name>.md`, holding that stage's goal, "done when" and sub-tasks.

## Key decisions (details in docs/HLevelP.md)
- **Scope:** one main repo (FastAPI, pinned to release 0.165.2, commit 0124309), Python only. Clone with `uv run codegraph repo clone`. A held-out second repo (for example httpx) only in Stage 11.
- **Chunking:** tree-sitter, one chunk per function, method or class (classes and modules as skeletons), plus Markdown doc sections, with a full metadata schema and a context header stored apart from the source. `qualified_name` follows Python's `__qualname__` (`@2` for repeats) and is what the code graph uses; `chunk_id` adds `#partN` for chunks split at the 1,500-token budget. Gold answers name a `qualified_name` (any part matches), or a `#partN` `chunk_id` when only one part holds the evidence. Run with `uv run codegraph chunk` (`--check` validates against Python's `ast`). Tests, the docs' example apps and the English docs are indexed with a `source_kind`; test chunks outnumber library chunks about 9 to 1, which Stage 3 measures.
- **Retrieval:** hybrid search (BM25 plus dense vectors, merged with RRF), then a reranker, with metadata filters. Stored in Qdrant: one collection (`QDRANT_COLLECTION`), four named vectors (dense and BM25, with and without the context header), built by `uv run codegraph index`. BM25 uses our code-aware tokenizer; RRF (k = 60) runs in our code. Default from Stage 3: hybrid, rerank-3 over the top 50, header on, test chunks included unweighted (test-split recall@10 78.9). Retrieval runs are evaluated with `uv run codegraph eval retrieval --config NAME` (configurations in `evals/fastapi-0124309/retrieval-configs.yaml`, run files in `results/retrieval/`). Embeddings and rerank scores are cached in `data/cache/`.
- **Embeddings:** voyage-code-4, 1024 dimensions. Local alternative: Qwen3-Embedding-0.6B (an optional Stage 8 experiment).
- **Reranker:** Voyage rerank-3 (rerank-2.5 as a fallback). Local alternative: Qwen3-Reranker-0.6B.
- **Code graph:** NetworkX behind a `GraphStore` interface, built by deterministic static analysis (no LLM): tree-sitter builds it, Python's `ast` checks it. Node IDs are the chunker's qualified names. Edges: CONTAINS, IMPORTS, CALLS, INHERITS, REFERENCES (every `Depends` form), each site with a rule and a confidence level (high, medium, low). Build with `uv run codegraph graph build [--check]` into `data/graph/` (`GRAPH_DIR`); inspect with `graph show NAME`. Bump `BUILDER_VERSION` when a builder change changes the graph. Stage 4 measured 47 of 48 hand-checked edges correct and every library base and import agreeing with the running code; graph tools default to medium confidence. Jedi was skipped by its rule.
- **Graph tools:** seven LangChain tools in `codegraph.graph.tools` (`find_entity`, `get_callers`, `get_callees`, `get_subclasses`, `get_bases`, `get_impact`, `get_path`), built by `GraphToolkit`; names resolved without an LLM (hybrid search only for descriptions); each returns an outline plus the chunks as `Document`s, traced as one Langfuse `tool` observation. Try one with `uv run codegraph graph query TOOL NAME`; evaluate with `uv run codegraph eval graph-tools --split dev` (hand-written plans in `evals/fastapi-0124309/graph/tool-plans-v1.yaml`). Stage 5 test essential recall 97.7 on the structural questions, against 82.9 for hybrid search at 10.
- **Orchestration:** LangChain components, LangGraph agent.
- **Decisions in the agent:** `codegraph.decider`: a `Decider` with Jev (TypeSafe, model `jev-latest`, via `typesafe-sdk`) as primary and Haiku 5.5 structured output (effort medium, adaptive thinking) as fallback, in one frame (cache in `data/cache/decider.sqlite`, `decide.*` spans, cost from `LLM_PRICES_PER_MTOK`, formerly `DECIDER_PRICES_PER_MTOK`, which is still read). Build with `make_decider(settings)`; `make_query_writer` (always Haiku) extracts entities and rewrites queries. Prompts are versioned in `codegraph.decider.prompts` (`PROMPT_VERSION`). Evaluate with `uv run codegraph eval decider --backend jev|llm --split dev`. Stage 6 test: route 86.0 (Jev), sufficiency thresholds 0.90 (Jev) / 0.80 (Haiku), grounding catches 97.9% of false claims; the test-policy filter is not applied by default (it hid answers that sit in the tests). Tests replay recorded service responses (`CODEGRAPH_RECORD_JEV=1` / `CODEGRAPH_RECORD_LLM=1` to record again). Text-producing steps use Haiku 5.5; final answers use Sonnet 5.5 (`ANSWER_LLM_MODEL`). **Decision:** stay on Sonnet 5.5 and Haiku 5.5; Opus 5.5 is not tried (Stage 8's budget). **Stage 8 budget (2026-12-15): $2.00 for the rest of the stage; Haiku answers in all dev experiments and ablations (`ANSWER_LLM_MODEL=claude-haiku-5-5 ANSWER_LLM_FALLBACKS=none`), Sonnet only in the final comparison; estimate every run's cost before starting it and record it in the Stage 8 ledger.** Record the concrete Jev model each response reports (for example `jev-1.14.0`).
- **Agent:** `codegraph.agent`, a LangGraph workflow (route → hybrid and/or graph search → merge → grade → at most 2 rewrites that add to the context → generate → grounding check, one revision). Build with `build_agent(settings)`, run with `Agent.run(question)` → `AgentAnswer`; try it with `uv run codegraph ask "QUESTION"`, evaluate with `uv run codegraph eval agent --split dev` (every trace read back and checked against the trace contract); study a run with `eval agent-report RUN` and compare two with `eval agent-compare A B` (paired bootstrap, per category); baselines with `eval pipeline --config NAME`, ablations with `eval agent --option KEY=VALUE`, many runs with `eval agent-table`, and the answer step alone on a run's recorded contexts with `eval replay --from RUN --variant NAME` (`--dry-run` estimates the cost first; variants set the answer model and a context policy). Stage 8.6 (Haiku replays): trimming long test chunks to windows around the question's terms and graph outlines to 12 entries cut the answer context 14% with no loss; dropping `partial` chunks cost correctness (relevant only −5.6). Haiku plans the graph tool calls; Sonnet 5.5 answers with `path:start-end` citations checked in code; statuses `answered`, `partial`, `refused`. Each node is our own `agent.<node>` span under `agent.run` (`traced_node`, contract in `codegraph.agent.node`); the LangChain handler goes only on the chat models. Answer prompts are versioned (`AGENT_PROMPT_VERSION`, now v2). Per-run options (`AgentOptions`: max rewrites, test policy, route fallback) travel as LangGraph's `Runtime` context. Stage 7 dev: route 85.0, essential groups in context 82.8, grounded 100, $0.036 per question (p50); the sufficiency threshold is Stage 8's to choose.
- **Tracing and evaluation:** the user's existing self-hosted Langfuse (server v4.88, http://localhost:3000), project `graphRAG`, Python SDK v5. Create the client only through `codegraph.tracing.get_langfuse()`. Each model call is recorded once, as our own generation (from Stage 7, Langfuse's LangChain handler); `get_langfuse()` blocks the Anthropic SDK's own OpenTelemetry spans, which would count every call's cost twice. Test with `uv run codegraph trace test`. Answers are judged by Haiku 5.5 (`JUDGE_LLM_MODEL`, `codegraph.evaluation.judge`, prompt `judge-v1`): `uv run codegraph eval judge RUN` adds correctness (against the reviewed key points in `evals/fastapi-0124309/judge/key-points-v1.yaml`, proposed by `eval judge-points`), faithfulness (each sentence against its cited lines) and citation scores to a saved run and its Langfuse traces; checked in Stage 8.3 against 24 blind hand-graded answers (`eval judge-check`): correctness labels agree 95.8% (kappa 0.90), key points 93.8%, sentence verdicts only 83.2% (kappa 0.34; the judge agrees with itself on 87–92%). **judge-v1 is frozen** (a revision was rejected on the held-out half). Decide on correctness; use faithfulness only as a mean, and not the optimistic `faithful` flag.
- **Containers:** Qdrant via `docker compose up -d`, on host port **6335** (6333 is used by another local project), and the app from Stage 10. Langfuse runs separately at http://localhost:3000.

**Terminology:** "LangGraph graph" means the agent's workflow. "Code graph" means the NetworkX graph of the repo. Never mix the two up in code or docs.

## Conventions
- **Use uv for everything:** `uv add`, `uv run`, `uv sync`, `pyproject.toml` and `uv.lock`. Never pip, requirements.txt or poetry. This includes Dockerfiles and CI.
- Python 3.12, `src/codegraph` package layout, ruff for lint and format, pytest for tests.
- Secrets only in `.env` (gitignored). Keep `.env.example` current with every variable name, without values.
- Model names and provider choices live in configuration, never hard-coded, so experiments can switch them.
- Every pipeline step is traced in Langfuse.
- `uv run codegraph doctor` checks every external service (Qdrant, Langfuse, Anthropic, Voyage, Jev). Run it first when something fails.
- Check current library documentation before writing code against a library API (tree-sitter, LangChain, LangGraph, Langfuse, Qdrant, Voyage, langchain-typesafe); these APIs change often.
- Unit tests must not need API keys. Tests that call external services are marked and skipped in CI.

## Workflow rules
1. Work through the stages in order. Do not implement anything beyond the current sub-task without asking.
2. When a stage starts, first write its sub-tasks in detail in its stage file, as a table with the columns `# | Sub-task | Details | Effort`, and agree on them with the user before implementing.
3. **Effort** on each sub-task: **medium** for standard sub-tasks, **high** for hard ones that need more reasoning (non-trivial design, unfamiliar APIs, tricky algorithms, evaluation design). The user sets the session's effort from this column before running the sub-task.
4. When a sub-task is finished, mark it done in its stage file and update the progress table below.
5. When a decision changes, update `docs/HLevelP.md`, the affected stage files and this file in the same change.

## Git workflow
- Remote: https://github.com/avivamidor1/CodeGraph-RAG (`origin`), base branch `main`.
- **Every stage is a branch** from `main`, named `stage-NN-<name>` (matching its stage file, for example `stage-00-foundations`).
- **Every sub-task is one commit** on that branch, with a message starting with its number, for example `0.1: initialize uv project`. The sub-task's status update in the docs goes in the same commit.
- **After the last sub-task of a stage:** push the branch and open a pull request into `main`. The user reviews and merges it on GitHub. Never merge it yourself, and never push to `main` directly (except the very first commit that creates `main`).
- Start the next stage only from an up-to-date `main` after the user has merged.

## Progress
| Stage | File | Status |
|---|---|---|
| 0. Foundations and setup | [stage-00](docs/stages/stage-00-foundations.md) | Done, merged |
| 1. Parsing and chunking | [stage-01](docs/stages/stage-01-parsing-chunking.md) | Done, merged |
| 2. Evaluation dataset v1 | [stage-02](docs/stages/stage-02-eval-dataset.md) | Done, merged |
| 3. Hybrid retrieval and retrieval evaluation | [stage-03](docs/stages/stage-03-hybrid-retrieval.md) | Done, merged |
| 4. Code graph | [stage-04](docs/stages/stage-04-code-graph.md) | Done, merged |
| 5. Graph retrieval tools | [stage-05](docs/stages/stage-05-graph-tools.md) | Done, merged |
| 6. Decision layer | [stage-06](docs/stages/stage-06-decision-layer.md) | Done, merged |
| 7. LangGraph agent | [stage-07](docs/stages/stage-07-langgraph-agent.md) | Done, merged |
| 8. Full evaluation and experiments | [stage-08](docs/stages/stage-08-full-evaluation.md) | In progress |
| 9. Incremental indexing | [stage-09](docs/stages/stage-09-incremental-indexing.md) | Not started |
| 10. Serving and UI | [stage-10](docs/stages/stage-10-serving-ui.md) | Not started |
| 11. Generalization test | [stage-11](docs/stages/stage-11-generalization.md) | Not started |
| 12. Documentation and packaging | [stage-12](docs/stages/stage-12-documentation.md) | Not started |
