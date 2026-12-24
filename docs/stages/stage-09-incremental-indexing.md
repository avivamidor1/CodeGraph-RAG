# Stage 9: Incremental indexing

**Status:** Done (9.1 to 9.7 and 9.9; 9.8 skipped by the user's decision, for later). Results below, merged (PR #10). The automated update was built later, as 12.13.

## Goal
Save the last indexed commit, then use `git diff` to find changed files. For each file, compare chunk hashes so that only changed chunks are embedded again, and delete or add chunks as needed. The code graph is rebuilt in full at the new commit and its diff against the old graph reported (option A below). Run it with `uv run codegraph index --update`, and optionally from a GitHub Action.

## Done when
A CI test shows an incremental update matches a full rebuild exactly, and the time and embedding savings are measured.

## Results
- **Exact.** The CI tests (local Qdrant, a fake embedder, a fixture repo with eight kinds of change) check that every update, chained or in one jump, writes the same chunks file and stats byte for byte as a full run. They also check, with the production comparison, that it gives the same collection as a full rebuild. On the Qdrant server, all five real updates (FastAPI 0.165.2 → 0.166.0 → 0.167.0 → 0.168.0 → 0.168.1, and 0.165.2 → 0.168.1 in one jump) equalled full rebuilds: the same points, payloads and sparse vectors, every dense vector bit-equal, the same top 50 in 80 searches, and byte-identical chunks and graph files (9.6, 9.7).
- **Savings, measured cold** (no embedding cache, as on a fresh machine). An update sent **8–15% of a full build's tokens**: $0.03–0.06 against $0.41, and 608–1,302 texts against 19,431. It took **16–27 s against about 105 s** for a cold full build, 4–6.5× faster. With every vector cached, a full rebuild takes 18–21 s, as fast as an update, so the saving is for machines without the cache, and it grows with the repo (9.7).
- **What it costs, and why.** Most of an update's embedding is the header vectors of chunks that only moved (520–879 per release), because the header keeps its line range. Removing it would cut an update's embedding 3–5× but did not help retrieval, and leaned worse for the default (9.1). Four releases one at a time cost 2.8× one jump, since the same files (the release notes most of all) shift every release.
- **Found on the way.** Qdrant's BM25 IDF counts deleted and overwritten vectors until it vacuums them, which by default waits for 20% of a segment. So updates now end by forcing a vacuum (9.6). And a relative `DATA_DIR` put the first real worktree inside the pinned clone (fixed and tested, 9.5).
- **The code graph** is rebuilt in full (3.2–3.9 s) and diffed. In all five releases no edge changed outside the files git reported, but a full rebuild doesn't have to prove that each time (9.4, 9.7).
- **Spend:** $0.58 (the header experiment $0.29, 9.3's server check $0.056, 9.7's cold runs $0.234).

## For later: automated updates (the user's decision, 2026-12-18)
9.8 was skipped. **Scheduled or automated incremental updates are to be added when the project moves to production.** Examples: a GitHub Action, or a cron job that runs `codegraph index --update` when FastAPI tags a release, or a weekly dry run that reports the cost. They need what this local project does not have: a Qdrant reachable from the runner, a Voyage key in its secrets, and the base commit's chunks file (or the collection's payloads) where the runner can read them. The command is ready for it:
- it is idempotent and resumes after a crash;
- `--dry-run` prices an update without writing;
- `--collection` must be named, so a scheduled job cannot move the evaluation index by accident;
- each run is one Langfuse trace.

## What exists today (read before planning)
- **The index** (`codegraph.retrieval.index`): one Qdrant point per chunk, id UUID5 of the `chunk_id`, the whole chunk as payload, four named vectors (`dense_header`, `dense_source`, `bm25_header`, `bm25_source`). The collection's metadata holds a fingerprint (repo, **commit**, chunks file hash, embedding model and dimension, BM25 k1, b and tokenizer version) and the BM25 statistics. So the last indexed commit is already saved, and the old chunks can be read back from the payloads (`chunk_from_payload`) without the old chunks file. Building into a collection with another fingerprint is refused unless `--recreate`.
- **Embedding cost:** Stage 3's full build sent 19,431 distinct texts, 3,437,919 tokens, $0.41 at list price, in about 1 min 45 s. A rebuild from the embedding cache (`data/cache/embeddings.sqlite`, keyed by text) takes about 4 s and sends nothing. So the cache already makes unchanged texts free **on this machine**; an honest saving has to be measured without it (a fresh machine, CI, a GitHub Action).
- **The context header holds the chunk's line range** (`# fastapi/routing.py:4588-4721`). One line added near the top of a file shifts every later chunk in it: their source is unchanged but their header text is new, so `dense_header` must be embedded again (a full rebuild would embed the new text too). `dense_source` and `bm25_source` are unchanged. Changing the header is out of scope (it would change retrieval and the gate's runs).
- **BM25's term-frequency part uses the corpus' average length** (`BM25Stats.avg_length`, one per sparse vector), which changes on nearly every update. Qdrant applies IDF itself (`Modifier.IDF`), so IDF stays right as points come and go; the stored TF weights do not.
- **Every payload holds `commit`**, so a full rebuild at the new commit differs from the old index in every point's payload.
- **Chunking is per file**, except doc sections, whose `references` list the example files their include lines pull in (`resolve_references` checks those paths in the repo).
- **The code graph** is built in about 3 s (definitions 1.2 s, imports 0.3 s, references 0.8 s, depends 0.3 s, write 0.25 s). Its resolution is global, not per file: re-exports through `__init__`, MRO across files, and the `unique_method_name` and `ambiguous_method` rules, which depend on every method name in the repo (adding a method anywhere can turn a resolved call into an ambiguous one).
- **The repo** is a shallow clone at 0.165.2 (`ensure_repo` checks the pin). Later releases: 0.166.0 (`23f37ae`), 0.167.0 (`db70c3c`), 0.168.0 (`a11076c`), 0.168.1 (`37949d8`). `git diff A B` needs only the two commits' trees, so depth-1 fetches of both are enough.
- **The evaluation stays pinned to 0124309.** The dataset's gold lines, the gate's committed runs and `codegraph_chunks` all belong to it. Stage 9 must not move the evaluation collection, the clone in `data/repos/fastapi`, or any setting in `recorded_settings`, or the gate needs a fresh judged run.
- **qdrant-client 1.20.0** (installed) has `update_vectors`, `delete_vectors`, `set_payload`, `overwrite_payload`, `scroll`, and `update_collection(metadata=...)`; its local mode (`QdrantClient(":memory:")`) supports collection metadata and the IDF modifier, so CI can run the index without a Qdrant server (confirmed in 9.1, with one difference noted there).

