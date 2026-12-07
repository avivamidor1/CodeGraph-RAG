# Stage 1: Parsing and chunking

**Status:** In progress. Sub-tasks done: 1.1, 1.2, 1.3.

## Goal
A tree-sitter parser that turns the repo into function, method and class chunks with the full metadata schema and the context header. Docs and module docstrings are chunked separately.

## What the pinned repo looks like (FastAPI 0.165.2, commit 0124309)
Measured before planning, because it drives the design:

| Folder | Files | Lines | What it is |
|---|---|---|---|
| `fastapi/` | 54 `.py` | 23,861 | The library: 583 definitions (379 functions, 79 async functions, 125 classes), 53 functions nested inside other functions |
| `tests/` | 658 `.py` | 99,393 | The test suite |
| `docs_src/` | 487 `.py` | 9,051 | Small example apps that the docs include |
| `docs/en/` | 159 `.md` | 27,565 | English docs (other languages are translations of these) |
| `scripts/` | 34 `.py` | 4,030 | Maintainer tooling |

Some definitions are very large. `FastAPI` is a 5,079-line class and `APIRouter` a 4,552-line class. 65 definitions are over 100 lines, mostly because every parameter carries an `Annotated[..., Doc("""...""")]` description (862 `Doc(` calls). For example `APIRouter.post` is 407 lines, and almost all of that is its signature. So "one chunk per definition" needs two rules: classes become a **skeleton** chunk, and definitions over a size budget are **split into parts**.

## Decisions for this stage
- **What gets indexed:** `fastapi/`, `tests/`, `docs_src/` and `docs/en/**/*.md`. Not `scripts/` and not the translated docs. The include and exclude globs live in the settings. Every chunk gets a `source_kind` (`library`, `test`, `example`, `doc`) so retrieval can filter.
- **Two IDs:** `chunk_id` is unique per chunk. `qualified_name` names the definition, and the parts of a split definition share it. Gold answers in Stage 2 and the code graph in Stage 4 refer to `qualified_name`; Qdrant stores `chunk_id`.
- **ID format:** Python's own `__qualname__` rules under the module path: `fastapi.routing.APIRouter.add_api_route`, a nested function is `fastapi.routing.get_request_handler.<locals>.app`, and a part is `...add_api_route#part2`. A name defined twice in one scope (a property setter, `@overload`, an `if`/`else` definition) gets `@2`, `@3` in source order. Doc sections use `docs/en/docs/tutorial/body.md#create-your-data-model`.
- **Nested definitions get their own chunks** as well as staying inside their parent's code. The code graph needs them, and the inner function is often the real logic (`get_request_handler.<locals>.app`).
- **Line ranges** are 1-based and inclusive, and a decorated definition starts at its first decorator. Citations print as `fastapi/routing.py:2413-2470`.
- **Size budget:** `CHUNK_MAX_TOKENS` in the settings (default 1,500, estimated as characters / 4 so no tokenizer download is needed). Over the budget, a definition is split at the boundaries of its parameters and body statements, never in the middle of one.
- **Context header** is stored apart from the code, so Stage 3's header on/off experiment only flips a flag.
- **Markdown** is split by a small heading splitter that knows about code fences, not a new dependency.

## Sub-tasks
Effort: **medium** for standard sub-tasks, **high** for hard ones that need more reasoning. Every sub-task ships its own unit tests on small fixture files in `tests/fixtures/chunking/` (no API keys, no cloned repo needed).

