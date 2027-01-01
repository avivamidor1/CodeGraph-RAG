# Serving runbook

How to run, operate and troubleshoot the CodeGraph RAG service: the API (`codegraph.api`), the NiceGUI UI (`ui/`) and the Qdrant they read, as one Compose stack. Decisions and measurements are in [stage 10](stages/stage-10-serving-ui.md).

## What runs where

This page is the local Compose stack. The public demo on Railway is set up by [deploy/railway.md](../deploy/railway.md) (12.9).

| Piece | Where | Port (host) | Reads | Writes |
|---|---|---|---|---|
| `qdrant` | container, `qdrant/qdrant:v1.20.3` | 127.0.0.1:6335 (HTTP), 6336 (gRPC) | volume `qdrant_storage` | the same volume |
| `api` | container, target `api` | 127.0.0.1:8000 | `./data/serve` (read-only), `/run/secrets` | volume `api_data` at `/data/cache`: caches, and `app.sqlite` (budget, conversations, issued traces) unless `APP_DATABASE_URL` points at Postgres (12.2) |
| `ui` | container, target `ui` | 127.0.0.1:8080 | `/run/secrets` | `/tmp` (tmpfs): NiceGUI's per-tab storage |
| Langfuse | on the host, its own setup | 3000 | | |

- The UI talks to the API only over HTTP and SSE, against [`contracts/openapi-v1.json`](../contracts/openapi-v1.json).
- The API serves its own collection, `SERVE_COLLECTION` (`codegraph_serve`), and never the evaluation's `QDRANT_COLLECTION`.
- A **serving bundle** (`data/serve/<repo>-<commit7>/`) holds the commit's chunks, code graph and indexed source files, each with a SHA-256 in `manifest.json`.

## Bootstrap a machine

Needs Docker, uv, a running Langfuse, and `.env` with the provider keys (`.env.example`).

```bash
docker compose up -d qdrant
uv run codegraph serve init --dry-run   # what it would write, and the index's price
uv run codegraph serve init             # secrets, the served index, the checks
docker compose up -d --build
docker compose ps                       # all three "healthy"
```

Open http://127.0.0.1:8080.

**What `serve init` does.** Each step is safe to run again.

1. **Secrets.** It writes the missing files in `./secrets/` (see [secrets/README.md](../secrets/README.md)) and never overwrites one:
   - the five provider keys, copied from `.env`;
   - a generated UI key, whose entry it adds to `app_api_keys`;
   - the UI's storage secret.
2. **The served index.** If `SERVE_COLLECTION` already matches a bundle, there is nothing to do. Otherwise it uses the bundle (`--bundle DIR`, or the only one in `data/serve`):
   - with a snapshot, it restores it (free);
   - without one, it builds the collection from the bundle's chunks. The build is priced first, and costs nothing when the vectors are in `data/cache`. It runs only with `--yes` if it costs anything. `--force` replaces an existing collection.
3. **Checks.** Qdrant, the served index, Langfuse, Anthropic, Voyage (embed and rerank) and Jev.

**No bundle yet?** Make one from a collection:

```bash
uv run codegraph index --rebuild --at 0124309 --collection codegraph_serve   # from the cache
uv run codegraph serve bundle --collection codegraph_serve --release 0.165.2 [--snapshot]
```

`--snapshot` adds a Qdrant snapshot, so another machine restores the index without paying to embed it.

## Day to day

```bash
scripts/dev.sh up                 # start everything, wait until healthy, run the doctor
scripts/dev.sh pause              # stop it, keeping all data (Langfuse only with --langfuse)
docker compose ps
docker compose logs -f api        # JSON, one access line a request
uv run codegraph doctor           # serve-index and serve-api are the serving checks
docker compose down               # volumes are kept
```

- **Health:** `/healthz` is liveness (200 while the process runs).
- **Readiness:** `/readyz` is 200 only when Qdrant, the collection, the bundle and the graph are all usable; otherwise 503 with the failing checks. It needs no key and shows no detail beyond short reasons.

## Settings

