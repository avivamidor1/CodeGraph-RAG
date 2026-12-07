# Stage 0: Foundations and setup

**Status:** In progress. Done: 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8

## Goal
Set up everything later stages depend on: a uv project skeleton, configuration and secrets handling, Docker Compose for Qdrant, a new `graphRAG` project in the existing self-hosted Langfuse with tracing connected from the start, and a basic CI pipeline (lint and tests). The FastAPI repo is cloned and pinned to a commit.

## Decisions for this stage
- **Embedding model:** voyage-code-4
- **Reranker:** Voyage rerank-3 (fall back to rerank-2.5 if rerank-3 is not available to the account)
- **Langfuse:** the existing self-hosted instance, with a new project `graphRAG`
- **Jev:** access confirmed through `TYPESAFE_API_KEY`
- **Keys:** `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY`, `TYPESAFE_API_KEY`, and the Langfuse project keys and host

## Sub-tasks
Effort: **medium** for standard sub-tasks, **high** for hard ones that need more reasoning.

| # | Sub-task | Details | Effort |
|---|---|---|---|
| 0.1 | **Initialize the project with uv** | `git init`, `uv init` with a `src/codegraph` package layout, Python 3.12, and ruff and pytest as development dependencies, plus `.gitignore` | medium |
| 0.2 | **Folder structure** | `src/codegraph/{config, ingestion, graph, retrieval, decider, agent, evaluation, api, ui}`, `tests/`, `eval/datasets/`, `docs/`, and `data/` (gitignored: the cloned repos, the graph file, index state) | medium |
| 0.3 | **Configuration and secrets** | `pydantic-settings` reading `.env` (gitignored), plus a committed `.env.example`. Model names live in the config so they can be swapped: the embedder, reranker and decider choices, and the Claude models | medium |
| 0.4 | **Target repo** | A script that clones FastAPI into `data/repos/fastapi`, **pinned to one tag or commit** written in the config, so the evaluation is reproducible | medium |
| 0.5 | **Docker Compose** | A Qdrant service with a persistent volume and a health check. The app service comes in Stage 10 | medium |
| 0.6 | **Langfuse** | Connect to the `graphRAG` project in the existing self-hosted instance (keys and base URL in `.env`), and confirm a test trace with one span appears (`uv run codegraph trace test`) | medium |
| 0.7 | **Check every provider** | `uv run codegraph doctor`: one call each to Qdrant, Langfuse, Anthropic (both model IDs, free Models API), Voyage (voyage-code-4 embedding and rerank-3 reranking) and Jev (`jev-latest`, one `choice` question), with a clear pass, warn or fail for each | high |
| 0.8 | **CI** | A GitHub Actions workflow using `setup-uv` that runs ruff and the unit tests (no API keys needed in CI yet) | medium |
| 0.9 | **Update the docs** | Add a short README (what the project is, how to run `doctor`), and update the progress table in `CLAUDE.md`. The model choices and self-hosted Langfuse are already recorded in `docs/HLevelP.md` | medium |

## Done when
`uv run codegraph doctor` passes every check and the test trace appears in the `graphRAG` Langfuse project.
