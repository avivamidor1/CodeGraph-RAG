# CodeGraph RAG: project stages

## Decisions so far
| Area | Decision |
|---|---|
| Scope | **One main repo: FastAPI, pinned to a fixed commit.** Python only. A **second, held-out repo** (for example httpx) was planned for the end, to test generalization (Stage 11, skipped for now) |
| Tooling | **uv** for environments and dependencies, Python 3.12 |
| Chunking | **tree-sitter**: one chunk per function, method or class (classes and modules as skeletons with method stubs), plus Markdown doc sections. Indexed: the library, its tests, the docs' example apps and the English docs. Chunks over 1,500 tokens are split into parts at syntax boundaries, each with an exact line range |
| Metadata | A full schema (`chunk_id`, qualified name, kind, file and lines, source kind, parent, signature, decorators, docstring, is_test, is_private, source, content_hash). `qualified_name` follows Python's `__qualname__` and is shared by a definition's parts; `chunk_id` adds `#partN`. Plus a **context header**, stored apart from the source and added before indexing |
| Lookup retrieval | **Hybrid:** BM25 plus dense vectors, merged with RRF, then a cross-encoder reranker, with metadata filters. Stored in **Qdrant**: one collection, four named vectors (dense and BM25, each with and without the context header). BM25 uses a **code-aware tokenizer** (whole identifiers plus their parts) as sparse vectors, with Qdrant applying the IDF. **RRF runs in our code** (k = 60), so test chunks can be weighted. **Default (chosen in Stage 3):** hybrid, rerank-3 over the top 50 fused, header on, test chunks included with no weighting |
| Embedding model | **voyage-code-4** (Voyage AI), 1024 dimensions, with a disk cache. Local alternative behind the same interface: Qwen3-Embedding-0.6B, not built (an optional Stage 8 experiment, skipped in 8.14: it needs `torch`) |
| Reranker | **Voyage rerank-3** (fall back to rerank-2.5 if rerank-3 is not available to the account; rerank-2.5 has no free tokens). Scores are cached per question and document. A local reranker (Qwen3-Reranker-0.6B) and Jev as a reranker were optional Stage 8 experiments, skipped in 8.14 |
| Code graph | **NetworkX** (a `MultiDiGraph` keyed by edge type) behind a small `GraphStore` interface, saved as sorted node-link JSON (byte-identical rebuilds). Built with **deterministic static analysis** in three passes (definitions, imports, references), no LLM: **tree-sitter builds it, Python's `ast` checks it**. **Node IDs are the chunker's qualified names**, so nodes map straight to chunks; code outside the repo becomes External nodes named as imported. Edges: CONTAINS, IMPORTS, CALLS, INHERITS, REFERENCES (every `Depends`/`Security` form, callable instances included). Each edge keeps its sites, each with a rule and a **confidence level**: high (definitions, imports, `self`/`super` along the MRO), medium (the receiver's type inferred in one step from a constructor or annotation), low (one class in the repo defines the method name). Unresolved calls get one of four reasons |
| Code graph results (Stage 4) | **47 of 48 hand-checked edges correct** (low confidence 9/10, every other level all correct); every library INHERITS edge (124) and imported name (805) agrees with the running code. Library calls unresolved: 14.3% (12.2% without calls through stored callables), so **Jedi was skipped** by the rule fixed in advance (run above 15%). Measuring found three builder errors, each fixed and measured again. Graph tools should default to medium confidence and above. Details in the Stage 4 file |
| Graph tools (Stage 5) | **Seven LangChain tools**: `find_entity`, `get_callers`, `get_callees`, `get_subclasses`, `get_bases`, `get_impact`, `get_path` (the plan named four; inheritance needed its own, and the agent needs a way to ask which node a name means). Names resolved **without an LLM**: exact, re-exports through the graph's imports, dotted suffix, short name, then hybrid search for a description; fixed ranking rules, and a true tie returned as a choice. `Depends`/`Security` declarations count with calls. A call in a definition's signature or decorators counts as that definition's. Each tool returns an outline for the LLM and the chunks as `Document`s (the part of a split definition that holds the call), one Langfuse `tool` observation per call |
| Graph tools results (Stage 5) | On hand-written tool-call plans for the structural questions: **test essential recall 97.7, 10 of 11 complete, precision 91.8**, against 82.9 recall@10 for hybrid configuration C; dev 100. The one miss is the graph's known gap (a class passed as a value); `get_path` from `FastAPI.get` to `APIRoute` stops at the same gap (`route_class(...)`). Details in the Stage 5 file |
| Orchestration | **LangChain** for the components, **LangGraph** for the agent |
| Decisions | A **`Decider` interface** with two backends in one frame (cache, cost, Langfuse tracing, ordered fallback): **Jev** (TypeSafe, `typesafe-sdk`), the primary, and **Haiku 5.5 with structured output** (effort medium, adaptive thinking), the fallback. Decisions: the route and the test policy (one request), the context grade per chunk with sufficiency, and the grounding check per sentence. Text-producing steps (extracting entities, rewriting the query) are a `QueryWriter` on Haiku; extracted names are resolved on the code graph without search. Final answers use **Haiku 5.5** from Stage 8.12 (the user's decision: as correct as Sonnet 5.5 at a tenth of the cost, less faithful to its citations); **Sonnet 5.5 is the high-faithfulness option** (`ANSWER_LLM_MODEL=claude-sonnet-5-5 ANSWER_LLM_FALLBACKS=default`); Opus 5.5 was not tried (Stage 8's budget) |
| Decision layer results (Stage 6) | On the test split, each backend alone: route accuracy **86.0 (Jev)** and 84.0 (Haiku); chunk grades kappa 0.54 and 0.52 against hand labels; sufficiency 78.6 and 79.6 at dev-tuned thresholds (0.90 Jev, 0.80 Haiku), calling 8.7% and 23.2% of incomplete contexts sufficient; grounding catches 97.9% and 100% of false claims, flagging 4.2% and 8.5% of true answers. Jev is about 10 to 16 times faster (p50 about 0.2 s) and costs $0.41 against $1.89 per 1,000 questions, so it stays primary. **The test-policy filter is not applied by default:** every unsafe choice was a question answered from the tests without asking about them, and the filter lowered C's recall@10 on test (78.9 to 77.2); Stage 8 compares it end to end. Details in the Stage 6 file |
| Agent (Stage 7) | A **LangGraph workflow**: route (Jev; for graph routes Haiku extracts names) → hybrid search (C's top 10) and/or graph search (**Haiku plans up to 4 graph tool calls over 2 rounds**; our code runs them, so each is recorded once) → merge (at most 20 chunks) → grade (sufficient at 0.90 Jev / 0.80 Haiku, by the backend that answered) → **at most 2 rewrites that add to the context** → answer (**Sonnet 5.5**, effort medium, chunks with file line numbers, every claim cited as `path:start-end` and checked in code; `answered`, `partial` or `refused` without a model call) → grounding (Jev; **one revision**, then flagged). Decider failures take the conservative path, marked (a failed plan searches both). **Tracing:** our own span per node under `agent.run`, Langfuse's LangChain handler only on the chat models; cost computed from `LLM_PRICES_PER_MTOK` (formerly `DECIDER_PRICES_PER_MTOK`). The test policy and the route fallback are built but off by default, for Stage 8 |
| Agent results (Stage 7, dev) | On the 20 dev questions, answer prompt v2: **every trace met the trace contract** (read back from Langfuse), route accuracy 85.0, essential gold groups in the final context 82.8 and cited 85.8, **grounded 100**, no citation outside the context, 2 of 3 unanswerable refused and no answerable one, p50 13.9 s and $0.036 per question. The sufficiency threshold (0.90) is the open question: 6 complete contexts were still judged insufficient and 12 of 20 questions used both rewrites; Stage 8 chooses it. Details in the Stage 7 file |
| Final configuration (Stage 8.12) | **D\*** is the agent's default: at most **one** rewrite (threshold 0.90), the answer's context trimmed (test chunks over 30 lines cut to windows around the question's terms, graph outlines at 12 entries), the query rewrite on Haiku at effort low without thinking, the graph planner's prompt cache on; Jev decides, no route fallback, no test filter or weight, rerank 50, entity extraction kept. **Test split** (50 questions, Haiku answering): **+6.7 points over C** (clear; multi-hop +10.6, clear; older scoring), essential evidence in context 86.5 against 78.9, $3.31 against $1.82 per 1,000 questions, p50 7.5 s. **Dev, Sonnet answering:** 4.0 points below Stage 7 (not clear) at $25.47 against $38.40 per 1,000 and half the latency; Haiku answering scores the same at $2.53 but is less faithful. **D\*'s costs and latencies here are from partly cached runs** (Stage 13.1): with nothing cached, today's agent measured $5.05 and 8.8 s p50 on test, and an estimated $4.70 (Haiku) and $27.70 (Sonnet) on dev. **The answer model is Haiku 5.5** by the user's decision (2026-12-16), Sonnet 5.5 the documented option for more faithful citations. |
| Merge (Fix 1) | A round's new chunks ordered by **rerank score** for the round's query (graph-only chunks scored by the same reranker), and up to **2 bridge chunks** pinned: a cut chunk whose node is called from a kept chunk's text and calls another kept chunk's node (CALLS or REFERENCES, at least medium confidence), **both ends graded relevant or in the merge's first `AGENT_HYBRID_TOP_K`** (F1.8: the looser rule pinned only non-gold chunks). Settings `AGENT_MERGE_RERANK`, `AGENT_BRIDGE_PINS`. |
| Regression gate (Stage 8.13) | `codegraph eval gate`, a CI step that reads only committed files: each run named in `evals/<dataset>/gate.yaml` must be of the current code (prompt versions, configuration and the settings a run depends on, dataset, judge and key points; a change fails until a fresh judged run is committed) and meet thresholds set from 8.12's test results minus a noise margin (correctness ≥ 0.86, faithfulness ≥ 0.82, essential groups in context and cited ≥ 0.80, route ≥ 0.80, the trace contract on every question, ≤ $5 per 1,000 questions). |
| Release gate (Eval 1) | One release set of 78 cases by reference to the frozen sets (43 v1 test, 20 verified, 15 dialogues), run in one go (`codegraph eval release`) and gated with a bound per capability (overall correctness ≥ 0.85, multi-hop evidence ≥ 0.76, verified correctness ≥ 0.82, pass-through ≥ 5/6, and more: the measured level minus two run-to-run standard deviations). It replaced the three gated runs. **Its scoring is superseded by Eval 2.** |
| Honest scoring (Eval 2) | Four numbers instead of one average (fully correct, completeness, wrong claims, unneeded "not found"), `judge-v2.1`, and **release-v2** (102 cases). Three uncached runs: **65.2% fully correct** (60.4 to 69.6), no invented feature. Haiku 5.5 judges daily runs, Sonnet 5.6 one baseline run and each release, never in one table. New gate limits are proposed and not in force yet. Details: [eval-02](stages/eval-02-honest-scoring.md) |
| Answer judge (Stage 8.2–8.3) | **Haiku 5.5** (`judge-v1`, frozen) scores saved runs: correctness against key points per question (reviewed by Claude), faithfulness of each sentence against its cited lines, citation accuracy in code; scores go into the run file and onto the Langfuse traces. **Checked against 24 blind hand-graded answers:** correctness labels agree 95.8% (kappa 0.90, 100% on the held-out half), key points 93.8% (kappa 0.78), sentence verdicts 83.2% (kappa 0.34; the judge agrees with itself on 87–92%). A prompt revision fitted on the tuning half did worse on the held-out half and was not kept. **Correctness drives decisions; faithfulness only as a mean.** Details in the Stage 8 file |
| Tracing | **The existing self-hosted Langfuse**, with a new project `graphRAG` |
| Containers | **Qdrant** during development, plus **the API and the UI** from Stage 10 (two images, one Compose file; `codegraph serve init` bootstraps a fresh machine: secret files, the served index, checks). Langfuse runs separately in the existing setup |
| Evaluation | A four-layer evaluation, a set of comparison experiments, and a CI regression gate |
| Retrieval results (Stage 3) | On the 48 answerable test questions: recall@10 44.6 (BM25), 62.1 (A, dense), 60.9 (B, hybrid), **78.9 (C, hybrid plus reranker)**; the reranker's gain is the only clear one. The header helps BM25 and the reranker. Hiding test chunks unless the question is about tests loses 19 points on questions answered from the tests. Multi-hop stays at 46.5, the gap the code graph is for. Details in the Stage 3 file |
| Evaluation dataset | **70 hand-written questions** (20 lookup, 18 explanation, 16 structural, 16 multi-hop), including 8 answered from the tests and 5 unanswerable ones. **Gold is groups of evidence** (essential or supporting), each naming chunks by `qualified_name` or a `#partN` chunk ID, with equivalent chunks as alternatives; structural gold is checked with `grep` and `ast`, never with the code graph. **20 dev / 50 test**, stratified by category with a fixed seed: tune on dev, report on test. Version 1 is **frozen** by its content hash and mirrored in Langfuse as `fastapi-0124309-v1`; changes go into a v2. The LLM candidate generator (`DATASET_LLM_MODEL`) stays for later versions |

## The stages
Each stage has its own file in [stages/](stages/) with its sub-tasks. A stage's sub-tasks are written in detail only when the project reaches that stage.

### Stage 0: Foundations and setup
Set up everything later stages depend on: a uv project skeleton, configuration and secrets handling, Docker Compose for Qdrant, a new `graphRAG` project in the existing self-hosted Langfuse with tracing connected from the start, and a basic CI pipeline (lint and tests). The FastAPI repo is cloned and pinned to a commit.
**Done when:** `uv run` works, Qdrant is up, and a test trace appears in Langfuse.

### Stage 1: Parsing and chunking
A tree-sitter parser that turns the repo into function, method and class chunks with the full metadata schema and the context header. Docs and module docstrings are chunked separately.
**Done when:** every chunk has a stable qualified-name ID and correct `file:line` ranges, and unit tests pass on sample files.

### Stage 2: Evaluation dataset, version 1
Done early so every later stage can be measured. Write 60–80 questions over FastAPI in four categories (*lookup, explanation, structural, multi-hop*). Each question gets **gold chunks** (groups of equivalent evidence, each essential or supporting, named by qualified name or by a `#partN` chunk ID when only one part of a split definition holds the evidence), a **gold route** label and a reference answer with `file:line` citations. 70 questions, including at least 8 answered from the tests and 5 unanswerable ones, split 20 dev / 50 test. Version 1 is written question by question by Claude, each checked against the source; the LLM candidate generator stays available for later versions. The labeling guide is [evals/README.md](../evals/README.md). The set is uploaded as a Langfuse dataset.
**Done when:** the dataset is versioned in the repo and in Langfuse.

### Stage 3: Hybrid retrieval and retrieval evaluation
Index the chunks in Qdrant (dense vectors, plus BM25 as sparse vectors or in memory), then add RRF fusion, the cross-encoder reranker and metadata filters, all as LangChain components and traced in Langfuse. Build the retrieval evaluation harness (recall@k and MRR, per category).
**Experiments:** A (vector only), B (hybrid), C (hybrid plus reranker), **the context header on versus off**, and **how to handle test chunks** (all chunks; tests left out unless the question is about tests; separate quotas; lower test scores), because tests outnumber library code about 9 to 1 in the index. Stage 2's dataset includes questions about tests so this can be measured. **Outcome:** C with the header and rerank depth 50 is the default, test chunks stay in without weighting, and Qdrant's server-side BM25 was added as a reference row for the tokenizer.
**Done when:** a first results table exists.

### Stage 4: Building and validating the code graph
The three-pass builder (definitions, imports, references) with resolution rules, confidence levels on edges, External nodes for code outside the repo, and REFERENCES edges for `Depends`. The graph is saved to a file and sits behind the `GraphStore` interface.
**Validation:** edge precision on 50 hand-checked edges, and the unresolved-call rate broken down by reason. Optionally, upgrade low-confidence resolution with **Jedi** and report precision before and after.
**Outcome:** 47 of 48 edges correct after two fixes found by the measurement; every library base class and import agrees with the running code (a check added to the plan, covering the whole population); library unresolved share 12.2% without stored callables, so Jedi was skipped.
**Done when:** the graph's quality is measured and documented.

### Stage 5: Graph retrieval tools
Entity resolution (exact name match first, with hybrid search as a fallback to find starting nodes). The traversal tools `get_callers`, `get_callees`, `get_subclasses`, `get_bases`, `get_impact` and `get_path`, plus `find_entity`, each limited in depth. Node IDs are turned back into chunks, and an outline of the path is built for the LLM. The tools are exposed as LangChain tools.
**Outcome:** on hand-written tool-call plans for the structural questions, test essential recall 97.7 (10 of 11 complete) at precision 91.8, against 82.9 for hybrid search at 10; the one miss is the graph's known gap for callables passed as values. One rule was added from a dev question: a call in a definition's signature or decorators counts as that definition's.
**Done when:** the tools return correct, traced results on the structural questions from the dataset.

### Stage 6: The decision layer
The `Decider` interface with its **Jev** and **Haiku structured-output** implementations, covering:
- the router (lookup, structural or both, with confidence)
- the context relevance grader
- metadata filter selection
- the grounding check

Haiku also handles entity extraction and query rewriting.
**Measured on its own:** route accuracy, filter accuracy, agreement between the grader and hand labels, and latency and cost for each implementation.
**Outcome:** both backends pass one contract suite (on recorded responses) and switch in configuration; labeled sets were made for the grader (350 chunk grades, 134 context sets from gold) and the grounding check (a false variant of each reference answer). On test, Jev routes 86% right, grades chunks at kappa 0.54, keeps false "sufficient" to 8.7% at a dev-tuned 0.90 threshold and catches 97.9% of false claims, at about 0.2 s and $0.41 per 1,000 questions; Haiku is close on accuracy but slower, costlier and less repeatable, so it is the fallback. The decided test filter can hide answers that sit in the tests, so the agent searches everything by default.
**Done when:** both implementations pass the same tests and can be switched in configuration.

### Stage 7: The LangGraph agent
The agent connects everything:
`route → hybrid / graph / both → grade_context → rewrite_query (at most 2 loops) → generate (with required file:line citations, and a refusal when the context is insufficient) → grounding_check`
Every node is a Langfuse span carrying its decision, confidence, chunk IDs, tokens and cost.
**Outcome:** the graph route plans its own tool calls with Haiku; answers are `answered`, `partial` or `refused`, with citations checked in code and one revision after a failed grounding check; `codegraph ask` answers one question and `codegraph eval agent` runs a split with every trace read back and checked. On dev, answer prompt v2 (written from v1's failures) is grounded on every answer at $0.036 per question (p50); the sufficiency threshold is left for Stage 8.
**Done when:** the agent answers all question types end to end with complete traces.

### Stage 8: Full evaluation and experiments
- **End-to-end metrics:** correctness, faithfulness, citation accuracy, and agent path metrics (route accuracy, tool use, number of loops)
- **Experiment D:** the full agent with graph tools, compared with A, B and C, **reported per question category**
- **Jev against the LLM decider:** accuracy, p50 and p95 latency, cost per 1,000 queries, and whether falling back to both routes on low confidence helps
- **Checking the LLM judge:** compare it with your own grading on about 20 answers and report how often you agree. The judge is **Haiku 5.5** (`JUDGE_LLM_MODEL`), cheap and not the answering model; this check decides whether it is good enough
- **CI regression gate:** a pull request fails if scores fall below a threshold
- **Budget (decided 2026-12-15):** the rest of the stage is capped at **$3.50** of API spend ($2.00, raised by $1.50 after 8.8 to fund the live runs of 8.9 to 8.11). Haiku 5.5 writes the answers in every dev experiment and ablation; Sonnet 5.5 only in the final comparison (and baseline C, to match A, B and D). No Sonnet repeats of the agent (noise from bootstrap intervals), and **Opus 5.5 is not tried**. A ledger in the Stage 8 file records every run's cost

**Done when:** the final results tables are complete, with experiments recorded in Langfuse.

**Outcome:** every run is judged (correctness against hand-reviewed key points, faithfulness, citations; the judge checked against 24 blind hand grades) and recorded as a Langfuse experiment. On the 50 held-out test questions the final agent D\* covers **6.7 points more of the needed facts** than one search with the same answer step (clear; multi-hop +10.6, clear; the older scoring, replaced in Eval 2) at $3.31 per 1,000 questions and 7.5 s p50. From Stage 7, one rewrite instead of two, a trimmed answer context, a cheaper query rewrite, a cached graph planner and **Haiku 5.5 answering** (the user's choice; Sonnet 5.5 is the more faithful option) cut the cost from $38.40 to $2.53 per 1,000 dev questions and p50 latency from 13.9 s to 6.3 s, at a correctness difference 20 dev questions cannot resolve (the later figures are from partly cached runs; with nothing cached, an estimated $4.70 and 10.2 s, Stage 13.1). The Haiku decider, a route fallback, the test filter and weight, a shallower rerank and dropping entity extraction were tried live and rejected. A repeat measured the noise (7.2 points per question). `codegraph eval gate` checks committed runs in CI. Jev as a reranker and the local Qwen3 models were skipped. Spend $2.79 of the $3.50 cap. Details: [stage-08](stages/stage-08-full-evaluation.md#results-815).

### Stage 9: Incremental indexing
Save the last indexed commit, then use `git diff` to find changed files. For each file, compare chunk hashes so that only changed chunks are embedded again, and delete or add chunks as needed. The code graph is rebuilt in full at the new commit (about 3 s) and its diff against the old graph is reported (decided 2026-12-17: its name resolution is global, so a call anywhere can change with a method added elsewhere, and an incremental graph would save about 2 s for a large risk to exactness). BM25's average lengths are stored with the index and kept on updates: only added or changed points are encoded, and every sparse vector is refreshed when an average drifts more than 1% or on `--refresh-bm25` (decided 2026-12-17: over four FastAPI releases the average moved 0.15% and a stale one left the top 10 unchanged, while a full refresh writes every point on every push). The context header keeps its line numbers (decided 2026-12-17: removing them would cut an update's embedding 3 to 5 times, but did not help retrieval and leaned worse for the default, −1.3 recall@10 over 65 questions, not clear), so a chunk that only moved re-embeds its header vectors. Updates write new points before deleting old ones and write the fingerprint last. Run it with `uv run codegraph index --update`, and optionally from a GitHub Action.
**Done when:** a CI test shows an incremental update matches a full rebuild exactly, and the time and embedding savings are measured.

**Outcome:** `codegraph index --update --to REF --collection NAME` moves an index, its chunks and its code graph to a new commit. It re-chunks only the files `git diff` reports, embeds only texts no stored vector covers, and keeps the BM25 pivot until it drifts 1%. It writes in a crash-safe order and ends by making Qdrant vacuum stale vectors: Qdrant's BM25 IDF counted them, which a server comparison found. The CI tests check that updates through a fixture repo equal full rebuilds; on the Qdrant server, all five real updates (FastAPI 0.165.2 → 0.168.1, release by release and in one jump) equalled full rebuilds, dense vectors bit for bit. Run cold, an update sent **8–15% of a full build's tokens** ($0.03–0.06 against $0.41) and took **16–27 s against about 105 s**. The GitHub Action (9.8) was skipped: **scheduled or automated updates are planned for the move to production.** Spend $0.58. Details: [stage-09](stages/stage-09-incremental-indexing.md#results).

### Stage 10: Serving and UI
A FastAPI backend and a thin **NiceGUI** UI showing answers with clickable citations, an interactive view of the part of the code graph used, the route that was taken, and a link to the Langfuse trace, with **follow-up questions** (a rewrite step in front of the unchanged agent). The UI is a separate uv project that talks to the API only over HTTP and SSE, against a committed OpenAPI contract checked in CI, so it can be swapped later. Built to production level: API keys, rate limits and a daily budget, bounded concurrency, honest health checks, zero-downtime index updates, secrets kept out of images and logs, logs, metrics and traces. Packaged as Docker images built with uv; one Compose file (Qdrant, the API and the UI) connects to the existing Langfuse. Decisions D1–D13 in the stage file (agreed 2026-12-19); budget $1.30.
**Done when:** `docker compose up` starts a working demo; a judged dev run through the API matches 8.12's D\* within noise; follow-ups are measured on a conversation set; a live index update is served without a restart; the failure drills pass and CI builds, scans and smoke-tests the images. **10.13 (the parity run, live update, load and drills on the real stack) was deferred by the user on 2026-12-21** to save budget and time; those items are covered by unit tests only (stage file, "Deferred: 10.13").

**Outcome:** a FastAPI service and a NiceGUI UI.
- **The API** serves its own collection from a hash-checked serving bundle. It has API keys, rate limits, a daily budget, bounded run slots and deadlines, an index watcher that swaps in a new release without a restart, JSON logs, Prometheus metrics and its own Langfuse environment.
- **The UI** is a separate uv project that knows only the committed OpenAPI contract. It shows answers with clickable citations, the code-graph view, the route and the trace link.
- **Follow-up questions** go through a condenser (`condense-v3`) in front of the unchanged agent. On a frozen set of 33 dialogues it passes pass-through (10/11) and entity retention (20/22), but misses the 5-point end-to-end target (+6.3, interval −3.0 to +16.3).
- **Packaging:** two images from one Dockerfile and a hardened Compose stack. A fresh machine is bootstrapped with `codegraph serve init`. CI lints, builds, scans and smoke-tests the images and checks the contract.
- **Security:** a review found no high-confidence vulnerability; two smaller ownership and error-text points were fixed.
- **Deferred:** the parity run through the API, the live update, load and drills (10.13, the user's decision).
- **Runbook:** [docs/serving.md](serving.md), including what is still not production (TLS and a proxy, one replica, no registry, no scheduled updates).

Spend $0.85 of $1.30. Details: [stage-10](stages/stage-10-serving-ui.md).

### Fix 1: graph chunks lost at the merge, and the verified set (after Stage 10)
A defect found after Stage 10: graph search found the functions that connect a question's code (`solve_dependencies` between the request handler and `request_body_to_args`), but the merge ranked graph chunks by discovery order and cut them before grading. **The merge now orders each round's new chunks by rerank score** for the round's query (graph-only chunks scored by rerank-3; `AGENT_MERGE_RERANK`), **and pins up to 2 cut chunks that connect two kept ones in the code graph** (`AGENT_BRIDGE_PINS`); both are `AgentConfig` fields. A **verified evaluation set** (20 questions written and checked outside the project, kept byte for byte in `evals/fastapi-0124309/verified/`) is part of the workflow through `--dataset verified` and is gated. **Results:** v1 test split, correctness unchanged, essential evidence in context 89.4 against 86.5 (+2.9, interval [0, +6.3]), multi-hop +13.9 (clear); verified set, source symbols in context 73.2 against 72.0 and cited 73.2 against 67.8, a score 4.6 points lower, a difference that sits on questions whose context did not change (noise). Spend $0.74 of $1.00. Details: [fix-01](stages/fix-01-graph-merge.md).

### Stage 11: Generalization test on the held-out repo
**Skipped for now** (the user, 2026-12-21; maybe later if the project expands).
Run the same pipeline on the second repo **without tuning**, using a small question set of 15–20 questions. Report honestly where quality holds up and where it drops.
**Done when:** a generalization section with results exists.

### Stage 12: Public production demo and deployment
**Done 2026-12-22** (approved 2026-12-21; decisions D1–D14 in [stage-12](stages/stage-12-public-demo.md)); hosting was revised to Railway in 12.1.
**Outcome:** live at `https://codegraph.autofiy.app`. Request, approval, sign-in, a cited answer and its charge were seen on the live site; a backup was restored equal to the live database; a faked client address does not get past the limits. Reject, invite, revoke and a budget refusal rest on unit tests and the user's own checks. A security review leaves no high-severity finding open. The agent is unchanged, so the evaluation gate stands. Merged (PR #13). **12.13, the nightly update to new FastAPI releases:** merged (PRs #14 and #15); the site has served 0.168.4 since 2026-12-23.
Run the existing app (the Stage 10 API and UI serving D\*, unchanged) as a live public demo for **at most 10 approved users**:
- a visitor requests access with an email address, and the admin is notified by email;
- the admin approves or rejects, and an approved user signs in with a personal magic link;
- each user has a **$0.30 budget**, enforced in the API by reserving before a run and settling after it, with one active run per user;
- the admin manages users, budgets, invitations and revocation through admin API routes, a CLI and a small admin page.

All authentication, access control and budget logic stays in FastAPI; NiceGUI stays a thin client of the contract.
**Setup:**
- **Railway** (the user's existing account), with three services: `ui` public at `codegraph.autofiy.app` with Railway's TLS, and `api` and `qdrant` on the private network only;
- Supabase Free Postgres for the app's data;
- Qdrant self-hosted as a private service, restored from the bundle's snapshot, which the API fetches at first boot with a pinned hash;
- Resend for email, from the same subdomain;
- Langfuse Cloud Hobby for production traces (the evaluation keeps the self-hosted Langfuse).

Railway was chosen over a Hetzner VM in 12.1: no server to administer, at about $9–12 a month of usage against about €6. The domain is the user's own ($0). Plus capped model use. Every external step is guided click by click.
**Done when:** the demo is live over HTTPS with only the proxy exposed, the whole flow works on the live stack, budgets hold under concurrent requests, and a security review is clean.

### Stage 13: Documentation and portfolio packaging
**Done 2026-12-24, pull request open** (decisions P1–P6 in [stage-13](stages/stage-13-documentation.md)). The user's read-through of the walkthrough is still open.

**A README for a stranger**, with the longer material in `docs/`:
- the architecture diagram, and a note separating the two graphs (LangGraph's workflow graph and the code graph)
- the results tables
- trace screenshots and links
- the design decisions (NetworkX over Neo4j, deterministic graph over LLM-extracted, Jev with an LLM fallback)
- honest limits (approximate call resolution, Python only)
- a demo GIF

**A project walkthrough for the user's own use**, a separate visual file the README does not link to: what each stage built, the architecture, and the real flows (ingestion, retrieval and answering, LangGraph against the code graph, serving, the nightly update and deployment).

**Done when:** a stranger can understand the project, run it (tested on a fresh clone) and trust the results, and the walkthrough covers every flow, checked against the code.

**Outcome:** a README of about 130 lines with a demo recorded on the live site, and [architecture](architecture.md), [results](results.md) and [commands](commands.md) behind it. The [walkthrough](project-walkthrough.html) has 11 chapters, one of them following a real question through every step. Checking the facts first found that D\*'s published cost and time came from partly cached runs; measured uncached, the agent costs **$5.05 per 1,000 questions with a median of 8.8 s**. The README was tested on a fresh clone. The history holds no secrets, and the project is MIT licensed. Going public is the user's step.

## Timeline (about 4 weeks)
| Week | Stages |
|---|---|
| 1 | 0, 1, 2, and the start of 3 |
| 2 | Finish 3, then 4 and 5 |
| 3 | 6, 7, 8 |
| 4 | 9, 10, 11 |
| 5 | 12 (the public demo, added 2026-12-21), 13 |

Stages 9 and 11 can be shortened if time runs out. Stages 2, 3 and 8 are the core of the portfolio, so protect those.
