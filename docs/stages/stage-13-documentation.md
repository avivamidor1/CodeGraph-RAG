# Stage 13: Documentation and portfolio packaging

**Status:** In progress. **P1–P6 and sub-tasks 13.1–13.10 approved by the user (2026-12-24)**, all as recommended. Branch `stage-13-documentation`, from `main` after PR #16.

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
| P5 | The demo GIF | **Recorded on the live site**, one question from asking to clicking a citation, with the user signed in and the email address out of the picture | It shows the real thing for about $0.003 of the user's budget. Alternative: a recorded answer on the landing page, free, but the agent's steps are not live |
| P6 | Traces | **Screenshots in the repo, and one public trace link** from Langfuse Cloud, of a question asked for this purpose | The evaluation's traces are in the local Langfuse, which nobody else can open. A shared trace is public to anyone with the link, so the user does the sharing. Alternative: screenshots only |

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
| 13.1 | **Facts, checked against the code** | A list of every fact and number the documents will use, each with its source (run file, stage file or `file:line`): D\*'s settings read from `Settings` and `AgentConfig`, the results tables recomputed from the run files, the counts of the pinned index and of the live one kept apart. Read the real flows in the code (`agent/graph.py`, `agent/retrieve.py`, `api/app.py`, `api/budget.py`, `serving/nightly.py`, `serving/bootstrap.py`) and note where the docs disagree. Kept in this file. Fix any other stale line found in `docs/HLevelP.md` | high |
| 13.2 | **Walkthrough 1: the system and its data** | The page itself (layout, navigation, one diagram style, light and dark, no network requests) and chapters 1–4 | high |
| 13.3 | **Walkthrough 2: answering and measuring** | Chapters 5–7. Chapter 5's data is extracted from the release run file by a small script, not retyped. The question is chosen for showing both searches, a rewrite and graph tool calls | high |
| 13.4 | **Walkthrough 3: production** | Chapters 8–11. Then a full check: every link opens, every diagram is readable at laptop width and in both themes, and the user reads it and lists what is still unclear, which is fixed here | high |
| 13.5 | **The detailed docs** | `docs/architecture.md`, `docs/results.md` and `docs/commands.md` from the README's current sections, corrected to today's code (P4). Results: retrieval A/B/C, the graph's validation, the decision layer, D\* against C on test, the release run, what was tried and rejected, how the judge was checked | medium |
| 13.6 | **Demo GIF and trace screenshots** | The GIF (P5; under 5 MB, in `docs/images/`), a screenshot of an answer with its code-graph view, and a Langfuse trace with the node spans, costs and scores. The user signs in, and shares the one public trace (P6), with click-by-click instructions. No email address, key or other user's question in any image | medium |
| 13.7 | **The README** | Rewritten for a stranger, about 200 lines: what it is, the GIF and the live link (sign-in needs approval; recorded answers are open to all), the architecture diagram (Mermaid, which GitHub draws), **the note separating the two graphs**, headline results with their intervals, design decisions with what each was chosen over (NetworkX over Neo4j, static analysis over an LLM-extracted graph, Jev with a Haiku fallback, voyage-code-4 and rerank-3 with the local alternatives, Haiku over Sonnet for answers), quick start, links. **Honest limits:** approximate call resolution, Python only, one repo with no generalization test (Stage 11 skipped), multi-hop still the weakest (78.6 on test), Haiku less faithful than Sonnet, the agent often calls its own answer `partial` (49 of the release run's 78 cases, at 91.1 average correctness), no load test or parity run through the API (10.13), follow-ups below their target | high |
| 13.8 | **The fresh-clone test** | Follow only the README in a new clone, up to a cited answer, and fix what is missing or wrong, including what a reader without Langfuse does. **Isolated from the real setup:** its own Qdrant container and port and its own Compose project name, because the Compose file fixes the name `codegraph-rag` and the default collection is the evaluation's `codegraph_chunks`. The embedding cache is copied in, so the index costs nothing | medium |
| 13.9 | **Ready to be public** | A secret scan of the whole git history (gitleaks) and a look for personal data in the docs, evaluation files and images; `LICENSE` and the notice (P3); the leftovers removed; the package metadata. Check GitHub's current rules for what changes on a public repo: the nightly schedule (GitHub can pause schedules on inactive public repos), Actions secrets on pull requests from forks, and the release archives. Then instructions for the user: description, topics, website link, visibility | medium |
| 13.10 | **Close** | This file, `docs/HLevelP.md`, `CLAUDE.md` (links to the new docs, the progress table). Push and open the pull request. Merging redeploys the site (above) | medium |

**Order.** The walkthrough comes before the README on purpose: writing it means reading every flow in the code, so the README is then a summary of checked material. If the README is needed sooner, 13.5–13.7 can move ahead of 13.2–13.4; only 13.1 must stay first.

## Cost
Under $0.10 in API calls: a few live questions for the GIF, the trace and the fresh-clone test, at about $0.003 each. If the fresh clone's embedding cache cannot be reused, a full index is about $0.41 at list price; I would ask first.

## Not in this stage
Any change to the agent, the evaluation or the UI; the generalization test (Stage 11); the deferred 10.13 runs; a blog post or video.