| # | Sub-task | Details | Effort |
|---|---|---|---|
| 1.1 | **Parser and file discovery** | `uv add tree-sitter tree-sitter-python` (check the current py-tree-sitter API first). `codegraph.ingestion.parser`: load the Python grammar once, parse bytes, and report syntax errors (`has_error`, with the location) without stopping the run. `codegraph.ingestion.files`: walk the repo with the include and exclude globs from the settings, in sorted order; map each path to its module name (`fastapi/routing.py` → `fastapi.routing`, `__init__.py` → the package) and its `source_kind`. New settings go into `.env.example` | medium |
| 1.2 | **Chunk schema** | A pydantic `Chunk` model in `codegraph.ingestion.chunk`: `chunk_id`, `qualified_name`, `kind` (`module`, `class`, `function`, `method`, `doc_section`), `repo`, `commit`, `file_path`, `start_line`, `end_line`, `module`, `parent_name`, `parent_class`, `part` / `part_count`, `signature`, `decorators`, `docstring`, `is_async`, `is_test`, `is_private`, `source_kind`, `source` (the text that gets indexed), `header`, `content_hash` (SHA-256 of `source`, used by Stage 9), `token_estimate`, and for docs `heading_path` and `references`. The ID rules from the decisions above, JSON Lines round-trip, and tests for each rule | high |
| 1.3 | **Function and method chunks** | Walk the tree with a scope stack: functions, async functions, methods, and nested functions and classes (`<locals>`). Pull out the signature (normalized whitespace), decorators, docstring, `is_async`; `is_private` (a leading underscore on the name, but not dunders), `is_test` (under `tests/`, a `test_*` function or a `Test*` class). Decorated definitions start at the first decorator. Duplicate names get `@2`. Fixtures cover each case, including a property getter and setter and an `@overload` set | high |
| 1.4 | **Class skeletons and splitting large definitions** | A class chunk is a skeleton: decorators, the `class` line with its bases, the docstring, class-level fields and assignments, and each method's signature line followed by `...`, with the full class's line range. A definition over `CHUNK_MAX_TOKENS` is split into `#part1..N` chunks at parameter and statement boundaries; every part has its exact line range, the same `qualified_name`, and `part` / `part_count`. Tested on a fixture that mimics `APIRouter.post` (a long `Doc()` signature) and one with a long body | high |
| 1.5 | **Module chunks** | One `module` chunk per Python file that has a docstring or top-level code: the docstring plus top-level imports, constants, `__all__` and `if __name__ == "__main__"`, with each function or class shown as a one-line stub. Long modules such as `fastapi/status.py` go through the same splitting as 1.4 | medium |
| 1.6 | **Markdown doc chunks** | Split `docs/en` pages at H1–H3 headings (ignoring `#` lines inside code fences). Each section keeps its heading path, line range and a slug ID (with `-2` for repeated headings). Sections under ~50 tokens merge into the one before; sections over the budget split at paragraph boundaries. MkDocs include lines such as `{* ../../docs_src/body/tutorial001_py310.py hl[4] *}` are resolved to repo paths and stored in `references`, so a doc section can later be linked to its example code | medium |
| 1.7 | **Context header** | `render_header(chunk)` and `embedding_text(chunk, with_header=True)`. Code header: file and line range, module, class, kind and name, a short signature (parameter names only, since full FastAPI signatures are hundreds of lines), decorators, and "part 2 of 3" when split. Doc header: file and heading path. Snapshot tests fix the exact format | medium |
| 1.8 | **Chunking pipeline and CLI** | `uv run codegraph chunk`: check the repo is at the pinned commit (`ensure_repo`), chunk every file, and write `data/chunks/fastapi-0124309.jsonl` plus `stats.json`. Print a summary: chunks by kind and by `source_kind`, split definitions, parse errors, and token-size percentiles. Traced in Langfuse as one `chunk-repo` trace (a span per phase, the stats as its output). Output is deterministic: two runs give byte-identical files | medium |
| 1.9 | **Validate on the real repo** | `uv run codegraph chunk --check`, plus a pytest marked `repo` that is skipped when the repo is not cloned (so CI skips it). Checks: (a) every non-skeleton chunk's `source` equals its file's lines `start_line..end_line` exactly; (b) every skeleton line appears inside its range; (c) all `chunk_id`s are unique; (d) **coverage against Python's own `ast`**: every `def`, `async def` and `class` in the indexed files has a chunk with the same qualified name and start line, and any miss is listed; (e) IDs and hashes are identical across two runs. The numbers (chunk counts, coverage, sizes) are written into this file | high |
| 1.10 | **Update the docs** | README (the `chunk` command, the chunk schema, the header format), `.env.example`, the progress table in `CLAUDE.md`, and `docs/HLevelP.md` for the decisions above (`chunk_id` versus `qualified_name`, what is indexed, splitting) | medium |

