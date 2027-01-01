# Commands

Run every command with `uv run`, for example `uv run codegraph doctor`. `--help` on any command lists all its options.

- **$** marks commands that call paid services (Anthropic, Voyage or TypeSafe). Results are cached in `data/cache/`, so a repeat usually costs little. Commands with `--dry-run` print the cost first.
- Most commands record a trace in Langfuse. `--no-trace` turns that off, and without Langfuse keys they warn and carry on.
- Settings come from `.env`. [.env.example](../.env.example) lists them.

## Set up and ask

| Command | What it does |
|---|---|
| `codegraph doctor` $ | Checks Qdrant, the index, the code graph, Langfuse, Anthropic, Voyage, Jev and the app, with one cheap call to each paid service. Run it first when something fails |
| `codegraph repo clone` | Checks out FastAPI at the pinned release and verifies the commit |
| `codegraph chunk` | Cuts the repo into `data/chunks/`. `--check` also validates the chunks against Python's `ast` |
| `codegraph index` $ | Embeds the chunks and builds the Qdrant collection. `--dry-run` prints the cost, `--recreate` rebuilds |
| `codegraph graph build` | Builds the code graph into `data/graph/`. `--check` validates it and checks that a rebuild is identical |
| `codegraph graph dependencies` | Reads the names (no code) that the target's locked dependencies define, at the versions and hashes in its `uv.lock`, for the name lookup |
| `codegraph ask "QUESTION"` $ | Answers a question and shows its citations, route, steps, cost and trace. `--show-context`, `--json`, `--max-rewrites N` |
| `codegraph trace test` | Sends one test trace to Langfuse and prints its link |

## Start and pause the local environment

A plain script, run without `uv run`. Langfuse is included when `DEV_LANGFUSE_PROJECT` in `.env` names its Compose project.

| Command | What it does |
|---|---|
| `scripts/dev.sh up` $ | Starts Langfuse, Qdrant, the API and the UI, rebuilds the two images, waits until all are healthy, then runs the doctor. `--db` leaves out the API and the UI, `--no-build` keeps the images, `--no-check` skips the doctor and its paid calls |
| `scripts/dev.sh pause` | Stops this project's containers and keeps all data. Langfuse stays up, because other projects may use it; `--langfuse` stops it too |
| `scripts/dev.sh status` | Shows what is running |

## Look into the code graph

| Command | What it does |
|---|---|
| `codegraph graph show NAME` | A node's edges, with the source line, rule and confidence of each. `--type`, `--min-confidence`, `--limit` |
| `codegraph graph query TOOL NAME` | Runs one graph tool: `find_entity`, `get_callers`, `get_callees`, `get_subclasses`, `get_bases`, `get_impact`, or `get_path NAME --to TARGET`. Filters: `--depth`, `--min-confidence`, `--source-kind`, `--within`. A description instead of a name uses paid search; `--no-search` prevents it |
| `codegraph graph unresolved` | Calls that could not be resolved, by reason |
| `codegraph graph runtime-check` | Compares inheritance and imports with FastAPI running, in a throwaway environment |
| `codegraph graph sample` | Draws the random sample of edges to label. Never overwrites a labeled sample |
| `codegraph graph precision` | Scores the current graph against the labeled sample |

## Move an index to another release

| Command | What it does |
|---|---|
| `codegraph index --update --to REF --collection NAME` $ | Updates an index, its chunks and its graph, embedding only what is new. `--dry-run` prices it, `--no-cache` measures it cold, `--refresh-bm25` re-encodes every sparse vector |
| `codegraph index --rebuild --at REF --collection NAME` $ | A full build at a release, for comparison. Never the evaluation's index |
| `codegraph index --compare A B` | Compares two collections entry by entry, and the results of the dev questions. Exits with 1 if they differ |

## Evaluate

**The release test and its gate**

| Command | What it does |
|---|---|
| `codegraph eval release` $ | Runs and judges all 78 release cases, about $0.42. `--dry-run` prices it. `--set v2` runs release-v2 (102 cases), which judge-v2 then judges |
| `codegraph eval gate` | Checks the committed run against `gate.yaml`. Free: CI runs it on every pull request. It catches only large drops |
| `codegraph eval release-compare --before RUNS --after RUNS` | Two systems on the same cases, as paired differences. Free. This is how to judge a change |
| `codegraph eval release-build` | Freezes the list of cases with the checksums of its sources. `--set v2` for release-v2 |
| `codegraph eval release-baseline RUNS --name NAME` | Saved release runs side by side under one judge: averages, spread, what moved, and the limits they give. Shows "fully correct", the split (correct, incomplete, wrong claim) and the answer score. Free |
| `codegraph eval release-drift --to REF` | Lists the cases whose evidence a newer FastAPI release changed. Free |

**Agent runs**