Set in `.env` for a local `uv run codegraph serve api`. Under Compose, `docker-compose.yml` sets them in the `api` service's `environment`; only `SERVE_COLLECTION`, `APP_DAILY_BUDGET_USD` and `APP_LOG_LEVEL` are passed through from your shell or `.env`. **Secrets are files only** in Compose: an environment variable would win over the file and show in `docker inspect`.

| Setting | Default | What it does |
|---|---|---|
| `APP_API_KEYS` | `[]` | JSON list of `{id, sha256, kind}`. Kind `client` asks; `ui` asks for end users (`X-End-User`); `metrics` reads `/metrics` only. In Compose, the secret file `app_api_keys`. |
| `APP_AUTH` | `on` | `off` is refused unless `APP_HOST` is loopback. |
| `APP_HOST`, `APP_PORT` | `127.0.0.1`, `8000` | Where uvicorn binds; the image sets `0.0.0.0`. `::` takes both IPv6 and IPv4 (12.9). |
| `APP_RATE_LIMIT_PER_MINUTE` | 10 | Runs a minute per key, or per end user of a `ui` key. |
| `APP_DAILY_BUDGET_USD` | 1.0 | The day's spend cap (UTC days), summed from runs and condenser calls and kept in `app.sqlite`, so a restart does not reset it. |
| `APP_RUN_COST_RESERVE_USD` | 0.02 | A run is admitted only while today's spend plus this reserve fits under the cap. |
| `APP_MAX_CONCURRENT_RUNS` | 4 | Agent runs at once, one thread each. |
| `APP_MAX_QUEUED_RUNS`, `APP_QUEUE_TIMEOUT_S` | 8, 15 | Runs waiting for a slot, and for how long; past either, 503 `overloaded` with `Retry-After`. |
| `APP_RUN_TIMEOUT_S` | 120 | An answer's deadline (504 `run-timeout`). The run's thread still finishes, so its trace and spend are recorded. |
| `APP_INDEX_POLL_S` | 30 | How often the index watcher reads the collection. |
| `APP_SHUTDOWN_GRACE_S` | 30 | How long shutdown waits for running answers (inside uvicorn's 45 s and Compose's 60 s). |
| `APP_MAX_BODY_BYTES` | 16384 | Request body cap, chunked bodies included (413). |
| `APP_CORS_ORIGINS` | empty (CORS off) | Comma-separated origins for a browser client that calls the API directly. |
| `APP_DOCS` | true | `/docs` and `/redoc`; turn off on an exposed deployment. |
| `APP_LOG_LEVEL` | `info` | Lower case: `debug`, `info`, `warning`, `error`. |
| `APP_LOG_QUESTIONS` | false | Puts questions in the access log; off by default (questions may hold personal data). |
| `APP_LANGFUSE_ENVIRONMENT` | `production` | The Langfuse environment the app's traces go to (the evaluation uses `development`). |
| `APP_DATABASE_URL`, `APP_DATABASE_SCHEMA`, `APP_DB_HEARTBEAT_H` | unset, `codegraph`, 24 | 12.2: the API's store in Postgres (secret file `app_database_url`), its schema (must exist), and the hours between heartbeat reads. Unset: SQLite on the cache volume. |
| `APP_USER_AUTH` | `off` | 12.3: `on` makes a `ui` key run and read only for a signed-in person (`X-User-Session`); `/v1/index` stays open to it. |
| `APP_ADMIN_EMAIL`, `APP_PUBLIC_URL` | unset, `http://127.0.0.1:8080` | The admin (created approved at startup) and the UI's address, which links point at. |
| `APP_MAX_USERS`, `APP_MAX_PENDING`, `APP_DEFAULT_BUDGET_USD` | 10, 50, 0.30 | Approved users (the admin not counted), waiting requests, and a new user's budget. |
| `APP_RUN_RESERVE_USD` | 0.03 | 12.4: held from a signed-in user's budget while their run is in flight, then replaced by its cost; also the charge when a cost is unknown. Raise it with a dearer answer model. |
| `APP_APPROVAL_LINK_TTL_H`, `APP_SIGNIN_LINK_TTL_MIN`, `APP_SESSION_TTL_D` | 168, 30, 30 | Magic-link and session lifetimes. |
| `APP_PUBLIC_PER_IP_HOUR`, `APP_PUBLIC_PER_EMAIL_DAY` | 5, 3 | Limits on the public routes, per visitor IP (`X-Client-IP` from a `ui` key) and per address. |
| `EMAIL_BACKEND`, `EMAIL_FROM`, `RESEND_API_KEY` | `log`, unset, unset | 12.5: `resend` sends through Resend, from a sender on a domain verified there (the key best as the secret file `resend_api_key`). `log` only writes the message, link included, to the log, and is refused with `APP_USER_AUTH=on` and a public `APP_PUBLIC_URL`. |
| `APP_CONVERSATION_TTL_H` | 24 | How long a conversation lives. |
| `APP_CONVERSATION_MAX_TURNS` | 20 | Turns per conversation (409 `conversation-full`). |
| `APP_CONVERSATION_WINDOW` | 3 | Earlier turns the condenser sees. |
| `CONDENSE_LLM_MODEL`, `_EFFORT`, `_THINKING`, `_MAX_TOKENS` | Haiku 5.5, low, disabled, 1024 | The follow-up condenser (`condense-v3`). |
| `SERVE_COLLECTION` | `codegraph_serve` | The served collection; `QDRANT_COLLECTION` is refused. |
| `SERVE_BUNDLE_DIR` | `DATA_DIR/serve` | Where bundles are. |
| `SERVE_BOOTSTRAP`, `SERVE_BUNDLE_URL`, `SERVE_BUNDLE_SHA256`, `SERVE_FETCH_TOKEN` | `off`, unset | 12.9: `on` makes `serve api` first fetch the pinned archive (`codegraph serve pack`) and restore its snapshot, when this machine does not hold that index yet. It replaces the served collection if that is another index. |
| `QDRANT_API_KEY` | unset | 12.9: the key of a Qdrant that wants one (secret file `qdrant_api_key`). |
| `SECRETS_DIR` | unset | A folder with one file per secret (`/run/secrets` in Compose). |
| `LANGFUSE_PUBLIC_URL`, `LANGFUSE_PROJECT_ID` | empty | The base of trace links for browsers (Compose: `http://localhost:3000`); the project id skips a lookup. |

