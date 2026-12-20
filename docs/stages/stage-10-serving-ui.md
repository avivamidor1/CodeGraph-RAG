# Stage 10: Serving and UI

**Status:** Done (2026-12-21), pull request open. Planned and agreed with the user (2026-12-19): D1–D13 and the $1.30 budget. 10.1–10.12 and 10.14 done (progress notes below); **10.13 deferred** (the user's decision, 2026-12-21: to save budget and time). Spend $0.85 of $1.30.

## Goal
A FastAPI backend and a thin UI showing answers with clickable citations, a view of the part of the code graph used, the route that was taken, and a link to the Langfuse trace. Package them as Docker images built with uv, and provide one Compose file (Qdrant, the API and the UI) that connects to the existing Langfuse.

**Built to production level (the user's request, 2026-12-19).** Production level here means: the service is safe to leave running and to expose behind a reverse proxy. It authenticates callers, limits what they can spend, refuses overload instead of falling over, reports its health honestly, survives an index update without a restart, keeps no secret in an image or a log, is observable (logs, metrics, traces), and is tested in CI as a container. It serves exactly the agent the evaluation measured (the same code path, checked by a judged run through the HTTP API).

**Two layers, one contract (the user's constraint, 2026-12-19).** The API is a separate service; the UI is a thin client that talks to it only over HTTP and SSE, never importing agent, retrieval or graph code. The contract is a committed, versioned OpenAPI document, so the UI can be swapped later (for example for Next.js) without touching the backend.

**Follow-up questions (the user's request, 2026-12-19).** The API and UI support multi-turn conversations through a conversation layer in front of the unchanged agent; the single-question path stays exactly as evaluated.

## Done when
1. `docker compose up` on a machine with the serving bundle and the secrets starts a working demo: Qdrant, the API and the UI healthy, a question answered with citations, the graph used, the route and the trace link, and a follow-up question answered in the same conversation.
2. A judged dev run **through the HTTP API** (single questions) matches 8.12's D\* dev run within noise (`eval agent-compare`), so the service is the agent that was evaluated.
3. Follow-ups are measured: on the conversation set, answers to follow-ups are about as correct as the agent's answers to the same questions asked on their own, and topic switches pass through unchanged (thresholds fixed in 10.1).
4. An `index --update` of the served collection while the app runs shows "updating", then the app serves the new release **without a restart**, and its citations point to the new commit.
5. The failure drills pass (overload, timeout, Qdrant down, Langfuse down, bad key, budget spent), and CI builds both images, scans them, smoke-tests them as containers, and fails when the API's OpenAPI document differs from the committed contract.

## What Stage 9 leaves for this stage
- **Keeping the app's index current.** `uv run codegraph index --update --to REF --collection NAME` moves a collection, its chunks file and its code graph to a newer release of the repo in place. It is about 20 s and a few cents per FastAPI release, and the result is equal to a full rebuild (Stage 9). The app should serve a collection of its own: never `QDRANT_COLLECTION`, which stays pinned to the evaluation's commit (0124309). It should load the code graph of the commit that collection's fingerprint names (`data/graph/<repo>-<commit7>.graph.json`).
- **During an update** the collection carries an `update_in_progress` marker, and `HybridRetriever.from_collection` refuses it, so the app should show "updating" instead of failing. The update clears the marker as its last write; a crashed update is resumed by running the same command again.
- **Release checkouts** live in `data/repos/<repo>@<commit7>`. Anything that reads source lines for a citation should read them from the commit the collection was built from, not from the pinned clone.
- **Not automated yet:** scheduled or automated updates (a GitHub Action, or a cron job on each release) are planned for the move to production (the user's decision in Stage 9). The Compose setup should not assume them.

## What exists today (read before implementing)
- **The agent** (`codegraph.agent.graph`): `build_agent(settings, langfuse=...)` builds it from real components; `Agent.run(question, options)` is **synchronous** (`workflow.invoke`) and returns `AgentAnswer` (answer, status, citations as `path:start-end` with the chunk each falls in, grounded, unsupported sentences, route with reason and confidence, rewrites, queries, tool calls with their outlines, chunk ids, usage, cost, elapsed, steps, grades, `trace_id`, `trace_url`). One run is one Langfuse trace with an `agent.run` root span, and `eval agent` checks each trace against the trace contract (`check_trace`: exactly one `agent.run` span, the contract's fields on every node span). `codegraph ask` is its only caller outside the evaluation. **It has no notion of a conversation:** its state starts from one question.
- **The query writer** (`make_query_writer`, Haiku) already rewrites queries inside a run (8.7: effort low without thinking, about 1.3 s); the conversation layer's condenser is a separate step before a run, with its own prompt.
- **Concurrency is already exercised:** `eval agent --concurrency 4` (8.11) runs questions in threads on one agent. The embedding and rerank caches share one SQLite connection under a lock (`retrieval/cache.py`), and hybrid searches are serialized by `_SEARCH_LOCK` (`agent/retrieve.py`).
- **Everything loads from settings that name the evaluation's state:** `HybridRetriever.from_settings` reads `QDRANT_COLLECTION`; `GraphToolkit.from_settings` and `load_graph` read the graph and chunks of `TARGET_REPO_COMMIT`; `SourceLines` reads files from the pinned clone `data/repos/fastapi`. The app needs all three from the served collection's commit instead.
- **`trace_url`** is built from `LANGFUSE_BASE_URL`. Inside a container that is `http://host.docker.internal:3000`, which a user's browser cannot open, so links need their own public base URL.
- **`data/` is about 700 MB** (repos 243 MB, cache 177 MB, chunks 168 MB, graph 114 MB). The app needs only one commit's chunks file (about 34 MB), graph file and indexed source files, plus a writable cache.
- **The gate** (`eval gate`, Stage 8.13): the committed runs must be of this code: prompt versions, `AgentConfig`, `AgentOptions` and `recorded_settings` (decider, models' effort, retrieval configuration). Stage 10 must not change any of them. The collection name and commit are not recorded settings, so serving another collection does not touch the gate. The conversation layer sits outside the agent, so it does not touch the gate either; it gets a gate entry of its own (10.8).
- **Nothing serving-related is installed:** no `fastapi`, `uvicorn` or UI framework in `pyproject.toml`; `src/codegraph/api` and `src/codegraph/ui` are empty packages (10.9 moves the UI out of the package, see D13); no Dockerfile. `docker-compose.yml` runs Qdrant only (host ports 6335/6336, bound to 127.0.0.1).
- **A name clash to watch:** the project indexes FastAPI's source, and the app will now depend on the `fastapi` package. `graph runtime-check` imports the pinned clone in a subprocess with the clone first on `sys.path` (`runtime_oracle.py`), so it should keep importing the clone, not the installed package; 10.1 checks this with a test.
- **Library notes checked today (2026-12-19):** FastAPI has built-in Server-Sent Events (`fastapi.sse.EventSourceResponse` and `ServerSentEvent`, any HTTP method, sync or async generators) and lifespan dependencies (`Depends(..., scope="lifespan")`). uv's Docker guide recommends a multi-stage build: `uv sync --locked --no-install-project` with cache and bind mounts, then the source and a second `uv sync --locked`; `UV_COMPILE_BYTECODE=1`, `UV_LINK_MODE=copy`, `UV_NO_DEV=1`, `UV_PYTHON_DOWNLOADS=0`; the runtime stage `python:3.12-slim-trixie` without uv, owned by a non-root user (the interpreter path must match the builder's). The UI frameworks' maintenance and features are in the D12 comparison below. **Chainlit's GitHub repository is archived** (checked with the GitHub API: `archived: true`, last push 2026-09-18, last release 2.12.0 on 2026-08-25); the original company stepped back in May 2025. 10.1 confirms the rest.

## The UI framework (D12, compared 2026-12-19)
The first comparison (Streamlit, Chainlit, Next.js) ruled out Chainlit (its GitHub repository is archived: no releases or security fixes since 2.12.0 on 2026-08-25) and set Next.js aside (a second toolchain, two to three times the work). The user then asked for a check of the actively maintained Python-only options. Maintenance was read from GitHub and PyPI on 2026-12-19; features from each project's current documentation.

| | **NiceGUI** 4.2.0 | Streamlit 1.68.0 | Shiny for Python 1.11.0 | Gradio 6.34.0 | Reflex 0.12.1 |
|---|---|---|---|---|---|
| Maintenance | Active (Zauberzeug, MIT): 4.0 → 4.2 in Nov–Dec 2026, 27 open issues, 16k stars. | Active (Snowflake, Apache-2.0): monthly releases, 1,223 open issues, 47k stars. | Active (Posit, MIT): three releases in Dec 2026, 463 open issues, 1.8k stars. | Active (Hugging Face, Apache-2.0): releases weekly, 130 open issues, 44k stars; fast-moving majors (6.x). | Active, but **pre-1.0** with a breaking-change guide per minor release (0.11, 0.12); 361 open issues. |
| Programming model | Event-driven and async, on FastAPI and Socket.IO; each browser tab keeps its own live UI objects, so a streaming chat is a loop updating elements. No reruns. | The script **reruns on every interaction**; state lives in `st.session_state`. Streaming and a side panel work, with care. | Reactive graph (inputs, outputs, effects), async. Clear but its own way of thinking. | Components wired by event handlers; aimed at model demos. | Compiles Python to a React app; state on the server over websockets. |
| Streaming chat and agent steps | `ui.chat_message`, `ui.markdown` updated as SSE events arrive, `ui.timeline`/`ui.expansion` for the steps. Built from parts. | `st.chat_message`, `st.status`, `st.write_stream`. Good. | `ui.Chat` with `append_message_stream` and nested `message_stream_context` for progress. Very good. | `gr.Chatbot` with `ChatMessage` "thoughts": nested, collapsible, with a spinner and duration. The best built-in agent-step view. | Built from parts. |
| Citations and a code panel | Citation chips open a **right drawer** (`ui.right_drawer`) or `ui.dialog` with the cited lines (`ui.code`, or server-highlighted HTML), next to the chat, without losing its state. | Buttons open `st.dialog`; inline links are not possible. | **Inline citation pills** (`<shiny-aside>`): a popover with markdown or code, and the cited answer text highlighted. The best citation UX, but the asides travel inside rendered markdown, which must then be built from model output safely. | No inline citations; a side `gr.Code` updated from `Chatbot.select`. Awkward. | Anything React can do, with more code. |
| Interactive code graph | **`ui.echart` with a `graph` series** (force layout, drag, zoom, categories), bundled; `on_point_click` opens a node's source. No extra dependency. | `st.graphviz_chart`: a static picture. Interactive needs a third-party component. | Through `shinywidgets` and an ipywidgets library (ipycytoscape or Plotly): the Jupyter widget stack in the image. | `gr.Plot` with Plotly; clicking a node to act on it is limited. | React libraries through wrapping. |
| Safety of rendered model output | `ui.markdown`, `ui.html` and `ui.chat_message` sanitize by default (DOMPurify), with a server-side sanitizer as an option; the docs list what needs care. | Markdown is escaped unless `unsafe_allow_html`. | Markdown rendered to HTML on the client; asides need raw tags, so sanitizing is ours. | Sanitized by default. | React escapes by default. |
| Tests in CI | **The `user` fixture**: simulated clicks and typing, no browser, fast. | `AppTest`, no browser. | Server tests (`local_server`) without a browser; UI tests use Playwright. | Python-side tests of handlers; UI tests with a browser. | Playwright. |
| Toolchain and image | Python only, one uv project. | Python only. | Python only (plus the widget stack for a graph). | Python only. | Needs **bun/Node** to build the front end: a second toolchain in the image. |

**Decision (proposed): NiceGUI.**
- **It fits what this UI does:** a streaming chat with live progress, a source panel beside the chat, and a code graph that ought to be clickable. Its event-driven model holds a multi-turn conversation and an SSE stream without Streamlit's reruns. Its bundled ECharts graph is the only interactive, clickable graph here that needs no extra dependency. Clicking a node opens that node's source.
- **It stays low-maintenance:** Python and uv only, MIT, active releases, few open issues. Its `user` fixture tests the UI in CI without a browser.
- **What it costs:** less built-in chat furniture than Gradio or Shiny (the progress view and the citation chips are ours to build), and a smaller community than Streamlit.
- **Runners-up.** Shiny's inline citation asides are the sharpest citation UX, but a graph would bring in the ipywidgets stack, its UI tests need a browser, and the asides would carry model output as raw HTML. Streamlit stays the fallback: it is the simplest, but its graph is static and its rerun model fights a streaming chat.
- **Ruled out.** Gradio fits a model demo better than a citation-heavy code assistant. Reflex is pre-1.0 and needs bun/Node.

Next.js stays the upgrade path. Like any UI here, it would be a client of the committed contract (D13), with no backend change.

## Follow-up questions (D7, revised 2026-12-19)
**Approach: a conversation layer in front of the unchanged agent.** A follow-up is turned into a standalone question, and the agent answers that question exactly as it answers any other. Nothing inside the agent changes, so its evaluation, its trace contract and the gate stay valid, and `POST /v1/ask` stays the stateless, evaluated single-question path.

- **The condenser** (`codegraph.conversation`): one Haiku 5.5 call (effort low, thinking off, structured output, as 8.7's rewrite) given the last few turns and the follow-up. It returns `{standalone: bool, question: str, entities: [...]}`. The history it sees for each turn: the question, the standalone question, the answer cut to a few hundred characters, and the qualified names the answer cited. Those names are what make "what calls it?" resolvable. When `standalone` is true (a first turn, a question that needs no history, a topic switch), the user's question goes to the agent **byte for byte unchanged**. Prompt versioned (`CONVERSATION_PROMPT_VERSION`), model and effort in settings (`CONDENSE_LLM_*`). It costs about $0.0002 and 1 s per follow-up.
- **State on the server.** A conversation store (SQLite on the cache volume) holds each conversation's owner (the API key's id), its turns (question, standalone question, answer, status, cited names, trace id), and timestamps. Limits: a time to live (`APP_CONVERSATION_TTL_H`, default 24), at most `APP_CONVERSATION_MAX_TURNS` turns (default 20), and a history window for the condenser (default the last 3 turns). Another key's conversation answers 404. Keeping state on the server keeps clients thin, which matters for swapping the UI; the runbook notes that more than one replica would need a shared store.
- **Endpoints:** `POST /v1/conversations` creates one; `POST /v1/conversations/{id}/turns` and `.../turns/stream` ask in it; `GET /v1/conversations/{id}` returns its turns; `DELETE` removes it. Every turn's answer carries `interpreted_as` (the standalone question). The UI shows it under the answer ("Answered as: ...") with a button that asks the user's own wording again as a standalone question, so a wrong rewrite is visible and fixable.
- **Tracing:** Langfuse `session_id` is the conversation id, so a conversation reads as one session. The condenser is traced as its own generation (`conversation.condense`). 10.1 decides between a short trace of its own in the same session and a parent span over `agent.run`; whichever it picks, `check_trace` must still pass on the agent's trace.
- **Limits and safety:** a turn counts as one ask for the rate limit and the budget. Earlier answers are model output fed back into a prompt, so they are delimited and treated as data. The risk stays inside the caller's own conversation, since nothing else is in it.
- **Measured, not assumed (10.8).** A conversation set of about 30 dialogues on the **dev** split (test stays untouched), following `evals/README.md`:
  - about 20 dialogues of two or three turns whose follow-ups, made standalone, are existing dev questions, so their gold chunks and reviewed key points are reused;
  - about 5 topic switches, which must pass through unchanged;
  - about 5 follow-ups that are already standalone.

  Candidates are proposed by a model and checked by hand, as in Stage 2. Metrics:
  1. Condensation: the standalone question keeps the gold entities, and switches pass through unchanged.
  2. End to end: correctness of the agent on the condensed question against the agent on the gold standalone question, paired, with the judge and its frozen key points.

  The thresholds are fixed in 10.1 against 8.9's repeat noise (7.2 points a question). The run is added to `gate.yaml`, so a condenser change needs a fresh run. About $0.20.
- **Not in Stage 10 (later, if the measurement says it is needed):** a conversation-aware agent that keeps the previous turn's context chunks instead of searching again, or reads the history in its own nodes. That changes the agent, so it needs a full evaluation and a new gate run.

## Decisions (agreed with the user, 2026-12-19)
| # | Question | Decision | Why |
|---|---|---|---|
| D1 | What does the app serve? | Its own collection, `codegraph_serve` (`SERVE_COLLECTION`), first rebuilt at 0124309 from the cache ($0) for the parity check, then moved to **0.168.1** with `index --update` (the latest release Stage 9 measured). Serving `QDRANT_COLLECTION` is refused at startup. | Stage 9's rule; parity needs the evaluated commit, the demo wants a current release. |
| D2 | How does the app get its files? | A **serving bundle**: `codegraph serve bundle --collection NAME` writes `data/serve/<repo>-<commit7>/` with a manifest (repo, release, commit, chunker and builder versions, hashes), the chunks file, the graph file and the indexed source files at that commit. Mounted **read-only**; checked against the manifest's hashes at load. Optionally (`--snapshot`) a Qdrant snapshot of the collection, restored by `serve restore`, so a fresh machine gets the index without paying to embed. | The image stays code only (data is versioned apart from code); the container needs no git, no clone, no Voyage call to start. |
| D3 | Who may call the API? | **API keys**, sent as `Authorization: Bearer`, stored as SHA-256 hashes (`APP_API_KEY_HASHES`), compared in constant time. Required unless `APP_AUTH=off`, which is refused when the API binds to anything other than loopback. The UI holds its own key server-side; the browser never sees it. | Every question costs money (about $0.003 each with Haiku); an open endpoint is a bill. |
| D4 | How are spend and load limited? | Per key: a token-bucket rate limit (`APP_RATE_LIMIT`, default 10 a minute). Globally: a daily spend cap (`APP_DAILY_BUDGET_USD`, default $1.00) summed from each answer's `cost_usd` (and each condenser call's) and stored in SQLite on the cache volume so restarts do not reset it; at most `APP_MAX_CONCURRENT_RUNS` agent runs at once (default 4, as 8.11 ran) with a short wait queue; past them, 503 with `Retry-After`. | In-process limits are honest for one replica; the runbook says what multiple replicas would need (a shared store). |
| D5 | Secrets in containers | **Compose secrets** (files in `./secrets/`, gitignored, mounted at `/run/secrets`) read by pydantic-settings' `secrets_dir`; `.env` keeps working for local development. No secret in an image layer, a log line or an API response. | Environment variables leak into `docker inspect`, crash dumps and child processes. |
| D6 | Metrics | A Prometheus `/metrics` endpoint (`prometheus-client`): requests by route and code, latency histograms, runs in flight, runs by status and route, follow-ups condensed or passed through, spend today, budget left, index commit and state. Not scraped by anything in this stage; the endpoint is protected like the API. | Langfuse covers model calls; operations need request-level numbers. |
| D7 | Follow-up questions | **Multi-turn** (revised from single-question in review) through a conversation layer in front of the unchanged agent (section above). `POST /v1/ask` stays single-question and stateless, exactly as evaluated. | Follow-ups make the demo usable as a chat, without touching the evaluated agent or the gate. |
| D8 | Answer model in the app | D\*: **Haiku 5.5** (the defaults). Sonnet 5.5 only by deployment settings (`ANSWER_LLM_MODEL`), not per request. | Keeps cost predictable and the served agent equal to the gated one. |
| D9 | Graph view in the UI | An interactive ECharts graph (NiceGUI's `ui.echart`, `graph` series, force layout): the nodes the answer's tool calls and citations touched, their edges among themselves and one hop out, capped at 40 nodes, colored by kind; clicking a node opens its source in the side panel. The API returns the subgraph as data (nodes and edges), not a picture, so another UI can draw it its own way. | Interactive with no extra dependency (D12). |
| D10 | Images and registry | Two images from one multi-stage Dockerfile, targets `api` and `ui`. The API image is built from the root project (dependency extra `api`); the UI image from the UI's own project (D13), so it carries no agent dependencies and the API image no UI framework. Built and scanned in CI; **not pushed** to a registry. | A registry and a deploy target belong to the move to production, like Stage 9's scheduled updates. |
| D11 | Stage 10 spend | **$1.30** in all (raised from $1.00 for the conversation set), every run priced before it starts and recorded in the ledger below. Expected: parity run and judging about $0.15, the conversation set's candidates and runs about $0.25, load and drills about $0.25, manual checks about $0.10. | Haiku throughout; no Sonnet run is needed. |
| D12 | UI framework | **NiceGUI** (comparison above), revised twice in review: Streamlit, then the Python-only alternatives compared. Chainlit ruled out (archived upstream). Streamlit is the fallback; Next.js the upgrade path, with no backend change. | Event-driven streaming chat, side source panel and a clickable graph, Python and uv only, tested without a browser. |
| D13 | How the UI is kept apart | **A separate uv project in `ui/`** (its own `pyproject.toml` and `uv.lock`; dependencies: `nicegui`, `httpx`, `pydantic`), so it **cannot** import `codegraph`: the package is not installed in its environment. Its API client and models are written against the committed contract `contracts/openapi-v1.json`. CI checks that the API's live OpenAPI document equals the committed one (a contract change is a deliberate, reviewed commit, and a breaking change needs `/v2`), and that every fake response the UI's tests use validates against it. The SSE events are part of the contract (names and JSON schemas). | The user's constraint: a thin client over HTTP and SSE only, so swapping the UI touches nothing else. Separate locks also keep the UI framework's dependency pins from constraining the API's. |

## The design (10.1, fixed 2026-12-19)

### What the checks found
Checked on 2026-12-19 against Context7 and the installed source (langgraph 1.3.1, langfuse 5.3.0, pydantic-settings 2.16.4, anyio 4.16.0), plus the current docs of FastAPI, uvicorn, NiceGUI 4.2 and prometheus-client.

1. **A Langfuse outage fails every answer today.** `Agent.run` calls `langfuse.get_trace_url`, which calls Langfuse's projects API until that succeeds once (`_get_project_id` caches only a success). With Langfuse unreachable it raises (measured: `ConnectError` at once for a refused port; a host that does not answer would hold each run for the client's timeout). The exception fails the run inside its root span. **Fix in 10.3:** resolve the project id once (at startup, best effort, short timeout; `LANGFUSE_PROJECT_ID` skips the call), never fail a run over a link, and build links from `LANGFUSE_PUBLIC_URL` (`{public_url}/project/{project_id}/traces/{trace_id}`, the SDK's own format). `codegraph ask` and `eval agent` get the same fix. Trace export itself already runs in the background and does not block.
2. **Streaming needs no change inside the agent.** `Pregel.stream(input, config, context=..., stream_mode="updates", version="v2")` yields each node's state update as the node finishes. Every node already appends a `StepRecord` (node, round, elapsed, calls, cost) and its own records (grades, drafts, tool calls, groundings) to the state, so `NodeEvent`s are built from the updates alone: no `get_stream_writer` call in any node, no change to the nodes or their spans.
3. **The SSE path must not iterate the agent in FastAPI's threadpool.** FastAPI runs a sync generator by sending each `next()` to the threadpool, so consecutive steps can run on different threads. The agent's spans are OpenTelemetry context managers that attach and detach a context on one thread, so splitting them across threads would detach on the wrong one and mix up parentage. Hence the thread model below: each run lives in one thread from start to end.
4. **uvicorn's `--limit-concurrency`** answers 503 at once, queues nothing, and counts idle keep-alive and open SSE connections. It stays a coarse backstop (64); the run slots and their queue are ours. `--timeout-graceful-shutdown` cancels tasks still running when it expires, so ours must be shorter than it.
5. **pydantic-settings `secrets_dir`:** one file per field (file name = field name), values stripped; **environment variables and `.env` take priority over secret files**, and a missing directory only warns. So in Compose a secret is given as a file only, never also as an environment variable. The secrets directory is set with `SECRETS_DIR` (unset locally, so no warning).
6. **Langfuse v5:** `create_score(name=, value=, trace_id=, data_type=, comment=)` for user feedback (queued; failures logged, not raised); `propagate_attributes(user_id=, session_id=, tags=, metadata=)` for trace attributes. Metadata values are limited to 200 characters, so the API puts ids there, not text. `_trace_attributes` already uses it for the trace's name and tags; `Agent.stream` gains an optional `trace_attributes` argument for the API's additions.
7. **NiceGUI 4.2:** `ui.markdown` and `ui.chat_message` sanitize with DOMPurify by default, which matters because answers are model output. `ui.link` and `ui.navigate.to` need our own URL checks (the docs say so), which matters because GitHub permalinks are built from served paths. `app.storage.tab` (server memory per browser tab) holds the conversation id. Run with `ui.run(reload=False, show=False, storage_secret=...)`. Its `user` fixture tests pages without a browser.
8. **The runtime check stays on the clone.** `graph runtime-check` runs the oracle with `uv run --isolated --no-project --with <the repo's own dependencies>`, with the clone first on `sys.path`, so the `fastapi` package the API installs cannot leak in. Two tests pin this down (`tests/test_graph_validate.py`): the command's isolation flags, and a clone package shadowing an installed package of the same name.

### Thread and state model (for 10.4 and 10.5)
- **One uvicorn worker** (one process, one event loop). Horizontal scaling is out of scope (the runbook says what it would need).
- **`ServingState`** is an immutable snapshot: the agent, the graph toolkit, the bundle (manifest, chunks, source files) and the index fingerprint. The app holds one reference to it; a request takes it when it starts and keeps it to the end, so a swap never changes a request mid-flight.
- **Runs.** `asyncio.Semaphore(APP_MAX_CONCURRENT_RUNS=4)`, with at most `APP_MAX_QUEUED_RUNS=8` waiting for up to `APP_QUEUE_TIMEOUT_S=15`; past either limit, 503 with `Retry-After`. Each admitted run gets **one thread** from a dedicated pool of the same size. That thread iterates `agent.stream()` from start to end inside the request's copied `contextvars` (request id), and hands each event to the event loop with `loop.call_soon_threadsafe` onto an `asyncio.Queue`. The async side reads the queue under the deadline (`APP_RUN_TIMEOUT_S=120`). On the deadline, or when the client disconnects, the async side stops reading, but the thread runs to its end: its trace is complete and its spend is recorded. **The slot is released when the thread ends, not when the response does**, so timed-out runs cannot pile up beyond the slots.
- **Index watcher.** An asyncio task reads the collection's metadata every `APP_INDEX_POLL_S=30` (in a thread) and keeps a state: `ready`, `updating` (the `update_in_progress` marker), or `unavailable` (Qdrant unreachable, collection missing, or no bundle for its commit). When the fingerprint names a new commit, it builds the new `ServingState` in a thread and swaps the reference. The old state is released once its last request ends.
- **Stores.** Three SQLite tables on the cache volume, one connection under a lock, WAL mode:
  - `spend` (per UTC day);
  - `conversations` and `turns`;
  - `issued_traces` (trace id → key id and conversation, 24 h), so feedback is accepted only on traces issued to the same key.
- **Shutdown.** The lifespan's exit stops the watcher and refuses new runs (503). It waits for running threads up to `APP_SHUTDOWN_GRACE_S=30`, then flushes Langfuse. uvicorn's `--timeout-graceful-shutdown` is 45 and Compose's `stop_grace_period` 60, so each limit sits inside the next.

### Follow-ups: the open points fixed
- **Tracing shape: option A.** The condenser runs in **its own short trace** (`conversation.condense`, one generation), in the conversation's session, with the agent's trace id in its metadata. The agent's trace stays exactly the evaluated shape (one `agent.run` root), so `check_trace` is unchanged. Langfuse's session view shows both traces of a turn in order. A turn whose question passed through makes a condense trace only if the condenser was called (a first turn calls nothing).
- **The "ask on its own" button** sends `standalone: true`, which skips the condenser for that turn.
- **Thresholds for 10.8** (dev; noise from 8.9: 7.2 points a question on a repeat, net −0.6 on the mean):
  - **pass-through:** at least 10 of the 11 topic switches and standalone follow-ups go to the agent byte for byte unchanged;
  - **entities:** the rewrite keeps one of its `entities_any` in at least 20 of the 22 follow-ups;
  - **end to end:** the mean correctness of the agent on the 22 rewritten follow-ups is at most **5 points** below its mean on the same targets asked on their own (paired, with the bootstrap interval reported).

  Counts set in 10.8, when the user's review left 22 follow-ups, 5 switches and 6 standalone turns; the 90% bar is unchanged.

### Settings added in Stage 10
`SERVE_COLLECTION`, `SERVE_BUNDLE_DIR`, `SECRETS_DIR`, `LANGFUSE_PUBLIC_URL`, `LANGFUSE_PROJECT_ID`; `APP_API_KEYS` (a JSON list of `{id, sha256, kind}` with kind `client`, `ui` or `metrics`: **this refines D3's `APP_API_KEY_HASHES`**, so a key has an id to log and to rate-limit by, and only a `ui` key may send `X-End-User`), `APP_AUTH`, `APP_RATE_LIMIT`, `APP_DAILY_BUDGET_USD`, `APP_MAX_CONCURRENT_RUNS`, `APP_MAX_QUEUED_RUNS`, `APP_QUEUE_TIMEOUT_S`, `APP_RUN_TIMEOUT_S`, `APP_INDEX_POLL_S`, `APP_SHUTDOWN_GRACE_S`, `APP_LOG_QUESTIONS`, `APP_CORS_ORIGINS`; `APP_CONVERSATION_TTL_H`, `APP_CONVERSATION_MAX_TURNS`, `APP_CONVERSATION_WINDOW`; `CONDENSE_LLM_MODEL`, `CONDENSE_LLM_EFFORT`, `CONDENSE_LLM_THINKING`. None of them is in `recorded_settings`, so none touches the gate. The condenser's settings and `CONVERSATION_PROMPT_VERSION` are recorded in 10.8's run file and checked by its gate entry.

### API contract v1
All endpoints are under `/v1` except health and metrics. JSON bodies are UTF-8, and errors are `application/problem+json`. The OpenAPI document generated from the app is committed as `contracts/openapi-v1.json` (10.4). This section is its specification; the document is the authority once it exists.

**Headers.**
- `Authorization: Bearer <key>` on every `/v1` route and `/metrics`.
- `X-Request-ID`: accepted when it is 1–64 characters of `[A-Za-z0-9._-]`, otherwise created; always returned.
- `X-End-User`: an opaque id of at most 64 characters, honored only for `ui` keys, used for rate limits.
- `Retry-After` on 429 and 503.

**Endpoints.**

| Method and path | Request | Response | Errors |
|---|---|---|---|
| `POST /v1/ask` | `AskRequest` | 200 `Answer` | 401, 413, 422, 429, 503, 504 |
| `POST /v1/ask/stream` | `AskRequest` | 200 `text/event-stream` (events below) | before the stream: as `/ask`; during it: an `error` event |
| `POST /v1/conversations` | (none) | 201 `Conversation` (no turns) | 401, 429 |
| `GET /v1/conversations/{id}` | | 200 `Conversation` | 401, 404 (absent, expired or another key's) |
| `DELETE /v1/conversations/{id}` | | 204 | 401, 404 |
| `POST /v1/conversations/{id}/turns` | `TurnRequest` | 200 `Answer` (with `interpreted_as`) | as `/ask`, plus 404, and 409 when the conversation is full |
| `POST /v1/conversations/{id}/turns/stream` | `TurnRequest` | 200 `text/event-stream` (a `condensed` event first) | as above |
| `GET /v1/source` | `path`, `start`, `end`, `context` (0–50, default 5) | 200 `SourceSlice` (at most 400 lines) | 401, 404 (path not in the bundle), 422 |
| `GET /v1/chunks/{chunk_id}` | | 200 `Chunk` | 401, 404 |
| `GET /v1/graph/neighbors/{name}` | `edge_types`, `direction` (`in`, `out`, `both`), `min_confidence` (default `medium`), `limit` (1–40, default 20) | 200 `Subgraph` | 401, 404 (no such node) |
| `GET /v1/index` | | 200 `IndexInfo` | 401 |
| `POST /v1/feedback` | `Feedback` | 202 | 401, 404 (a trace not issued to this key), 422 |
| `GET /healthz` | (no auth) | 200 `{"status": "ok"}` | |
| `GET /readyz` | (no auth) | 200 or 503 `Readiness` | |
| `GET /metrics` | (`metrics` key) | 200 Prometheus text | 401, 403 |

**Models** (`?` marks a field that may be null).
- `AskRequest`: `question` (str, 3–2,000 characters after trimming), `debug` (bool, default false). `TurnRequest` adds `standalone` (bool, default false).
- `Answer`:
  - `id`: the trace id when traced, else the request id;
  - `question`; `interpreted_as?` (only in a conversation, the question the agent answered);
  - `answer`: markdown with `path:start-end` citations;
  - `status`: `answered`, `partial` or `refused`;
  - `grounded?`; `unsupported` (the sentences);
  - `route`: `{route: lookup | structural | both, reason, confidence?, rewrites, queries}`;
  - `citations: [Citation]`; `tool_calls: [{tool, arguments, error?}]`; `graph: Subgraph`;
  - `index: {repo, release?, commit}`; `trace: {id?, url?}`;
  - `usage: {elapsed_ms, cost_usd?}`;
  - `debug?`: `{nodes, steps, grades, chunk_ids, context_tokens}`, only when asked for.
- `Citation`: `text`, `file_path`, `start_line`, `end_line`, `chunk_id?`, `qualified_name?`, `in_context` (whether a context chunk holds it), `source_url` (the `/v1/source` query for it), `permalink` (`https://github.com/<owner>/<repo>/blob/<commit>/<path>#L<a>-L<b>`).
- `Subgraph`:
  - `nodes`: `{id (qualified name), kind (module, class, function, method, external), file_path?, start_line?, end_line?, role (center, cited, tool or neighbor)}`; `center` is the node asked for in `/v1/graph/neighbors` (added in 10.4);
  - `edges`: `{source, target, type (CONTAINS, IMPORTS, CALLS, INHERITS, REFERENCES), confidence (low, medium, high)}`;
  - `truncated` (bool; at most 40 nodes).
- `SourceSlice`: `file_path`, `commit`, `start_line`, `end_line`, `highlight: [a, b]`, `lines: [{number, text}]`, `permalink`.
- `Chunk`: `chunk_id`, `qualified_name`, `kind`, `source_kind`, `file_path`, `start_line`, `end_line`, `signature?`, `docstring?`, `source`.
- `IndexInfo`: `repo`, `release?`, `commit`, `chunks`, `built_at?`, `state` (`ready`, `updating` or `unavailable`), `detail?`.
- `Conversation`: `id`, `created_at`, `expires_at`, `turns: [{question, interpreted_as?, answer: Answer, created_at}]`.
- `Feedback`: `trace_id` (32 hexadecimal characters), `value` (1 or −1), `comment?` (at most 1,000 characters). It becomes the Langfuse score `user_feedback` (NUMERIC) on that trace.
- `Readiness`: `status` (`ready`, `updating` or `unavailable`), `checks: {qdrant, collection, bundle, graph}` (each `ok` or a short reason with no secrets or paths), `commit?`.
- `Problem`: `type` (a URI under `https://codegraph.local/problems/`), `title`, `status`, `detail`, `request_id`, `retry_after?`. Types:
  - `invalid-request`; `unauthorized`; `forbidden`; `not-found`;
  - `conversation-full`; `body-too-large`;
  - `rate-limited`; `budget-exhausted` (`Retry-After` until 00:00 UTC);
  - `overloaded`; `index-updating`; `index-unavailable`;
  - `run-timeout`; `internal` (a run that failed: the detail names the trace, never a stack trace).

**SSE events** (`text/event-stream`; every event has an `id`, the event number):
- `condensed` `{interpreted_as, standalone}` (turns only, first);
- `progress` `NodeEvent` = `{node, round, elapsed_ms, summary}`. `node` is one of `route`, `hybrid_search`, `graph_search`, `merge`, `grade_context`, `rewrite_query`, `generate`, `grounding_check`. `summary` holds the route, its reason and confidence; the query; the tool calls `{tool, arguments}`; the pool size; the grade (`p_sufficient`, `sufficient`, relevant/partial counts); the draft's status; the grounding verdict. Only the fields that node sets are present;
- `answer` `Answer`, then the stream ends;
- `error` `Problem`, then the stream ends;
- a comment line (`: ping`) every 15 s while a node runs, sent by FastAPI itself (found in 10.4).

## Sub-tasks
| # | Sub-task | Details | Effort |
|---|---|---|---|
| 10.1 ✅ | **API checks and the design fixed** | Check current docs (Context7, then the installed source): FastAPI SSE and lifespan dependencies, uvicorn's graceful shutdown and limits, NiceGUI 4.x (`ui.chat_message`, `ui.markdown` sanitizing, `ui.right_drawer`, `ui.code`, `ui.echart` graph series and click events, the `user` test fixture, running behind a reverse proxy, storage per browser tab), Langfuse SDK v5 (scores for feedback, trace `user_id`/`session_id`/tags, building a trace URL from another base), LangGraph `stream(stream_mode="updates")` with a `Runtime` context, pydantic-settings `secrets_dir`, Compose secrets, healthchecks and `extra_hosts: host-gateway`, `prometheus-client`. Confirm that `graph runtime-check` still imports the pinned clone once `fastapi` is installed (a test). Write the **API contract v1** (each endpoint, the request and response models, error codes, the SSE event names and payloads, conversations included), the thread and state model for 10.5, the condenser's tracing shape, and the conversation set's thresholds. Record D1–D13 as agreed. | high |
| 10.2 ✅ | **The served target and the serving bundle** | An `IndexTarget` (collection, repo, commit, chunks, graph, source root) resolved from a collection's fingerprint, and the loaders taking it explicitly: `HybridRetriever`, `GraphToolkit`/`load_graph`, `SourceLines`. The evaluation's path keeps building the target from `QDRANT_COLLECTION` and `TARGET_REPO_COMMIT`, so its behavior is unchanged (all tests and `eval gate` pass untouched). `codegraph serve bundle --collection NAME [--snapshot]` writes the bundle of D2 (source files from the commit's worktree, filtered by `INDEX_INCLUDE`/`INDEX_EXCLUDE`); `codegraph serve restore BUNDLE --collection NAME` restores a snapshot and checks the fingerprint; loading a bundle verifies the manifest's hashes and that the collection's fingerprint names the bundle's commit and chunks hash. Refuse `SERVE_COLLECTION == QDRANT_COLLECTION`. Tests with the fixture repo and local Qdrant. | high |
| 10.3 ✅ | **A streaming entry point to the agent** | `Agent.stream(question, options)` yields one `NodeEvent` per node visit (node, round, elapsed, and a short public summary: the route and its confidence, the queries, each tool call, the grade's p and verdict, the draft's status, the grounding verdict), then the final `AgentAnswer`. `Agent.run` becomes "the last item of `stream`", so the evaluation, the CLI and the API share one code path, one root span and one trace. No change to prompts, `AgentConfig`, `AgentOptions` or recorded settings: the gate passes on the committed runs. Tests: `run` and `stream` give equal answers with fake components; the trace contract check passes on a streamed run. Also 10.1's first finding: a Langfuse outage must not fail a run (the project id resolved once, best effort; links from `LANGFUSE_PUBLIC_URL`), with a test that runs the agent against an unreachable Langfuse. | medium |
| 10.4 ✅ | **The API service** (`codegraph.api`) | App factory with a lifespan that loads one `ServingState` (agent, toolkit, bundle, index info). Endpoints, all under `/v1`: `POST /ask` (JSON answer), `POST /ask/stream` (SSE: `progress` per node, then `answer`, or `error`; heartbeats while a node runs); `GET /source` (lines of one served file with context, the path checked against the bundle's file list, no traversal); `GET /chunks/{chunk_id}`; `GET /graph/neighbors/{name}` (to explore from the UI); `GET /index` (repo, release, commit, chunks, state: ready, updating, unavailable); `POST /feedback` (a score on the answer's trace). Plus `GET /healthz` (process alive) and `GET /readyz` (Qdrant reachable, collection ready and matching the bundle, graph loaded). **A public response schema of its own**, versioned, not `AgentAnswer` dumped: citations carry an in-app source reference and a GitHub permalink at the served commit (`blob/<commit>/<path>#L<a>-L<b>`); the answer carries the subgraph used as data (D9) and the trace link built from `LANGFUSE_PUBLIC_URL`; steps, grades and costs only with `debug=true`. Errors as `application/problem+json` with a request id, never a stack trace. The OpenAPI document is generated from the app and committed as `contracts/openapi-v1.json`, with a test that the two are equal (D13). Tests with `TestClient` and fake components. | high |
| 10.5 ✅ | **Production hardening** | Auth (D3), rate limits and the daily budget (D4), each with clear 401/403/429 problems. The UI holds one key for all its visitors, so it would be an open relay for that key: it sends an end-user id (a hash of the browser session) that the API uses for rate limits on the UI key's calls only, and the runbook requires authentication at the reverse proxy before the UI is exposed beyond localhost. Bounded run slots with a wait queue and `Retry-After`; a per-run deadline (`APP_RUN_TIMEOUT_S`, default 120 s: the response ends with a 504 problem or an `error` event; the worker thread finishes and its trace is still sent); a client that disconnects stops the stream (the run still finishes, so its trace and spend stay correct). Input limits: question 3–2,000 characters after trimming, control characters stripped, request body size capped. **Index state:** a background task reads the collection's metadata every `APP_INDEX_POLL_S` (default 30 s): with `update_in_progress`, `/readyz` and `/ask` answer 503 "index updating"; when the fingerprint names a new commit, the matching bundle is loaded in the background and swapped in atomically (runs in flight finish on the old state); with no bundle for the new commit, 503 naming the missing bundle. Graceful shutdown: stop accepting, wait for runs in flight up to a limit, flush Langfuse. CORS closed by default; security headers on every response. Tests for each path, with fakes and local Qdrant. | high |
| 10.6 ✅ | **Observability** | Structured JSON logs (one line per request: request id, key id, route, status, latency, cost, trace id, conversation id; questions logged only with `APP_LOG_QUESTIONS=true`; secrets never). `X-Request-ID` accepted or created, returned, and put on the trace. Langfuse: the app runs with `LANGFUSE_ENVIRONMENT=production`, so its traces stay apart from the evaluation's; tags `source:api`, `release:<tag>`; `user_id` is the key's id (not the key). Prometheus `/metrics` (D6). Langfuse down must not stop answers (traces dropped, counted in a metric, logged once). Tests: log fields, metrics after requests, an answer served with Langfuse unreachable. | medium |
| 10.7 ✅ | **The conversation layer** (`codegraph.conversation`) | The condenser and the conversation store, and the conversation endpoints (section "Follow-up questions"): `POST /v1/conversations`, `POST .../turns` and `.../turns/stream` (a `condensed` event before the agent's progress), `GET` and `DELETE`, each in the contract. Pass-through is byte for byte when `standalone` is true. Ownership, time to live, turn and size limits; turns count toward the rate limit and budget; `session_id` on the traces; the condenser traced as `conversation.condense` with its cost. Settings `CONDENSE_LLM_*`, `CONVERSATION_PROMPT_VERSION`, `APP_CONVERSATION_*`. Tests with a fake condenser and recorded Haiku responses (`CODEGRAPH_RECORD_LLM=1` to record again), as the decider's tests do. | high |
| 10.8 ✅ | **Measuring follow-ups** | The conversation set (about 30 dev dialogues: follow-ups that map to existing dev questions, topic switches, already-standalone follow-ups), proposed by a model and **checked by hand by the user** following `evals/README.md`, then frozen. `codegraph eval conversation --split dev`: condensation (gold entities kept, switches passed through unchanged) and end to end (the agent on the condensed question against the agent on the gold standalone question, paired, judged with judge-v1's frozen key points). Thresholds as fixed in 10.1. The run is added to `gate.yaml` with the condenser's prompt version and settings, so changing the condenser needs a fresh run. About $0.20, priced first. | high |
| 10.9 ✅ | **The NiceGUI UI** (`ui/`, its own uv project, D13) | Talks to the API over HTTP and SSE only; a small typed client written against `contracts/openapi-v1.json`. Chat layout with example questions; each question in the current conversation (a "new conversation" button starts another); progress streamed into a step list under the message (condensed question, route, searches, grading, rewrite, answer, grounding check); the answer with a status badge (answered, partial, refused), the grounding verdict, unsupported sentences marked and "Answered as: ..." for follow-ups, with the button that asks it again on its own; **citations as clickable chips** that open a source panel (a right drawer beside the chat: the cited lines highlighted, from `/v1/source`) with the GitHub permalink at the served commit; tabs for **the graph used** (D9, with the tool calls listed), **the route** (route, reason, confidence, rewrites, queries) and the **Langfuse trace link**; time and cost; thumbs up or down (sent to `/v1/feedback`); a banner with the served release and commit, and the "updating" and error states. The API key comes from the UI's own secret. Tests with NiceGUI's `user` fixture against a fake API whose responses validate against the contract; a test that nothing in `ui/` imports `codegraph`. | medium |
| 10.10 ✅ | **The Docker images** | One multi-stage `Dockerfile`, uv's recommended pattern: the uv builder image pinned by version and digest, `uv sync --locked --no-dev --no-install-project` with cache and bind mounts (the root project with `--extra api` for the API target; `ui/`'s own lock for the UI target), then the source and a second sync; the runtime stage `python:3.12-slim-trixie` with only `/app` (venv included), no uv, no compilers. Targets `api` (uvicorn, one worker, `--timeout-graceful-shutdown`) and `ui` (the NiceGUI app, production mode, no reload). Non-root user, works with a read-only root filesystem (writable `/tmp` and the cache volume only), `HEALTHCHECK` (Python, no curl), OCI labels (revision, version, source). A `.dockerignore` that keeps out `data/`, `.env`, `secrets/`, `.git`, tests and evaluation results. API dependencies added with `uv add --optional api ...`. Check: no secret in `docker history`, image sizes recorded. | medium |
| 10.11 ✅ | **Compose: the demo stack** | Extend `docker-compose.yml`: `qdrant` (as today), `api`, `ui`. `depends_on` gated on health; Compose secrets (D5); Langfuse on the host through `host.docker.internal` with `extra_hosts: host-gateway`, and `LANGFUSE_PUBLIC_URL=http://localhost:3000` for links; ports bound to 127.0.0.1; the bundle mounted read-only, a named volume for caches, the budget store and conversations; `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, memory and CPU limits, log rotation, `restart: unless-stopped`. `docker compose up -d qdrant` keeps working alone for development. A bootstrap for a fresh machine (`codegraph serve init`): restore the bundle's snapshot or rebuild the collection (priced with `--dry-run` first), then check everything with `doctor`. | medium |
| 10.12 ✅ | **CI for serving** | A new CI job: build both images with Buildx and the GitHub Actions cache; lint the Dockerfile (hadolint); scan both images (Trivy, failing on fixable critical CVEs); a container smoke test (the API's `/healthz` 200 and `/readyz` 503 with no index, the UI's health 200, the API refusing a request without a key). The contract check (the API's OpenAPI document equals the committed one) and the API tests run in the existing unit job; the UI project gets its own lint and test steps (`uv sync --locked` in `ui/`). No secrets; no push to a registry (D10). | medium |
| 10.13 ⏸ deferred | **End to end on the real stack** (deferred by the user, 2026-12-21; see "Deferred: 10.13" below) | Price each step before running it (ledger below). (a) **Parity:** rebuild `codegraph_serve` at 0124309 from the cache, bundle it, `docker compose up`; run the dev split through the API (`eval agent --via-api URL`, which writes the same run file), judge it and compare with 8.12's D\* Haiku dev run (`eval agent-compare`): expected within noise. (b) **Follow-ups through the API:** a few dialogues from the conversation set through the UI and the API, checked by hand against 10.8's results. (c) **Live update:** `index --update --to 0.168.1 --collection codegraph_serve` and `serve bundle` while the app runs: "updating" shown, then the new release served without a restart, citations at the new commit. (d) **Load:** 20 requests at once against 4 slots: latency p50 and p95, the 503s as designed, every trace read back and checked against the trace contract (no mixed traces). (e) **Drills:** Qdrant stopped, Langfuse stopped, a bad key, the budget spent, a run past its deadline: each behaves as 10.5 says. Results recorded here. | high |
| 10.14 ✅ | **Security review, runbook and close** | Run a security review of the branch (auth, path handling in `/source`, conversation ownership, prompt handling of earlier answers, headers, secrets, container settings) and fix what it finds. `docs/serving.md`: the runbook (bootstrap, every `APP_*` setting, updating the served release, rotating keys, raising the budget, reading metrics and traces, troubleshooting, swapping the UI against the contract) and **what is still not production**: TLS and a reverse proxy, more than one replica (limits, budget and conversations are per process or per volume), a registry and a deploy target, scheduled index updates (Stage 9). `.env.example` with every new variable; `codegraph doctor` checks the bundle, the served collection and the API. Results in this file, `docs/HLevelP.md` and `CLAUDE.md`; push the branch and open the pull request. | medium |

## Progress notes
**10.2 (2026-12-19).**
- **`IndexTarget`** (`codegraph.target`): collection, repo, commit, chunks file, graph file, source root. `HybridRetriever.from_settings(collection=)`, `GraphToolkit.from_settings(target=)`, `load_graph(settings, target)`, and `build_agent`/`real_components(target=)` take it. `IndexTarget.evaluation(settings)` gives exactly the paths used before, so the evaluation is unchanged: the unit and `repo` tests and `eval gate` pass untouched. `serve_collection` refuses `QDRANT_COLLECTION`.
- **Serving bundles** (`codegraph.serving.bundle`), with three commands:
  - `codegraph serve bundle [--collection] [--out] [--release] [--snapshot] [--force]`;
  - `serve restore BUNDLE [--collection] [--force]`;
  - `serve check`.
- **How a bundle is written.** It finds the chunks file whose hash is the collection's fingerprint. That file is in `data/chunks`, or in `rebuild/` after `index --rebuild`. The graph must be one whose stats name that chunks hash, and the checkout must be at the commit (the pinned clone or the release worktree). The indexed files come from the chunker's own include and exclude, as recorded in the chunks stats. The bundle is written to a temporary folder and renamed into place. It is refused if the collection changes meanwhile, or while it carries an `update_in_progress` marker.
- **How a bundle is used.** `load_bundle` checks every file's SHA-256. `open_served` finds the bundle by the served collection's commit and refuses a fingerprint mismatch. `Bundle.source_file` serves only paths the manifest lists, and the manifest refuses absolute paths and `..`.
- **Snapshots** need the Qdrant server: local mode has none. Checked on the server: the snapshot is created, streamed to the bundle and deleted from the server. Restoring it under another name keeps the collection's metadata, so the fingerprint and point count match the bundle.
- **Settings.** `SERVE_COLLECTION` (default `codegraph_serve`) and `SERVE_BUNDLE_DIR` (default `DATA_DIR/serve`, through `Settings.bundle_dir`). `httpx` became a direct dependency (it was already installed through qdrant-client).
- **Found on the way: `GRAPH_DIR` does not follow `DATA_DIR`.** It is a fixed `data/graph`, so Stage 9's fixture tests wrote `repo-*` graphs into the real `data/graph`: 129 files, gitignored, harmless, left in place. The shared test helper (`tests/test_incremental.make_settings`) now sets `graph_dir` inside the temporary folder. The first version of `SERVE_BUNDLE_DIR` had the same flaw and wrote two fixture bundles to `data/serve`; they were deleted, and the default now follows `DATA_DIR`.
- **Not done here:** a bundle of the real FastAPI index. `codegraph_serve` does not exist yet; 10.13 (a) builds it at 0124309 from the embedding cache and bundles it.

**10.3 (2026-12-19).**
- **`Agent.stream(question, options, *, trace_attributes=None)`** yields a `NodeEvent` (node, round, elapsed, cost, error, summary) after each node visit, then the `AgentAnswer`. It runs the workflow in LangGraph's `values` mode (`version="v2"`): the step records a step appended say which nodes ran, and the state they left gives the summary (`codegraph.agent.events`). No node changed.
- **`Agent.run` is now the last item of `stream`.** All 1,106 earlier tests pass unchanged through it, the end-to-end ones on every path included. The new tests check, on five paths, that the stream's answer equals `run`'s apart from timings, that the events match the step records, and that the trace contract holds. A stream left early (a disconnected client) closes its spans, and the agent stays usable.
- **`trace_attributes`** (`user_id`, `session_id`, `tags`, `metadata`) go to Langfuse's `propagate_attributes`; other keys are refused.
- **10.1's finding 1 fixed.** `TraceLinks` (`codegraph.tracing`) makes the trace link and never raises. A failed lookup gives no link, and the lookup is not retried for 60 s, so an outage costs at most one call a minute. `LANGFUSE_PROJECT_ID` skips the lookup altogether. `LANGFUSE_PUBLIC_URL` rewrites links for the browser. A test runs the agent three times against a real Langfuse client pointed at a closed port: every run answers, with a trace id and no link. `build_agent` and `build_pipeline` take the links from settings, so `codegraph ask` and `eval agent` get the fix too.
- **Unchanged, so the gate passes untouched:** prompts, `AgentConfig`, `AgentOptions` and `recorded_settings`. One change to note: a run's `elapsed_ms` now also counts the time its consumer takes between events. That is nothing for `run`, and a queue push for the API.
- **Live check:** one `codegraph ask` (lookup, answered, grounded, 7.2 s) gave a working trace link.

**10.4 (2026-12-19).**
- **`codegraph.api`**: `schemas` (contract v1's models), `convert` (`AgentAnswer` → `Answer`, GitHub permalinks, the subgraph used), `errors` (problems and request ids), `runs` (one thread per run), `store` (SQLite: issued traces), `state` (the `ServingState` and readiness), `app` (`create_app`, every route of the contract except conversations).
- **Commands:** `uv run codegraph serve api [--host --port]` runs uvicorn with one worker, a 45 s graceful shutdown and a 64-connection backstop. `serve openapi [--check]` writes or checks the contract.
- **The contract is committed** as `contracts/openapi-v1.json`, generated from the app with sorted keys. A unit test fails when the two differ. Invalid requests are documented as problems, not FastAPI's default 422 body. The stream's events are listed under `x-sse-events`, and the schemas that appear only in events or problems are added to the components.
- **Dependencies:** `fastapi` 0.168.3 and `uvicorn` 0.58.0 as the `api` extra. The dev group includes `codegraph[api]`, so the tests and CI (`uv sync --locked`) have them without a flag.
- **Startup:** the app loads the served index in its lifespan. If that fails it still starts: `/healthz` answers 200, while `/readyz` and every `/v1` route answer 503 `index-unavailable` with the reason. Until 10.5 every caller is the key id `anonymous`.
- **Found:** FastAPI's SSE sends a `: ping` comment every 15 s on an idle stream, so the contract's heartbeat needs no code. Its iteration of a sync generator does run each step on the threadpool (10.1's finding 3), so the stream route reads the run's queue asynchronously instead.
- **Tests:** 20 API tests over a real serving bundle of the fixture repo, with a fake agent:
  - the routes and the public answer: citations, permalinks, the subgraph roles and edges;
  - the SSE event order and the error event;
  - one thread per run, not the event loop's;
  - problems that never leak internals;
  - request ids;
  - `/v1/source` refusing every path outside the bundle;
  - feedback only on traces issued to the same key;
  - an unready but live app;
  - the contract file.
- **Live check on the real stack.** `codegraph_serve` was rebuilt at 0124309 from the embedding cache: 10,160 points, nothing sent, $0, 20 s, and the chunks and graph are identical to the evaluation's. Then `serve bundle` (1,358 source files, 37.8 MB) and `serve check`. With `serve api` running:
  - `/readyz` was ready;
  - a streamed structural question gave 11 progress events and a grounded `partial` answer, with permalinks at 0124309, a 40-node subgraph and a trace link ($0.0062, 17.3 s);
  - `/v1/source` and `/v1/graph/neighbors` answered;
  - `../.env` was refused with 404;
  - SIGTERM shut down cleanly.

**10.5 (2026-12-19).**
- **Keys** (`codegraph.api.auth`): every `/v1` route needs `Authorization: Bearer <key>`; `/healthz` and `/readyz` do not.
  - Keys are stored as SHA-256 in `APP_API_KEYS` (`{id, sha256, kind}`). Every entry is compared in constant time, so the timing does not say which one matched.
  - A `metrics` key gets 403 on `/v1`. A `ui` key may send `X-End-User`, which is rate-limited apart; a client key's `X-End-User` is ignored, so it cannot get around its own limit.
  - 401 answers carry `WWW-Authenticate: Bearer`. `codegraph serve key --id ID --kind KIND` makes a key and prints its entry.
- **Startup refuses an unsafe configuration:**
  - `APP_AUTH=off` with a host that is not loopback (live: `--host 0.0.0.0` exited with the reason);
  - auth on with no client or ui key;
  - two keys with one id;
  - `SERVE_COLLECTION` = `QDRANT_COLLECTION`.

  `serve api` now binds to `APP_HOST`/`APP_PORT`, so the check sees the real address.
- **Limits** (`codegraph.api.limits`):
  - **Rate limit:** a token bucket per key, or per end user of a ui key (`APP_RATE_LIMIT_PER_MINUTE`, 10).
  - **Daily budget:** `APP_DAILY_BUDGET_USD` (1.00), with a run admitted only while today's spend plus `APP_RUN_COST_RESERVE_USD` (0.02) fits. Spend is stored per UTC day in SQLite, so a restart does not reset it, and `Retry-After` runs until 00:00 UTC.
  - **Run slots:** 4, with 8 waiting for up to 15 s, then 503 `overloaded`.
  - **Deadline:** 120 s (504, or an `error` event on the stream). A run's thread always finishes; its slot is given back and its cost counted when it ends, whether or not the response is still there.
  - The stream is admitted and started in a dependency, so a refusal is a problem response before any event. A client that leaves before the stream begins still gets its slot back.
- **The index watcher:** every `APP_INDEX_POLL_S` (30 s) it reads the collection's metadata.
  - During an update: 503 `index-updating`.
  - A new commit with a bundle: the new state is loaded in a thread and swapped in whole, without a restart.
  - A new commit with no bundle: 503 `index-unavailable`, naming the missing bundle.
  - Qdrant unreachable: 503, saying so.

  `/readyz` agrees with the watcher.
- **Shutdown:** the watcher stops, new runs get 503 `overloaded`, and running ones get `APP_SHUTDOWN_GRACE_S` (30) before Langfuse is flushed.
- **Requests:** bodies over `APP_MAX_BODY_BYTES` (16 KiB) get 413, at once from `Content-Length`. A chunked body is read up to the cap first: FastAPI turned an error raised mid-read into a 400, so it cannot be refused from inside the read.
- **Headers:** `nosniff`, `DENY`, `no-referrer`, a `default-src 'none'` CSP (not on `/docs`, whose page loads from a CDN), and `no-store` on `/v1`. CORS is off unless `APP_CORS_ORIGINS` is set. `/docs` can be turned off (`APP_DOCS`); the OpenAPI document stays public.
- **Secrets from files:** `get_settings()` reads secrets from the folder `SECRETS_DIR` names (D5).
- **Contract:** bearer security, and the new 401, 403, 413, 429, 503 and 504 problems on every route.
- **Tests:** 18 new ones (`tests/test_api_hardening.py`) cover every path above. Among them: a real swap from v3 to v5 in the fixture repo, and a run past its deadline whose slot and cost still come back. The 10.4 tests now run with a key.
- **Live:**
  - without a key or with a wrong one, 401;
  - with a key, the index;
  - one question answered and grounded ($0.0052, 12.4 s), with the security headers and request id, and its cost in the spend table.

**10.6 (2026-12-19).**
- **Logs** (`codegraph.api.observability`): JSON lines on stdout, set up by the production entry `app_factory` (`APP_LOG_LEVEL`). uvicorn runs with `log_config=None` and its access log off.
- **The access line:** one per request, written when the response ends, so a stream's line comes after its last event. It holds the request id, method, route template, status, latency and key id, plus what the route left:
  - for a run: the trace id, cost, answer status, agent route and the run's own time;
  - for a stream: its event count;
  - for a refusal: the problem's kind.

  The question is logged only with `APP_LOG_QUESTIONS`. Probes are logged only when they fail. A test searches every line for the keys and finds none.
- **Metrics:** `GET /metrics` for a `metrics` key (403 for others; open when auth is off on loopback), from a registry of the app's own. It reports:
  - requests by route template, method and code, and their latency;
  - problems by kind;
  - runs by status and route, their time and cost;
  - runs in flight and waiting;
  - spend today and budget left;
  - the index state, and the served commit and release;
  - Langfuse export and trace-link failures.

  Labels are templates and enums, never ids: the tests check a chunk id never appears.
- **Langfuse:** the app's client uses `APP_LANGFUSE_ENVIRONMENT` (`production`), apart from the evaluation's `LANGFUSE_ENVIRONMENT`. Runs carry the tags `source:api` and `release:<tag>`, the key id as user, and the request id and commit as metadata (ids only).
- **Langfuse trouble:** `TelemetryLogHandler` counts the exporter's errors and the trace links' warnings, and lets one line per five minutes through to the log.
- **Langfuse down, answers up:** a test runs a real `Agent` (fake components) behind the API with a real Langfuse client pointed at a closed port. Both answers are served without a link, and the link failure is counted once (the 60 s back-off from 10.3).
- **Tests:** 10 new ones (`tests/test_api_observability.py`). The contract adds `/metrics`.
- **Live:**
  - one question: grounded `partial`, $0.0053;
  - one JSON access line, with no question and no key in the log;
  - `/metrics` gave the run, its cost, today's spend ($0.0104, which counts 10.5's run: the budget survived a restart) and the index info;
  - the trace read back from Langfuse is in environment `production`, with user `live` and the request id and commit in its metadata. This SDK has no call to read a trace's tags, so the tags are checked by the unit test.
- **Found for 10.10:** the Voyage client loads its tokenizer from the Hugging Face Hub on first use (`voyage_token_counter`), and huggingface_hub prints a plain-text warning. In a container that means a download at startup and a non-JSON line. The image should carry the tokenizer, or keep `HF_HOME` on the cache volume with `HF_HUB_OFFLINE=1` after a first fetch. Offline with nothing cached, token counts fall back to the estimate, which only touches the cost reports.

**10.7 (2026-12-19).**
- **The condenser** (`codegraph.conversation`; prompt `condense-v1`, `CONVERSATION_PROMPT_VERSION`): one Haiku call (`CONDENSE_LLM_*`: effort low, thinking off, structured output) over the last `APP_CONVERSATION_WINDOW` (3) turns and the new question. Each turn it sees gives the question, the question answered, a 400-character answer excerpt and the cited qualified names.
  - With no history, or with `standalone: true` in the request, nothing is called.
  - When the model says standalone, the user's question goes to the agent byte for byte.
  - A failed or unusable call (an API error, an empty rewrite, a refusal, `max_tokens`) never fails the turn: the question goes through as written, and the metric counts it.
- **Recorded Haiku answers** (`tests/fixtures/llm/condense-v1.json`, `CODEGRAPH_RECORD_LLM=1` to record again):
  - "Who calls it?", after a turn about `get_dependant`, became "Which functions or modules call fastapi.dependencies.utils.get_dependant?";
  - a topic switch and a follow-up that names its subject went through as written.
- **Store:** `conversations` and `turns` tables (owner key, time to live `APP_CONVERSATION_TTL_H` 24 h, at most `APP_CONVERSATION_MAX_TURNS` 20 turns). An expired conversation is deleted when next touched.
- **Routes** (in the contract):
  - `POST /v1/conversations` (201);
  - `GET` and `DELETE /v1/conversations/{id}` (another key's is a 404);
  - `POST /v1/conversations/{id}/turns`;
  - `.../turns/stream`, whose events are `condensed` (`CondensedEvent`), then `progress`, then `answer`.

  A turn is admitted like `/v1/ask` (rate limit, budget, slot), plus 409 `conversation-full`. It then runs as one background task: condense, run the agent, save the turn. So the turn is saved, its slot given back and its cost counted even past the deadline or after the client leaves (tested: a 504 turn is saved). A turn's `usage.cost_usd` includes the condenser's, and `debug.condense` shows how the question came to be. Creating a conversation is not rate-limited: rows are small and expire.
- **Tracing:** the condenser makes its own trace (`conversation.condense`) in the conversation's Langfuse session; the agent's turn trace carries the session, the tag `conversation`, and the condense trace's id in its metadata. That link runs from the agent's trace to the condense trace, the reverse of what 10.1 wrote: when the condenser runs, the agent's trace does not exist yet. Metrics: `codegraph_condensations_total{outcome}` (skipped, as_written, rewritten, error) and the condenser's cost.
- **Found live and fixed: FastAPI's own spans.** FastAPI 0.168 opens OpenTelemetry spans of its own while it handles a request (`fastapi.dependencies`, scope `fastapi`). Langfuse does not export them, but runs started inside a dependency became their children. Every API run joined the request's trace, and a turn's condense call and agent run were two roots in one trace (seen in the session view). `codegraph.tracing.fresh_trace` now starts every API run and every condenser call with no current span. `tests/test_fresh_trace.py` stands in for FastAPI's span with a local tracer; it fails without the fix and passes with it. Checked live again: three separate traces in the session.
- **Tests:** 26 new ones: the condenser (13), the API's conversations (9) and fresh traces (3), plus a log field. The trace contract (`check_trace`) is unchanged.
- **Live:** two conversations, two turns each, through the real API.
  - "Who calls it?" became "Who calls fastapi.dependencies.utils.get_dependant?" and was answered, grounded, with the right callers.
  - "Which tests cover it?" became "Which tests cover fastapi.routing.APIRouter.include_router?".
  - The stored turns hold both questions.

**10.8 (2026-12-20).** The candidates were drafted for the user's review: `evals/fastapi-0124309/conversations/candidates-v1.yaml`, with the rules in `evals/README.md` ("The conversation set").
- **35 dialogues on the dev split:** 24 follow-ups covering all 20 dev questions as targets (3 of them unanswerable, 3 with the referent two turns back), 5 topic switches and 6 standalone turns.
- **Checks run on the draft:**
  - every follow-up's entity is in its history's questions and not in the follow-up itself;
  - switch and standalone turns are copied verbatim from `v1.jsonl`, except one standalone turn that is worded freely.
- **Deliberately not done:** the condenser was not run on the candidates, so the set does not bend to what Haiku does.
- **Reviewed by the user (2026-12-20):** 33 accepted, 2 rejected.
  - `conv-006` was rejected because `entities_any: [FastAPI]` is too trivial, and `conv-005` covers `lookup-011` more naturally.
  - `conv-017` was rejected for the same trivial entity, before the set's first run.
  - Frozen as `conversations-v1.yaml`, with its sha256 in `conversations-v1.manifest.json`: 22 follow-ups, 5 switches, 6 standalone turns.
  - The follow-ups target 18 of the 20 dev questions: `multi_hop-008` lost its only follow-up with `conv-017`, and `multi_hop-016` is reached by a standalone turn.
  - The thresholds' counts follow: pass-through at least 10 of 11, entities at least 20 of 22.
- **`uv run codegraph eval conversation [--dry-run]`** (`codegraph.evaluation.conversation_eval`):
  - It plays each dialogue as the API does: every turn goes through the condenser with the last three turns, then the agent, live.
  - It judges the final turns with judge-v1 against their targets' key points, and pairs them with the D\* Haiku dev run.
  - `--dry-run` prices the run from that baseline: 71 agent runs, 37 condenser calls and 34 judged answers, **$0.22 expected, $0.35 high**.
- **Gate support:** an entry may be `kind: conversation`. It checks that the run used this agent, this condenser (prompt version and settings), this window and the frozen set in full, and applies thresholds on `pass_through`, `entities_kept`, `gap_points` and `follow_up_correctness`. Three new gate tests.
- **First run, condense-v1 (2026-12-20):** `results/conversation/conversation-v1-dev.json`, $0.27 (agent $0.231, condenser $0.004, judge $0.036), 166 s.
  - **Pass-through: 7 of 11. FAIL** (at least 10). All four misses are small, harmless additions: "In FastAPI, …", "… in a FastAPI app", "… in fastapi.exceptions …" (`conv-030`, `conv-033`, `conv-034`, `conv-035`). The model said not standalone and added context the question did not need.
  - **Entities: 19 of 22. FAIL** (at least 20).
    - `conv-003` is a matcher miss: the rewrite names APIKeyQuery, APIKeyHeader and APIKeyCookie, but the literal check for "API key" does not match "APIKey".
    - `conv-011` and `conv-020` were left as written (standalone), so "that endpoint" and "them" were not resolved. `conv-011`'s answer was still right; `conv-020` lost its refusal (correctness 0 against 1).
  - **End to end: follow-ups 88.2 against 93.0 asked alone, a gap of +4.8 points. Pass** (at most 5). The 95% interval is wide, −5.5 to +17.3, n=22. The switch and standalone turns, mostly the same questions, came out +6.1 lower, so run-to-run noise is about the size of the gap (8.9 measured 7.2 points a question).
  - **Trace contract:** 32 of 33. `conv-001`'s agent trace has 12 model generations for 11 paid requests: Jev's `plan` failed and Haiku answered as the fallback, and the failed request's generation is traced but is not a paid call. This is a limit of the existing check, not something the conversation layer does.
- **The checker fix and the v1 rescore.** `conv-003` showed the literal entity check was wrong, so referents now match ignoring case, spaces, underscores, dots and hyphens (`entities_kept`). `eval conversation --rescore TAG` recomputes a saved run's scores with no calls. Rescored, v1's entities are 20 of 22 (pass), and pass-through stays 7 of 11.
- **condense-v2 (2026-12-20):** a complete question is copied character for character, and any word that points back at the conversation makes it a follow-up. Its two cases from v1's misses are recorded tests. Run as `conversation-v1-dev-condense-v2.json`, $0.244.
  - **Pass-through: 11 of 11. Pass.**
  - **Entities: 18 of 22. FAIL.** Four follow-ups went through as written or were resolved wrongly:
    - `conv-012` ("does that filter …"), `conv-016` ("takes them") and `conv-020` ("routes that use them") were left as written. `conv-020` is one of v2's own recorded cases: it was resolved in the test, but not here, where the earlier answer differed.
    - `conv-011` resolved "that endpoint" to a docs example function rather than `/users/{user_id}`.
  - **End to end: follow-ups 83.3 against 93.0, a gap of +9.7 points. FAIL.** The interval is +0.5 to +21.8, so the loss is real.
  - The switch and standalone turns scored exactly the baseline (gap 0.0, interval [0, 0]). They passed through unchanged, so the agent's caches gave the same answers. That also means v1's +6.1 on those turns was not noise: it came from the added words, which turned them into new questions.
  - Neither prompt passes all three thresholds. v1 resolves follow-ups better (20 of 22, a +4.8 gap) but rewrites complete questions; v2 keeps complete questions but leaves more follow-ups unresolved.
- **condense-v3 (2026-12-20):** the model lists the words of the new question that point back (`references`), and the code decides. With none, or none the question contains, the user's question goes through as written; with some, the model's rewrite is used. Run as `conversation-v1-dev-condense-v3.json`, $0.228. Reported as it came out, as agreed beforehand: no further tuning on this set.
  - **Pass-through: 10 of 11. Pass.** `conv-031` listed "that scheme", which refers to the OAuth2PasswordBearer the question itself names, and the rewrite only spelled the name out.
  - **Entities: 20 of 22. Pass.** `conv-007` ("does it send …") listed no reference. `conv-011` listed "that endpoint", but its rewrite left the question unchanged.
  - **End to end: follow-ups 86.7 against 93.0, a gap of +6.3 points. FAIL** (at most 5). The interval is −3.0 to +16.3, so no difference is shown.
  - Most of the loss is one target. `multi_hop-009` scored 1.00 in the baseline, but 0.33, 0.67 and 0.33 here in three dialogues (`conv-001`, `conv-023`, `conv-031`). It was asked three ways, and every way scored lower than the baseline's one answer.
- **The three prompts side by side** (dev conversation set; pass-through of 11, entities of 22, follow-up gap in points):

  | Prompt | Pass-through | Entities | Gap (95% interval) | Thresholds passed |
  |---|---|---|---|---|
  | condense-v1 (rescored) | 7, fail | 20, pass | +4.8 (−5.5 to +17.3), pass | 2 of 3 |
  | condense-v2 | 11, pass | 18, fail | +9.7 (+0.5 to +21.8), fail | 1 of 3 |
  | condense-v3 | 10, pass | 20, pass | +6.3 (−3.0 to +16.3), fail | 2 of 3 |

  With 22 follow-ups the gap's interval is about ±10 points, twice the 5-point threshold. The end-to-end threshold asks more than this set can measure.
- **Decision (the user, 2026-12-20): the app keeps condense-v3,** the only version that guarantees pass-through in code and the one that passes both checks the set measures reliably.
  - **Recorded as not met:** the stage's end-to-end target, a follow-up gap of at most 5 points (measured +6.3, interval −3.0 to +16.3). The threshold was not changed after the fact.
  - **Done-when 3** ("about as correct as the same questions asked alone, and switches pass through unchanged") is met for pass-through and not shown for correctness. A larger conversation set would be needed to show it either way.
- **The gate entry:** `gate.yaml` now names `conversation-v1-dev-condense-v3` (`kind: conversation`), with the measured values minus a noise margin, as in 8.13:
  - `pass_through` at least 0.9;
  - `entities_kept` at least 0.85;
  - `follow_up_correctness` at least 0.80;
  - `gap_points` at most 12.

  A change to the agent, the condenser's prompt or settings, the window or the set now fails CI until a fresh judged conversation run is committed.
- **Committed:**
  - the frozen set, its manifest and the reviewed candidates;
  - the three run files (v1 rescored, v2, v3);
  - `codegraph.evaluation.conversation_eval` and `eval conversation [--dry-run] [--rescore TAG]`;
  - the gate's conversation kind;
  - condense-v3 with its recorded Haiku answers (`tests/fixtures/llm/condense-v3.json`).
- **Spend in 10.8:** $0.74 (runs $0.271, $0.244 and $0.228; recordings $0.001). With it, Stage 10's total is about $0.79 of $1.30.

**10.9 (2026-12-20).**
- **`ui/`, a uv project of its own** (`codegraph-ui`: nicegui 4.2.0, httpx, pydantic; its own `uv.lock`). It cannot import `codegraph`, which is not installed there, and a test checks both the imports and that.
- **Settings:** `UI_API_URL`, `UI_API_KEY` (a `ui` kind key), `UI_STORAGE_SECRET`, `UI_HOST`, `UI_PORT` and `UI_TITLE`. Secrets may also come from `SECRETS_DIR`, and `ui/.env.example` lists them all. Run with `uv run codegraph-ui`.
- **The client** (`codegraph_ui.api`) speaks only HTTP and SSE (its own small SSE parser). It sends the UI's key and `X-End-User`: a hash of the visitor's browser session id, or of a per-tab id without a storage secret. The models (`codegraph_ui.models`) are written by hand against the contract and ignore unknown fields.
- **The page** (`codegraph_ui.page`). One browser tab is one conversation. Each answer shows:
  - a step list streamed from `condensed` and `progress`;
  - the answer: status badge, grounding badge, time and cost, "Answered as: …" with "Ask my words instead" (`standalone: true`), and the unsupported sentences;
  - citation chips that open a fixed source panel (the cited lines highlighted, from `/v1/source`, with the GitHub link at the served commit and a close button);
  - tabs for the graph used (an interactive ECharts force graph where clicking a node opens its source; neighbors are named on hover), the route and the trace link;
  - thumbs up and down, sent to `/v1/feedback`.

  A banner shows the served release, or "updating" or "unavailable", refreshed every 30 s. Problems are explained in words, with `Retry-After`. Answers are rendered with NiceGUI's sanitizing markdown, source lines are escaped, and only `https://github.com/` permalinks become links.
- **Tests:** 27 UI tests (`cd ui && uv run pytest`):
  - contract tests: every fake API payload validates against `contracts/openapi-v1.json` with jsonschema, and the contract has every route and SSE event the UI uses;
  - client tests: SSE parsing, problems and error events, settings from files, graph options, citations as inline code;
  - page tests in NiceGUI's simulated browser (the `user` fixture) against a fake API: a streamed answer, a follow-up in the same conversation and asking it as written, the source panel, feedback, a refusal, a new conversation, an unreachable API.
- **Found by the tests:** the client's `_get(path, **params)` collided with `/v1/source`'s own `path` parameter, and the index was fetched twice on load (`ui.timer` fires at once by default).
- **Found live, against the real API in the browser pane, and fixed:**
  - file paths in answers lost their underscores to markdown emphasis (`test_parameter_extraction.py`); cited spans are now inline code;
  - the body was transparent, so a dark browser showed through behind light cards;
  - the source panel was not fixed and scrolled out of view;
  - 40 labels on the graph overlapped;
  - new messages did not scroll into view.
- **Live check:** a question, a follow-up ("that scheme" became OAuth2PasswordBearer) and a third question, with the source panel and graph checked on screen. 4 runs, $0.018.
- **Follow-up, the dark theme (the user's request, 2026-12-20).** A high-contrast dark palette in one module (`codegraph_ui.theme`):
  - page #0B0F17, cards #121826, text #E6EDF3 (about 16:1), accent #38BDF8;
  - citations #7DD3FC on #0E2A3B, status badges with dark text on bright fills, and an amber highlight bar in the source panel;
  - Inter for text and JetBrains Mono for code, paths and graph labels, from Google Fonts with a system fallback;
  - graph labels drawn light with a dark outline.

  Found while checking it on screen:
  - Quasar's default `bg-primary` (also `!important`) overrode the badge and chip colors, so they are now created with `color=None`;
  - markdown2 still reads `_` as emphasis inside the raw `<code>` that wraps a citation, so `_` and `*` are encoded there (a new test).

  28 UI tests pass.
- **The user's restyle (2026-12-21).** The user reworked `codegraph_ui.theme` into an obsidian/zinc palette (page #09090B, cards #111114, the same cyan accent #38BDF8) with glass panels (backdrop blur) and gradient message bubbles. It is still one module, with no API change; the 28 UI tests pass.

**10.10 (2026-12-20).**
- **One multi-stage `Dockerfile`, two targets,** following uv's Docker guide:
  - the builder is `ghcr.io/astral-sh/uv:0.13.6-python3.12-trixie-slim`, the uv that wrote the locks; the runtime is `python:3.12-slim-trixie`, the same interpreter path. Both are pinned by digest.
  - Dependencies come first, `uv sync --locked --no-install-project`, with uv's cache and bind mounts, then the project with `--no-editable`. The runtime holds only the virtual environment: no uv, no compilers, no source tree.
  - **`api`:** the root project with the `api` extra. It runs `codegraph serve api` with `APP_HOST=0.0.0.0` (so auth must be on) and `DATA_DIR=/data`.
  - **`ui`:** built from `ui/`'s own lock. It runs `codegraph-ui` with `NICEGUI_STORAGE_PATH=/tmp/nicegui`.
  - Both run as uid 10001 with a root-owned virtual environment, have a Python `HEALTHCHECK` (no curl in the image) and carry OCI labels (source, version, revision).
- **10.6's tokenizer finding, closed.** The build fetches Voyage's `MongoDB/voyage-code-4` tokenizer into `HF_HOME=/opt/hf` (`ARG EMBEDDING_MODEL`), and the runtime sets `HF_HUB_OFFLINE=1`. Checked with `--network none`: the tokenizer loads and counts with no network.
- **`.dockerignore` is an allowlist:** `pyproject.toml`, `uv.lock`, `README.md`, `src/` and the same four for `ui/`. The build context is 2 MB; `data/`, `.env`, `secrets/`, `.git`, tests and results never reach the builder.
- **Sizes:** `codegraph-api` 644 MB (a 330 MB virtual environment: numpy 63, anthropic 37, zstandard 21, networkx 18, grpc 17 and so on; the tokenizer 7 MB), `codegraph-ui` 348 MB. Rebuilds with an unchanged lock take seconds.
- **Checks:**
  - no secret in either image's history or environment (the only `*KEY*` variable is the Python image's public `GPG_KEY`);
  - uid 10001, and the virtual environment cannot be written to;
  - with no keys the API container refuses to start, with the reason as a JSON log line.
- **A smoke test of both containers,** each with a read-only root, a tmpfs `/tmp`, `--cap-drop ALL` and `no-new-privileges`:
  - secrets as files in `/run/secrets` (`SECRETS_DIR`, D5), the bundle mounted read-only, a named cache volume, and Qdrant and Langfuse reached through `host.docker.internal`;
  - both healthy, and the UI container talked to the API container by name on a private network;
  - one question answered through both in the browser: grounded, $0.0018. The spend landed in the volume's `app.sqlite`, every log line was JSON, there was no Hugging Face message, and the trace link used `http://localhost:3000` (`LANGFUSE_PUBLIC_URL`).
  - The containers, network, volume and secret files were removed afterwards.
- **Not here:**
  - the Google Fonts stylesheet loads from the visitor's browser, so the UI image stays offline-clean and fonts fall back to system ones without network;
  - Compose is 10.11, and hadolint, Trivy and the CI build are 10.12.

**10.11 (2026-12-21).**
- **`docker-compose.yml` runs the demo:** `qdrant` (as before), `api` and `ui`, built from the two targets (`codegraph-api:local`, `codegraph-ui:local`).
  - `depends_on` waits on health: the API on Qdrant, the UI on the API.
  - Ports bound to 127.0.0.1: the UI on 8080, the API on 8000 (for clients and 10.13's `--via-api`), Qdrant on 6335/6336 as before.
  - **Secrets as files only (D5):** eight Compose secrets from `./secrets/` (gitignored but for its README), mounted at `/run/secrets` and read through `SECRETS_DIR`. None is also an environment variable, which would win over the file (a test checks the Compose file for this).
  - The API reaches the host's Langfuse at `host.docker.internal:3000` (`extra_hosts: host-gateway`); answer links use `LANGFUSE_PUBLIC_URL=http://localhost:3000`.
  - The bundles in `./data/serve` are mounted read-only; the named volume `api_data` at `/data/cache` holds the caches and the budget and conversation store.
  - The API and UI share a hardened block: a read-only root with a 64 MB `/tmp` tmpfs, `cap_drop: [ALL]`, `no-new-privileges`, `restart: unless-stopped`, json-file logs rotated at 10 MB × 3. Limits: the API 2 CPUs, 2 GB and 256 processes; the UI 1 CPU, 512 MB and 256 processes. Qdrant keeps no limit (below).
  - `stop_grace_period: 60s` on the API, outside uvicorn's 45 s and the app's 30 s.
  - `docker compose up -d qdrant` still runs Qdrant alone: checked with no `./secrets/` folder at all (Compose only warns about a missing secret file, and only for a service that uses it).
- **`codegraph serve init`** (`codegraph.serving.init`), the bootstrap for a fresh machine. Each of its three steps is safe to run again:
  1. **Secrets:** it writes the missing files in `./secrets/` (folder 0700, files 0644 so uid 10001 can read the bind mounts) and never overwrites one. The five provider keys come from this machine's settings (`.env`). The UI key is generated, and its `{id, sha256, kind: ui}` entry is added to `app_api_keys`, which is created if missing; an existing list keeps its keys, with ids kept unique. The UI's storage secret is generated too.
  2. **The served index:**
     - nothing to do when `SERVE_COLLECTION` already matches a bundle (found by its fingerprint's commit);
     - otherwise the bundle (`--bundle`, or the only one in `SERVE_BUNDLE_DIR`) has its snapshot restored, which is free;
     - or, with no snapshot, the collection is built from the bundle's own chunks file under the bundle's fingerprint. That build is priced first with `plan_index` (cached vectors cost nothing) and runs only with `--yes` when it costs anything.
     - `--force` replaces the collection; `--dry-run` writes nothing and only prints the plan and its price.
  3. **Checks:** the doctor's service checks (`SERVING_CHECKS`: Qdrant, Langfuse, Anthropic, Voyage embed and rerank, Jev), not the evaluation's own index and graph checks.
- **Tests** (`tests/test_serving_init.py`, 6, no services): secrets written once and then kept, the UI key's hash in `app_api_keys`, an existing key list kept, a broken one refused; a fresh in-memory Qdrant built from a bundle, then `ready`, then `--force`; several bundles need `--bundle`; the CLI; and the Compose file's rules (secrets as files only, hardening, loopback ports, the read-only bundle).
- **Live check:**
  - `serve init` wrote the eight secrets; `codegraph_serve` was already served at 0124309; all six checks passed.
  - `docker compose up -d --build`: all three healthy and `/readyz` ready (Qdrant, collection, bundle, graph). A request without a key got 401.
  - Memory in use: the API 452 MB, the UI 79 MB, Qdrant 567 MB.
  - Through the UI in the browser, a question was answered with five citations (4.5 s, $0.0018). A follow-up in the same conversation ("that header" became "the Authorization header") came back partial with six citations (7.8 s, $0.0028). The trace link was `http://localhost:3000/...`.
  - All 29 API log lines were JSON. The container's environment holds no secret (only `SECRETS_DIR` and the image's public `GPG_KEY`). The process runs as uid 10001, and the root filesystem refused a write.
  - `docker compose stop` shut the API down cleanly in 2 s.
- **Found:**
  - `APP_LOG_LEVEL` takes lower case only (`info`); the Compose default was `INFO` and the API refused to start.
  - **A CPU limit on Qdrant broke Stage 9's bit-exact test.** With Qdrant limited to 2 CPUs, `tests/test_incremental_repo.py` failed twice: the vectors were bit-equal, but 19 of 80 approximate searches returned another top list. Without the limit it passed. Qdrant sizes its index-building threads from the CPUs it sees. The evaluation shares this Qdrant, so it keeps no limit, as the plan said ("as today").
- **Not here:** CI for the images is 10.12; the parity run, the live update, load and drills are 10.13.

**10.12 (2026-12-21).**
- **`.github/workflows/ci.yml` has three jobs**, still with no secrets and no registry push (D10):
  - **`lint-and-test`** (as before) gains the contract step, `codegraph serve openapi --check`. The API tests already ran there.
  - **`ui`:** the UI project on its own (`working-directory: ui`, `uv sync --locked` from `ui/uv.lock`, so `codegraph` is never installed), then ruff check, ruff format and its 28 tests.
  - **`images`:**
    - hadolint on the `Dockerfile` at its strictest threshold (info) and shellcheck on the smoke script;
    - Buildx builds both targets with the GitHub Actions cache (one scope a target) and `REVISION` set to the commit;
    - Trivy scans both images and fails on a fixable critical CVE;
    - then the container smoke test.
  - Third-party actions are pinned by commit (setup-buildx v4.4.1, build-push v7.4.0, hadolint-action v3.5.0, trivy-action v0.36.0 with Trivy v0.70.0), as setup-uv already was.
- **`scripts/smoke_images.sh`** runs the containers as Compose does: a read-only root with a tmpfs `/tmp`, no capabilities, `no-new-privileges`, and secrets as files. An empty Qdrant runs beside them, a throwaway key list is generated, and a tmpfs stands in for the cache volume. It checks:
  - the API: `/healthz` 200; `/readyz` 503 with no index; 401 without a key; the key accepted;
  - the UI: its page 200, and the API reached from the UI container by name;
  - both: health checks healthy, uid 10001, no secret in the environment, and no traceback in the logs.

  On failure it prints the last log lines of both containers, and it always removes what it started. Locally it takes about 8 s.
- **Local runs of the same tools:**
  - hadolint v2.14.0: no findings.
  - Trivy v0.70.0 (Debian 13.8 base): no fixable high or critical CVE in either image.
  - actionlint 1.7.12 and shellcheck v0.11.0: clean. One shellcheck false positive (the commas in a tmpfs option) is disabled in place.
- **Found by the smoke test, a UI bug from 10.9:** a request with no browser behind it (the Docker health check, curl) left the page waiting for a connection that never came. NiceGUI then deleted the client, and the page read `app.storage.tab` and logged a traceback, so every 15 s health check wrote one. `main.root` now returns when the client never connected. Checked: a plain GET, then 20 s, leaves no traceback.
- **Also found:** the API's store needs a writable `/data/cache`. With a read-only root and no volume, startup fails with "unable to open database file". Compose mounts the volume; the smoke test uses a tmpfs.

**10.14 (2026-12-21).**
- **Security review of the branch.** It covered auth and key kinds, `/v1/source` and bundle paths, conversation and feedback ownership, SQL, subprocesses and deserialization, XSS and links in the UI, error bodies and logs, headers and CORS, SSRF, containers and CI. No high-confidence vulnerability was found. Two smaller points were fixed:
  - **Conversations and feedback were owned by the key alone,** so every visitor of the UI (one shared `ui` key) shared ownership. Ids are 128-bit random and never shown, so this was not exploitable as built. Ownership is now `Caller.owner`: the key's id plus `X-End-User` for a `ui` key. A test checks that one visitor gets 404 on another's conversation.
  - **An unexpected exception's text** while loading the index was shown to keyed callers (`/v1/index`, 503 problems). Now only our own operator errors keep their message (`BundleError`, `ServeConfigError`, `UpdateInProgressError`, such as "no serving bundle for ..."). Other exceptions show their kind, and the log keeps the text. A test checks this.
  - Conversations made before this change by a `ui` key with an end user are no longer found (24 h lifetime; none in use).
  - Recorded, not changed: the UI has no login of its own (by design: authentication goes at the reverse proxy).
- **`docs/serving.md`**, the runbook: what runs where; bootstrap; every `APP_*` and serving setting; updating the served release (and the brief `unavailable` window between the update and the new bundle); keys and rotation; the budget; metrics and traces; troubleshooting by symptom and problem kind; swapping the UI against the contract (keep the key server-side); the security model and this review; and what is still not production.
- **`codegraph doctor`** gains two checks, also in `DEFAULT_CHECKS`:
  - `serve-index`: the served collection matches a bundle whose files all match their hashes. It warns when there is no collection or an update is running, and refuses `QDRANT_COLLECTION` before any call.
  - `serve-api`: `/readyz` at `APP_HOST:APP_PORT`, using loopback when the API binds every address. It warns when the API is not running and fails with the failing checks when it is unready.

  `serve init` runs `serve-index` too. Five tests (`tests/test_doctor_serving.py`). Live: `serve-index` passed (`codegraph_serve` at 0124309, 1,358 source files verified); `serve-api` warned (the stack was down).
- **`.env.example`** was checked against every `Settings` field (none missing), and `ui/.env.example` against the UI's settings.

## Deferred: 10.13 (the user's decision, 2026-12-21)
The end-to-end run on the real stack was skipped to save budget and time. About $0.44 of the $1.30 was left; 10.13 was priced at about $0.35.

**Not done, so not claimed:**
- **Done when 2 (parity):** no judged dev run went through the HTTP API, so the service is not yet *measured* to be the evaluated agent. It runs the same code path (`Agent.stream`, whose last item is `Agent.run`'s answer, 10.3), and the gate still checks that code against 8.12's runs.
- **Done when 4 (live update):** the index watcher's swap is covered by unit tests (10.5) only. No real `index --update` to 0.168.1 has run against the running stack.
- **Done when 5 (drills):** overload, timeout, Qdrant down, Langfuse down, a bad key and a spent budget are covered by unit tests (10.5, 10.6). The bad key was also seen live (10.11, 10.12). They were not run as drills against the containers. No load test ran (20 requests against 4 slots).

**What is done:**
- the Compose demo with a question and a follow-up (done when 1, 10.11);
- the follow-up measurement (done when 3, 10.8: two of its three thresholds met);
- CI's image build, scan, smoke test and contract check (the CI half of done when 5, 10.12).

**To pick up later:** run 10.13 as planned, pricing each step first.

## Ledger
| Run | Estimated | Spent |
|---|---|---|
| 10.3: one `codegraph ask` (Haiku D\*) | $0.004 | $0.0029 |
| 10.4: `codegraph_serve` rebuilt from the embedding cache | $0 (cached) | $0 |
| 10.4: one streamed question through the API | $0.005 | $0.0062 |
| 10.5: one question through the API with a key | $0.005 | $0.0052 |
| 10.6: one question through the API (logs, metrics, trace read back) | $0.005 | $0.0053 |
| 10.7: three recorded condenser answers (Haiku) | $0.001 | $0.0002 |
| 10.7: two live conversations, two turns each | $0.026 | $0.0287 |
| 10.8: the conversation run, condense-v1 (33 dialogues, judged) | $0.22 (high $0.34) | $0.271 |
| 10.8: re-recorded condenser answers (condense-v2) | $0.001 | $0.0003 |
| 10.8: the conversation run, condense-v2 | $0.22 (high $0.34) | $0.244 |
| 10.8: re-recorded condenser answers (condense-v3) | $0.001 | $0.0003 |
| 10.8: the conversation run, condense-v3 | $0.22 (high $0.34) | $0.228 |
| 10.9: the UI live against the API (4 questions) | $0.02 | $0.018 |
| 10.9: the user's try-out and the theme check (7 questions) | not priced (the user's own use) | $0.038 |
| 10.10: the container smoke test (1 question) | $0.003 | $0.0018 |
| 10.11: `serve init` checks, and a question and a follow-up through the Compose stack | $0.01 | $0.0046 (checks: a few tokens) |
