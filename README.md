# CodeGraph RAG

Ask how FastAPI works, and get an answer that points at the exact lines of source code behind each claim.

It searches the code in two ways: as **text**, and through a **graph of what calls what**. An agent picks the right one for each question, judges whether it found enough, writes the answer, and checks every sentence and citation before you see it.

![A question on the live site: the steps as they run, the answer with its citations, one citation opened, and the part of the code graph that was used](docs/images/demo.gif)

*Recorded on the live site and shortened: this answer took 11 seconds and cost $0.004.*

**Try it:** [codegraph.autofiy.app](https://codegraph.autofiy.app). Six recorded answers are open to everyone. Asking your own questions needs approval, because each one costs real money.

## Does it work?
Measured on a frozen release test of 102 cases, with nothing cached (24 December 2026). A judge model marks every answer against a list of facts, and must quote its evidence. Two judges did this apart: Claude Haiku 5.5 on three runs, and the stricter Claude Sonnet 5.6 on the first.

| | Haiku, average of three runs | Sonnet, first run |
|---|---|---|
| **Fully correct:** every needed fact, and nothing wrong | **65.2%** [57, 73] | **59.8%** [50, 70] |
| **Completeness:** share of all listed facts stated | 72.4% [67, 77] | 71.7% [66, 77] |
| **Answers with a wrong claim** | **6.9%** [3, 11] | **16.7%** [10, 25] |
| **Says it did not find something** it had, or was not asked for | 57.9% [50, 66] | 60.8% [52, 70] |

- **The true rate of wrong claims is probably nearer Sonnet's.** In a graded sample, Haiku found only 2 of the 5 answers with one.
- **It varies from run to run:** the three runs gave 65.7, 69.6 and 60.4% fully correct.
- **It invented no feature:** 20 of the cases ask about something FastAPI does not have, and no answer in any run treated it as real.
- **Against one well-tuned search,** on the same 50 held-out questions: 75.5% fully correct against 63.3%, a gain of 12.2 points (2.0 to 22.4). The gain has a price: the agent adds an unneeded "not found" to 46.9% of its answers, against 14.3%. One run each, judged by Haiku.
- **Cost and speed:** $5.05 per 1,000 questions and 8.8 seconds for a typical one, measured with nothing cached.
- **The search underneath:** reranking lifted recall at 10 from 60.9 to 78.9. On questions about code structure, the graph tools reach 97.7, against 82.9 for search.

These numbers are for FastAPI 0.165.2, the version the evaluation is pinned to. The live site follows FastAPI's releases and served 0.168.4 on 24 December 2026.

[All results](docs/results.md), including what was tried and dropped, and how far to trust the numbers.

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
3. **Answer.** Claude writes the answer and cites `path:line` for each claim. Another model checks each sentence, and code checks that each citation points at lines the model was really shown.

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
| Claude Haiku 5.5 for answers | Claude Sonnet 5.5 | Equally correct on the tuning questions, much cheaper. It stays less close to its citations, so Sonnet remains one setting away |
| Voyage `voyage-code-4` and `rerank-3` | Local Qwen3 models | Strong results without a GPU. The local models were planned and never tested |
| One retry | None, or two | None lost 11 points. Two gained nothing |

## Limits
- **One codebase, Python only.** Everything is measured on FastAPI. A test on a second library was skipped, so nothing shows that the scores carry over.
- **Questions that span several files are its weak spot:** 56% of those answers are fully correct, against 83% for lookups.
- **The code graph is approximate.** 14.3% of the library's calls cannot be resolved, mostly methods on objects whose type is unclear.
- **It is cautious, often without need.** It marks about 63% of its answers `partial` and then has to say what it did not find. In more than half of all answers, that was something it had or was not asked for.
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