The answer model and every agent setting keep the evaluated defaults (D\*, Haiku 5.5). Changing them changes the served agent away from what the gate checks.

## Update the served release

The index watcher swaps in a new commit's bundle **without a restart**:

```bash
uv run codegraph index --update --to 0.168.1 --collection codegraph_serve --dry-run   # price
uv run codegraph index --update --to 0.168.1 --collection codegraph_serve
uv run codegraph serve bundle --collection codegraph_serve --release 0.168.1
```

What callers see along the way:

1. **During the update:** `/readyz` and `/v1/index` say `updating`, and runs get 503 `index-updating` with `Retry-After`.
2. **After the update, before the bundle is written:** the collection names a commit with no bundle yet, so the state is `unavailable` ("no serving bundle for ...") for a few seconds.
3. **Once the bundle exists:** at the next poll the watcher loads it and serves the new commit. Requests already running finish on the old state.

A crashed update resumes when you run the same command again. Old bundles can be deleted once nothing serves them. Scheduled updates are not set up (below).

**Not yet exercised live:** this flow is covered by unit tests only, because 10.13 was deferred.

## Keys

- **Add a key:**

  ```bash
  uv run codegraph serve key --id NAME --kind client     # or ui, or metrics
  ```

  It prints the key once, and its entry. Add the entry to the JSON list in `secrets/app_api_keys` (or `APP_API_KEYS`), then recreate the API so it reads the file again:

  ```bash
  docker compose up -d --force-recreate api
  ```

  `restart` is not enough when an editor replaced the file, because a single-file bind mount keeps the old one.
- **Revoke a key:** remove its entry and recreate the API the same way.
- **Rotate the UI's key:** delete `secrets/ui_api_key` and its entry in `secrets/app_api_keys`. Run `uv run codegraph serve init`, then:

  ```bash
  docker compose up -d --force-recreate api ui
  ```

