# CodeGraph RAG

Ask questions about a Python codebase and get answers grounded in the code, with `file:line` citations.

CodeGraph RAG combines two kinds of retrieval:

- **Hybrid search** over code chunks (one chunk per function, method or class, cut with tree-sitter): BM25 keyword search plus `voyage-code-4` embeddings, merged with reciprocal rank fusion and reranked with Voyage `rerank-3`.
- **A code knowledge graph** built by static analysis (no LLM): which function calls which, imports, inheritance. It answers structural questions that similarity search misses, such as *"who calls `solve_dependencies()`?"* or *"what breaks if I change `APIRoute`?"*.

A LangGraph agent routes each question, retrieves, checks that the context is relevant, and writes a cited answer. The routing and grading decisions use [Jev](https://docs.typesafe.ai), a decision model, with a Claude Haiku fallback. Every step is traced in Langfuse, and every design choice is measured against an evaluation dataset.

The target codebase is [FastAPI](https://github.com/fastapi/fastapi), pinned to release `0.165.2`.

> **Status:** Stage 0 (foundations) of 13. See [the plan](docs/HLevelP.md) and [progress](CLAUDE.md#progress).

## Stack

| Part | Choice |
|---|---|
| Parsing and chunking | tree-sitter |
| Vector store | Qdrant |
| Embeddings, reranker | Voyage `voyage-code-4`, `rerank-3` |
| Code graph | NetworkX |
| Orchestration | LangChain, LangGraph |
| Decisions (routing, grading) | Jev (TypeSafe), Claude Haiku 5.5 as the alternative |
| Answers | Claude Sonnet 5.5 |
| Tracing and evaluation | Langfuse (self-hosted) |
| Tooling | uv, ruff, pytest, GitHub Actions |

## Quick start

**Prerequisites:** [uv](https://docs.astral.sh/uv/), Docker, a running Langfuse instance, and API keys for Anthropic, Voyage AI and TypeSafe. uv installs Python 3.12 for you.

```bash
uv sync                          # install dependencies
cp .env.example .env             # then fill in the keys
docker compose up -d             # start Qdrant on localhost:6335
uv run codegraph doctor          # check every service
uv run codegraph repo clone      # fetch FastAPI at the pinned release
```

`codegraph doctor` makes one cheap call to each service and prints a pass, warn or fail line for each:

```
PASS  qdrant         v1.20.3 at http://localhost:6335, 0 collection(s)
PASS  langfuse       keys accepted at http://localhost:3000
PASS  anthropic      key valid; models: claude-haiku-5-5 (Claude Haiku 5.5), claude-sonnet-5-5 (Claude Sonnet 5.5)
PASS  voyage-embed   voyage-code-4: 1024-dim vector (17 tokens)
PASS  voyage-rerank  rerank-3: top score 0.84
PASS  jev            model jev-1.14.0: route=structural (confidence 0.98)
```

## Commands

| Command | What it does |
|---|---|
| `uv run codegraph doctor` | Checks Qdrant, Langfuse, Anthropic, Voyage and Jev |
| `uv run codegraph repo clone` | Checks out the target repo at the pinned tag and verifies the commit |
| `uv run codegraph trace test` | Sends one test trace to Langfuse and prints its link |

## Configuration

All settings are environment variables, read from `.env`; [.env.example](.env.example) lists every one. Model and provider choices (embedding model, reranker, decision backend, Claude models) are settings, so experiments can switch them without code changes.

Qdrant runs on host port **6335** (not the default 6333), so it doesn't clash with other local Qdrant instances.

## Development

```bash
uv run pytest                    # unit tests (no keys or network needed)
uv run ruff check .              # lint
uv run ruff format .             # format
```

CI runs lint, the format check and the unit tests on every pull request. Tests that call real services are marked `integration` and skipped in CI.

## Project layout

```
src/codegraph/
  config/       settings and secrets
  ingestion/    repo cloning, tree-sitter chunking
  graph/        code knowledge graph and graph tools
  retrieval/    hybrid search and reranking
  decider/      Jev and LLM decision backends
  agent/        LangGraph agent
  evaluation/   evaluation harness and experiments
  api/, ui/     FastAPI backend and Streamlit UI
  cli.py, doctor.py, tracing.py
docs/
  HLevelP.md    high-level plan and decisions
  stages/       one file per stage, with its sub-tasks
eval/datasets/  evaluation questions
```