| Command | What it does |
|---|---|
| `codegraph eval agent` $ | Runs the agent on a split and checks every trace. `--split dev\|test`, `--dataset verified`, `--question ID`, `--option KEY=VALUE`, `--concurrency N`. `--no-cache` gives real cost and time |
| `codegraph eval pipeline --config NAME` $ | A baseline: one search, then the agent's answer step |
| `codegraph eval conversation` $ | Plays the follow-up dialogues and judges them. `--dry-run` prices it |
| `codegraph eval judge RUN` $ | Adds correctness, faithfulness and citation scores to a saved run (judge-v1) |
| `codegraph eval judge RUN --judge v2` $ | Marks a saved run's answers with judge-v2 into a file of its own per judge model: fully correct, completeness, wrong claims, unneeded "not found", and what changed against v1. `--dry-run` prices it for free, `--batch` halves the price, `--resume-batch ID` picks up a sent batch, `--model NAME` picks the judge |
| `codegraph eval agent-report RUN` | Where a run's cost, time and context went |
| `codegraph eval agent-compare A B` | Paired differences between two runs, with intervals |
| `codegraph eval agent-table RUNS` | Saved runs side by side, as Markdown |

**Parts on their own**

| Command | What it does |
|---|---|
| `codegraph eval retrieval --config NAME` $ | Scores a search configuration from `retrieval-configs.yaml` |
| `codegraph eval retrieval-table`, `retrieval-compare A B`, `retrieval-misses --config NAME` | Tables, paired differences and missed evidence, from saved runs |
| `codegraph eval graph-tools` $ | Runs the prepared tool calls on the structural questions |
| `codegraph eval decider --backend jev\|llm` $ | Scores one decision model on every decision |
| `codegraph eval decider-report` | Compares the decision models' saved runs |
| `codegraph eval replay --from RUN --variant NAME` $ | Repeats only the answer step on a run's recorded context. `--dry-run` prices it |
| `codegraph eval rewrites --from RUN` $ | Writes a run's query rewrites again with other settings |
| `codegraph eval loop-sim --from RUN` | Simulates loop settings on a run's recorded rounds |

**The datasets**

| Command | What it does |
|---|---|
| `codegraph eval check` | Checks every question against the chunks and prints the mix. `--strict` also fails on unmet targets |
| `codegraph eval build`, `eval split`, `eval freeze` | Build the items file, assign dev and test, and freeze the version by its hash |
| `codegraph eval upload` | Uploads the frozen version to Langfuse and compares it item by item |
| `codegraph eval generate` $ | Drafts candidate questions. Not used for version 1 |
| `codegraph eval judge-points` $ | Proposes the facts a right answer must contain, for review |
| `codegraph eval judge-sheet` | Writes judge-v2's blind grading sheet of 48 saved answers. `--check` lists what is still to grade, `--judge --model NAME --batch` ($) has a model judge them, and `--compare` compares every model with the sheet |
| `codegraph eval judge-check` | Prepares a blind grading sheet, or compares a filled one with the judge. `--repeat` ($) compares the judge with itself |
| `codegraph eval decider-gold`, `eval decider-sets` | Build and check the decision layer's labeled sets |

## Serve the app

The [runbook](serving.md) explains when to use these.

| Command | What it does |
|---|---|
| `codegraph serve api` | Runs the API |
| `codegraph serve bundle --collection NAME` | Writes everything the app needs for one release. `--snapshot` adds a copy of the index |
| `codegraph serve init` | Prepares a new machine for the Docker stack: secret files, index, checks. `--dry-run` shows the plan and any cost |
| `codegraph serve check` | Checks the served index against its bundle |
| `codegraph serve restore BUNDLE` | Restores a bundle's index into Qdrant |
| `codegraph serve pack BUNDLE --out FILE` | Packs a bundle into the archive the live site downloads |
| `codegraph serve key --id ID` | Makes an API key. `--kind client\|ui\|metrics` |
| `codegraph serve openapi` | Writes the API contract. `--check` fails if the committed one differs |
| `codegraph serve examples` | Writes the landing page's recorded answers from the release run |
| `codegraph serve nightly` $ | Moves the live site to FastAPI's newest release. Run by a GitHub Action; `--check` and `--dry-run` change nothing |

**People** (`codegraph users ...`): `list`, `approve`, `reject`, `revoke`, `restore`, `resend`, `invite`, `budget`, `ledger`, `delete`, `test-email`. The admin page offers the everyday ones.

## Develop

```bash
uv run pytest -m "not integration and not repo"   # unit tests: no keys, no network
uv run ruff check .
uv run ruff format .
cd ui && uv run pytest                            # the UI is a project of its own
```

Plain `uv run pytest` also runs the tests marked `integration`, which call paid services, and `repo`, which need the cloned FastAPI.