- **Rotate a provider key:** update `.env`, delete the matching file in `secrets/`, run `serve init`, then recreate the API.
- **Rotate the UI's storage secret:** delete `secrets/ui_storage_secret` and run `serve init`. This also resets every visitor's identity and per-visitor rate limits.

Keys are stored only as SHA-256 digests and compared in constant time. The access log carries the key's id, never the key.

## People

The signed-in admin (`APP_ADMIN_EMAIL`) has `/v1/admin/...`; from a terminal, `codegraph users` does the same on the app's own store. A user is named by email or by number:

```bash
uv run codegraph users list
```

- **Requests:** `approve WHO`, `reject WHO`. **Without a request:** `invite EMAIL [--budget USD]`.
- **Access:** `revoke WHO` (at once), `restore WHO`, `resend WHO` (a new link), `delete WHO` (their data too, no undo).
- **Money:** `budget WHO --add USD`, `--set USD` or `--reset-spent`; `ledger WHO` lists every change.
- **Email:** `test-email [ADDRESS]` checks sending. A user whose last email failed shows why in `list`.

The same is at `/admin` in the UI, for the signed-in admin.

**The UI's side:** sign-in needs `UI_STORAGE_SECRET`, which signs the cookie that names a visitor's storage; their session is kept there, on the UI's disk (`NICEGUI_STORAGE_PATH`), never in the browser. Behind a proxy with HTTPS, set `UI_SECURE_COOKIE=on` and `UI_CLIENT_IP_HEADER` to the header the proxy writes the visitor's address in. Leave that empty with no proxy: a visitor could write the header themself.

**Selected examples:** visitors who have not signed in see the headline and six unedited answers of the final release run, labelled as chosen from the best. The headline is worked out from the saved run of 90 common questions (`HEADLINE_RUN`). Its link goes to `UI_RESULTS_URL`: while the repository is private a visitor gets a 404 there, so set it empty on the `ui` service to hide the link. They are in `src/codegraph/api/examples.json`, written by `uv run codegraph serve examples` (free) from the run named in `codegraph.api.examples`. After a new release run, point `RUN_PATH` at it and run the command again; a test fails while the two differ.

At most `APP_MAX_USERS` users have a place, the admin not counted. The command needs the store to exist already: start the API once first.

## The budget

- **Per user (12.4):** a signed-in user has a budget of their own. A question needs `APP_RUN_RESERVE_USD` free, else 403 `user-budget-exhausted` (with `remaining_usd`); a second question while one runs gets 409 `run-in-progress`. The `ledger` table has every charge.
- **A run whose cost is unknown costs its user the whole reserve.** If the log says "a run's cost is not known", a model has no entry in `LLM_PRICES_PER_MTOK` (most likely `jev-latest` moved to a new version): add it and restart.
- **The daily cap is global.** Past it, runs get 429 `budget-exhausted` with `Retry-After` until midnight UTC.
- **To raise it:** set `APP_DAILY_BUDGET_USD` in `.env` (Compose reads it there), then recreate the API:

  ```bash
  docker compose up -d --force-recreate api
  ```

  Today's spend is kept.
- **To see it:** `codegraph_spend_today_usd` and `codegraph_budget_left_usd` in `/metrics`.

## Public demo
`https://codegraph.autofiy.app` runs on Railway (project `codegraph-demo`), with Supabase, Resend and
Langfuse Cloud. The whole setup, with every variable, is [deploy/railway.md](../deploy/railway.md).

| To do | How |
|---|---|
| Let someone in, change a budget, revoke | `/admin`, signed in with the admin's address |
| See what a question did and cost | the answer's **Trace** tab (admin only), or Langfuse Cloud → Tracing, environment `production` |
| Look at the data | Supabase → Table Editor, schema **`codegraph`** (not `public`). Read only: changes belong on `/admin`, which also keeps the history, the sessions and the emails right |
| Read the logs | Railway → the service → **Logs**; the API writes one line a request |
| Stop all spending | Railway → `api` → set `APP_DAILY_BUDGET_USD` to `0` and deploy: every question is refused, the site stays up |
| Undo a bad deploy | Railway → the service → **Deployments** → an earlier one → **Rollback** |
| Put a backup back | "`db-backup`" in deploy/railway.md; stop `api` first |

