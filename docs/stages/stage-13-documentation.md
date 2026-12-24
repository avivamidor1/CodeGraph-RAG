# Stage 13: Documentation and portfolio packaging

**Status:** Done (2026-12-24), pull request open. One part is still open: the user's read-through of the walkthrough (13.4). Making the repository public is the user's step after the merge (13.9). **P1–P6 and sub-tasks 13.1–13.10 approved by the user (2026-12-24)**, all as recommended. Branch `stage-13-documentation`, from `main` after PR #16.

## Goal
Two readers, two documents:

1. **A stranger** (a recruiter, an engineer, an interviewer) opens the repo and within a few minutes knows what it is, sees it work, can check the results and can run it. This is the **README**, with the longer material moved to `docs/`.
2. **The user** wants to understand the whole system deeply: what was built in each stage, how the parts fit, and what really happens in each flow. This is the **project walkthrough**, a separate visual file that the README does not link to.

No change to the agent, the prompts or the settings: the evaluation gate stays valid and no new evaluation run is needed.

## Done when
1. A stranger can understand the project, run it and trust the results. "Run it" is tested on a fresh clone, following only the README.
2. Every number in the README, `docs/` and the walkthrough comes from a committed run file or a stage file, and each document says which.
3. The walkthrough covers ingestion, retrieval and answering, the two graphs, evaluation, serving and access, the nightly update and deployment, and what each stage built. Each flow was checked against the code, not only against the docs.

