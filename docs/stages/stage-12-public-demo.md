# Stage 12: Public production demo and deployment

**Status:** Planned (2026-12-21), **waiting for the user's review and approval** of the decisions (D1–D14) and the sub-tasks. Nothing is implemented, provisioned or deployed. Branch `stage-12-public-demo`, from `main` after PR #12 (Fix 1 and Eval 1). Documentation and portfolio packaging moved to Stage 13 unchanged.

## Goal
Run the existing CodeGraph RAG application (the Stage 10 API and UI, serving the evaluated agent D\*) as a **live public demo** on the Internet, for **at most 4 approved users**, at low cost:

1. A visitor enters an email address to request access.
2. The owner (the admin) gets an email notification.
3. The admin approves or rejects the request.
4. An approved user gets a personal magic link that signs them in.
5. Each approved user has a budget, **$0.30 by default**, enforced on the backend.

The admin can list users and requests, approve or reject, see each user's spend and remaining budget, add to or reset a budget, invite someone directly, and revoke access.

**Constraints (the user's, 2026-12-21):**
- All authentication, access control and budget logic lives in the FastAPI service. NiceGUI stays a thin HTTP/SSE client of the committed contract (Stage 10's D13).
- No over-engineering: this is a demo for four people, not a SaaS product. Reuse what Stage 10 built.
- The agent does not change. The served agent stays the gated D\* (Haiku 5.5 answering), so `codegraph eval gate` stays green without a fresh `eval release` run. (Checked: `recorded_settings` holds only agent settings, none of the `APP_*` ones.)

## Done when
1. The demo is reachable at `https://<domain>` with a valid TLS certificate. Only ports 80 and 443 (and SSH by key) are open. The API, Qdrant and the database are not reachable from the Internet.
2. The full flow works on the live stack: request → admin email → approve → user email → magic link → signed in → a question answered with citations → the remaining budget goes down. Reject, revoke and a direct invitation also work.
3. A user can never spend more than their budget plus at most one run's overshoot, also under concurrent requests (unit tests drive parallel asks). A drill on the live stack with a $0.01 budget is refused cleanly.
4. User data (users, sessions, budgets, the ledger, conversations) is in managed Postgres (Supabase) and survives rebuilding the VM.
5. Production traces go to Langfuse Cloud, environment `production`. The evaluation keeps the self-hosted Langfuse.
6. CI is green (lint, tests, contract, images, gate). `docs/serving.md` has a "Public demo" runbook. A security review of the branch finds no open high-severity issue.

## Current state: what exists and what is missing
Checked on `main` at 9b92549 (2026-12-21).

| Component | How it works today | Local or deployable | What has to change |
|---|---|---|---|
| **FastAPI API** (`codegraph.api`) | API keys (SHA-256, kinds `client`, `ui`, `metrics`), per-caller rate limit, a **global** daily budget, run slots and queue, deadlines, an index watcher, JSON logs, `/metrics`, `/healthz`, `/readyz`. A `ui` key acts for anonymous visitors named by `X-End-User`. Image `codegraph-api` (644 MB, non-root, read-only root). Memory in use 452 MB. | Deployable as an image. Binds to loopback in Compose. Has no notion of a *person*. | Users, access requests, magic links, sessions, roles (admin), a **per-user** budget with reservations, admin endpoints, email sending, a Postgres store. Contract v1 grows (additive). |
| **NiceGUI UI** (`ui/`) | A separate uv project. Holds a `ui` key server-side and sends each tab's opaque id as `X-End-User`. One page: ask, answer with citations, graph view, route, trace link, follow-ups. Memory 79 MB. | Deployable as an image. **Has no login**: anyone who reaches it can ask (the runbook says so). | A public landing page (what it is, request access, sign in by email, example answers), a magic-link landing page, the user's session in `app.storage.user`, the remaining budget, an admin page. All decisions stay in the API. |
| **Qdrant and the index** | `qdrant/qdrant:v1.20.3` in Compose, volume `qdrant_storage`. The app serves its own collection `codegraph_serve` (10,160 points, 2 dense 1024-d and 2 sparse vectors). Memory with both collections 335–567 MB. | Deployable (it is a container). The eval collection stays on the laptop. | Nothing in the code. On the server: restore `codegraph_serve` from the bundle's snapshot ($0) and keep Qdrant off the public network. A memory limit in the production overlay (the bit-exact test that forbade one runs only on the laptop). |
| **Serving bundle** (`data/serve/fastapi-0124309`, 39 MB) | Chunks, code graph, 1,358 source files, SHA-256 manifest. Mounted read-only. `serve init` restores a snapshot or rebuilds the collection from the cache. | Portable: copy it (and an optional snapshot) to any machine. | Copy it to the server with `rsync`. Make the snapshot (`serve bundle --snapshot`) so the server does not pay to embed. |
| **Model dependencies** | Anthropic (Haiku 5.5: answer, planner, writer, condenser, fallback decider), TypeSafe Jev (decisions), Voyage (voyage-code-4 for the query, rerank-3). The Voyage tokenizer is baked into the image (`HF_HUB_OFFLINE=1`). No local models. | Deployable: all are HTTPS APIs. Keys are Compose secret files. | Nothing in the code. The user sets **provider-side spend limits** on the keys used by the demo (a second fuse behind the app's budgets). |
| **SQLite and local files** | `app.sqlite` on the `api_data` volume: `spend` (global, per UTC day), `conversations`, `turns`, `issued_traces`. Caches: `embeddings.sqlite`, `rerank.sqlite`, `decider.sqlite` (same volume). | Works on one VM. **Not backed up**: lost with the VM or the volume. | App data moves to Postgres (D3). The caches stay SQLite on the volume: they are caches, and losing them costs cents. |
| **Langfuse** | Self-hosted on the laptop (`localhost:3000`), project `graphRAG`. The app writes to environment `production`, the evaluation to `development`. Answers link to traces with `LANGFUSE_PUBLIC_URL`. | **Local only.** A server cannot reach the laptop, and visitors cannot open the links. | Production traces go to **Langfuse Cloud** (Hobby, free). Trace links are shown to the admin only. The evaluation stays on the self-hosted instance. |
| **Provider keys and configuration** | `.env` for development; secret files in `./secrets/` written by `serve init`; settings in `docker-compose.yml`. | Deployable. | New secrets: the database URL, the email provider's key, the token signing secret. New settings: public URL, admin email, user cap, default budget, reserve. A production Compose overlay instead of editing the dev file. |
| **Email** | None. | Missing. | An `EmailSender` (Resend in production, a log backend for development, a fake for tests) and four plain messages. A sending domain verified with SPF and DKIM. |
| **Hosting, domain, HTTPS** | None. Ports bind to `127.0.0.1`. No TLS, no proxy, no registry. CI builds, scans and smoke-tests images but pushes nothing. | Missing. | One small VM, a domain, Caddy for TLS (Let's Encrypt), a firewall. Images built on the VM from the git checkout (no registry needed). |

**Also still open from Stage 10** (the runbook's "What is still not production"): one replica only (fine for this demo), metrics not scraped, nothing alerts, 10.13's checks on the real stack deferred. Stage 12 does not reopen 10.13. Its go-live check (12.11) does run the real stack end to end, but not the judged parity run.

## Recommended architecture

```
 visitor ──HTTPS──▶ Caddy (TLS, Let's Encrypt) ──▶ ui (NiceGUI) ──HTTP──▶ api (FastAPI) ──▶ qdrant
                    one Hetzner VM, Docker Compose, ports 80/443 only        │   │
                                                                             │   ├──▶ Anthropic, Jev, Voyage
                                                                             │   ├──▶ Resend (email)
                                                                             │   └──▶ Langfuse Cloud (traces)
                                                                             └──TLS──▶ Supabase Postgres (users, budgets, ledger, conversations)
```

- **One VM runs the Stage 10 Compose stack** plus Caddy. Only Caddy publishes ports. The UI calls the API on the Compose network, so the API is never public: its keys and admin endpoints are not on the Internet.
- **The API owns every rule.** The UI forwards the visitor's session token. The API resolves it to a user and decides (auth, role, budget, caps).
- **App data in Supabase Postgres**, used as a plain database only (no Supabase Auth, no Data API). Caches stay on the VM.

### Options compared

**Hosting the API and UI.** Needs about 1.1 GB in use (API 452 MB, Qdrant about 400–570 MB, UI 79 MB, Caddy about 30 MB), persistent volumes and long-lived WebSockets (NiceGUI).

| Option | Monthly | Fit |
|---|---|---|
| **Hetzner Cloud CX23** (2 vCPU, 4 GB, 40 GB, x86, Germany/Finland) | **about €6** (€5.49 + €0.50 IPv4) | **Recommended.** Runs the existing Compose stack unchanged, with room to spare. x86 like CI's images. Backups +20% (optional). If CX23 is out of stock, use CAX11 (ARM, about €6.50 with IPv4; images built on the VM, Qdrant has arm64 images). |
| Render, Railway, Fly.io (PaaS) | about $15–25 for three services with enough memory and a volume | More moving parts (three services, a private network, volumes), and free tiers sleep or are too small (512 MB < the API's 452 MB plus headroom). No reuse of the Compose file. |
| Google Cloud Run (scale to zero) | low | NiceGUI needs sticky WebSocket sessions; the API keeps in-process state (slots, rate limits, the index watcher). A redesign. |
| Oracle Cloud Always Free (ARM) | $0 | Free, but capacity is often unavailable and idle instances can be reclaimed. A risky base for a public demo. |

**Database (the user's question: Supabase Free instead of SQLite).** **Supabase Free is suitable, and recommended** for the app's data (D3):
- 500 MB database per project; this demo needs well under 10 MB.
- Postgres gives atomic conditional updates and row locks for the budget, with no single-process assumption.
- The data lives off the VM, so the VM can be rebuilt or replaced without losing users or budgets.
- Supabase Studio is a convenient read-only view of users and the ledger. Writes go through the API only, so the rules hold.

Caveats, each with a mitigation:
- **Free projects pause after about a week without database activity.** The API runs a small heartbeat query daily (a few requests a day count as activity), and `doctor` reports a paused project.
- **The Free plan has no automatic backups.** A nightly `pg_dump` from the VM, keeping 7 days, is enough for this data.
- **Exposure.** Supabase exposes the `public` schema through its Data API by default. The app's tables go in a private schema (`codegraph`) that is not exposed, the Data API is turned off, and the app connects with a dedicated role over TLS.
- **Connectivity.** Direct connections are IPv6; Docker on the VM reaches Supabase through the IPv4 **session pooler** (port 5432), in the same region as the VM (Frankfurt, `eu-central-1`, a few ms from Hetzner's German sites).

SQLite would also work on one VM, and it stays as the store for development and unit tests (one store interface, two backends, one contract suite, the same pattern as the `Decider`). It is not recommended in production because the data would live and die with one VM volume, with no backups.

**Qdrant: Cloud or self-hosted.** **Self-host on the VM (D5).**
- **Qdrant Cloud Free** (1 GB RAM, 0.5 vCPU, 4 GB disk) would hold the collection. But a free cluster is **suspended after a week of inactivity and deleted after four weeks** unless reactivated, which is a poor fit for a demo that may sit idle. Each run also makes several searches, and each would cross the Internet.
- **Self-hosted** is what Compose already runs, costs nothing extra, stays on the private network, and restores from the bundle's snapshot for $0.

**Email: Resend (D6).** Free: 3,000 emails a month, 100 a day, sending paused (never billed) past them. A simple HTTP API called with `httpx` (no SDK needed), and domain verification by DNS (SPF, DKIM). This demo sends a few dozen emails a month.
- Alternatives: Postmark, Brevo, Amazon SES (needs sandbox approval).
- Gmail SMTP with an app password is not recommended: it ties the demo to a personal account, and deliverability is worse.

**Domain and HTTPS (D7).**
- A domain from Cloudflare Registrar or Porkbun, about **$10–12 a year**. It is needed anyway, to send email from a verified domain.
- DNS at Cloudflare (free), DNS-only records.
- **Caddy** in the Compose overlay gets and renews Let's Encrypt certificates automatically, with a Caddyfile of a few lines.
- A Cloudflare Tunnel is a valid alternative (no open ports at all), but adds a component and an account dependency. Not needed here.

**Langfuse and internal services in production (D8).**
- **Production traces go to Langfuse Cloud, Hobby plan** (free: 50k units a month, 30 days of data, 2 seats, EU region).
- Estimate: a run is one trace with about 15–30 observations, so 4 users × about 100 questions a month is about 6–12k units, well inside the free plan.
- The self-hosted Langfuse on the laptop stays for evaluation (`development`). The server cannot reach the laptop, and self-hosting Langfuse v3+ needs Postgres, ClickHouse, Redis and object storage, too heavy for a 4 GB VM.
- **Trace links are shown to the admin only**: other users cannot open Langfuse anyway.
- **Internal services stay internal.** Qdrant, the API and `/metrics` publish no host ports in production. The admin works over SSH (`docker compose exec api codegraph users ...`) or through the admin page.
- A free uptime monitor (for example UptimeRobot or Better Stack) on the UI's public health path is optional.
- Logs stay `docker compose logs` (JSON, rotated).

### The budget: enforcing $0.30 a user on the backend (D9)
**What counts.** Every model-related cost of a user's request:
- the agent run: Anthropic (answer, graph planner, query writer, fallback decider), Jev decisions, and Voyage query embedding and rerank, as the agent already sums them in `AgentAnswer.cost_usd`;
- the condenser call of a follow-up (`Condensation.cost_usd`).

A cache hit costs $0 because nothing is paid. Email and Langfuse are free, and are not charged to users.

**Measured cost of a run** (the release run, 135 runs and turns): p50 $0.002, p95 $0.007, **max $0.009**. So $0.30 is roughly 50–150 questions per user.

**Algorithm (reserve, run, settle):**
1. **Admit.** One atomic statement:
   ```sql
   UPDATE users SET reserved_usd = reserved_usd + :r
   WHERE id = :u AND status = 'approved'
     AND spent_usd + reserved_usd + :r <= budget_usd
   ```
   It also inserts a row into `reservations(id, user_id, usd, started)`. No row updated means the run is refused (`user-budget-exhausted`, with the remaining amount). The reserve `:r` is `APP_RUN_RESERVE_USD`, **$0.03**: more than 3× the largest run measured. One reservation covers a follow-up's condenser call and its run together.
2. **One run in flight per user** (`APP_USER_MAX_ACTIVE_RUNS=1`). With this and the reserve, concurrent requests cannot overspend: a second request waits or is refused. A user can overshoot their budget by at most one run's cost above the reserve, which no measured run reached.
3. **Settle** when the run's thread ends: after its deadline too, and when the client has gone (Stage 10 already counts cost there). In one transaction: `reserved -= r`, `spent += actual`, a row in `ledger(user_id, kind, usd, trace_id, at)`, and the reservation deleted. An unknown cost (`None`, for example a model without a price) is **charged at the reserve**: the check fails closed.
4. **Crash recovery.** At startup, reservations older than the run deadline plus a margin are settled at their full reserve and logged.
5. **Fuses behind it.**
   - The global daily cap (`APP_DAILY_BUDGET_USD`) stays, for example $1.50 a day.
   - Startup refuses a configuration where any configured model has no price.
   - Provider-side monthly limits are set by the user.
   - Worst case at default budgets: 4 × $0.30 = **$1.20** in all, plus the admin's own use.
6. **Admin operations** write ledger rows (`grant`, `reset`) and change `budget_usd` or `spent_usd` in the same transaction, so `/v1/me` and the admin list always agree with the ledger.

### Access, magic links and abuse (D10–D12)
- **Users:** `pending`, `approved`, `rejected` or `revoked`, with role `user` or `admin`. The admin is the address in `APP_ADMIN_EMAIL`, who signs in with a magic link like anyone else.
- **Cap:** at most `APP_MAX_USERS=4` approved users, the admin not counted. Approving a fifth is refused until someone is revoked. Requests past the cap are kept as pending (a waitlist), up to `APP_MAX_PENDING=50`.
- **Tokens:**
  - Magic-link and session tokens are 256-bit random values, stored only as SHA-256.
  - Magic links are single-use. An approval link lasts 7 days, a sign-in link 30 minutes.
  - Sessions last 30 days. Revoking a user deletes their sessions, so the next request gets 401.
- **Link scanners.** Mail security scanners fetch links. A magic link therefore opens a page with a **Continue** button, and only the button's POST redeems the token. The same applies to the admin's approve link.
- **No account enumeration.** "Send me a sign-in link" always answers the same way, whether or not the address is approved.
- **Abuse of the public form:**
  - a rate limit per client IP (the UI forwards it; trusted only from the `ui` key) and per email;
  - a honeypot field;
  - the pending cap;
  - one admin notification per new address.
  - A CAPTCHA (Cloudflare Turnstile) only if spam appears.
- **Privacy:** a short notice on the request form: what is stored (the email, questions in traces for 30 days), and that a user can ask to be deleted (`codegraph users delete EMAIL` removes their data).

### Are invitation links and cached examples worth it? (D13, D14)
- **Personal invitations: yes, nearly free.** "Invite" is "approve" without a request: the admin enters an address, the user is created approved and gets the magic link. It is the natural path for a recruiter or a colleague the user contacts directly.
- **Generic shareable invite codes: no.** They could be forwarded, and they would break "one budget per person".
- **Cached example answers for visitors: yes (recommended, can be dropped).** About six recorded answers from the judged release run, chosen across categories (lookup, multi-hop, a refusal), each with its citations and the cited lines embedded. They are shown on the public landing page and labeled as recorded, with the commit and date.
  - It costs $0 a view and needs no sign-in.
  - It shows the product to people who will not wait for approval.
  - It is honest: real outputs with their judge scores, not live calls.
  - Effort: medium.

## Estimated costs

| Item | Plan | Cost |
|---|---|---|
| VM (Hetzner CX23, 2 vCPU, 4 GB) with IPv4 | paid | about **€6 a month** (about $7) |
| VM backups (Hetzner, optional) | paid | about €1.10 a month |
| Domain | paid | about **$10–12 a year** (about $1 a month) |
| Supabase (Postgres) | **Free** | $0 (500 MB, pauses after a week idle, no backups) |
| Qdrant (self-hosted on the VM) | free (open source) | $0 |
| Resend (email) | **Free** | $0 (3,000 a month, 100 a day) |
| Langfuse Cloud | **Hobby, free** | $0 (50k units a month, 30 days) |
| TLS (Caddy, Let's Encrypt), DNS (Cloudflare) | free | $0 |
| Uptime monitor (optional) | free tier | $0 |
| **Model use by users** | usage, capped | at most **$1.20** at default budgets (4 × $0.30), plus the admin's own; the global daily cap and provider limits as fuses |
| **Total running cost** | | **about $8–9 a month** plus model use (realistically under $2 a month) |
| **Stage 12 development spend** (live checks, D2) | | **$0.30** cap: the go-live drill and a few live questions; no evaluation run is needed because the agent does not change |

Free-tier figures were checked on 2026-12-21: Hetzner prices after its 2026 increase, Supabase, Qdrant Cloud, Resend and Langfuse pricing. 12.1 checks them again on the providers' own pages before anything is bought.

## Decisions (proposed, for the user's approval)
| # | Question | Proposal | Why |
|---|---|---|---|
| D1 | Scope | The public demo of the existing app. The agent, prompts and retrieval do not change (D\*, Haiku 5.5). One replica. | The gate stays valid; the demo is what was evaluated. |
| D2 | Stage 12 budget | **$0.30** of model spend for development and live checks; infrastructure about $8–9 a month from go-live. | Nothing needs a judged run. |
| D3 | App data | **Supabase Free Postgres** behind the existing `AppStore` interface (users, requests, tokens, sessions, budgets, ledger, reservations, conversations, turns, issued traces, the global daily spend). SQLite stays for development and unit tests; one contract suite runs on both (Postgres in CI as a service container). Plain versioned SQL migrations applied at startup (no ORM, no Alembic). Private schema, Data API off, TLS, session pooler. Daily heartbeat; nightly `pg_dump`. | The user's preference; data off the VM; atomic budget updates; fits easily in the free tier. |
| D4 | Hosting | **One Hetzner CX23** (or CAX11) in Germany, running the Stage 10 Compose stack with a production overlay (`deploy/compose.prod.yml`). Images built on the VM from the git checkout; no registry. | Cheapest, reuses everything, nothing to redesign. |
| D5 | Qdrant | **Self-hosted** on the VM, restored from the bundle's snapshot; no host port. | Qdrant Cloud Free suspends idle clusters; self-hosting is free and private. |
| D6 | Email | **Resend Free**, called with `httpx` behind an `EmailSender` (backends `resend`, `log`, and a test fake). Messages: admin notification, approval with link, sign-in link, rejection (short). | Simple API, generous free tier, domain-verified mail. |
| D7 | Domain and TLS | A domain (about $10–12 a year), DNS at Cloudflare, **Caddy** with Let's Encrypt in the overlay; firewall allows 22 (keys only), 80, 443. | Automatic certificates; no extra service. |
| D8 | Langfuse in production | **Langfuse Cloud Hobby** (EU), environment `production`; trace links for the admin only; the evaluation stays self-hosted. | The laptop is not reachable; self-hosting v3+ is too heavy for the VM. |
| D9 | Budget enforcement | Reserve, run, settle (above): reserve $0.03, one active run a user, unknown costs charged at the reserve, crash recovery, the ledger, the global daily cap kept as a fuse. | No overspend under concurrency; every model cost counted. |
| D10 | Authentication | Magic links only (no passwords): single-use, hashed, scanner-safe (redeem by POST), sessions of 30 days. The UI keeps its `ui` service key and forwards the user's session (`X-User-Session`); with `APP_USER_AUTH=on` every run, conversation and feedback route needs a valid session. `client` keys keep working for scripts and the evaluation. | Auth stays in the API; the UI stays thin; nothing to remember for users. |
| D11 | Admin | Admin endpoints in the API (`/v1/admin/...`, admin role), a CLI over them (`codegraph users list|approve|reject|invite|budget|revoke|delete|resend`, run with `docker compose exec api`), and a small admin page in the UI. The notification email links to the admin page. | One set of rules, usable from a phone or a terminal. |
| D12 | Limits | 4 approved users (admin excluded), default budget $0.30, 50 pending requests, rate limits on the public form. Contract v1 grows additively (new paths and problem types; `/v1/ask` unchanged for `client` keys). | The user's numbers; no breaking change for existing clients. |
| D13 | Invitations | Personal invitations, yes (same path as approval). Generic invite codes, no. | Useful and nearly free; codes break per-person budgets. |
| D14 | Example answers | Yes: about six recorded, judged answers on the public landing page (can be dropped if time is short). | Zero cost; shows the product to visitors waiting for approval. |

## Sub-tasks
Each sub-task is one commit on `stage-12-public-demo`. **The user does every sign-up, purchase and DNS change** (Hetzner, Supabase, Resend, the domain, Langfuse Cloud) and puts the keys into `.env` or the server's secret files; Claude does not create accounts or enter payment details.

| # | Sub-task | Details | Effort |
|---|---|---|---|
| 12.1 | **Design, checks and accounts** | **Goal:** fix every open detail before code. **Tasks:** check current docs (psycopg 3 and its pool, Supabase's pooler, TLS and schema exposure, Resend's API, Caddy, NiceGUI `app.storage.user` and page routes); confirm the providers' prices and limits on their own pages; write the design into this file: API contract additions (paths, schemas, problem types `user-budget-exhausted`, `access-revoked`, `link-invalid`, `capacity-full`), the database schema and migrations, token and session lifecycle, the threat model (link scanners, enumeration, form abuse, a stolen session, admin actions), the reserve's value from the release run, and settings and secrets added. **The user** creates the accounts (D3–D8) when we reach 12.9; until then everything runs locally. **Depends on:** approval of this plan. | high |
| 12.2 | **The app store on Postgres** | **Goal:** the API's state in Postgres, SQLite kept for development. **Tasks:** an `AppStore` protocol over today's store; a Postgres implementation (psycopg 3, a small pool, used through `asyncio.to_thread` like today); versioned SQL migrations applied at startup into schema `codegraph`; `APP_DATABASE_URL` (secret file `app_database_url`; empty means SQLite); the existing tables moved (spend, conversations, turns, issued traces); a daily heartbeat query; one contract test suite run on SQLite always and on Postgres when `APP_TEST_DATABASE_URL` is set (CI: a `postgres` service container, no secrets); `doctor` checks the database. **Depends on:** 12.1. | high |
| 12.3 | **Users, access requests, magic links and sessions** | **Goal:** people, not just keys. **Tasks:** tables (users, login tokens, sessions); `POST /v1/access-requests`, `POST /v1/auth/links` (always 202), `POST /v1/auth/sessions` (redeem a token), `DELETE /v1/auth/sessions/current`, `GET /v1/me`; `X-User-Session` resolved by the API; under `APP_USER_AUTH=on`, run, conversation and feedback routes need a session, and the owner of conversations and traces becomes the user; the user cap and pending cap; rate limits for the public routes by forwarded client IP and by email; revocation is immediate; contract v1 regenerated. Unit tests for every token path (expired, reused, revoked, wrong kind). **Depends on:** 12.2. | high |
| 12.4 | **Per-user budgets** | **Goal:** $0.30 a user, never overspent. **Tasks:** budget columns, `reservations` and `ledger`; reserve, run, settle (D9) around `/v1/ask`, streams and conversation turns, condenser included; one active run a user; unknown cost charged at the reserve; crash recovery at startup; prices checked at startup; the global daily cap kept; `/v1/me` shows budget, spent, remaining. Tests: parallel asks against a small budget never exceed it; a timed-out run still settles; a crash leaves no money unaccounted. **Depends on:** 12.3. | high |
| 12.5 | **Email** | **Goal:** the four messages delivered. **Tasks:** `EmailSender` with `resend` (httpx, timeout, retries on 429/5xx), `log` (development: the link goes to the log) and a test fake; plain-text and simple HTML templates with the public base URL (`APP_PUBLIC_URL`); sending off the request path; failures recorded on the user so the admin can resend. Settings `EMAIL_BACKEND`, `EMAIL_FROM`, `APP_ADMIN_EMAIL`, secret `resend_api_key`. **Depends on:** 12.3. | medium |
| 12.6 | **Admin: API, CLI and invitations** | **Goal:** run the demo from a phone or a terminal. **Tasks:** `/v1/admin/users` (list with status, budget, spent, remaining, last active), approve, reject, revoke, delete, invite, budget add and set, reset spent, resend link, each writing a ledger or audit row; the admin role from `APP_ADMIN_EMAIL`; the CLI `codegraph users ...` over the same service layer; the notification email links to the admin page. **Depends on:** 12.4, 12.5. | medium |
| 12.7 | **UI: landing, sign-in, budget and admin page** | **Goal:** the visitor's and the admin's flows in NiceGUI, with no logic of its own. **Tasks:** a public landing page (what the project is, request access with the privacy note, "send me a sign-in link"); `/auth` with a **Continue** button; the session in `app.storage.user`; the remaining budget in the header; the new problem types shown plainly; sign out; trace links only when the API sends them (the admin); an admin page (table and buttons) for admin sessions. The fake API and the contract tests updated; `cd ui && uv run pytest`. **Depends on:** 12.3–12.6 (contract). | medium |
| 12.8 | **Example answers for visitors** | **Goal:** something to see without signing in (D14). **Tasks:** choose about six answers from the judged release run across categories; export them (answer, citations with the cited lines embedded, judge correctness, commit) into a committed JSON file; `GET /v1/examples` (the `ui` key, no session); the landing page shows them, labeled as recorded. Can be dropped if the user prefers. **Depends on:** 12.7. | medium |
| 12.9 | **The production configuration** | **Goal:** one command deploys on a fresh VM. **Tasks:** `deploy/compose.prod.yml` (Caddy with Let's Encrypt on 80/443 only; no host ports for the API, the UI or Qdrant; a Qdrant memory limit; `APP_DOCS=false`, `APP_USER_AUTH=on`, `FORWARDED_ALLOW_IPS`; Langfuse Cloud URLs; the database and email settings); a `Caddyfile` with security headers (HSTS) and the UI's WebSocket; `serve init` writes the new secret files; a VM setup section (SSH keys only, Hetzner firewall, unattended upgrades, Docker); the nightly `pg_dump` (cron, 7 kept); CI validates the overlay (`docker compose config`) and smoke-tests the stack with SQLite and the `log` email backend. **The user** creates the accounts here (Hetzner, Supabase, Resend, the domain, Langfuse Cloud). **Depends on:** 12.2–12.7. | medium |
| 12.10 | **Langfuse Cloud and operations** | **Goal:** observable and fenced in production. **Tasks:** a Langfuse Cloud project (EU), keys as secrets, `codegraph trace test` against it, links built from the Cloud URL; `doctor` checks the database, email and the public URL; an optional uptime monitor on the UI's health path; **the user** sets provider-side spend limits for the demo's keys (Anthropic, Voyage, TypeSafe). **Depends on:** 12.9. | medium |
| 12.11 | **Go live and the end-to-end check** | **Goal:** the public demo running. **Tasks:** on the VM: clone, `rsync` the bundle and its snapshot, `serve init` (restores the index for $0), `docker compose -f docker-compose.yml -f deploy/compose.prod.yml up -d --build`; TLS valid; from outside, only 80/443/22 answer. The live flow: request → admin email → approve → user email → link → a question → budget down; reject, invite and revoke; a $0.01 budget refused; a follow-up. Spend recorded in the ledger below (at most $0.10 expected). A "Public demo" section in `docs/serving.md`. **Depends on:** 12.9, 12.10. | medium |
| 12.12 | **Security review and the stage's close** | **Goal:** safe to leave running. **Tasks:** a security review of the branch (tokens, sessions, admin routes, enumeration, form abuse, headers, the forwarded IP, SQL, the email templates, secrets in logs); fixes; the HLevelP outcome, `CLAUDE.md` and this file updated; push the branch and open the pull request. **Depends on:** 12.11. | medium |

## Ledger
| Sub-task | Run | Estimated | Actual |
|---|---|---|---|
| | | | |