- **A deploy** follows every push to the trigger branch. It takes the site down for about a minute
  and signs everyone out.
- **An email "a model has no price"** means Jev's alias moved: add the new model to
  `LLM_PRICES_PER_MTOK` and deploy `api`. Until then each question costs its user $0.03.
- **Dates to keep:** `SERVE_FETCH_TOKEN` expires 2027-12-22, 22:00 UTC (midnight in Israel). Every nightly update needs it, and a start
  on an empty volume. An expired one makes the update fail and go back.
- **Limits:** 10 users, $0.30 each, $1 a day in all, one question at a time for each user, 5 access
  or sign-in requests an hour from one address (a whole household shares one).

### Known deployment issues
Recorded on 2026-12-24, not fixed. Details: [eval-02](stages/eval-02-honest-scoring.md), "For later work on deployment".

- **`api` deploys from `main` without waiting for CI**, because the nightly update and Railway's Wait for CI would
  block each other. Merge only when the pull request's checks are green.
- **Every deploy of `ui` signs all users out**: its sessions are kept in the container.

### The nightly update
`.github/workflows/nightly-index.yml` asks at 05:07 in Israel whether FastAPI has a release newer than
the served one, and stops there at no cost when it has not. Otherwise it runs
`codegraph serve nightly` (`codegraph.serving.nightly`): update the live index, unpack and restore the
new archive, search it, publish it as a release of this repository, change Railway's
`SERVE_BUNDLE_URL` and `SERVE_BUNDLE_SHA256`, and wait until `https://codegraph.autofiy.app/status`
names the new release. If it does not, the old pin goes back. The admin gets an email about a change
or a failure, and none on a quiet night. The API is down for a moment; nobody is signed out.

- **By hand:** GitHub → **Actions → Nightly index update → Run workflow**. `try` prices the update and
  changes nothing, `update` does it, `retry` switches to an archive that did not go live before.
- **"live X, newest Y: held"** in the log: Y's archive was published but the site did not start on it.
  The schedule leaves it alone, so a bad archive cannot take the site down every night. Read the
  failed run's log and the `api` log on Railway, then `retry`. To build it again, delete the
  release `index-fastapi-Y` and its tag first.
- **Over the cost limit** (`NIGHTLY_MAX_COST_USD`, $0.25): usually a new `CHUNKER_VERSION`, which means a
  full build (about $0.41). Raise the limit in the workflow for one run.
- **"does not say the site serves X":** open `/status`. The job needs it to check its own work, so it does
  not start while the site is away.
- **"Railway holds the deployment until GitHub's runs end":** turn off **Wait for CI** on `api` (Settings,
  Source), then run `retry`.
- **"THE SITE MAY BE DOWN":** set both variables on Railway's `api` back by hand. A release's SHA-256
  is on its GitHub release page; its address is found as in deploy/railway.md, section 3.
- **Stop it:** GitHub → **Actions → Nightly index update → ⋯ → Disable workflow**.
- **It may stop by itself.** In a public repository GitHub disables scheduled workflows after 60 days
  without repository activity. It does not say what counts, so do not rely on the job's own releases:
  look at the Actions page now and then, and press **Enable workflow** if it was disabled.
- The evaluation stays on 0.165.2. The site says so whenever it serves another release.

## Metrics and traces