## Progress notes
- **1.1 (done):** tree-sitter 0.27.0 with tree-sitter-python 0.25.0. With the default globs, discovery on the pinned repo finds 1,358 files: 54 library, 658 test, 487 example and 159 doc files, matching the measurements above. Every Python file gets a module name. Parsing all 1,199 Python files takes about 0.3 seconds, with no syntax issues. The folder decides `source_kind` before the file name does, so the six `docs_src/**/test_main.py` files count as examples, not tests.
- **1.2 (done):** `codegraph.ingestion.chunk` holds the `Chunk` model, the ID rules (`child_qualified_name`, `NameDeduper`, `make_chunk_id` / `split_chunk_id`, `slugify`, `doc_qualified_name`) and JSON Lines read and write. Changes from the plan:
  - The enclosing scope is `parent_name`, not `parent_id`. It holds a qualified name (the enclosing module, class or function), not a `chunk_id`. A part's whole definition has no chunk of its own: its parts link through their shared `qualified_name` plus `part` / `part_count`.
  - `language` (`python` or `markdown`) is stored on every chunk.
  - The model checks itself. It is frozen, rejects unknown fields, and fills in `content_hash` and `token_estimate` from `source`; given values must match. `chunk_id` must follow the ID rules, and the fields must fit the chunk's kind: a method needs a `parent_class`, a doc section has no module, and a module chunk is named after its module. A corrupted line in a chunks file fails with its line number.
  - About half of the English doc headings (1,146 of 2,279 heading-looking lines) carry an explicit MkDocs anchor such as `{ #request-body }`. 1.6 will use that anchor when there is one, and `slugify` otherwise.

- **1.3 (done):** `codegraph.ingestion.python_chunker` walks the tree with a scope stack: `collect_definitions` finds every `def`, `async def` and `class`, including ones inside `if` / `try` blocks and inside other functions, and `chunk_python_file` turns functions and methods into chunks. Class chunks come in 1.4 and module chunks in 1.5. Results on the pinned repo:
  - All 1,199 Python files give 7,240 definitions and 6,263 function and method chunks, in about 1 second, with no duplicate IDs.
  - **A quick check against Python's own `ast` matches all 7,240 definitions exactly:** the same qualified names (with `@2` for repeats), the same start lines (counting decorators) and the same end lines. The full check, with every chunk's text compared to the file, is 1.9.
  - `is_test` follows pytest's naming (`test*` functions, `Test*` classes, and everything inside them) plus test files. That matters: 29 example chunks are real tests inside example files that are not named `test_*.py`, such as `docs_src/app_testing/tutorial001.py`.
  - Signatures and decorators are one line with comments removed.
  - **For 1.4:** 101 chunks are over the 1,500-token budget. The largest, `tests.test_include_router_defaults_overrides.test_openapi` (about 96,000 tokens), is mostly one `assert ... == {...}` statement. Splitting only at statement boundaries is not enough: one statement that is over the budget must be split further, at the boundaries of its own child nodes (and at line boundaries as a last resort).

## Done when
Every chunk has a stable qualified-name ID and correct `file:line` ranges, and unit tests pass on sample files. Concretely: `uv run codegraph chunk --check` reports 100% `ast` coverage of definitions, exact line ranges and unique IDs on the pinned repo, and the unit tests pass in CI.