## Current state (read before planning, 2026-12-24)
- **The README is out of date.** It was last changed in Stage 10. Its status line says "Stages 0–9 of 13", it has no live link, and its Agent section still describes Stage 7: Sonnet 5.5 answering, up to 2 rewrites, dev results only. The defaults are now D\* and Fix 1: Haiku 5.5, at most 1 rewrite, a trimmed context, rerank order and bridge pins at the merge. The headline results (test 91.6 against 84.9; the release run's 91.1) are missing.
- **It is also too long for a first read:** 388 lines, with a command table of about 35 rows before any result.
- **`docs/HLevelP.md` had a stale line:** Stage 12 said "the first real update is left", but the site has served 0.168.4 since 2026-12-23. Fixed with this plan; 13.1 looks for others.
- **The repository is private and has no license.** Nobody can read a portfolio in that state (P2, P3).
- **Leftovers:** `eval/datasets/.gitkeep` (the datasets live in `evals/`) and `src/codegraph/ui/`, an empty package whose docstring names Streamlit (the UI is `ui/`).
- **What helps:** the release run file (`evals/fastapi-0124309/release/results/release-v1-dstar-fix1.json`) records each question's route, queries, tool calls, chunk grades, nodes, cost and answer. The walkthrough can follow a real question step by step at no cost. The landing page's six recorded answers can be shown without signing in.
- **Merging to `main` deploys.** Railway redeploys on every push to `main`: about a minute down, and everyone is signed out.

## Decisions (approved 2026-12-24)
| # | Decision | Choice | Why, and the alternative |
|---|---|---|---|
| P1 | The walkthrough's format | **One self-contained HTML page, `docs/project-walkthrough.html`**, with diagrams as inline SVG. Opens in a browser by double-click, works offline, light and dark | A flow such as "one question through the agent" is easier to learn by stepping through it, with the real data shown at each step, than from a static Mermaid chart. Alternative: `docs/project-walkthrough.md` with Mermaid, easier to edit and readable on GitHub, but static, and large diagrams become hard to read |
| P2 | Repository visibility | **Make it public at the end (13.9), by the user**, after a scan of the full git history | The README is for strangers. Going public also exposes the 179 commits' author email, the stage files, the evaluation data and the release archives of the index. If it stays private, 13.9 shrinks to the scan and the cleanup |
| P3 | License | **MIT**, plus a short notice that the evaluation files and the index quote FastAPI's source, itself MIT | Without a license others may look but not reuse. Alternative: no license, said openly |
| P4 | README length | **About 200 lines; the depth moves to `docs/`:** `architecture.md` (how each part works), `results.md` (all tables and how they were measured), `commands.md` (the command table) | Alternative: one long README, corrected |
| P5 | The demo GIF | **Recorded on the live site**, one question from asking to clicking a citation, with the user signed in and the email address out of the picture | It shows the real thing for under $0.01 of the user's budget. Alternative: a recorded answer on the landing page, free, but the agent's steps are not live |
| P6 | Traces | **Changed by the user (2026-12-24): a screenshot only, the trace stays private.** First plan: **screenshots in the repo, and one public trace link** from Langfuse Cloud, of a question asked for this purpose | The evaluation's traces are in the local Langfuse, which nobody else can open. A shared trace is public to anyone with the link, so the user does the sharing. Alternative: screenshots only |

## The walkthrough's content (13.2–13.4)
Each chapter has a diagram, a plain explanation, the reason for the design, and links to the code and the stage file.

| Chapter | What it explains | Shown as |
|---|---|---|
| 1. The system on one page | Every component, what talks to what, what runs locally and what runs in production | A map; clicking a part opens its chapter |
| 2. The stages | What each stage (0–12, Fix 1, Eval 1) added, what it measured, what was tried and rejected, what was skipped (11) or deferred (10.13) | A timeline, with the scores as they moved |
| 3. Two different graphs | The LangGraph graph (the agent's steps) against the code graph (FastAPI's functions, classes and calls): what a node and an edge is in each, when each is built, and where they meet (`graph_search`) | Side by side |
| 4. Ingestion | A file → tree-sitter → chunks and context header → four vectors → Qdrant; the same files → three passes → the code graph; the qualified names both share | A flow, following one real FastAPI function |
| 5. One question, end to end | A real multi-hop question from the release run: route, both searches, fusion and rerank, graph tool calls, merge with pins, grades, the rewrite, the answer, the grounding check | A stepper: the state after each node |
| 6. The agent's rules | Every branch, the loop's limits, what happens when Jev, Haiku or the answer model fails | The workflow diagram, with paths to switch on |
| 7. How quality is measured | The datasets and splits, gold evidence, the judge and its check, the release set, the CI gate | A flow from question to gate |
| 8. A request in production | Browser → UI → API → agent and back as events; reserving and settling the budget; conversations and the condenser | A sequence diagram |
| 9. Access | Request → approval → magic link → session → revoke | A state diagram |
| 10. The nightly update and deployment | Incremental indexing (what is re-embedded and why); the nightly job from "is there a new release?" to the switch, with every failure and rollback path; how a push to `main` deploys | A flow and a state diagram |
| 11. Where things are | Concept → module → tests → stage file | A searchable table |

## Sub-tasks
Each sub-task is one commit on `stage-13-documentation`. Effort: **medium** for standard sub-tasks, **high** for hard ones that need more reasoning.

| # | Sub-task | Details | Effort |
|---|---|---|---|
| 13.1 ✅ | **Facts, checked against the code** | A list of every fact and number the documents will use, each with its source (run file, stage file or `file:line`): D\*'s settings read from `Settings` and `AgentConfig`, the results tables recomputed from the run files, the counts of the pinned index and of the live one kept apart. Read the real flows in the code (`agent/graph.py`, `agent/retrieve.py`, `api/app.py`, `api/budget.py`, `serving/nightly.py`, `serving/bootstrap.py`) and note where the docs disagree. Kept in this file. Fix any other stale line found in `docs/HLevelP.md` | high |
| 13.2 ✅ | **Walkthrough 1: the system and its data** | The page itself (layout, navigation, one diagram style, light and dark, no network requests) and chapters 1–4 | high |
| 13.3 ✅ | **Walkthrough 2: answering and measuring** | Chapters 5–7. Chapter 5's data is extracted from the release run file by a small script, not retyped. The question is chosen for showing both searches, a rewrite and graph tool calls | high |
| 13.4 ◐ written, waiting for the user's read-through | **Walkthrough 3: production** | Chapters 8–11. Then a full check: every link opens, every diagram is readable at laptop width and in both themes, and the user reads it and lists what is still unclear, which is fixed here | high |
| 13.5 ✅ | **The detailed docs** | `docs/architecture.md`, `docs/results.md` and `docs/commands.md` from the README's current sections, corrected to today's code (P4). Results: retrieval A/B/C, the graph's validation, the decision layer, D\* against C on test, the release run, what was tried and rejected, how the judge was checked | medium |
| 13.6 ✅ | **Demo GIF and trace screenshots** | The GIF (P5; under 5 MB, in `docs/images/`), a screenshot of an answer with its code-graph view, and a Langfuse trace with the node spans, costs and scores. The user signs in, and shares the one public trace (P6), with click-by-click instructions. No email address, key or other user's question in any image | medium |
| 13.7 ✅ | **The README** | Rewritten for a stranger, about 200 lines: what it is, the GIF and the live link (sign-in needs approval; recorded answers are open to all), the architecture diagram (Mermaid, which GitHub draws), **the note separating the two graphs**, headline results with their intervals, design decisions with what each was chosen over (NetworkX over Neo4j, static analysis over an LLM-extracted graph, Jev with a Haiku fallback, voyage-code-4 and rerank-3 with the local alternatives, Haiku over Sonnet for answers), quick start, links. **Honest limits:** approximate call resolution, Python only, one repo with no generalization test (Stage 11 skipped), multi-hop still the weakest kind of question (which figure to quote: see Facts), Haiku less faithful than Sonnet, the agent often calls its own answer `partial` (49 of the release run's 78 cases, at 91.1 average correctness), no load test or parity run through the API (10.13), follow-ups below their target | high |
| 13.8 ✅ | **The fresh-clone test** | Follow only the README in a new clone, up to a cited answer, and fix what is missing or wrong, including what a reader without Langfuse does. **Isolated from the real setup:** its own Qdrant container and port and its own Compose project name, because the Compose file fixes the name `codegraph-rag` and the default collection is the evaluation's `codegraph_chunks`. The embedding cache is copied in, so the index costs nothing | medium |
| 13.9 ✅ | **Ready to be public** | A secret scan of the whole git history (gitleaks) and a look for personal data in the docs, evaluation files and images; `LICENSE` and the notice (P3); the leftovers removed; the package metadata. Check GitHub's current rules for what changes on a public repo: the nightly schedule (GitHub can pause schedules on inactive public repos), Actions secrets on pull requests from forks, and the release archives. Then instructions for the user: description, topics, website link, visibility | medium |
| 13.10 ✅ | **Close** | This file, `docs/HLevelP.md`, `CLAUDE.md` (links to the new docs, the progress table). Push and open the pull request. Merging redeploys the site (above) | medium |

**Order.** The walkthrough comes before the README on purpose: writing it means reading every flow in the code, so the README is then a summary of checked material. If the README is needed sooner, 13.5–13.7 can move ahead of 13.2–13.4; only 13.1 must stay first.

## Facts (13.1, checked 2026-12-24)
The source for 13.2–13.7. Read in the code or recomputed from the run files, not copied from the docs. When a document needs a number that is not here, check it and add it.

### Corrections to what the docs said
1. **D\*'s cost and latency were recorded on partly cached runs.** Stage 7's run paid for every call, so "$38.40 to $2.53" and "13.9 s to 6.3 s" were not a fair comparison. **Measured with nothing cached (2026-12-24, `agent-v2-test-dstar-uncached`, $0.253): $5.05 per 1,000 questions, p50 8.8 s, p95 21.2 s on test.** Estimated before that: $4.40 and 9.6 s on test, $4.70 and 10.2 s on dev (`scripts/estimate_uncached.py`; slightly low, since cached rerank scores in the merge are not counted). A correction is in the Stage 8 file. **The README quotes the measured run.** Correctness and evidence are unaffected.
2. **Live questions cost more than the runs suggest:** three on the live demo cost $0.024 in all. So $0.30 is nearer 40–60 questions than the "50–150" in the Stage 12 file.
3. **Bridge pinning rarely acts.** The release run's traces have 152 merges, 18 with anything to cut, and **one** pinned bridge (`multi_hop-014`). Describe it as a safety net, not as a source of the gains.
4. **The nightly job is scheduled for 05:07 in Israel but is not punctual:** its first scheduled run (2026-12-24) started at 12:04. It found nothing new and ended in 24 s.
5. **Stale text fixed with this sub-task:** the status lines of stages 0–3, 9–11, Fix 1 and Eval 1, and the "optional Stage 8 experiment" lines in `docs/HLevelP.md`. **Left for 13.9:** the docstring of `codegraph/agent/graph.py` says Sonnet writes the answer (Haiku does by default).

### The agent (`codegraph/agent/graph.py`, `loop.py`, `retrieve.py`, `answer.py`, `grounding.py`)
- **Eight nodes:** route, hybrid_search, graph_search, merge, grade_context, rewrite_query, generate, grounding_check.
- **First round:** `lookup` runs hybrid search only, `structural` graph search only, `both` the two in parallel. **After a rewrite** hybrid search always runs, and graph search only when the route uses the graph and the rewrite names an entity.
- **Hybrid search:** 100 candidates each from dense and BM25, RRF (k = 60), rerank-3 over the top 50, top 10 kept.
- **Graph search:** Haiku plans at most 4 calls over 2 planning rounds, per visit; repeats are skipped and cost no budget.
- **Merge:** at most 20 chunks: those graded relevant, then the round's new ones by rerank score, then partial ones; up to 2 bridges.
- **Grade:** Jev labels each chunk and gives a sufficiency probability; irrelevant chunks leave the pool. Enough at 0.90 (Jev) or 0.80 (Haiku as the fallback). At most 1 rewrite.
- **Status:** `answered` when the context was enough; `partial` when it was not but a chunk is relevant, or when grading failed; `refused` otherwise, a fixed sentence with no model call.
- **Answer:** Haiku 5.5, effort medium, adaptive thinking; test chunks over 30 lines cut to windows, graph outlines to 12 entries. Each citation must fall inside a chunk the model was given.
- **Grounding:** Jev checks each sentence at 0.50; an unsupported sentence or an outside citation sends the answer back once.
- **When something fails:** a failed plan searches both routes; failed entity extraction leaves the planner without names; a failed merge rerank keeps the order found; a failed grade answers from the ungraded chunks as `partial`; a failed rewrite answers with what there is; a failed grounding check returns the answer unchecked. A failure of the answer model ends the run with an error.

### Serving (`codegraph/api`)
- **31 operations** in the contract, 10 of them the admin's.
- **Admission, in order:** API key (and session) → index ready → rate limit → daily budget → the user's reservation ($0.03) → a run slot (4 at once, 8 waiting, 15 s) → the run, on one thread, with a 120 s deadline. A run that passes its deadline, or whose reader leaves, still finishes, is charged and is traced.
- **Settling:** the real cost replaces the reservation. An unknown cost is charged at the reserve or the known part, whichever is more. A reservation left by a crash is charged at the reserve.
- **A conversation turn** runs the condenser first; a question it calls standalone reaches the agent byte for byte unchanged.

### The nightly update (`codegraph/serving/nightly.py`)
- **What is live** is what Railway's two variables pin; no other state exists.
- **Steps:** compare releases ($0) → restore the live index in the job's own Qdrant → price the update (limit $0.25) → size check (0.7 to 1.5 times the old) → update → pack → restore and search the new archive (4 test searches, 3 must hit) → publish a GitHub release → switch the pin → wait for Railway (10 min) and the site's `/status` (5 min) → on failure, put the old pin back.
- **`held`:** an archive that was published but did not go live is left alone until someone runs `retry`.

### Numbers
| Fact | Value | Source |
|---|---|---|
| Pinned index (0.165.2) | 1,358 files, 10,160 chunks: tests 6,485, docs 1,670, examples 1,304, library 701 | `data/chunks/fastapi-0124309.stats.json` |
| Live index (0.168.4) | 1,370 files, 10,278 chunks | the same file for 2d6a884; `/status` |
| Code graph (0.165.2) | 9,151 nodes; 26,666 edges: CALLS 12,516, CONTAINS 7,240, IMPORTS 5,598, INHERITS 854, REFERENCES 458 | the graph's stats file |
| Calls | 23,228: 17,302 resolved, 1,670 builtins, 4,256 unresolved | the same |
| Dataset v1 | 70 questions, 20 dev and 50 test; 8 answered from the tests, 5 unanswerable | `v1.jsonl` |
| Retrieval, test recall@10 | BM25 44.6, dense 62.1, hybrid 60.9, hybrid and reranker **78.9** | `results/retrieval/*-test.json` |
| Graph tools, 11 structural test questions | essential recall **97.7** against 82.9 for hybrid search at 10 | `results/graph-tools/plans-v1-test.json` |
| Route accuracy, test | Jev 86.0, Haiku 84.0 | `results/decider/*-test.json` |
| D\* against C, test, correctness | **91.6 against 84.9** (+6.7 [+0.9, +13.6]); multi-hop 78.6 against 68.1 | `agent-v2-test-dstar-haiku`, `pipeline-c-rerank50-v2-test-haiku` |
| D\* with Fix 1, test | 91.5; multi-hop 83.1; essential evidence in context 89.4 | `agent-v2-test-dstar-fix1` |
| Release run, 78 cases | **91.1**: lookup 94.6, multi-hop 88.5, conversations 88.9, false premises 100 (2 cases); every bound held | `release-v1-dstar-fix1`, `eval gate` |
| Its statuses | answered 26, partial 49, refused 3 | the same |
| Follow-ups, 22 dev dialogues | 86.7 in conversation against 93.0 alone (+6.3 [−3.0, +16.3]); the 5-point target missed | `conversation-v1-dev-condense-v3` |
| Incremental update, cold | 8–15% of a full build's tokens, $0.03–0.06 against $0.41, 16–27 s against about 105 s | `measurements-9.7.json`, the Stage 9 file |
| Code | 39,900 lines in `src/codegraph`, 2,100 in `ui/src`, 25,600 in tests; 1,461 unit tests and 63 UI tests (29 more need services) | `wc`, `pytest --collect-only` |

**Which multi-hop figure to quote:** the comparison with C is 8.12's (78.6 against 68.1). Fix 1's test run reached 83.1, under its first, looser bridge rule; the only run of exactly today's agent is the release run (88.5, on a different mix of cases). Never mix the three in one table without saying so.

### The walkthrough's example (chapter 5)
**`multi_hop-014`** (how scopes reach a dependency through a chain of `Security(...)`): route `both`, four different graph tools, one rewrite, the release run's only pinned bridge, a revision after the grounding check, and full marks from the judge. The run file has no decision per step, so those come from its trace in the local Langfuse (`f8b29403ca449bead19a2019ac5f26ab`); 13.3 exports that trace once into a small committed file.

### Found in 13.3 (for the README and `docs/results.md`)
- **Who checked what must be said plainly.** "By hand" in our docs often means by Claude: the 70 questions and their gold (`verified_by: claude`), the 48 labeled graph edges, the graph-tool plans, and the judge's key points (`reviewed_by: claude`). Claude models also write and judge the answers. The checks by someone else are the user's 24 blind grades and review of the 35 dialogue candidates, the 20 questions from outside the project, and the comparison with FastAPI running. Never write "hand-checked" without saying by whom.
- **`partial` in numbers (release run):** 49 partial answers average 87.5 correctness, 26 `answered` ones 96.8.
- **3 of the release run's 15 revisions fixed only a shortened file name** (`utils.py:323`), with every sentence already supported; 2 more cited lines outside the context, 10 had an unsupported sentence. Accepting a short name that matches one context file would save those calls. **Not done: it changes the agent, so it would need a new gated run.**
- **The one pinned bridge did not help:** both chunks it connects were then graded irrelevant (`multi_hop-014`). This is new evidence for Fix 1's follow-up "revisit bridge pinning".

### Ready to be public (13.9, 2026-12-24)
- **Secrets:** gitleaks over all 185 commits found 9 matches, all checksums or test names. None of the 26 real secret values is in the history or in the logs of the 40 Actions runs, which also become public.
- **Personal data:** the owner's email is the author address of every commit, so it becomes public (accepted in P2). It is gone from `pyproject.toml`. No local paths.
- **Added:** `LICENSE` (MIT) and `THIRD_PARTY_NOTICES.md` (FastAPI's license, since the evaluation files and the index quote its source). **Removed:** `eval/` and the empty `src/codegraph/ui`. Two outdated comments fixed.
- **What GitHub's docs say changes:** the code, the Actions history and logs are visible to everyone; anyone can fork; scheduled workflows are disabled after 60 days without repository activity (in the runbook). Workflows from forks get no secrets, and first-time contributors need approval to run them. Secret scanning is on by default.
- **For the user to confirm:** that the verified set, written outside the project, may be published.

**Going public (the user's steps, after the pull request is merged):**
1. The repository's page → the gear next to **About** → description, website `https://codegraph.autofiy.app`, topics `rag`, `langgraph`, `knowledge-graph`, `code-search`, `fastapi`, `llm-evaluation`, `python` → **Save changes**.
2. **Settings → Actions → General → Approval for running fork pull request workflows**: **Require approval for all external contributors** → **Save**.
3. **Settings → General → Danger Zone → Change visibility → Change to public**, and follow the confirmations.
4. Check in a private window: the README with its GIF and diagram, and the site's `/status`.

### The fresh-clone test (13.8, 2026-12-24)
A new clone in a temporary folder, a clean environment, its own Qdrant (project `cg-fresh`, port 6399), following only the README:
- **Without keys:** install, clone, chunk, graph build, graph query and the gate all work, with the same counts as here. A missing key gives a clear error.
- **With the three keys and no Langfuse:** the dry run says $0.41, the index builds (embeddings reused, $0), and two questions got right, cited answers ($0.0094 in all). 1,420 unit tests pass.
- **Changed in the README:** the part that needs no keys comes first; every `--no-trace` is gone (without Langfuse the commands only warn); what the doctor's failures mean.
- **Not tested:** a machine without uv's download cache, Linux, and the containers (CI builds and smoke-tests those).

### The images (13.6)
In `docs/images/`, recorded on the live site on 2026-12-24 (FastAPI 0.168.4), with the email, budget and admin button hidden and Langfuse's sidebar cropped out: `demo.gif` (22 s, 0.5 MB), `answer.png`, `code-graph.png`, `trace.png`.
- **The GIF is nine still frames and skips waiting.** The real run took 11.4 s and $0.0040, with its route remembered from a first try. A caption must say so.
- **A bug found and fixed while recording** (approved by the user): Quasar colored the visitor's question black on the dark bubble. One rule in `ui/src/codegraph_ui/theme.py`; the live site gets it when this stage is merged. The recording has the fix applied to the page.
- Two questions, $0.009 of the admin's budget.

### For the README (13.5)
- `docs/architecture.md`, `docs/results.md` and `docs/commands.md` hold the README's old sections, corrected. 13.7 replaced them with links.
- **The agent's clearest weakness is a complete list:** 3 of the release run's 4 incorrect answers (`structural-006`, `-012`, `-015`) missed or miscounted items. The fourth (`conv-005`) is a strict verdict on a fair answer.
- Cost and time: the measured uncached run (the user's go-ahead, 2026-12-24).

### How the walkthrough page is made (13.2–13.4)
[docs/project-walkthrough.html](../project-walkthrough.html), all 11 chapters. Checked in 13.4: every file, test and command it names exists; every button and diagram part works; no text overflows its box; light, dark, laptop and phone widths. Chapter 5's data is written into the page by `scripts/walkthrough_example.py` (from the release run file and its trace in the local Langfuse), never by hand. To change it:
- **A chapter is a `<section id data-title>`;** the menu is built from them, and the map's parts link to them by id.
- **Diagrams** are data for one function, `diagram()` (nodes, edges, zones). Colors mean one thing everywhere: blue is text search, orange the code graph, green AI models (checked for color blindness in both themes).
- **Found while writing:** most unresolved library calls are methods on an object of unknown type (220 of 385), not functions held in variables (64).

## Cost
**$0.26 spent** on the uncached test run and its one-question trial, approved by the user on 2026-12-24. The rest: under $0.10 in API calls: a few live questions for the GIF, the trace and the fresh-clone test, at under $0.01 each. If the fresh clone's embedding cache cannot be reused, a full index is about $0.41 at list price; I would ask first.

## Not in this stage
Any change to the agent, the evaluation or the UI; the generalization test (Stage 11); the deferred 10.13 runs; a blog post or video.