- **Metrics:** Prometheus text at `/metrics`, for a `metrics` key. Nothing scrapes it yet.

  ```bash
  curl -s -H "Authorization: Bearer $METRICS_KEY" http://127.0.0.1:8000/metrics
  ```

  | Metric | What it counts |
  |---|---|
  | `codegraph_http_requests`, `codegraph_http_request_duration_seconds`, `codegraph_problems` | requests by route and status, latency, problems by kind |
  | `codegraph_runs`, `codegraph_run_duration_seconds`, `codegraph_runs_in_flight`, `codegraph_runs_waiting`, `codegraph_run_cost_usd` | agent runs by status and route, slots, cost |
  | `codegraph_condensations`, `codegraph_condense_cost_usd` | follow-ups condensed or passed through |
  | `codegraph_spend_today_usd`, `codegraph_budget_left_usd` | the budget |
  | `codegraph_index_state`, `codegraph_index_info` | `ready`, `updating` or `unavailable`, and the commit and release served |
  | `codegraph_trace_export_failures`, `codegraph_trace_link_failures` | Langfuse trouble (answers are still served) |

- **Traces:** in Langfuse, environment `production`.
  - Each run is one trace with an `agent.run` root, and each condenser call is a short trace of its own, in the conversation's session.
  - A trace's `user_id` is the key's id, and its metadata holds the end user of a `ui` key.
  - Answers carry the trace link (`LANGFUSE_PUBLIC_URL`), and `POST /v1/feedback` scores a trace issued to the same caller.
- **Logs:** JSON lines on stdout, rotated by Docker (10 MB × 3). Every request has an `X-Request-ID`, echoed in its problem responses and its log lines.

## Troubleshooting

Start with `uv run codegraph doctor` and `docker compose logs api`.

| Symptom | Likely cause | What to do |
|---|---|---|
| The API exits at start: "APP_API_KEYS has no client or ui key", or "APP_AUTH=off with APP_HOST=..." | `app_api_keys` empty or missing; `APP_AUTH=off` on a non-loopback host | `serve init`, or add a key |
| The API exits at start: a validation error on a setting | a bad value, for example `APP_LOG_LEVEL=INFO` | fix the value (lower case for the log level) |
| The API exits at start: "unable to open database file" | `/data/cache` not writable (no volume) | mount the `api_data` volume (Compose does) |
| `/readyz` 503, `collection` failing | `SERVE_COLLECTION` missing in Qdrant | `serve init` |
| `/readyz` 503, `bundle` failing; "no serving bundle for ..." | no bundle for the commit the collection is at | `serve bundle --collection codegraph_serve` |
| "... does not match the manifest" | a bundle file changed after it was written | write the bundle again (`--force`) |
| 503 `index-updating` | an `index --update` is running or crashed midway | wait, or run the same update again |
| 401 `unauthorized` | no key, a wrong key, or a revoked one | check the `Authorization: Bearer` header |
| 403 `forbidden` | a `metrics` key on `/v1`, or a `client` key on `/metrics` | use the right kind |
| 429 `rate-limited` / `budget-exhausted` | per-caller limit / the day's cap | wait for `Retry-After`, or raise the setting |
| 503 `overloaded` | all run slots busy and the queue full | retry after `Retry-After`; raise `APP_MAX_CONCURRENT_RUNS` only with the CPU and API quotas for it |
| 504 `run-timeout` | an answer passed `APP_RUN_TIMEOUT_S` | check the trace for the slow step |
| Answers without trace links; `codegraph_trace_export_failures` rising | Langfuse unreachable from the container | check `http://host.docker.internal:3000` from the API container, and the Langfuse keys |
| The UI's banner says "The API is not reachable." or "Index unavailable: ..." | the API is down, or up but unready | `docker compose ps`, then the API's readiness |
| The UI's fonts look plain | the visitor's browser cannot reach Google Fonts | expected offline; system fonts are used |

## Swapping the UI

The UI is a thin client, and any other client can replace it with no backend change.

- **The contract.** It is [`contracts/openapi-v1.json`](../contracts/openapi-v1.json): JSON bodies, `application/problem+json` errors, and the SSE event names and payloads (`progress`, `condensed`, `answer`, `error`) under `x-sse-events`. CI fails when the app's document differs from the committed one. A breaking change needs `/v2`.
- **Keep the key server-side.** A replacement (for example Next.js) should call the API from its server (route handlers), holding a `ui` key. It sends each visitor's opaque id as `X-End-User`, so rate limits, conversations and feedback stay per visitor. The browser never sees the key.
- **Calling the API from the browser instead** needs `APP_CORS_ORIGINS` and a per-user credential in front of the API, which this service does not provide.
- **Tests.** Validate the new client's fakes against the contract, as `ui/tests/test_contract.py` does.

