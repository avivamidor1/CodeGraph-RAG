# CodeGraph RAG

Ask how FastAPI works, and get an answer that points at the exact lines of source code behind each claim.

It searches the code in two ways: as **text**, and through a **graph of what calls what**. An agent picks the right one for each question, judges whether it found enough, writes the answer, and checks every sentence and citation before you see it.

![A question on the live site: the steps as they run, the answer with its citations, one citation opened, and the part of the code graph that was used](docs/images/demo.gif)

*Recorded on the live site and shortened: this answer took 11 seconds and cost $0.004. An earlier version of the agent wrote it.*

**Try it:** [codegraph.autofiy.app](https://codegraph.autofiy.app). Six selected examples are open to everyone. Asking your own questions needs approval, because each one costs real money.

## Does it work?
**On 102 test questions: an average answer score of 84 out of 100, no wrong claim found in 95% of the answers, and no invented feature in the 20 questions about things FastAPI does not have.**
**Judged by Claude Haiku 5.5. The stricter Claude Sonnet 5.6, marking the same answers, gave 80 out of 100, and found no wrong claim in 88%.**

One run on 25 December 2026, on FastAPI 0.165.2, with nothing cached. The test is hard on purpose:
- **40** of the 82 questions that have an answer need evidence from two or more files.
- **77** of the 102 need at least two separate facts to be right, and 45 need three or more.
- **20** ask about a feature that does not exist, as if it did.
- **15** are follow-ups that only make sense with the question before them.

**Before and after the last change to the agent** (percent; "before" is the average of three runs for Haiku and one run for Sonnet):

| | Haiku, before | Haiku, after | Sonnet, before | Sonnet, after |
|---|---|---|---|---|
| **Answer score** (out of 100) | 79.7 | **83.7** | 76.9 | **79.8** |
| **Fully correct** | 65.2 | 66.3 | 59.8 | 60.8 |
| **Incomplete** | 27.9 | 28.7 | 23.5 | 27.5 |
| **Has a wrong claim** | 6.9 | 5.0 | 16.7 | 11.8 |
| **Unneeded "not found"** | 57.9 | **23.8** | 60.8 | **26.5** |
| **Invented features** | 0 | 0 | 0 | 0 |

- **Answer score:** the share of the needed facts an answer states, halved if it has a wrong claim, and 0 if it invents a feature. It is a new way of measuring, added at the end.
- **Fully correct:** every needed fact is there, and nothing is wrong.
- **Incomplete:** nothing is wrong, but a needed fact is missing.
- **Has a wrong claim:** the code or the reference proves at least one statement wrong.
- **Unneeded "not found":** the answer says it could not find something that it had, or that nobody asked for.

**Only the drop in unneeded "not found" is a clear improvement.** Every other difference is small enough to be chance.

### What to keep in mind
- **Two goals were missed:** 75% fully correct, and half as many wrong claims.
- **A separate set of 36 new questions** gave 34 fully correct, against 29 for the agent before. It is small: one run, judged by Haiku only, and written by a Claude session that had seen earlier results.
- **No person has reviewed the grades yet.** In a sample graded by Claude, Haiku found only 2 of the 5 answers with a wrong claim, so Sonnet's number is probably nearer the truth.
- **The live site differs in one detail.** The test run could look names up in Starlette and Pydantic, the libraries under FastAPI. The live site cannot, so it says that such a name "may come from" them instead of confirming it or ruling it out. That lookup differs for 3 of the 102 questions.
- **The live site also answers from a newer FastAPI** (0.168.4 on 25 December 2026), which was not measured.

**Measured on earlier versions of the agent:**
- **Against one well-tuned search,** on the same 50 questions: 75.5% fully correct against 63.3%, a gain of 12.2 points (2.0 to 22.4).
- **Speed:** 8.8 seconds for a typical question, one at a time with nothing cached. **Cost:** about half a cent a question, then and now.
- **The search underneath, unchanged since:** reranking lifted recall at 10 from 60.9 to 78.9. On questions about code structure, the graph tools reach 97.7, against 82.9 for search.

[All results](docs/results.md), what the [last change](docs/results.md#the-last-change-to-the-agent) was, and how far to trust the numbers.

## How it works

```mermaid
flowchart LR
  Q[Question] --> T["Text search<br/>(Qdrant, reranked)"]
  Q --> K["Code graph<br/>(NetworkX)"]
  T --> G{Found<br/>enough?}
  K --> G
  G -->|no: search once more| Q
  G -->|yes| A["Answer with<br/>citations"]
  A --> C{Every claim<br/>supported?}
  C -->|no: fix once| A
  C -->|yes| O[You]
```

1. **Prepare.** The source is cut into one piece per function, method or class, each with its exact lines. A parser builds the code graph from the same files, with no AI involved.
2. **Search.** The agent chooses text search, the code graph, or both. If the result does not look sufficient, it tries once more with a better query.
3. **Answer.** Code first looks up every code name in the question, so the answer can say plainly when something does not exist. Claude then writes the answer and cites `path:line` for each claim. Another model checks each sentence, and code checks that each citation points at lines the model was really shown.

> **Two different graphs.** The *code graph* is a map of FastAPI: its nodes are functions and classes. The *LangGraph graph* is the agent's workflow: its nodes are steps. The agent runs the second and looks things up in the first.

<p>
  <img src="docs/images/code-graph.png" alt="The part of the code graph an answer used: HTTPBasic, HTTPBearer and HTTPDigest pointing at HTTPBase" width="49%">
  <img src="docs/images/trace.png" alt="The same answer's trace in Langfuse: every step with its time and cost" width="49%">
</p>

*Left: the code graph behind the answer above. Right: its trace in Langfuse, with the time and cost of each step.*

[The architecture in detail](docs/architecture.md)

## Design decisions

| Choice | Instead of | Why |
|---|---|---|
| A code graph next to text search | Search alone | "Who calls X?" is a structure, not a passage. Search has no way to know its list is complete |
| Building the graph with a parser | Extracting it with a language model | Same result every time, free, and checkable. 805 of 805 library imports and 124 of 124 classes that could be compared agree with FastAPI running |
| NetworkX in memory | Neo4j | 9,151 nodes load from one file. A small interface keeps the choice reversible |
| Jev for decisions, Claude Haiku as the fallback | Claude for everything | About as accurate at routing and grading, 10 times faster and a fifth of the cost |
| Claude Haiku 5.5 for answers | Claude Sonnet 5.6 | In a small test Sonnet made no wrong claim in 30 answers, against 9 in 60 for Haiku, but was not shown to be more often fully correct. A question would cost about ten times as much. Sonnet remains one setting away |
| Voyage `voyage-code-4` and `rerank-3` | Local Qwen3 models | Strong results without a GPU. The local models were planned and never tested |
| One retry | None, or two | None lost 11 points. Two gained nothing |

## Limits
- **One codebase, Python only.** Everything is measured on FastAPI. A test on a second library was skipped, so nothing shows that the scores carry over.
- **Questions that span several files are its weak spot:** 59% of those answers are fully correct by Haiku and 48% by Sonnet, against 71% and 64% for lookups.
- **The code graph is approximate.** 14.3% of the library's calls cannot be resolved, mostly methods on objects whose type is unclear.
- **It is still more cautious than it needs to be.** It marks 61% of its answers `partial`, and more than half of those are fully correct. In about a quarter of all answers it says it did not find something it had or was not asked for.
- **Follow-up questions** covered 6.3 points fewer facts than the same question asked alone (older scoring). The target was 5.
- **Claude wrote and checked most of the test questions,** and Claude models write and judge the answers. No person has reviewed most reference answers. The outside checks are 20 questions from elsewhere and a review of the reference answers. The judge was compared with 48 answers graded by Claude with code checks; the owner's own review of 12 is still to come.
- **Not tested under load.** The live site runs as a single instance for at most 10 people.

## Run it yourself
**Without any keys,** you can build the code graph and query it. You need [uv](https://docs.astral.sh/uv/) and git:

```bash
uv sync                          # install, including Python 3.12
cp .env.example .env
uv run codegraph repo clone      # FastAPI at the pinned release
uv run codegraph chunk           # cut it into 10,160 chunks
uv run codegraph graph build     # 9,151 nodes, in a few seconds
uv run codegraph graph query get_callers solve_dependencies
uv run codegraph eval gate       # check the committed evaluation run
```

**To ask questions,** you also need Docker, and API keys for [Anthropic](https://console.anthropic.com), [Voyage AI](https://www.voyageai.com) and [TypeSafe](https://typesafe.ai) (Jev). Put them in `.env`, then:

```bash
docker compose up -d qdrant      # the search database, on port 6335
uv run codegraph index --dry-run # shows the cost: $0.41 at list price
uv run codegraph index
uv run codegraph ask "Which functions call solve_dependencies?"
```

A question costs about half a cent. [Langfuse](https://langfuse.com) is optional: without its keys, commands warn that they are not traced and carry on.

`uv run codegraph doctor` checks every service. Until you set up Langfuse and the web app, their lines warn or fail, and that is fine.

The web app, with its API and UI in containers, is described in the [runbook](docs/serving.md). [All commands](docs/commands.md)

## Built with
Python 3.12, LangGraph and LangChain, tree-sitter, NetworkX, Qdrant, Voyage AI, Jev, Claude, FastAPI, NiceGUI, Langfuse, uv, Docker and GitHub Actions. The live site runs on Railway and Supabase, and follows FastAPI's new releases with a nightly job.

## Documentation

| | |
|---|---|
| [Architecture](docs/architecture.md) | How each part works |
| [Results](docs/results.md) | Every measurement, and what was dropped |
| [Commands](docs/commands.md) | The command line |
| [Evaluation guide](evals/README.md) | How the questions are written and labeled |
| [Runbook](docs/serving.md) | Running the app, budgets, updates, troubleshooting |
| [Plan and stages](docs/HLevelP.md) | The decisions, in the order they were made |

**Development:** `uv run pytest -m "not integration and not repo"` runs the unit tests, with no keys or network. `uv run ruff check .` lints. CI also checks the API contract, the evaluation gate and the Docker images.

## License
[MIT](LICENSE). The evaluation files and the index quote FastAPI, which is also under MIT: see the [notices](THIRD_PARTY_NOTICES.md).