## Decisions for this stage (agreed 2026-12-17)
- **"Exactly" means** (fixed in 9.1, see its notes): the updated collection and a full rebuild at the new commit, **both taking each text's vector from one source** (the embedding cache on this machine, a deterministic fake in CI), have the same point ids, equal payloads, equal sparse vectors (as index-to-value maps), equal dense vectors (bit-equal on the Qdrant server; within one float32 step in local mode), the same fingerprint and the same integer BM25 totals, and the same top 50 for a fixed set of queries. The chunks file is equal line for line, and the graph files byte for byte. Voyage itself does not return the same vector twice for one text, so no comparison can ask two separate embedding calls to agree.
- **What is diffed:** files from `git diff --name-status -M A B` (filtered by `INDEX_INCLUDE` and `INDEX_EXCLUDE`); chunks by `chunk_id`, and within a chunk by **the text each vector is made from**: the header text decides `dense_header` and `bm25_header`, the source decides `dense_source` and `bm25_source`; anything else that changed (lines, `commit`) is a payload update only.
- **Vectors are reused from the collection, not the embedding cache.** Before embedding, a needed text is looked up among the old points' texts (by hash) and its stored vector reused, so a function moved to another file keeps its `dense_source` vector. The cache stays on as usual, but the update reports what it **would** send without it, which is the saving a fresh machine sees.
- **BM25: a stored average (decided 2026-12-17).** The average lengths in the collection's metadata are a stored pivot, not recomputed on every update. **The new averages are computed once, over the whole target chunk set, before any sparse vector is encoded** (from the user's review). So when the drift passes 1%, the update goes straight to one full refresh with the new averages and never encodes a changed point twice. To compute them without tokenizing every chunk again, the metadata keeps each sparse vector's integer token total and chunk count, both for the corpus as it is and for the stored pivot (9.1: the average is derived from the integers, never read back as a float). The new totals are the old ones minus the removed and changed chunks' token counts plus the added and changed ones', which is exact. An index without the totals, like the current `codegraph_chunks`, gets them from one pass over its payloads. Below the threshold, an update encodes only the points it adds or changes, with the stored averages. It re-encodes every point's sparse vectors and stores the new averages only when an average at the new commit differs from the stored one by more than 1% (`BM25_REFRESH_DRIFT`, default 0.01), or when `--refresh-bm25` is passed. A full build keeps taking its averages from its own chunks; `index --recreate --bm25-from COLLECTION` builds with another index's stored averages, which is what the update is compared with. Why: the investigation below.
- **The header keeps its line numbers (decided 2026-12-17).** Removing them would cut an update's embedding 3 to 5 times, but it did not help retrieval and leaned slightly worse for the default configuration (investigation below). It would also leave the pinned evaluation describing an old index. A shifted chunk re-embeds its header vectors only.
- **Dependencies between chunks stay inside a file.** A method's header holds its own docstring, not its class's. So editing a class docstring re-embeds the class chunk (its skeleton source and header), plus the header vectors of any later chunks the edit shifts. The dependency the other way is real: a class skeleton holds a stub (decorators and signature) of each method, and a module skeleton holds a stub of each top-level definition. So a changed signature or decorator re-embeds the enclosing class or module chunk too. Since a changed file is re-chunked whole and diffed by text, these cases need no special code; the fixture repo covers them. The one dependency across files is a doc section's include lines.
- **Order and crash safety (from the user's review):** the update first writes an `update_in_progress` marker (from, to) to the collection's metadata, then upserts the new and changed points, updates vectors and payloads, and **deletes removed points only after that**. It writes the new fingerprint and BM25 statistics last and clears the marker. Deleting last keeps the old points, and their vectors, in the collection until the new points are written. A run that crashes and is started again can still reuse them, instead of paying to embed them a second time. Every step is idempotent: a re-run compares the payloads as they now are with the target chunks, so points already written are no-ops. While the marker is set, the collection may hold old and new points side by side, so the retriever refuses a marked collection.
- **The update never touches the evaluation's state.** The new commit is checked out in its own worktree (`data/repos/fastapi@<short commit>`), chunks and graph files are written under the new commit's name (as today), and the experiments update a scratch collection, never `codegraph_chunks`.
- **The code graph: option A** (decided 2026-12-17, below).

## Investigation before fixing the design (2026-12-17)
The user asked for two questions to be measured before the design is fixed. Scripts were throwaway, kept out of the repo. FastAPI 0.166.0 and 0.168.1 were fetched at depth 1 into scratch worktrees (the pinned clone stays at 0.165.2) and chunked with the current chunker. Token counts below are estimated (characters / 3.5, scaled by 0.774 so that the full index comes to Stage 3's measured 3.44M).

**1. Line numbers in the context header.** The header's first line holds the chunk's line range. The header text is used in four places: the `dense_header` and `bm25_header` vectors, the reranker's input (`retriever._rerank` sends `embedding_text(chunk, header)`) and the `page_content` the decider grades. It is not used for citations: the answer prompt takes `file_path`, `start_line` and `end_line` from the payload (`agent.answer`), and the decider gets `location` as its own field.

| Update | Chunks changed | Of them only shifted | Texts to embed, line numbers kept | Texts to embed, line numbers removed |
|---|---|---|---|---|
| 0.165.2 → 0.166.0 | 1,067 (66 added, 22 removed, 100 code changed) | **879** (552 in `release-notes.md`, 183 in `fastapi/routing.py`) | 1,157 texts, about 388k tokens ($0.047) | 226 texts, about 64k tokens ($0.008) |
| 0.165.2 → 0.168.1 | 1,149 (134 added, 49 removed, 206 code changed) | **760** (468 in `release-notes.md`, 158 in `fastapi/routing.py`) | 1,302 texts, about 436k tokens ($0.052) | 406 texts, about 149k tokens ($0.018) |

A full build embeds about 3.44M tokens ($0.41). With line numbers kept an update sends 11–13% of that; removed, 2–4%. FastAPI prepends every release's notes to one file, so most shifts are doc sections of `release-notes.md`. A shifted chunk would then need only a payload update.

*Retrieval (free part, measured):* a local BM25 that reproduces the committed `bm25` runs exactly (recall@10 30.9 dev, 44.6 test) gives **the same recall@10 without line numbers** on both splits. The top 10 is the same set on 64 of 65 questions, the same order on 48. Recall@20 and complete@10 are equal, and MRR@20 is 36.3 against 36.1.

*Dense vectors and the reranker (measured 2026-12-17, $0.29: $0.233 to embed the 10,160 new header texts, $0.058 of rerank calls).* A second collection, `codegraph_chunks_nolines`, was built from the chunks with each header's `path:start-end` rewritten to `path`. It was evaluated with the four configurations below (run files `<config>-nolines-<split>.json`, configurations in `retrieval-configs.yaml`). Paired bootstrap, 95% interval, with line numbers → without:

| Configuration | Dev recall@10 (17) | Test recall@10 (48) | Both (65): recall@10 | Both: complete@10 | Both: MRR@20 |
|---|---|---|---|---|---|
| BM25 alone | 30.9 → 30.9 | 44.6 → 44.6 | 41.0 → 41.0 | 26.2 → 26.2 | 36.3 → 36.1 |
| Dense alone (A) | 52.5 → 50.5 | 62.1 → 62.4 | 59.6 → 59.3 [−3.2, +3.7] | 36.9 → 35.4 | 49.7 → 50.1 |
| Hybrid (B) | 52.9 → 47.1 | 60.9 → 59.2 | 58.8 → 56.0 **[−6.7, −0.4]** | 46.2 → 44.6 | 42.7 → 41.2 |
| **Hybrid + rerank-3 (C, the default)** | 75.5 → 66.7 [−22.1, 0.0] | 78.9 → 80.3 [0.0, +3.3] | 78.0 → 76.7 [−5.2, +1.6] | 60.0 → 56.9 [−7.7, 0.0] | 69.7 → 67.3 [−6.3, +0.1] |

Each signal on its own does not change: BM25 is identical, and dense alone is within ±0.3. The combinations lean slightly worse. The fused candidates move (the top-10 set is the same on only 25 of 65 hybrid questions), and hybrid alone loses 2.8 points of recall@10, a clear difference. The default C is mixed and not clear: +1.4 on test, −8.8 on dev, −1.3 on both, with every pooled point estimate negative. Dev's drop is mostly one question (`lookup-011`, OpenAPI 3.0 versus 3.1). Its gold chunk `FastAPI.__init__#part6` was ranked 2nd by hybrid and 1st after reranking. Without line numbers it falls out of the 50 fused candidates the reranker sees, so the reranker never gets to place it. So removing the line numbers saves embedding on updates, but on this dataset it is not free for retrieval. The loss is small and within noise, and there is no gain to offset it.

*What it would do to the pinned evaluation:* the chunks file changes, so the index fingerprint and `codegraph_chunks` change. All 10,160 header vectors and every rerank and Jev grade of a changed text are new API calls. The committed Stage 3 and Stage 8 numbers then describe the old index. `codegraph eval gate` would still pass, because it does not check the index (a gap in the gate either way). An honest switch needs a fresh judged D* test run (Stage 8.12: $0.17 plus $0.06 judging), committed and named in `gate.yaml`. Total: about **$0.55**.

*Rejected:* keeping the line numbers but not re-embedding shifted chunks. The stored vector would describe old line numbers that no full rebuild produces, so the update would not equal a rebuild.

**2. Re-encoding BM25 on every update.** Timed on a scratch collection of all 10,160 points in the local Qdrant server (built from the embedding cache, then deleted), median of 3:

| Step | All 10,160 points | 1,000 changed points | 100 points |
|---|---|---|---|
| Re-encode both sparse vectors (local) | 1.91 s | 0.19 s | (small) |
| `update_vectors`, batches of 256 | 0.90 s | 0.08 s | 0.03 s |
| `set_payload` of `commit` on every point (one filtered call) | 0.16 s | | |

At FastAPI's size a full sparse refresh is about **2.8 s per update** (about 3,600 points a second, mostly the single-threaded encoding). It grows with the repo: about 4.6 minutes for a million chunks on every push.

*How much the average moves, and what a stale one does:* `avg_length` (header on) moved −0.07% from 0.165.2 to 0.166.0 and −0.15% to 0.168.1. Scoring the 0.168.1 corpus with 0.165.2's average gives the same top-10 set on 65 of 65 questions (64 in the same order) and a top-50 overlap of 0.999. Even a 10% stale average keeps the top-10 set on 46–51 of 65 questions, with recall@20 within 1.6 points.

*Decided (2026-12-17), as proposed:* treat the average length as a **stored pivot**, not something recomputed on every update. The update encodes only changed points with the stored pivot. It refreshes every sparse vector (and the pivot) when the corpus average has drifted more than a threshold (say 1%), or with `--refresh-bm25`. "Matches a full rebuild exactly" then holds against a full rebuild that keeps the index's pivot. Past a refresh, it holds against a plain full rebuild. The CI test checks both paths.

## The code graph (decided 2026-12-17: option A)
The plan says "rebuild the changed file's nodes, then re-resolve references in files that depend on it". Two ways:
- **A (recommended): rebuild the graph in full at the new commit (about 3 s) and report its diff against the old graph** (nodes and edges added and removed, by type and file). Exact by construction. The graph's resolution is global, so "files that depend on it" is not just the importers: it is also every file with a call resolved or left ambiguous by method name, the subclasses of a changed class in other files, and the importers of any module that re-exports a changed name. Computing that set right is the hard part, and it saves about 2 of 3 seconds. The plan's wording changes in `docs/HLevelP.md`.
- **B: a true incremental graph.** Parse only the changed files, drop their nodes and edges, compute the affected set above, and re-resolve only those files' sites, falling back to a full build when the set is large. Checked against a full build in CI and on the real releases. Shows more, risks more: the reference builder (`codegraph.graph.references`, 806 lines) resolves the whole repo in one pass and would need a per-file seam.

**The user chose A.** `docs/HLevelP.md` says so.

## Sub-tasks
Effort: **medium** for standard sub-tasks, **high** for hard ones that need more reasoning. Unit tests need no API keys or services: a small fixture git repo built in the test, a deterministic fake embedder, and Qdrant's local mode. Tests on the real FastAPI clone are marked `repo` (and `integration` when they call Voyage).

| # | Sub-task | Details | Effort |
|---|---|---|---|
| 9.1 ✅ | **API checks, a survey of real updates, and the design fixed** | Check current docs (Context7, then the installed source): qdrant-client 1.20 (`update_vectors`, `set_payload` by filter, `delete` by ids, `scroll` with vectors, how `update_collection(metadata=...)` merges keys, local mode's parity with the server for named and sparse vectors, IDF and metadata); git (`diff --name-status -M` between two depth-1 fetches, rename similarity, `worktree add`). A throwaway survey of 0.165.2 → 0.166.0 and → 0.168.1: files changed by source kind, chunks added, removed, source-changed and **only shifted**, the texts to embed per vector and their tokens and dollars, and the cross-file dependencies of chunking (doc includes; anything else found). Write here: the update algorithm, the definition of equal, the CLI and settings names, and any decision above the checks change | high |
| 9.2 ✅ | **Incremental chunking** | `codegraph.ingestion.update`: `changed_files(repo, A, B)` (added, modified, deleted, renamed, filtered by include and exclude, with source kinds); re-chunk the changed files and the doc files whose include lines point at an added or deleted file; keep every other file's chunks with `commit` set to B; write the chunks file and stats under B's name. Tests on a fixture repo whose commits cover an edit, a line shift, an added, a deleted and a renamed file, a function moved between files, a split chunk gaining a part, and a doc include whose target appears: each equals a full `codegraph chunk` at that commit | high |
| 9.3 ✅ | **The index update** | `codegraph.retrieval.update`: `plan_update(old payloads, new chunks)` gives the points to delete, add and change, per changed point which vectors need a new text, and the texts no stored vector covers (with tokens and dollars, as `plan_index` does); `apply_update` runs the steps in the order above under the `update_in_progress` marker (upsert, then delete, fingerprint last), reuses stored vectors by text hash, computes the new BM25 totals and averages before encoding, encodes sparse vectors with the stored averages and refreshes them all past 1% drift or on `--refresh-bm25` (the drift reported either way), and writes the new fingerprint last; then `verify_index`. Each step a Langfuse span under one `index-update` trace (texts reused, sent, tokens, cost, seconds). Tests on local Qdrant with a fake embedder: each change kind (including a class docstring edit and a method signature change that alters its class's skeleton), reuse of a moved function's vector, a crash after the upserts followed by a re-run that embeds nothing new, the token totals updated by deltas equal to totals recomputed from scratch, an update past the drift threshold that encodes each point once, a refused marked collection | high |
| 9.4 ✅ | **The code graph at the new commit** | `run_graph_build` at B in the new worktree, then `codegraph.graph.diff`: nodes and edges added and removed by type, rule and file, written next to the graph as `<repo>-<B7>.from-<A7>.diff.json` and summarised in the trace. Tests: the diff of two fixture builds | medium |
| 9.5 ✅ | **`codegraph index --update`** | `uv run codegraph index --update --to REF [--collection NAME] [--dry-run] [--no-cache]`: reads the base commit from the collection's fingerprint, fetches REF into its worktree, runs 9.2, 9.3 and 9.4, and prints the plan (with `--dry-run`, nothing more: files, chunks, texts to embed, tokens and dollars) or the report (each step's time, texts reused and sent, the graph diff, the trace URL). `--no-cache` turns off the embedding cache so the saving is real. Refuses `QDRANT_COLLECTION` unless `--collection` names it, so the evaluation index cannot be moved by accident. `.env.example` and settings for anything new | medium |
| 9.6 ✅ | **The equality check and the CI test** | `codegraph.retrieval.compare.compare_collections(a, b)` and `uv run codegraph index --compare A B` (and `index --rebuild --at REF --collection NAME [--bm25-from C]` for the reference build): point ids, payloads, every vector, fingerprint and BM25 statistics, and the top 50 of a fixed query set, listing each difference. The CI test (unit, no services): on the fixture repo, a full build at the first commit, updates through each later commit, and at each commit the updated collection, chunks file and graph equal a full rebuild's with the index's stored BM25 averages, and after a forced or drift refresh a plain full rebuild's; also one jump over several commits. A `repo` test runs the same on 0.165.2 → 0.166.0 with the embedding cache | high |
| 9.7 ✅ | **Measure on real FastAPI releases** | Into a scratch collection (never `codegraph_chunks`): 0.165.2 → 0.166.0; 0.165.2 → 0.168.1 in one jump; and the chain 0.166.0 → 0.167.0 → 0.168.0 → 0.168.1. Each compared with a full rebuild at the target (from the cache, so free) by `index --compare`. Report per update: files and chunks changed (shifted only apart), texts embedded against a full build's 19,431 (tokens, dollars), the time of each step with the cache off against the full build cold (Stage 3: 1 min 45 s) and warm (4 s), the graph's time and diff, and equal or not. Cost estimated with `--dry-run` first and recorded; expected a few cents. Afterwards check `codegraph_chunks`' fingerprint is unchanged and `uv run codegraph eval gate` passes | medium |
| 9.8 ⏭️ skipped | **GitHub Action (optional)** | A `workflow_dispatch` and weekly workflow with no secrets: fetches the latest FastAPI release, chunks both commits and writes `index --update --dry-run`'s plan (files, chunks, texts, tokens, dollars) to the job summary. Running the real update from an Action needs a hosted Qdrant and a Voyage key, so it is documented, not built. Skip if time is short. **Skipped (2026-12-18, the user's decision):** scheduled or automated updates (an Action or a cron job) are for the move to production; see "For later" above | medium |
| 9.9 ✅ | **Update the docs** | README (`index --update`, the measurements), `docs/HLevelP.md` (the graph decision, an outcome line), the Stage 10 file (how the app's index is updated), `CLAUDE.md` | medium |

## Progress notes
**9.1 (done, 2026-12-17).** No code was kept: the checks and the survey used throwaway scripts on scratch collections and worktrees, which were then removed. Context7 was used for Qdrant's documentation. The behaviour was then checked by running it against the local Qdrant server (v1.20.3, port 6335) and qdrant-client 1.20.0's local mode.

*What the checks found*
- **Qdrant.** `update_vectors` replaces only the named vectors it is given and leaves the others and the payload alone. `overwrite_payload` replaces the payload; `set_payload` merges keys. `update_collection(metadata=...)` merges top-level keys (documented from server v1.16), and setting a key to `None` removes it. All of this behaves the same on the server and in local mode. Large integers in metadata read back exactly. Floats on the server do not: an average stored as `108.13456789012345` came back as `...44`. That is why the BM25 pivot is stored as integers.
- **Cosine vectors are normalized on upload.** On the server, upserting a vector that was read back from Qdrant stores it bit-for-bit unchanged, so reused vectors stay exact. **Local mode normalizes again and can move a component by one float32 step (6e-8)**, so CI compares dense vectors to 1e-6 and counts how many are bit-equal. Sparse vectors read back with their indices sorted. The server stores their values as float32 and local mode as float64; both are recomputed from the text, so this does not matter.
- **Voyage is not deterministic.** The same three texts embedded twice without the cache differed by up to 4.6e-4 per component (cosine 0.99999), and one text alone against the same text in a batch by as much. This cost $0.0001. So "matches a full rebuild" must fix the vector per text: the comparison rebuild takes its vectors from the embedding cache that the update fills, and reusing a stored vector is as good as embedding the text again.
- **Reading the old state is cheap.** Scrolling every payload of `codegraph_chunks` (10,160 points, read-only) took 0.52 s and parsing them into `Chunk`s 0.11 s. Retrieving the two dense vectors of 1,000 points by id took 0.59 s. So the update reads all payloads, but fetches vectors only for points whose text is reused under another id.
- **git.** `git fetch --depth 1 origin tag REF` adds a release to the shallow clone without moving its checkout. `git diff --name-status -M -z A B` works between two such depth-1 commits, and `git worktree add --detach DIR REF` checks one out apart from the pinned clone. One rename (`R100`) appears, in 0.166.0 → 0.167.0. A rename counts as the old path removed and the new path changed, because a chunk's qualified name holds its module path.

*The survey* (all five updates; full chunks at each release from the current chunker; tokens estimated as before; graph built in full at the target):

| Update | Files changed / removed | Chunks added / removed / code changed / **only shifted** / other metadata | Texts to embed | Tokens (est.) | Dollars (est.) | Chunk all files / changed files only | Graph build |
|---|---|---|---|---|---|---|---|
| 0.165.2 → 0.166.0 | 35 / 2 | 66 / 22 / 100 / **879** / 2 | 1,157 | 387k | $0.047 | 1.31 s / 0.14 s | 3.4 s |
| 0.166.0 → 0.167.0 | 22 / 5 | 64 / 53 / 169 / **568** / 21 | 897 | 321k | $0.039 | 1.22 s / 0.09 s | 3.7 s |
| 0.167.0 → 0.168.0 | 10 / 0 | 36 / 6 / 51 / **600** / 0 | 721 | 202k | $0.024 | 1.28 s / 0.04 s | 3.8 s |
| 0.168.0 → 0.168.1 | 10 / 0 | 25 / 25 / 61 / **520** / 0 | 608 | 177k | $0.021 | 1.18 s / 0.02 s | 4.3 s |
| 0.165.2 → 0.168.1 (one jump) | 47 / 2 | 134 / 49 / 206 / **760** / 1 | 1,302 | 436k | $0.052 | 1.18 s / 0.19 s | 3.7 s |

- **Per-file re-chunking was prototyped and matched a full re-chunk exactly**, in order and line for line, on all five updates. The prototype re-chunked the changed files, carried every other file's chunks with `commit` set to the new commit, and laid them out in discovery order.
- **No doc include crossed files** in these releases: no unchanged file's chunks changed. The rule stays anyway, because `resolve_references` checks whether *any* repo file exists at an include's candidate paths, indexed or not. So 9.2 re-chunks an unchanged doc file when an added or removed path (any file) is one of its include lines' candidates.
- **"Other metadata" changes are real and need only a payload update.** In 0.167.0, 21 `#part2` chunks of `APIRouter` methods changed only `signature`: a split chunk keeps the full signature in its metadata, while its header shows only the short form.
- **Shifted chunks are 45–83% of the changed chunks in every update**, mostly `release-notes.md` and `fastapi/routing.py`. This is the cost of keeping line numbers, as decided.
- **Re-chunking everything takes about 1.2 s**, so per-file re-chunking saves about a second. It is kept because the plan asks for it and because the equality test checks it; embedding dominates an update's time.

*The fixed design*
1. **Base state.** Read the collection's fingerprint (the base commit) and every payload (the old chunks). Refuse if the `update_in_progress` marker belongs to another target, or the repo or models differ. If the marker belongs to the same target, resume. Refuse `QDRANT_COLLECTION` unless `--collection` names it.
2. **Target tree.** `git fetch --depth 1 origin tag REF` (or the commit) into `data/repos/<repo>`, then `git worktree add --detach data/repos/<repo>@<short> REF`. The pinned checkout is never moved.
3. **Changed files.** `git diff --name-status -M -z BASE REF`. The changed set is added, modified and the new path of renames, filtered by `INDEX_INCLUDE` and `INDEX_EXCLUDE`. The removed set is deleted and the old path of renames. Unchanged doc files whose include candidates meet an added or removed path are added to the changed set.
4. **Chunks at the target.** Re-chunk the changed files, carry the rest with `commit` set to REF, write `<repo>-<short>.jsonl` and its stats in discovery order, and hash it for the fingerprint.
5. **Plan.** Diff the old and new chunks by `chunk_id`, and each vector by its text:
   - new ids are upserted;
   - ids that are gone are deleted;
   - kept ids get `update_vectors` for the vectors whose text changed, and `overwrite_payload` when anything but `commit` changed;
   - every point gets `set_payload({"commit": REF})` with one filtered call.

   A dense text needed under a new id is first looked up among the old points' texts by SHA-256 and its stored vector fetched; only texts with no match are embedded. BM25: new current totals = old totals − removed and changed chunks' token counts + added and changed ones'. Drift = |current average / pivot average − 1|. Past `BM25_REFRESH_DRIFT` (0.01), or with `--refresh-bm25`, the pivot becomes the current totals and every point's sparse vectors are encoded with it. Otherwise only the new and changed texts are encoded, with the pivot. Either way this is decided before anything is encoded. `--dry-run` stops here and prints the plan: files, chunks per kind, texts reused and to embed, tokens, dollars and the drift.
6. **Apply**, in this order:
   1. set the marker `{from, to, started}`;
   2. upsert new points (batches of 256);
   3. update vectors, then overwrite payloads of changed points;
   4. set `commit` on every point;
   5. on a refresh, update every remaining point's sparse vectors;
   6. delete removed points;
   7. write the metadata (fingerprint, BM25 k1, b, current and pivot totals) and remove the marker in one `update_collection` call;
   8. run `verify_index`.

   A re-run after a crash starts again at step 5 of the algorithm against the payloads as they now are, so finished work becomes a no-op. The marker keeps the base commit, so the diff is still taken from the base.
7. **Graph.** `run_graph_build` in the worktree at REF, then the diff against the base graph. If the base graph file is missing, the base is built first from the base worktree.
8. **Tracing.** One `index-update` trace with spans `base`, `git`, `chunk`, `plan`, `embed`, `write`, `bm25`, `metadata`, `graph`, `verify`. Each carries counts, seconds and, for `embed`, Voyage's usage and cost.

*BM25 statistics in the metadata.* `BM25Stats` gains optional integer `total_length` and pivot fields. The average a document is encoded with is computed as today (`max(total, 1) / count`) from the pivot's integers. Queries use only `encode_query`, which does not read the statistics, so the existing `codegraph_chunks` is still read as it is. Its first update derives the integers from its payloads, which gives bit-for-bit the average it was built with.

*Commands and settings* (adding to `.env.example` and `Settings`):
- `uv run codegraph index --update --to REF [--collection NAME] [--dry-run] [--no-cache] [--refresh-bm25] [--no-trace]`
- `uv run codegraph index --rebuild --at REF --collection NAME [--bm25-from COLLECTION]`: a full chunk, index and graph build at a release's worktree, which the comparisons use
- `uv run codegraph index --compare A B [--queries dev]`
- `BM25_REFRESH_DRIFT=0.01`

The retriever refuses a collection that carries the marker.

*Changes to the decisions above:* none in substance. "Exactly" is now defined against one vector per text, and the BM25 pivot is stored as integers.

**9.2 (done, 2026-12-17).** `codegraph.ingestion.update`:
- `git_changes(root, base, target)` parses `git diff --name-status -M -z`. A rename counts as its old path removed and its new path changed. The paths whose existence changed are kept apart, for the include rule below.
- `include_dependents` finds unchanged Markdown pages that have an include candidate among those paths. To support it, `markdown_chunker.include_candidates` was split out of `resolve_references`, with no change to its output.
- `update_chunks` re-chunks the changed files and those pages. It carries every other file's chunks with `commit` set to the target, and carries their parse issues from the base stats. It returns everything in path order.
- `run_chunk_update` reads the base chunks file and stats, writes the target's, and traces one `chunk-update` span with a `git-diff` span inside.

*Carrying needs a matching base.* The stats file now records `chunker_version` (`pipeline.CHUNKER_VERSION`, 1, to bump when the chunker's output changes), `include` and `exclude`, as well as `max_tokens`. If the base stats differ in any of these, name another repo or commit, or are missing, the whole repo is chunked again and the output says why (about 1 s for FastAPI). Stats written before 9.2 lack the new fields, so `codegraph chunk` was run once for 0.165.2. It rewrote the chunks file byte for byte (SHA-256 `6841377d…`, so the index fingerprint is unchanged) and added the fields to the stats. The 0124309 stats were never committed (`data/` is not in git); any other machine needs the same one-off run.

*Tests* (`tests/test_ingestion_update.py`, 14 tests, no services). A git repo is built in the test with eight commits: a function body edited; a line added on top, shifting every chunk below it; files added, deleted and renamed; a non-indexed file changed; a function moved between files; a class docstring and a method signature edited; a split function gaining parts; an include target appearing; a non-indexed file appearing at a closer include candidate; a parse error fixed; the include targets removed. Each update from the commit before, and one jump over all of them, writes the same chunks file and stats **byte for byte** as `run_chunking` at the target. Other tests check:
- what was re-chunked at each step;
- the page's references following its include target;
- parse issues carried and cleared;
- the class skeleton picking up the new method signature, while the method's header keeps its own docstring;
- a moved function keeping its source text;
- a mismatched or missing base falling back to a full run;
- the rename on both sides, a clear error for an unknown commit, and parsing of every git status.

*On FastAPI* (scratch worktrees, removed afterwards):

| Update | Re-chunked files | Carried files | Include dependents | Equal to full chunking | Update / full time |
|---|---|---|---|---|---|
| 0.165.2 → 0.166.0 | 30 | 1,143 | none | yes, byte for byte | 0.45 s / 1.04 s |
| 0.166.0 → 0.167.0 (one rename) | 18 | 1,155 | none | yes | 0.40 s / 0.99 s |
| 0.167.0 → 0.168.0 | 8 | 1,168 | none | yes | 0.34 s / 1.02 s |
| 0.168.0 → 0.168.1 | 2 | 1,174 | none | yes | 0.34 s / 1.01 s |
| 0.165.2 → 0.168.1 (one jump) | 36 | 1,141 | none | yes | 0.43 s / 1.02 s |

The update's time is mostly reading and writing the 19 MB chunks file and walking the tree. Chunking itself took under 0.2 s. The re-chunked counts are lower than the "files changed" counts in the survey, because changed files outside the index globs and deleted files need no chunking.

**9.3 (done, 2026-12-17).** `codegraph.retrieval.update`:
- `plan_update(client, collection, chunks, fingerprint, embedder, drift_threshold=0.01, refresh_bm25=False)` reads every payload and compares it with the target chunks. It decides, per point, add, change (which named vectors, and whether the payload) or delete. It finds a stored point for each dense text it needs, and prices the rest: tokens, cache hits, dollars.
- The BM25 decision is taken here, once. The current totals are updated by delta, and the drift is measured against the stored pivot. Past 1%, or with `refresh_bm25`, the pivot becomes the new totals, and every untouched point goes on a sparse-only list.
- `apply_update(client, plan, embedder)` runs the agreed order:
  1. write the marker (holding the base, the target and the BM25 decision);
  2. fetch the reused vectors, then embed the rest;
  3. upsert new points;
  4. write changed vectors and overwritten payloads in one `batch_update_points` stream;
  5. set `commit` on every point;
  6. refresh sparse vectors, if decided;
  7. delete removed points;
  8. write the fingerprint, BM25 pivot, current totals and the marker's removal in one metadata write;
  9. run `verify_index`.

  Each step is an `index-update.<step>` span under an `index-update` span, with the plan's summary as its input and the embedding usage and seconds per step as its output.

*Metadata.* `BM25Stats` gains an optional integer `total_length`, and documents are encoded with `BM25Stats.average`, the average of the integers. `BM25Totals` (count and total) is stored as `bm25_current`. Full builds now write both, and `build_index(..., bm25_pivot=...)` builds with another index's pivot (the reference an update is compared with). An index built before 9.3 has neither field. Its first update derives the totals from its payloads, which gives bit-for-bit the average it was built with (tested). `codegraph_chunks` is untouched and still reads as before.

*Refusals.* `build_index` without `--recreate`, and `HybridRetriever.from_collection`, refuse a collection with an `update_in_progress` marker. `plan_update` refuses:
- a missing index;
- a fingerprint that differs in anything but `commit` and `chunks_sha256` (model, dimension, BM25 k1 or b, tokenizer version, repo);
- an unfinished update to another commit.

A re-run with the same target resumes. It takes the base and the BM25 decision from the marker, and on a refresh it rewrites every point's sparse vectors again, because the commit step has already moved every point's `commit`, so the points already refreshed can't be told apart.

*Tests* (`tests/test_index_update.py`, 13, on local Qdrant with a hash-based fake embedder; the fixture repo of 9.2 builder was shared):
- every update through the eight fixture commits, and one jump, equals a full build with the same pivot. This runs at a 100% threshold (never refreshing) and at 1%, which refreshes on this small repo; after a refresh the update also equals a plain full build;
- the delta totals equal totals computed from scratch;
- a shifted chunk sends only its header text;
- a moved function reuses its stored source vector;
- a crash at the delete step resumes, embeds nothing more and ends equal;
- a forced refresh encodes each point's sparse vectors exactly once;
- a pre-9.3 index gets its exact pivot;
- an update to the same chunks does nothing;
- a fingerprint mismatch, an unfinished update to another commit and a missing index are refused;
- the plan prices before anything is embedded.

*On the Qdrant server* (v1.20.3, scratch collections, deleted afterwards), 0.165.2 → 0.166.0. A copy of the 0.165.2 index was built from the cache (13.9 s, nothing sent), then updated:
- **The plan** (1.2 s): add 66, change 981 (979 header vectors, 100 source vectors), delete 22, 9,157 unchanged. It needed 1,209 dense texts: 52 reused from stored points (moved code) and 1,157 to embed (none cached, 468,760 tokens, $0.056). Drift was 0.07% (header) and 0.09% (source), so no refresh.
- **The update** took 16.9 s: embedding 14.4 s, change 2.2 s, upsert 0.19 s, commit 0.14 s, the rest under 0.02 s. Voyage was sent 1,157 texts, 467,611 tokens, **$0.0561**.
- **Compared with a full build of the 0.166.0 chunks** with the same pivot (from the now-filled cache, 13.1 s): the same 10,204 point ids, no payload difference, no sparse difference, **every dense vector bit-equal**, and equal fingerprint, pivot and current totals. Those 1,157 texts are now in the embedding cache, so 9.7's runs will find them there; 9.7 measures the uncached cost from the plan.

*Spend so far in Stage 9:* $0.29 (9.1, the header experiment) + $0.0001 (9.1, the determinism check) + $0.056 (9.3) = **$0.35**.

**9.4 (done, 2026-12-17).** `codegraph.graph.diff`:
- `diff_graphs(base, target, changed_files=...)` compares two graph stores.
  - **Nodes:** added, removed, changed (any attribute but the lines) and only shifted (the lines moved).
  - **Edges**, keyed by (source, target, type): added, removed, changed (the sites differ in more than their lines: rule, confidence, context, import flags) and only shifted.
  - **Counts:** by node kind, by edge type, by the rules of added and removed sites, and by file.
  - **Flags:** whether the builder version changed, and the edges added, removed or changed **whose source lies in a file `git diff` did not touch**. Those are the effects of global resolution that a per-file graph update would have to find.
- `run_graph_update` builds the target's graph with `run_graph_build`, under a `graph-update` span. When the base commit's graph is present, it diffs the two in a `graph-diff` span and writes `<repo>-<target7>.from-<base7>.diff.json` next to the graph; the base is in the name, since one target can be diffed against several bases. Without a base graph it returns the build and the reason.

*Tests* (`tests/test_graph_diff.py`, 5):
- hand-made graphs with every kind of change, including an edge whose source moved to a file git did not report;
- a graph diffed with itself;
- a builder version change;
- the fixture repo's commits: an edited body changes nothing structural, an added line only shifts, a deleted, added and renamed module, and a function moved between modules;
- no base graph.

*0.165.2 → 0.166.0* (scratch worktree, against the committed build's graph):
- The rebuild plus diff took 3.9 s.
- Nodes: 9,151 → 9,203 (56 added, 4 removed, 279 only shifted).
- Edges: 26,666 → 26,831. 181 were added (CALLS 76, CONTAINS 44, IMPORTS 39, REFERENCES 22), 16 removed, 8 changed (7 CALLS, 1 IMPORTS) and 1,048 only shifted. One added call was resolved by `unique_method_name`.
- **No edge changed outside the files git reported** in this release. So a per-file graph update would have been right here too, but it would still have to prove that on every release, and the full rebuild costs under 4 s.
- Most edge changes are in `tests/test_dependency_lifespan.py` (89) and the new `docs_src/events/catalog` example (21 + 21).

**9.5 (done, 2026-12-17).** `uv run codegraph index --update --to REF --collection NAME [--dry-run] [--no-cache] [--refresh-bm25] [--no-trace]`. The flow is in `codegraph.incremental.run_index_update`; the CLI only checks the arguments and prints `format_run`.
1. Read the collection's base commit: from its fingerprint, or from an unfinished update's marker, which is then resumed.
2. `ingestion.repo.checkout_at(settings, REF)` fetches REF at depth 1 into the pinned clone, without moving its checkout. It checks REF out in its own worktree, `data/repos/<repo>@<commit7>`, reused when present; the pinned commit is the clone itself. The base commit is fetched too if the clone lacks it.
3. Run 9.2 (chunks), 9.3 (plan; `--dry-run` stops here) and 9.3 (apply).
4. Run 9.4 (graph). If the base has no graph but has a chunks file, the base graph is built first in the base's checkout.
5. One `index-update-run` trace holds all of it. Read back from Langfuse for the run below, it has 21 observations: `chunk-update` with `git-diff`, `index-update` with its nine step spans, and `graph-update` with `graph-build` (and its passes) and `graph-diff`.

*Guards and settings.*
- `--collection` is required, even for `QDRANT_COLLECTION`, so the evaluation index cannot be moved by a forgotten flag.
- `--to` is required. `--update` cannot be combined with `--recreate` or `--reference-bm25`.
- Errors from git, the pin, the plan or Qdrant print one line and exit 1.
- `--no-cache` turns off the embedding cache for real costs and times.
- New setting `BM25_REFRESH_DRIFT` (default 0.01), in `.env.example`.

*A bug found on the real repo and fixed.* `DATA_DIR` is relative (`data`) and git runs from inside the pinned clone, so the first real run created the worktree inside the clone (`data/repos/fastapi/data/repos/fastapi@23f37ae`). The fixture tests had absolute temporary paths and could not see it. `worktree_path` now resolves to an absolute path. A test runs from a temporary working directory with a relative `DATA_DIR` and checks that the worktree lands beside the clone. The misplaced worktree was removed and pruned.

*Tests* (`tests/test_incremental.py`, 4, no services). The fixture repo plays the upstream as a `file://` remote with a tag per commit; the pinned clone, worktrees, chunks and graph go to a temporary data folder, with Qdrant local and a fake embedder. They cover:
- an update by tag (`v0` → `v3`), whose chunks file equals a full chunking and whose collection equals a full build; the pinned clone is untouched, and the missing base graph was built and the diff written;
- a second update by commit id (`v3` → `v7`), also equal to a full build;
- an update to where it already is, which embeds nothing;
- a dry run, which writes nothing to the collection and embeds nothing;
- the CLI's argument checks;
- the relative data folder.

*On FastAPI* (a scratch copy of the 0.165.2 index built from the cache, then deleted):
- `--dry-run --no-cache` printed the plan without writing: 35 files changed and 2 removed, 30 re-chunked and 1,143 carried; 66 points to add, 981 to change and 22 to delete; 1,209 dense texts needed, 52 reused and 1,157 to embed (468,760 tokens, $0.056 uncached); BM25 drift +0.07% and +0.09%, so the pivot is kept.
- The update itself (cache on; those texts were cached in 9.3) took **12.2 s** end to end, including git, chunking, plan, writes and graph, and cost nothing. The graph diff matched 9.4's.
- The worktree `data/repos/fastapi@23f37ae` and the 0.166.0 chunks, graph and diff files stay in `data/`, which is not in git, for 9.7.

**9.6 (done, 2026-12-18).**
- **`codegraph.retrieval.compare.compare_collections(client, a, b, dense_tolerance=0, queries=..., query_vectors=...)`** and `uv run codegraph index --compare A B [--queries dev|none] [--dense-tolerance X]`, which exits 1 if they differ. It checks:
  - point ids;
  - payloads;
  - sparse vectors, as index-to-value maps;
  - dense vectors: bit-equal by default, counted and with the largest difference reported;
  - metadata: fingerprint, BM25 pivot, current totals, and no `update_in_progress` marker on either;
  - each query's top 50 on all four named vectors.

  Ties may come back in any order, and scores may differ by a relative 1e-6 (see below). Each difference is listed (20 per kind).
- **`uv run codegraph index --rebuild --at REF --collection NAME [--bm25-from C]`** (`incremental.run_rebuild`) builds the reference an update is compared with. It runs a full `run_chunking`, `build_index(recreate=True, bm25_pivot=C's)` and `run_graph_build` at REF, writing chunks and graph to `rebuild/` folders beside the usual ones. It then reports whether they are byte-identical to the files the update wrote. It refuses `QDRANT_COLLECTION`, which it would drop.

*Found on the server: Qdrant's BM25 statistics count stale vectors.* The first real comparison (0.165.2 → 0.166.0, updated against rebuilt) had equal points, payloads and sparse vectors, all 20,408 dense vectors bit-equal and equal metadata. But **40 of 40 BM25 searches** (20 dev questions × 2 sparse vectors) returned other top lists, with scores off by about 0.06%, while all 40 dense searches agreed. The updated collection reported 20,452 indexed vectors for 20,408 live ones.

Qdrant documents this: the statistics behind `Modifier.IDF` "can include outdated data until the optimizer rebuilds the affected segments", and the vacuum optimizer only runs once 20% of a segment is stale. Our sparse vectors were right, but Qdrant's IDF still counted the deleted points and the overwritten vectors.

*The fix: a `vacuum` step in `apply_update`, after the deletes and before the metadata.* It sets `deleted_threshold` to 1e-4 and `vacuum_min_vector_number` to 100 (Qdrant's minimum), waits until the collection is green twice in a row, and restores the old settings, even on an error. Local mode has no optimizer and skips it. On the same update it took about 1.5 s, and the indexed vectors came back to 20,408.

After it, the top lists agreed, but some scores still differed **in their last float32 bit** (two of the nine top-3 scores checked by hand, such as 21.529005 against 21.529003): the two collections split their points into segments differently, so the same sums are added in another order. The query comparison therefore allows a relative 1e-6 on scores, a millionth of the 0.06% shift it must still catch, and a test checks both.

*Tests.*
- `tests/test_compare.py` (7, local Qdrant): two builds of the same chunks are equal (vectors bit-equal, 8 searches); a changed payload, sparse vector, dense vector, missing point and marker are each listed; a dense tolerance admits 1e-7 and not 1e-2; fingerprint and totals differences are named; a missing collection is an error; ties at the cut and last-bit score differences pass while an IDF-sized shift fails.
- **The CI equality test is now the production comparison.** `tests/test_index_update.py` (13) checks every update through the fixture commits, the jump, the crash and resume, the refresh and the pre-9.3 index with `compare_collections` at a 1e-6 dense tolerance (local mode, 9.1). The comparison is against a full build with the same pivot and, after a refresh, a plain one. `tests/test_incremental.py` (5) now builds its reference with `run_rebuild` and also checks that the rebuilt chunks file and graph file are **byte-identical** to the ones the update wrote. One more test checks that `--rebuild` refuses the evaluation index.
- `tests/test_incremental_repo.py` (marked `repo` and `integration`, so skipped in CI) runs 0.165.2 → 0.166.0 on the Qdrant server with the embedding cache. It builds the base, updates it, rebuilds 0.166.0 with the update's pivot and compares with **no dense tolerance** and the 20 dev questions. It passed: the same 10,204 points, payloads and sparse vectors, **all 20,408 dense vectors bit-equal**, equal metadata, the same top 50 in all 80 searches, and byte-identical chunks and graph files. It takes about 57 s and sends nothing to Voyage when the cache holds 0.166.0's texts.

**9.7 (done, 2026-12-18).** `uv run python scripts/measure_incremental.py`. Results are in `evals/fastapi-0124309/results/incremental/measurements-9.7.json`, with every step's plan, Voyage usage, seconds per step, graph diff, comparison and trace URL. There are two scenarios, each in scratch collections deleted afterwards:
- the **chain**: the pinned 0.165.2 index updated release by release to 0.168.1;
- the **jump**: 0.165.2 straight to 0.168.1.

**Every update ran cold, as on a fresh machine.** Its embedder had an empty cache of its own (`data/cache/stage9/`), so every text it needed that the collection did not hold went to Voyage. Each update was then compared (`compare_collections`, no dense tolerance, the 20 dev questions on all four vectors) with a full rebuild at the same release (`run_rebuild --bm25-from`). The rebuild's embedder read the update's cache first and the project's second: one vector per text, and nothing sent, so its time is a **warm** full build. The dry run priced the chain's first step at $0.0563 and the jump at $0.0616, and the whole run at about $0.22, more than the plan's "a few cents", because cold runs send every new text for real. **It spent $0.2343.**

| Update | Files changed / removed | Points add / change / delete | Only shifted | Reused from the collection | Sent to Voyage | Tokens (of a full build's 3.44M) | Cost | Update wall time (embed) | Warm full rebuild | Equal to the rebuild |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.165.2 → 0.166.0 | 35 / 2 | 66 / 981 / 22 | 879 | 52 | 1,157 | 467,611 (13.6%) | $0.0561 | 26.7 s (15.0 s) | 19.3 s | yes |
| 0.166.0 → 0.167.0 | 22 / 5 | 64 / 758 / 53 | 568 | 136 | 897 | 403,489 (11.7%) | $0.0484 | 22.6 s (10.0 s) | 20.5 s | yes |
| 0.167.0 → 0.168.0 | 10 / 0 | 36 / 651 / 6 | 600 | 52 | 719 | 296,356 (8.6%) | $0.0356 | 19.7 s (6.9 s) | 18.4 s | yes |
| 0.168.0 → 0.168.1 | 10 / 0 | 25 / 581 / 25 | 520 | 84 | 608 | 273,015 (7.9%) | $0.0328 | 16.2 s (6.1 s) | 17.6 s | yes |
| 0.165.2 → 0.168.1 (jump) | 47 / 2 | 134 / 967 / 49 | 760 | 136 | 1,302 | 511,657 (14.9%) | $0.0614 | 22.1 s (10.3 s) | 17.6 s | yes |

*Equal, every time.* All five matched their rebuilds: the same points (10,204 to 10,245), payloads and sparse vectors; **every dense vector bit-equal** (20,408 to 20,490); equal metadata; the same top 50 in all 80 searches; and byte-identical chunks and graph files. The evaluation index was not touched (its fingerprint was the same before and after, also checked separately), and `eval gate` passes.

*Embedding.* An update sent **8–15% of a full build's tokens**: $0.03 to $0.06 against $0.41, and 600 to 1,300 texts against 19,431. Most of what it sent is the header vectors of chunks that only moved: 520–879 points per update, mostly `release-notes.md` and `fastapi/routing.py` (9.1's trade-off, kept). Reusing stored vectors saved 52–136 texts per update, from code that moved or came back.

*The chain costs more than the jump.* Four releases one by one sent 3,381 texts, 1.44M tokens, $0.173. The single jump sent 1,302 texts, 0.51M tokens, $0.061. Each step re-embeds the shifted headers of files that shift again in the next release, the release notes most of all. Updating per release keeps an index current; skipping releases is about 2.8× cheaper.

*Time.*
- A cold update took **16–27 s** end to end, against Stage 3's cold full build of about 105 s: **4–6.5× faster**. Embedding took 6–15 s of it.
- Of the rest: about 3.3–3.9 s rebuilding the graph, about 2 s for the vacuum (9.6), 1.4–2.4 s writing changed points, and under 0.5 s chunking. The remainder is git (fetch and worktree), reading the payloads and planning.
- **A warm full rebuild took 17.6–20.5 s**, so on this machine, with every vector in the cache, a full rebuild is as fast as an update. The update's advantage is cost and time on a machine without the cache (CI, a server, another developer), and it grows with the repo: the embedding a full build needs grows with the whole repo, the update's only with the change.

*BM25.* Drift from the stored pivot reached +0.22% (`bm25_source`) after four releases, well under 1%: no update refreshed the sparse vectors.

*Graph.* The graph diffs ran from nothing at all (0.168.0 → 0.168.1, which touched only two indexed files) to 320 added edges (the jump). **No edge changed outside the files git reported, in any of the five.**

*Left in `data/` (not in git):* the release worktrees `data/repos/fastapi@{23f37ae,db70c3c,a11076c,37949d8}` (243 MB with the pinned clone); the chunks, graph and diff files of each release; the `rebuild/` folders; and the cold caches in `data/cache/stage9/` (22 MB, paid vectors, kept so a re-run of the comparison costs nothing).

*Spend in Stage 9:* $0.35 before 9.7 + $0.2343 = **$0.58**.