## Security model and review (10.14)

**The model:**
- every `/v1` route needs a key;
- a `ui` key acts for end users, who own their conversations and traces (by the key's id plus `X-End-User`);
- `/v1/source` serves only files the bundle's manifest lists, at checked relative paths;
- model output and source files are rendered sanitized in the UI (`ui.markdown` with DOMPurify, and escaped HTML in the source panel);
- secrets are files, never in images, environment, logs or responses;
- containers run read-only, unprivileged and without capabilities, on loopback ports.

**The review of the branch (2026-12-21)** found no high-confidence vulnerability. Two smaller points were fixed:
- **Ownership by the visitor, not the key.** Conversations and feedback were owned by the key alone, so every visitor of the UI shared ownership. Conversation ids are 128-bit random and never shown, but ownership is now the key's id plus `X-End-User` (a test checks it).
- **No unexpected exception text in responses.** The text of an unexpected exception while loading the index was shown to callers with a key in `/v1/index` and 503 problems. Now only our own operator errors keep their message. Other exceptions show their kind, and the log keeps the rest (a test checks it).

**Checked and sound:**
- the key check and `APP_AUTH=off`;
- key kinds and `X-End-User` validation;
- path handling in `/v1/source` and bundles;
- SQL (parameters only);
- no shell or untrusted deserialization;
- XSS in the UI (sanitized markdown, escaped source, ECharts data only as values, link schemes checked);
- error bodies, logs, headers and CORS;
- no SSRF (no outbound URL from request input);
- container settings, and CI (no `pull_request_target`, no secrets).

**The review of the public demo (12.12, 2026-12-22)** left no high-severity finding open. What it changed:
- access and sign-in requests take a second for every address, so their time does not say who has access;
- the per-IP limit counts an IPv6 network (/64) as one, and access requests no longer use up a person's sign-in links;
- the UI sends `Strict-Transport-Security` (with `UI_SECURE_COOKIE=on`) and a `Content-Security-Policy`.

`orjson` 3.13.0 and `pillow` 13.0.0 have published advisories and no fixed release (2026-12-22). A visitor's input does not reach the affected code; upgrade both when a fix is out (`uvx pip-audit` on the exported lock).

## What is still not production
This is about the Compose stack on one machine; the public demo above has TLS, sign-in, Postgres and backups.

- **TLS and a reverse proxy.** Both ports bind to loopback, with no TLS. An exposed deployment needs:
  - a proxy that terminates TLS;
  - `APP_USER_AUTH=on` (without it, anyone who reaches the UI asks with its key);
  - `FORWARDED_ALLOW_IPS` set to the proxy;
  - `APP_DOCS=false`.
- **One replica.** The rate limits, run slots and queue are in one process. The budget, conversations and issued traces are in one SQLite file on one volume. More replicas would need a shared store (for example Redis or Postgres) and sticky or shared conversations.
- **No registry or deploy target.** CI builds, scans and smoke-tests the images but pushes nothing (D10).
- **No scheduled index updates** for this stack: updating the served release is the manual three-command flow above. The public demo has the nightly update.
- **Not exercised end to end** (10.13, deferred): a judged run through the API, a live update while serving, a load test, and failure drills against the containers. These are covered by unit tests only.
- **Metrics are not scraped and nothing alerts.**
- **No names file, here or on the public demo.** The agent looks up the code names of a question in FastAPI's code graph. For names of Starlette and Pydantic it could also read a file built by `codegraph graph dependencies`, but a serving bundle cannot carry it. Without it, the answer says that such a name "may come from" those libraries ([what that changes](results.md#the-last-change-to-the-agent)).
- **Backups.** The served index can be rebuilt from a bundle, but this stack's `app.sqlite` (today's spend, conversations) is not backed up. The public demo's Postgres is, nightly (`deploy/backup.sh`).
