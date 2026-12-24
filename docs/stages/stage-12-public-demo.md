# Stage 12: Public production demo and deployment

**Status:** Done, merged (PR #13; 12.13 in PRs #14 and #15). Planned 2026-12-21; **D1–D14 and sub-tasks 12.1–12.12 approved by the user (2026-12-21)**, with three changes:
- **The domain:** the demo runs on a subdomain of the user's existing domain, `codegraph.autofiy.app` ($0).
- **Hosting:** Railway, which the user already pays for, assessed in 12.1 against Hetzner. **12.1 recommends Railway**, and D4 and D7 are revised (see "Railway assessment").
- **External steps:** every manual or external step gets exact click-by-click instructions, with the values to enter and a check for each, until the demo works on the public URL (see "External steps").

**The cap was raised from 4 to 10 approved users on 2026-12-22 (the user, with 12.4)**: worst case at default budgets 10 × $0.30 = $3.00 in all; the daily cap (planned as $1.50, built as the default $1.00), the 4 run slots with 8 waiting, and every free plan still fit.

Also approved: the admin is not counted in the user cap; link lifetimes of 7 days (approval) and 30 minutes (sign-in), sessions of 30 days; prices re-checked in 12.1. **12.1–12.12 done** (design and progress below). Branch `stage-12-public-demo`, from `main` after PR #12. Documentation and portfolio packaging moved to Stage 13 unchanged.

## Goal
Run the existing CodeGraph RAG application (the Stage 10 API and UI, serving the evaluated agent D\*) as a **live public demo** on the Internet, for **at most 10 approved users** (4 in the first plan), at low cost:

1. A visitor enters an email address to request access.
2. The owner (the admin) gets an email notification.
3. The admin approves or rejects the request.
4. An approved user gets a personal magic link that signs them in.
5. Each approved user has a budget, **$0.30 by default**, enforced on the backend.

The admin can list users and requests, approve or reject, see each user's spend and remaining budget, add to or reset a budget, invite someone directly, and revoke access.

**Constraints (the user's, 2026-12-21):**
- All authentication, access control and budget logic lives in the FastAPI service. NiceGUI stays a thin HTTP/SSE client of the committed contract (Stage 10's D13).
- No over-engineering: this is a demo for ten people, not a SaaS product. Reuse what Stage 10 built.
- The agent does not change. The served agent stays the gated D\* (Haiku 5.5 answering), so `codegraph eval gate` stays green without a fresh `eval release` run. (Checked: `recorded_settings` holds only agent settings, none of the `APP_*` ones.)

## Done when
1. The demo is reachable at `https://codegraph.autofiy.app` with a valid TLS certificate. Only the UI has a public domain; the API, Qdrant and the database are not reachable from the Internet.
2. The full flow works on the live stack: request → admin email → approve → user email → magic link → signed in → a question answered with citations → the remaining budget goes down. Reject, revoke and a direct invitation also work.
3. A user can never spend more than their budget plus at most one run's overshoot, also under concurrent requests (unit tests drive parallel asks). A drill on the live stack with a $0.01 budget is refused cleanly.
4. User data (users, sessions, budgets, the ledger, conversations) is in managed Postgres (Supabase) and survives rebuilding the services and their volumes.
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

## Recommended architecture (revised in 12.1: Railway)

```
 visitor ──HTTPS──▶ Railway edge (TLS, codegraph.autofiy.app) ──▶ ui (NiceGUI)
                                                                   │ HTTP + SSE, private network
                                                                   ▼
                                       api (FastAPI, volume /data) ──▶ qdrant (volume, private only)
                                        │
                                        ├──▶ Anthropic, Jev, Voyage
                                        ├──▶ Resend (email)
                                        ├──▶ Langfuse Cloud (traces)
                                        └──TLS──▶ Supabase Postgres (users, budgets, ledger, conversations)
```

- **One Railway project, three services** (`ui`, `api`, `qdrant`). Only `ui` has a public domain. `api` and `qdrant` are reachable only on Railway's private network (`*.railway.internal`), so the API's keys and admin routes are not on the Internet. Railway terminates TLS.
- **The API owns every rule.** The UI forwards the visitor's session token. The API resolves it to a user and decides (auth, role, budget, caps).
- **App data in Supabase Postgres**, used as a plain database only (no Supabase Auth, no Data API). Caches and the serving bundle stay on the API's volume.
- The Compose stack stays the local and CI setup; Railway is the production target. The first plan's VM setup (Hetzner and Caddy) is kept below for comparison.

### Options compared (the first plan; hosting is revised by "Railway assessment")

**Hosting the API and UI.** Needs about 1.1 GB in use (API 452 MB, Qdrant about 400–570 MB, UI 79 MB, Caddy about 30 MB), persistent volumes and long-lived WebSockets (NiceGUI).

| Option | Monthly | Fit |
|---|---|---|
| **Hetzner Cloud CX23** (2 vCPU, 4 GB, 40 GB, x86, Germany/Finland) | **about €6** (€5.49 + €0.50 IPv4) | **Recommended in the first plan** (superseded by Railway in 12.1). Runs the existing Compose stack unchanged, with room to spare. x86 like CI's images. Backups +20% (optional). If CX23 is out of stock, use CAX11 (ARM, about €6.50 with IPv4; images built on the VM, Qdrant has arm64 images). |
| Render, Railway, Fly.io (PaaS) | about $15–25 for three services with enough memory and a volume (12.1: Railway is about $9–12 of usage on an existing plan) | More moving parts (three services, a private network, volumes), and free tiers sleep or are too small (512 MB < the API's 452 MB plus headroom). No reuse of the Compose file. |
| Google Cloud Run (scale to zero) | low | NiceGUI needs sticky WebSocket sessions; the API keeps in-process state (slots, rate limits, the index watcher). A redesign. |
| Oracle Cloud Always Free (ARM) | $0 | Free, but capacity is often unavailable and idle instances can be reclaimed. A risky base for a public demo. |

**Database (the user's question: Supabase Free instead of SQLite).** **Supabase Free is suitable, and recommended** for the app's data (D3):
- 500 MB database per project; this demo needs well under 10 MB.
- Postgres gives atomic conditional updates and row locks for the budget, with no single-process assumption.
- The data lives off the host, so the services and their volumes can be rebuilt or replaced without losing users or budgets.
- Supabase Studio is a convenient read-only view of users and the ledger. Writes go through the API only, so the rules hold.

Caveats, each with a mitigation:
- **Free projects pause after about a week without database activity.** The API runs a small heartbeat query daily (a few requests a day count as activity), and `doctor` reports a paused project.
- **The Free plan has no automatic backups.** A nightly `pg_dump` (a Railway cron service, keeping 7 days) is enough for this data.
- **Exposure.** Supabase exposes the `public` schema through its Data API by default. The app's tables go in a private schema (`codegraph`) that is not exposed, the Data API is turned off, and the app connects with a dedicated role over TLS.
- **Connectivity.** On the Free plan direct connections are IPv6 only, and the **shared pooler in session mode** (`aws-N-REGION.pooler.supabase.com:5432`, host copied from the Connect dialog) is the IPv4 route. The app uses it, with `sslmode=verify-full` and Supabase's CA certificate. Region: the same as the Railway services (12.9 picks both, EU West: Railway `europe-west4`, Supabase `eu-central-1` or `eu-west-1`).

SQLite would also work on one VM, and it stays as the store for development and unit tests (one store interface, two backends, one contract suite, the same pattern as the `Decider`). It is not recommended in production because the data would live and die with one volume, with no backups.

**Qdrant: Cloud or self-hosted.** **Self-host it as a private service (D5).** On Railway it is a service from the `qdrant/qdrant:v1.20.3` image with its own volume.
- **Qdrant Cloud Free** (1 GB RAM, 0.5 vCPU, 4 GB disk) would hold the collection. But a free cluster is **suspended after a week of inactivity and deleted after four weeks** unless reactivated, which is a poor fit for a demo that may sit idle. Each run also makes several searches, and each would cross the Internet.
- **Self-hosted** is what Compose already runs, stays on the private network, and restores from the bundle's snapshot for $0. On Railway it costs its memory (about $2–3 a month, see below).

**Email: Resend (D6).** Free: 3,000 emails a month, 100 a day, sending paused (never billed) past them. A simple HTTP API called with `httpx` (no SDK needed), and domain verification by DNS (SPF, DKIM). This demo sends a few dozen emails a month.
- Alternatives: Postmark, Brevo, Amazon SES (needs sandbox approval).
- Gmail SMTP with an app password is not recommended: it ties the demo to a personal account, and deliverability is worse.

**Domain and HTTPS (D7, revised: the user's domain).**
- The demo runs at **`codegraph.autofiy.app`**, a subdomain of `autofiy.app`, which the user already owns: **$0**.
- Railway issues and renews the Let's Encrypt certificate. DNS needs a **CNAME** (`codegraph` → the target Railway shows) and a **TXT** verification record; both are required.
- If the zone is on Cloudflare, the CNAME is **DNS only** (grey cloud): a second proxy in front of Railway's edge has broken WebSocket upgrades for others, and NiceGUI depends on them.
- `.app` is on the HSTS preload list, so browsers only ever use HTTPS. That is fine, because Railway serves HTTPS from the start.
- Email is sent from the same subdomain (`noreply@codegraph.autofiy.app`). Resend's records are at `resend._domainkey.codegraph` and `send.codegraph`, so they neither clash with the CNAME nor touch the previous project's mail on `autofiy.app`.
- Caddy and a firewall are no longer needed (they were for the VM).

**Langfuse and internal services in production (D8).**
- **Production traces go to Langfuse Cloud, Hobby plan** (free: 50k units a month, 30 days of data, 2 seats, EU region).
- Estimate: a run is one trace with about 15–30 observations, so 10 users × about 100 questions a month is about 15–30k units, inside the free plan's 50k.
- The self-hosted Langfuse on the laptop stays for evaluation (`development`). The hosted services cannot reach the laptop, and self-hosting Langfuse v3+ needs Postgres, ClickHouse, Redis and object storage, too heavy and costly for this demo.
- **Trace links are shown to the admin only**: other users cannot open Langfuse anyway.
- **Internal services stay internal.** Qdrant, the API and `/metrics` have no public domain. The admin works through the admin page, or runs the CLI in the API service (`railway ssh --service api`, then `codegraph users ...`).
- A free uptime monitor (for example UptimeRobot or Better Stack) on the UI's public health path is optional.
- Logs: Railway's log view per service (the API's JSON lines are searchable there).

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
2. **One run in flight per user** (a unique index). With this and the reserve, concurrent requests cannot overspend: a second request waits or is refused. A user can overshoot their budget by at most one run's cost above the reserve, which no measured run reached.
3. **Settle** when the run's thread ends: after its deadline too, and when the client has gone (Stage 10 already counts cost there). In one transaction: `reserved -= r`, `spent += actual`, a row in `ledger(user_id, kind, usd, trace_id, at)`, and the reservation deleted. An unknown cost (`None`, for example a model without a price) is **charged at the reserve**: the check fails closed.
4. **Crash recovery.** At startup, reservations older than the run deadline plus a margin are settled at their full reserve and logged.
5. **Fuses behind it.**
   - The global daily cap (`APP_DAILY_BUDGET_USD`) stays, for example $1.50 a day.
   - Startup refuses a configuration where any configured model has no price.
   - Provider-side monthly limits are set by the user.
   - Worst case at default budgets: 10 × $0.30 = **$3.00** in all, plus the admin's own use.
6. **Admin operations** write ledger rows (`grant`, `reset`) and change `budget_usd` or `spent_usd` in the same transaction, so `/v1/me` and the admin list always agree with the ledger.

### Access, magic links and abuse (D10–D12)
- **Users:** `pending`, `approved`, `rejected` or `revoked`, with role `user` or `admin`. The admin is the address in `APP_ADMIN_EMAIL`, who signs in with a magic link like anyone else.
- **Cap:** at most `APP_MAX_USERS=10` approved users, the admin not counted. Approving an eleventh is refused until someone is revoked. Requests past the cap are kept as pending (a waitlist), up to `APP_MAX_PENDING=50`.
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

## Railway assessment (12.1, 2026-12-21)
The user asked whether the two-layer stack can run on Railway, which they already pay for, instead of a new Hetzner VM. **It can, and 12.1 recommends it (D4 revised).** Facts below are from Railway's own docs (plans, volumes, public and private networking, Dockerfiles, config as code), read 2026-12-21.

**How the stack maps to Railway.** Create a **new project** (`codegraph-demo`): environments created after 2025-10-16 resolve private names to IPv4 and IPv6, older ones to IPv6 only.

| Service | Source | Volume | Network | Notes |
|---|---|---|---|---|
| `qdrant` | Docker image `qdrant/qdrant:v1.20.3` | `/qdrant/storage` (about 0.3 GB) | private only: `qdrant.railway.internal:6333` | `QDRANT__SERVICE__API_KEY` set, so only our API can use it. |
| `api` | this repo, `Dockerfile`, final stage `api` | `/data` (the bundle under `/data/serve`, caches under `/data/cache`, about 0.3 GB) | private only: `api.railway.internal:8000` | Settings as Railway variables (secrets as sealed variables). First boot fetches the bundle and restores Qdrant (12.9). |
| `ui` | this repo, `Dockerfile`, final stage `ui` | none | public: `codegraph.autofiy.app` (and the generated `*.up.railway.app`) | `UI_API_URL=http://api.railway.internal:8000`. |
| `db-backup` (cron) | this repo, `Dockerfile`, final stage `backup` | `/backups` (small) | none | Daily `pg_dump`, 7 kept. |

**HTTP, SSE and WebSockets.**
- The visitor's browser talks to NiceGUI over a **WebSocket**. Railway's edge exempts WebSockets from its duration and idle limits.
- Plain HTTP through the edge is capped at 15 minutes, and closed after 5 minutes with no data.
- The **SSE stream** (`/v1/ask/stream`, conversation turns) runs **UI → API on the private network**, which does not pass through the public edge, so those caps do not apply to it. It also sends a ping every 15 s and the run's deadline is 120 s, far inside them anyway.
- Nothing in the contract changes.
- 12.11 checks the WebSocket upgrade on the custom domain, because community reports blame a second proxy (Cloudflare's orange cloud) for broken upgrades, so the CNAME stays DNS-only.

**Memory and cost on top of the existing plan.** Railway bills what a service holds: RAM $10 a GB-month, CPU $20 a vCPU-month, volumes $0.15 a GB-month; builds are free.

| Service | Memory in use (Stage 10, measured) | About a month |
|---|---|---|
| `api` | 452 MB | $4.50 + CPU |
| `qdrant` (the served collection only) | about 250–350 MB (567 MB held both collections on the laptop) | $2.50–3.50 |
| `ui` | 79 MB | $0.80 |
| CPU (mostly idle; a run is a few seconds of one core) | about 0.05–0.15 vCPU on average | $1–3 |
| Volumes (about 0.6–1 GB) and the cron service | | under $0.25 |
| **Total** | about 0.8–0.9 GB | **about $9–12** |

This is usage added to the user's existing plan; no new plan fee. If the plan's included usage ($5 Hobby, $20 Pro) is not used up by other projects, part of it is absorbed. Hobby's limits (48 GB and 48 vCPU per service, 5 GB per volume, 2 custom domains per service) are far above this demo's needs. The user's plan and current usage are read in 12.9's guided setup; nothing here depends on which plan it is.

**Railway against the Hetzner VM.**

| | Railway | Hetzner VM (first plan) |
|---|---|---|
| Monthly | about $9–12 of usage (less with spare included usage) | about €6 fixed |
| New account | none (the user's) | Hetzner |
| Server administration | none | OS updates, SSH keys, firewall, Docker |
| TLS and domain | built in (CNAME and TXT) | Caddy |
| Keeping API and Qdrant private | private networking, no public domain | no host ports |
| Deploys | from GitHub on push, or by hand; build logs and rollbacks in the dashboard | `git pull` and `docker compose up --build` over SSH |
| Downtime on redeploy | **short downtime for services with a volume** (`api`, `qdrant`): Railway cannot overlap two deployments that mount one volume | short, while Compose recreates a container |
| Same setup as local | no: three services configured in the dashboard, documented in `deploy/railway.md` | yes: the same Compose file plus an overlay |
| Getting data in | a volume cannot be copied into, so the API fetches the bundle at first boot (12.9) | `rsync` |

**What Railway needs from us (12.9), none of it a redesign:**
- **No multi-stage `--target`.** Railway builds a Dockerfile's last stage (it has a path setting, `RAILWAY_DOCKERFILE_PATH`, but no target). One build variable selects the stage: `ARG SERVICE=api` declared before the first `FROM`, and a final `FROM ${SERVICE}`. Local Compose and CI keep `--target`.
- **Volumes and a non-root user.** Railway's docs: images that run as a non-root UID have permission problems on volumes, and `RAILWAY_RUN_UID=0` is the fix. To stay non-root anyway, the API's entrypoint starts as root, gives `/data` to uid 10001, and drops to it with `setpriv`. Compose, which starts as 10001, skips that step.
- **Getting the bundle onto the volume.** `data/` is not in git or in images (Stage 10's D2). At first boot (`SERVE_BOOTSTRAP=on`), the API:
  - downloads a tarball (the bundle and its Qdrant snapshot) from a **GitHub release of this private repo**, using a fine-grained read-only token;
  - checks its **pinned SHA-256** (`SERVE_BUNDLE_SHA256`) and unpacks it to `/data/serve`;
  - restores the snapshot into `qdrant` over the private network, with the existing `restore_snapshot` upload. Embedding costs $0.

  Each step runs only when its result is missing or is not the pinned one. A new release of the index is a new tarball and hash.
- **Binding.** `APP_HOST=::`, with a socket of our own that takes IPv4 too (12.9: asyncio's would be IPv6-only). The UI is reached only through the public edge and stays on `0.0.0.0`.
- **Health.** Railway checks a path only during a deploy: `/healthz` for both services, with a timeout long enough for the first boot's restore.
- **Config as code** (`railway.json`) is marked deprecated in Railway's docs (old files work until 2027-01-01), so the services are configured in the dashboard, and `deploy/railway.md` records every setting and variable so the setup can be rebuilt.
- **Downtime on redeploy** of `api` and `qdrant` (a volume prevents overlapping deployments) is acceptable for this demo; the UI shows its "API not reachable" banner for those seconds.

## Estimated costs

| Item | Plan | Cost |
|---|---|---|
| Railway usage: `api`, `ui`, `qdrant` (about 0.8–0.9 GB RAM in use, a little CPU, about 1 GB of volumes) | paid, usage on the user's **existing** plan | about **$9–12 a month** of usage (RAM $10/GB-month, CPU $20/vCPU-month, volumes $0.15/GB-month); absorbed in part if the plan's included usage ($5 Hobby, $20 Pro) is not already used by other projects; no new plan fee |
| Railway cron service for the nightly `pg_dump` | paid, usage | cents a month (runs seconds a day) |
| Domain `codegraph.autofiy.app` | the user's existing domain | **$0** |
| Supabase (Postgres) | **Free** | $0 (500 MB, pauses after a week idle, no backups) |
| Qdrant (self-hosted as a Railway service) | open source | in the Railway usage above |
| Resend (email) | **Free** | $0 (3,000 a month, 100 a day) |
| Langfuse Cloud | **Hobby, free** | $0 (50k units a month, 30 days) |
| TLS (Railway, Let's Encrypt) | included | $0 |
| Uptime monitor (optional) | free tier | $0 |
| **Model use by users** | usage, capped | at most **$3.00** at default budgets (10 × $0.30), plus the admin's own; the global daily cap and provider limits as fuses |
| **Total running cost** | | **about $9–12 a month** of Railway usage (less if the plan's included usage is spare) plus model use (at most $3.00 until the admin adds to a budget) |
| **Stage 12 development spend** (live checks, D2) | | **$0.30** cap: the go-live drill and a few live questions; no evaluation run is needed because the agent does not change |

Figures re-checked in 12.1 (2026-12-21): Railway's plans page (Hobby $5 and Pro $20 a month, each including that much usage; RAM $10/GB-month, vCPU $20/month, volumes $0.15/GB-month, egress $0.05/GB, builds free); Supabase Free (500 MB, a pause after a week idle, no backups); Resend Free (3,000 a month, 100 a day); Langfuse Hobby (50k units, 30 days). Hetzner, the first plan's host, would have been about €6 a month fixed.

## Decisions (approved 2026-12-21; D4 and D7 revised in 12.1)
| # | Question | Proposal | Why |
|---|---|---|---|
| D1 | Scope | The public demo of the existing app. The agent, prompts and retrieval do not change (D\*, Haiku 5.5). One replica. | The gate stays valid; the demo is what was evaluated. |
| D2 | Stage 12 budget | **$0.30** of model spend for development and live checks; infrastructure about $8–9 a month from go-live. | Nothing needs a judged run. |
| D3 | App data | **Supabase Free Postgres** behind the existing `AppStore` interface (users, requests, tokens, sessions, budgets, ledger, reservations, conversations, turns, issued traces, the global daily spend). SQLite stays for development and unit tests; one contract suite runs on both (Postgres in CI as a service container). Plain versioned SQL migrations applied at startup (no ORM, no Alembic). Private schema, Data API off, TLS, session pooler. Daily heartbeat; nightly `pg_dump`. | The user's preference; data off the VM; atomic budget updates; fits easily in the free tier. |
| D4 | Hosting | **Revised in 12.1: Railway** (the user's existing account), a new project with three services: `ui` (public, `codegraph.autofiy.app`), `api` and `qdrant` (private network only), built from the GitHub repo's Dockerfile. Was: one Hetzner CX23 with Compose. | No server to administer (OS updates, firewall, SSH, TLS), private networking and TLS built in, and no new account; at about $3–5 a month more than the VM ("Railway assessment"). |
| D5 | Qdrant | **Self-hosted** as a private Railway service (`qdrant/qdrant:v1.20.3`, a volume, an API key), restored from the bundle's snapshot; no public domain. | Qdrant Cloud Free suspends idle clusters; self-hosting is free and private. |
| D6 | Email | **Resend Free**, called with `httpx` behind an `EmailSender` (backends `resend`, `log`, and a test fake). Messages: admin notification, approval with link, sign-in link, rejection (short). | Simple API, generous free tier, domain-verified mail. |
| D7 | Domain and TLS | **Revised: `codegraph.autofiy.app`** on the user's existing domain ($0); Railway's certificate (CNAME plus TXT); email from the same subdomain. | No purchase; TLS handled by the platform. |
| D8 | Langfuse in production | **Langfuse Cloud Hobby** (EU), environment `production`; trace links for the admin only; the evaluation stays self-hosted. | The laptop is not reachable; self-hosting v3+ is too heavy for the VM. |
| D9 | Budget enforcement | Reserve, run, settle (above): reserve $0.03, one active run a user, unknown costs charged at the reserve, crash recovery, the ledger, the global daily cap kept as a fuse. | No overspend under concurrency; every model cost counted. |
| D10 | Authentication | Magic links only (no passwords): single-use, hashed, scanner-safe (redeem by POST), sessions of 30 days. The UI keeps its `ui` service key and forwards the user's session (`X-User-Session`); with `APP_USER_AUTH=on` every run, conversation and feedback route needs a valid session. `client` keys keep working for scripts and the evaluation. | Auth stays in the API; the UI stays thin; nothing to remember for users. |
| D11 | Admin | Admin endpoints in the API (`/v1/admin/...`, admin role), a CLI over them (`codegraph users list|approve|reject|invite|budget|revoke|delete|resend`, run with `docker compose exec api`), and a small admin page in the UI. The notification email links to the admin page. | One set of rules, usable from a phone or a terminal. |
| D12 | Limits | 10 approved users (4 until 2026-12-22; admin excluded), default budget $0.30, 50 pending requests, rate limits on the public form. Contract v1 grows additively (new paths and problem types; `/v1/ask` unchanged for `client` keys). | The user's numbers; no breaking change for existing clients. |
| D13 | Invitations | Personal invitations, yes (same path as approval). Generic invite codes, no. | Useful and nearly free; codes break per-person budgets. |
| D14 | Example answers | Yes: about six recorded, judged answers on the public landing page (can be dropped if time is short). | Zero cost; shows the product to visitors waiting for approval. |

## The design (12.1, fixed 2026-12-21)

### Who calls what
- **Three kinds of caller:**
  - The UI holds its `ui` key, as today.
  - A signed-in person is identified by a **session token** that the UI forwards as `X-User-Session`.
  - `client` keys (scripts, the evaluation) keep working unchanged.
- **`APP_USER_AUTH=on`** (production): a `ui`-key request to any route that runs the agent or reads a user's data needs a valid session, or 401 `session-required`. Off by default, so local development and the tests keep Stage 10's behavior.
- **Ownership:** with a session, the owner of conversations, feedback and issued traces is `user:<id>` (it was the key plus `X-End-User`). `X-End-User` stays for `ui` keys without user auth.
- **The admin** is the user whose email is `APP_ADMIN_EMAIL`, role `admin`, created at startup if missing. The CLI (`codegraph users ...`) calls the same service layer inside the `api` service, so it needs no key.
- **Trace links** (`trace_url`) are returned only to the admin and to `client` keys.

### API contract additions (v1, additive)
Public routes need only the `ui` key; they answer the same way whatever the address, so nobody learns which emails exist.

| Route | Caller | Body → response | Notes |
|---|---|---|---|
| `POST /v1/access-requests` | `ui` key | `{email, website?}` → 202 `{status: "received"}` | `website` is a honeypot (filled means a bot: 202, nothing stored). A new address becomes `pending` and the admin is emailed once. A known address changes nothing. |
| `POST /v1/auth/links` | `ui` key | `{email}` → 202 `{status: "sent-if-allowed"}` | Emails a sign-in link only to an approved user (or the admin). |
| `POST /v1/auth/sessions` | `ui` key | `{token}` → 201 `{session_token, expires_at, me: Me}` | Redeems a magic link; 400 `link-invalid` for unknown, used or expired. Called only from the page's **Continue** button (POST), never on GET. |
| `DELETE /v1/auth/sessions/current` | session | → 204 | Sign out. |
| `GET /v1/me` | session | → `Me {email, role, status, budget_usd, spent_usd, reserved_usd, remaining_usd}` | |
| `GET /v1/index` | `ui` key | adds `sign_in_required` | 12.7: true with `APP_USER_AUTH=on`, so the UI needs no setting of its own to know. |
| `GET /v1/examples` | `ui` key | → `{recorded_at, questions, average_correctness, examples: [Example]}` | 12.8: recorded answers (`Answer`, with no trace or cost) with the cited lines embedded, and the average of the run they come from. |
| `GET /v1/admin/users` | admin session | `?status=` → `{users: [AdminUser], places_taken, places}` (`Me` fields plus id, created, decided, last seen, email error) | 12.6 added the places, so the UI can show "7 of 10". |
| `POST /v1/admin/users/{id}/approve` | admin | → `AdminUser` | Sends the approval link; 409 `capacity-full` past `APP_MAX_USERS`. |
| `POST /v1/admin/users/{id}/reject` | admin | → `AdminUser` | Sends a short rejection email. |
| `POST /v1/admin/users/{id}/revoke` | admin | → `AdminUser` | Deletes sessions and unused links; the next request gets 403 `access-revoked`. `.../restore` sets it back to approved (counted in the cap). |
| `POST /v1/admin/users/{id}/links` | admin | → 202 `AdminUser` | Sends a fresh link: the 7-day one until they have signed in once, then a sign-in link. |
| `POST /v1/admin/users/{id}/budget` | admin | `{op: add\|set\|reset-spent, usd}` → `AdminUser` | Writes a ledger row in the same transaction. |
| `GET /v1/admin/users/{id}/ledger` | admin | → `[LedgerEntry]` | |
| `POST /v1/admin/invites` | admin | `{email, budget_usd?}` → `AdminUser` | Creates an approved user (or approves a pending one) and sends the link. |
| `DELETE /v1/admin/users/{id}` | admin | → 204 | Deletes the user and their data (conversations, sessions, ledger). Traces in Langfuse expire after 30 days (Hobby). |

**New problem types:**

| Type | Status | When |
|---|---|---|
| `session-required` | 401 | No session, or an unknown or expired one. |
| `access-revoked` | 403 | The user is revoked or rejected. |
| `link-invalid` | 400 | Unknown, used or expired link; one message for all three. |
| `user-budget-exhausted` | 403 | Remaining budget below the reserve; the body has `remaining_usd`. Not 429, because waiting does not help. |
| `run-in-progress` | 409, `Retry-After: 5` | The user already has a run. |
| `capacity-full` | 409 | Approving past the cap. |
| `wrong-state` | 409 | An admin operation that does not fit the user now (12.6): rejecting someone already approved, deleting while their question runs, revoking the admin. |

`forbidden` covers non-admins on admin routes. `/v1/ask` and the stream are unchanged for `client` keys. The UI's contract tests and fakes follow (12.7).

### Database schema (migration 1, schema `codegraph`)
Amounts are **integer micro-dollars** (`BIGINT`, $0.30 = 300,000), exact in both SQLite and Postgres. **Times are UTC epoch seconds** (`DOUBLE PRECISION`; changed in 12.2 from `TIMESTAMPTZ`, so both backends share every statement; `to_timestamp(created)` shows them in Studio). SQLite uses the same tables, without a schema name. Migrations are numbered `.sql` files applied at startup under an advisory lock, recorded in `schema_migrations`. 12.2 wrote migrations 1 (Stage 10's tables) and 2 (row-level security, Postgres only); the tables below are 12.3's and 12.4's, written then with the same conventions (`INTEGER PRIMARY KEY` on SQLite for the identity columns).

```sql
CREATE TABLE users (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,                      -- lower-cased, trimmed, checked
  status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','revoked')),
  role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin')),
  budget_micros BIGINT NOT NULL DEFAULT 300000 CHECK (budget_micros >= 0),
  spent_micros BIGINT NOT NULL DEFAULT 0 CHECK (spent_micros >= 0),
  reserved_micros BIGINT NOT NULL DEFAULT 0 CHECK (reserved_micros >= 0),
  created_at TIMESTAMPTZ NOT NULL, decided_at TIMESTAMPTZ, last_seen_at TIMESTAMPTZ,
  email_error TEXT                                 -- the last send failure, for the admin
);
CREATE TABLE login_tokens (
  token_sha256 TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users ON DELETE CASCADE,
  purpose TEXT NOT NULL CHECK (purpose IN ('approval','sign-in')),
  created_at TIMESTAMPTZ NOT NULL, expires_at TIMESTAMPTZ NOT NULL, used_at TIMESTAMPTZ
);
CREATE TABLE sessions (
  token_sha256 TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users ON DELETE CASCADE,
  created_at TIMESTAMPTZ NOT NULL, expires_at TIMESTAMPTZ NOT NULL, last_seen_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE reservations (
  id TEXT PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users ON DELETE CASCADE,
  micros BIGINT NOT NULL, started_at TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX one_run_per_user ON reservations (user_id);  -- one active run per user
CREATE TABLE ledger (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('run','turn','grant','set','reset','expired')),
  micros BIGINT NOT NULL, trace_id TEXT, actor TEXT, at TIMESTAMPTZ NOT NULL
);
CREATE TABLE events (   -- status changes and admin actions, for the audit
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id BIGINT REFERENCES users ON DELETE CASCADE, actor TEXT NOT NULL,
  action TEXT NOT NULL, at TIMESTAMPTZ NOT NULL
);
-- Stage 10's tables, moved: spend (day, micros), conversations (owner instead of key_id), turns, issued_traces (owner).
```

The unique index enforces "one active run per user" in the database itself, so the second of two parallel requests fails its `INSERT` and gets `run-in-progress`.

**Supabase security:**
- The tables live in schema `codegraph`, which is not in the Data API's exposed schemas, and the **Data API is turned off**.
- RLS is enabled with no policies, so nothing is reachable through the anon or authenticated roles even if the API is turned back on.
- The app connects as a dedicated role `codegraph_app` that owns only that schema, through the session pooler (`codegraph_app.<project-ref>`), with `sslmode=verify-full`.
- The `postgres` password is used only once, in the setup guide.

### Tokens and sessions
- **Generation:** tokens are `secrets.token_urlsafe(32)` (256 bits); only their SHA-256 is stored, and lookups go by digest.
- **Approval link:** 7 days, single use. **Sign-in link:** 30 minutes, single use. A new link of the same purpose invalidates the older unused ones.
- **Link URL:** `https://codegraph.autofiy.app/auth?t=TOKEN`. The UI page shows "Continue to CodeGraph RAG", and only the button POSTs the token, so mail scanners that fetch links do not use it up. The page sends no third-party requests, and it removes the token from the address bar after reading it.
- **Session:** 30 days from creation, `last_seen_at` updated at most once a minute. It lives in the UI's `app.storage.user`, which is server-side and keyed by NiceGUI's signed session cookie.
- **The UI has no volume**, so a UI redeploy signs everyone out. Users then ask for a sign-in link again, which is acceptable for this demo.
- **Revoking, rejecting or deleting** a user removes their sessions and links in the same transaction.

### The budget (D9), with numbers
- **Reserve** `APP_RUN_RESERVE_USD` = **$0.03** (3.3× the largest of 135 release-run runs and turns, $0.009; p95 $0.007, p50 $0.002).
- **A run is admitted when all of these hold:**
  - the rate limit allows it;
  - the user is approved;
  - `spent + reserved + reserve ≤ budget`;
  - the user has no other active run (the unique index);
  - the global daily cap has room;
  - a run slot is free.

  The reservation is made atomically with the admission check:

  ```sql
  UPDATE users SET reserved_micros = reserved_micros + :r
  WHERE id = :u AND status = 'approved' AND spent_micros + reserved_micros + :r <= budget_micros
  RETURNING ...
  ```

  plus the `INSERT` into `reservations`, in one transaction.
- **Settle** when the run's thread ends, in one transaction: delete the reservation, `reserved -= r`, `spent += actual`, and add a ledger row (`run`, or `turn` with the condenser's cost included).
  - `actual` is the run's `cost_usd`, rounded up to the micro-dollar.
  - A missing cost (`None`) is charged as the reserve.
  - A run whose real cost is above the reserve is still charged in full (the user can end slightly below zero remaining). The next run is then refused.
- **A slot or deadline failure after the reservation** releases it at no charge (nothing ran).
- **Startup:** reservations older than `APP_RUN_TIMEOUT_S` plus 10 minutes are settled at the reserve, with ledger kind `expired`.
- **Startup also refuses** to run if a configured model (answer, fast, condenser, Jev) has no price in `LLM_PRICES_PER_MTOK`, or Voyage's models none in `VOYAGE_PRICES_PER_MTOK`.
- **The global daily cap** stays (`APP_DAILY_BUDGET_USD`; production runs the default $1.00), as a second fuse.
- **A user with less than $0.03 left** is told so (`user-budget-exhausted` with `remaining_usd`), and the admin can add to the budget.

### Abuse limits (public routes)
- Limits are in-process token buckets: one replica is enough for this demo.
  - **Per client IP:** 5 access requests and 5 sign-in-link requests an hour.
  - **Per email:** 3 a day.
- **The client IP:** the UI reads it from Railway's forwarding headers and sends it as `X-Client-IP`. The API trusts that header only from a `ui` key. The header is `UI_CLIENT_IP_HEADER`: `X-Real-IP` on Railway (its docs name it for the client's address; checked in 12.7), empty with no proxy. The docs do not say whether a visitor's own `X-Real-IP` is overwritten, so E5 tests it.
- **Caps:** at most `APP_MAX_PENDING` (50) pending users; past it, requests are accepted and dropped (202, so nothing is revealed), and the admin's list shows that the cap was reached.
- **Admin notification:** one email per new address.
- **CAPTCHA:** Cloudflare Turnstile only if spam appears; not built now.

### Threat model

| Threat | Mitigation |
|---|---|
| A mail scanner opens a magic link and uses it up | Redeem only by POST from the page's button. |
| A link is stolen from a mailbox | Single use, 30 minutes for sign-in; approval links 7 days but single use; a used link shows `link-invalid`, and the admin can revoke. |
| A session token is stolen | It never reaches the browser: it lives server-side in the UI, behind NiceGUI's signed cookie. 30 days. Revoke removes it. |
| Account enumeration | The public routes answer the same way for every address. |
| Form spam, email bombing of a third party | Per-IP and per-email limits, one admin notification per address, no email to the requester until approval, a honeypot, the pending cap. |
| One user drains the money | The per-user reserve, one run at a time, the global daily cap, provider-side limits. |
| Someone becomes admin | The admin is only `APP_ADMIN_EMAIL`, set in Railway's variables. Admin routes check the role on every call. The admin's sign-in link is 30 minutes. |
| The API or Qdrant reached from the Internet | No public domain on either; Qdrant also needs its API key; API keys still required. |
| The database read through Supabase's Data API | The Data API is off, a private schema, RLS with no policies, a dedicated role. |
| Secrets leaked | Railway sealed variables; nothing secret in git, images or logs (Stage 10's rules kept); the bundle token is read-only and scoped to this repo. |
| A tampered bundle download | The SHA-256 is pinned in settings and checked before unpacking; the manifest's file hashes are checked as today. |
| Prompt injection through a question | The agent only reads public FastAPI code and has no tools with side effects; its cost is bounded by the budget. |
| Personal data | Emails and questions only. A privacy note on the form; questions in Langfuse for 30 days (`APP_LOG_QUESTIONS` stays off); the admin can delete a user. |

### Settings and secrets added
- **Settings:**
  - App: `APP_USER_AUTH` (off), `APP_PUBLIC_URL`, `APP_ADMIN_EMAIL`, `APP_MAX_USERS` (10), `APP_MAX_PENDING` (50), `APP_DEFAULT_BUDGET_USD` (0.30), `APP_RUN_RESERVE_USD` (0.03). One active run a user is the database's unique index, not a setting (12.4).
  - Links and sessions: `APP_APPROVAL_LINK_TTL_H` (168), `APP_SIGNIN_LINK_TTL_MIN` (30), `APP_SESSION_TTL_D` (30).
  - Database: `APP_DB_HEARTBEAT_H` (24).
  - Email: `EMAIL_BACKEND` (`log` / `resend`), `EMAIL_FROM`.
  - Serving bundle: `SERVE_BOOTSTRAP` (off), `SERVE_BUNDLE_URL`, `SERVE_BUNDLE_SHA256`.
  - Qdrant: `QDRANT_API_KEY`.
  - UI: `UI_CLIENT_IP_HEADER` (empty; `X-Real-IP` on Railway), `UI_SECURE_COOKIE` (off; `on` behind HTTPS).
- **Secrets** (files under Compose, sealed variables on Railway): `app_database_url`, `resend_api_key`, `serve_fetch_token`, `qdrant_api_key`.
- `.env.example` and `secrets/README.md` list them all.

**Not changed:** the agent, its settings and prompts, so `codegraph eval gate` stays valid (`recorded_settings` holds none of these).

## External steps (the user's, guided)
Every step outside the repo is done by the user. Claude writes exact instructions (where to click, the values to enter, and a check after each step) in `deploy/railway.md` and in the session, at the sub-task that needs it, and stays with it until the check passes. Claude does not create accounts, enter passwords or payment details, or change DNS. Until 12.9, everything runs locally (SQLite, the `log` email backend, Postgres in a local container for tests).

| # | Step | When | Check |
|---|---|---|---|
| E1 | Supabase: a project (EU region, Free), the `codegraph_app` role and schema (SQL given), the Data API off, the session-pooler connection string and CA certificate | 12.9 | `uv run codegraph doctor` passes `database` against it from the laptop |
| E2 | Resend: an account, the domain `codegraph.autofiy.app`, its DNS records (DKIM TXT, SPF MX and TXT on `send.codegraph`), an API key restricted to sending; click and open tracking left off (it would rewrite the sign-in links) | 12.9 | Resend shows "Verified"; a test email from `codegraph users test-email` (12.6) arrives |
| E3 | GitHub: a release with the bundle tarball (the command is given) and a fine-grained token (this repo only, Contents read-only) | 12.9 | `curl` with the token downloads the asset, and its SHA-256 matches |
| E4 | Railway: a new project, the `qdrant`, `api`, `ui` and `db-backup` services, volumes, variables (a full table), private networking, health checks; the plan and current usage read | 12.9 | All three deployed and healthy; the API's log shows the bootstrap restored 10,160 points |
| E5 | DNS for `codegraph.autofiy.app`: the CNAME and TXT Railway shows (DNS-only if on Cloudflare) | 12.9 | Railway shows the domain verified and the certificate issued; `curl -I https://codegraph.autofiy.app` answers 200; six access requests from one machine, each with a different made-up `X-Real-IP`, still reach the limit of 5 (Railway overwrites the header) |
| E6 | Langfuse Cloud: an EU account, organization and project `codegraph-demo`, API keys | 12.10 | `codegraph trace test` against Cloud shows a trace |
| E7 | Spend limits for the demo's keys: Anthropic (a workspace with a monthly limit), Voyage, TypeSafe | 12.10 | Each console shows the limit |
| E8 | Go live: the walk-through of the whole flow with a second email address | 12.11 | Every item of "Done when" checked off |

## Sub-tasks
Each sub-task is one commit on `stage-12-public-demo`. **The user does every sign-up, purchase and DNS change** (Railway, Supabase, Resend, DNS for `codegraph.autofiy.app`, the GitHub release token, Langfuse Cloud), guided step by step ("External steps"); Claude does not create accounts or enter passwords or payment details.

| # | Sub-task | Details | Effort |
|---|---|---|---|
| 12.1 ✅ | **Design, checks and accounts** | **Goal:** fix every open detail before code. **Done (2026-12-21):** docs checked (psycopg 3 and `psycopg_pool`; Supabase's pooler, TLS and schema exposure; Resend's send API and domain records; NiceGUI `app.storage.user`; Railway's plans, volumes, networking, Dockerfiles and config as code); prices re-checked; Railway assessed and chosen (D4, D7 revised; "Railway assessment"); the design written ("The design (12.1)": callers, the contract additions and problem types, the schema, Supabase security, tokens and sessions, the budget with its numbers, abuse limits, the threat model, settings and secrets); the external steps listed with their checks ("External steps"). Accounts are created at 12.9, guided. **Depends on:** approval of this plan. | high |
| 12.2 ✅ | **The app store on Postgres** | **Goal:** the API's state in Postgres, SQLite kept for development. **Done (2026-12-21):** `AppStore` is a protocol over one shared SQL core with two backends, `SqliteStore` and `PostgresStore` (psycopg 3.3 and `psycopg_pool`; prepared statements off; a dropped connection replaced; the schema must exist and is never created). `open_store(settings)` picks Postgres when `APP_DATABASE_URL` is set (secret file `app_database_url`), schema `APP_DATABASE_SCHEMA`. Migrations are `.sql` files in `codegraph/api/migrations` (shared, or `.postgres` / `.sqlite` only), applied at start under an advisory lock: 1, Stage 10's tables (spend in micro-dollars, `owner` instead of `key_id`); 2, RLS on every table (Postgres). A Stage 10 SQLite file is converted in place. Every store call in async code now runs in a thread, including the run's spend (tracked, so shutdown waits for it). A heartbeat read every `APP_DB_HEARTBEAT_H` (24) hours; `doctor` gains `app-store` (it never writes). **Tests:** `tests/test_store.py`, one contract suite on both backends (parallel spend and turns, four replicas migrating at once, RLS, no credentials shown, the Stage 10 conversion); CI runs it against a `postgres:17-alpine` service. 1,295 unit tests pass; the OpenAPI contract and the gate are unchanged. **Depends on:** 12.1. | high |
| 12.3 ✅ | **Users, access requests, magic links and sessions** | **Goal:** people, not just keys. **Done (2026-12-21):** **Data:** migration 3 adds `users` (budget columns ready for 12.4), `login_tokens`, `sessions` and `events`, with RLS on Postgres; the store methods are shared by both backends. **Logic:** `codegraph.api.accounts.Accounts` holds the rules. **Routes:** `POST /v1/access-requests` (a honeypot field `website`), `POST /v1/auth/links`, `POST /v1/auth/sessions`, `DELETE /v1/auth/sessions/current`, `GET /v1/me`. **Problem types:** `session-required`, `access-revoked`, `link-invalid`. **Sessions:** `X-User-Session` is resolved in `authenticate` for `ui` keys (and with auth off). The caller's owner becomes `user:<id>`, and Langfuse's user id is the same, never an email. With `APP_USER_AUTH=on`, a `ui` key needs a session for every run and read except `/v1/index` (the UI's banner before sign-in). **Limits:** `X-Client-IP` is trusted from `ui` keys only, with limits per IP an hour (429) and per address a day (silent drop, shared by both public routes). **Email:** goes out through a `Mailer` off the request path. Only `LogMailer` exists so far; 12.5 adds Resend. **Admin:** created from `APP_ADMIN_EMAIL` at startup. **Contract:** v1 regenerated (additive; the UI's contract tests pass unchanged). **Left to later sub-tasks:** the user cap is enforced when approving (12.6, `capacity-full`), and the budget itself in 12.4. **Tests:** 12 store tests on both backends (parallel requests for one address make one user, parallel redeems of one link make one session, only digests stored, revoking ends sessions and links) and 16 API flow tests (`tests/test_accounts_api.py`). 1,334 unit tests pass; the gate is unchanged. **Depends on:** 12.2. | high |
| 12.4 ✅ | **Per-user budgets** | **Goal:** $0.30 a user, never overspent. **Done (2026-12-22):** migration 4 adds `reservations` (a unique index: one active run a user) and `ledger`, with RLS on Postgres. `AppContext.admit` holds `APP_RUN_RESERVE_USD` ($0.03) after the rate limit and the daily cap and before the run slot; `codegraph.api.budget.Admission` ends it once: settled at the real cost (user's spend, the day's spend and a ledger row in one transaction), or released at no charge when nothing ran. A turn's condenser call and run are one `turn` charge. **Fails closed:** a cost not fully known (no price, a run that failed part way) is charged at the reserve. The money moves before the answer is sent, so `/v1/me` is current and the next question is never refused by the last one. **Recovery:** a failed settle is retried; a reservation older than the deadline plus 10 minutes is charged at the reserve (`expired`) at startup, or when it stands in its user's way. Startup refuses a configured model without a price. Problem types `user-budget-exhausted` (403, `remaining_usd`) and `run-in-progress` (409, `Retry-After: 5`); contract v1 regenerated (additive). The user cap became 10. **Known limit:** Jev's price is kept by concrete model (`jev-1.14.0`) but the setting is the alias `jev-latest`: when TypeSafe moves it, costs become unknown and every run is charged $0.03, with a warning in the log, until the new model's price is added (an alert for it belongs in 12.10). **For 12.6:** deleting a user removes their reservation, so refuse it while a run is in flight. **Tests:** store tests on both backends (parallel reserves and settles, ten users at once) and `tests/test_budget_api.py`; 1,372 unit tests pass (29 integration and repo tests too); the gate is unchanged. **Depends on:** 12.3. | high |
| 12.5 ✅ | **Email** | **Goal:** the four messages delivered. **Done (2026-12-22, code and tests; no real email sent yet: the Resend account comes in 12.9):** `codegraph.api.mail` has `ResendMailer` (httpx; 10 s timeout; up to 3 tries on a network error, a 5xx or a rate limit, honouring `Retry-After`; one idempotency key per message, so a retry never sends twice; a spent quota or a refused sender is not retried) and `LogMailer` for development; `make_mailer` picks by `EMAIL_BACKEND`. **Refused at startup:** `resend` without `RESEND_API_KEY` or `EMAIL_FROM`; with `APP_USER_AUTH=on` and a public `APP_PUBLIC_URL`, the `log` backend and a plain-http address. Messages (admin notice, approval link, sign-in link, rejection) have text and HTML parts from the same words, escaped, loading nothing. Emails go out off the request path on two threads of their own; a failure is kept in the user's `email_error` (a failed admin notice on the requester's) with an event and `codegraph_emails_total{kind,outcome}`, and cleared by the next email that goes out. Logs and errors hold no address and no link. The rejection is sent from 12.6. **Tests:** `tests/test_mail.py` against a fake Resend server; 1,394 unit tests pass; the gate and the contract are unchanged. **Depends on:** 12.3. | medium |
| 12.6 ✅ | **Admin: API, CLI and invitations** | **Goal:** run the demo from a phone or a terminal. **Done (2026-12-22):** the rules are methods of `Accounts`, called by `/v1/admin/...` (`codegraph.api.admin`; every route behind `admin_only`) and by `codegraph users list, approve, reject, revoke, restore, resend, invite, budget, ledger, delete, test-email` (`codegraph.api.people_cli`; it works on the store directly, so it needs no key, and never migrates it). **The cap** (`APP_MAX_USERS`, 10; the admin not counted) is counted and taken in one transaction, under an advisory lock on Postgres, so two approvals at once cannot share the last place. Approving twice sends one email; an invitation of a waiting address approves it, and of an approved one sends a new link; restore sends none. **Budgets:** add, set (0 to $100) and reset-spent, each a ledger row holding the change, so the ledger sums to the user's figures. **Delete** removes the user, sessions, links, ledger, conversations and issued traces, is refused while a question of theirs runs, and leaves an audit row with their number only. The admin cannot be rejected, revoked or deleted, and an earlier `APP_ADMIN_EMAIL` stops being admin at startup. New problem types `capacity-full` and `wrong-state`; contract v1 regenerated (additive). The admin page itself is 12.7. **Tests:** store tests on both backends (ten approvals racing for three places) and `tests/test_admin_api.py` (every admin route refused to users, client keys and no session); 1,417 unit tests pass; the gate is unchanged. **Depends on:** 12.4, 12.5. | medium |
| 12.7 ✅ | **UI: landing, sign-in, budget and admin page** | **Goal:** the visitor's and the admin's flows in NiceGUI, with no logic of its own. **Done (2026-12-22):** three pages. **`/`** is the chat, or the landing page when the API says `sign_in_required` and there is no session: what the project is, one email field with "Request access" and "Email me a sign-in link", the honeypot and the privacy note. **`/auth`** shows a **Continue** button whose POST redeems the link; opening the page calls nothing, the token leaves the address bar at once, and the page loads nothing from another site. **`/admin`** lists who is waiting, who has access and who has none, with a button for each of 12.6's operations (delete asks first; the API's own reason is shown when it refuses) and reads the list again every 15 s. The session lives in `app.storage.user` (`codegraph_ui.people`) and goes along as `X-User-Session`; a session that ended leads back to signing in. The chat's header shows what is left, read again after each question; the Trace tab appears only when the API sends a link (it still sends one to everyone: 12.10). An API that is away gets a page that retries. Every response forbids framing and sends no referrer to other sites; the cookie lasts 30 days. **Tests:** the UI's 51 and the API's 1,418 unit tests pass, every fake payload and request body checked against the contract. **Looked at in a browser,** desktop and phone, against the real API on Postgres: request, approval, sign-in and one real question ($0.0075), which found and fixed the chat header running off a phone's screen. **Depends on:** 12.3–12.6 (contract). | medium |
| 12.8 ✅ | **Example answers for visitors** | **Goal:** something to see without signing in (D14). **Done (2026-12-22):** six answers of the judged release run (Eval 1): a fact (`lookup-001`), a "why" (`explanation-005`), the code graph (`structural-002`), a path across files that is `partial` and says what it did not find (`multi_hop-012`), one of the verified set (`F13`) and a refusal of a feature that does not exist (`explanation-018`). `codegraph serve examples` writes them from the committed run and the serving bundle, through the API's own conversion, into `src/codegraph/api/examples.json` (173 KB, in the image). `GET /v1/examples` serves them with no session. The landing page lists the questions, and one opens as a live answer does: verdicts, text, citations that open the embedded lines, the graph and the route (the chat's answer view, now `codegraph_ui.answer`, shared). **Honest by design:** all six were judged correct, so the page says so and gives the run's average over its 78 questions, 91%. No cost or time is shown: the run reused cached decisions, so both are lower than a live answer's. **Found on the way and fixed:** clicking a node of the chat's graph never opened its source (a coroutine was dropped). **Tests:** the file equals the run's answers and every citation has its lines (`tests/test_examples.py`); 1,421 unit tests and the UI's 55 pass; looked at in a browser, desktop and phone. **Cost:** none. **Depends on:** 12.7. | medium |
| 12.9 ✅ | **The Railway configuration** | **Goal:** the services deploy from the repo, with nothing secret in git. **Part 1, the repo's side, done (2026-12-22):** the build variable `SERVICE` picks the image (`api`, `ui`, `backup`); the Dockerfile's cache mounts are gone (Railway accepts only ids holding a service's own id); `deploy/entrypoint.sh` starts as root only on Railway, hands the volume to the app's user and drops to it with no capability; `QDRANT_API_KEY` everywhere, through one `codegraph.qdrant.connect_qdrant`; `SERVE_BOOTSTRAP` (`codegraph.serving.bootstrap`, and `codegraph serve pack` for the archive); a `backup` image that dumps, checks, prunes to 7 and restores (`deploy/backup.sh`); `deploy/railway.md` and `deploy/supabase.sql`. **Changed from the plan:** binding to `::` alone makes asyncio's socket IPv6-only (measured: IPv4 refused, the image's own health check with it), so `APP_HOST=::` opens one socket for both families, and the UI stays on `0.0.0.0`; the pin is a statement of what is served, so another index in the collection is replaced, not only a missing one. **Found:** Railway kills a stopped container at once by default, so the API gets 60 s. **Tests:** 10 new unit tests; the smoke test's production part (root's volume, no privilege left, a keyed Qdrant, an access request, backup and restore by the app's own role), run locally and added to CI; the real index from an empty volume: ready in 13 s (from a local file server, not GitHub), 10,160 points, nothing fetched at the second start; the SQL and migrations on Supabase's own Postgres image. **Cost:** none. **Part 2, guided (E1–E5), done (2026-12-22):** Supabase, Resend, the GitHub release and token, Railway (Amsterdam) and DNS; the demo answers at `https://codegraph.autofiy.app`. The API restored 10,160 points and applied migrations 1–4; one backup run by hand held 11 tables; all 13 secrets are sealed; only `ui` has a public address, and the API's routes answer 404 there. **Found by the first real sign-ins and fixed:** `/admin` did not ask a signed-out admin to sign in; a refused link led back into the session already in that browser (the admin's), so pressing Continue now ends that session first, and the pages name the signed-in account. The API's own role checks were never passed. **Left to 12.11:** the forged `X-Real-IP` check of E5 (it emails the admin), a restore of a production backup; **to 12.12:** no HSTS header yet. **Depends on:** 12.2–12.7. | high |
| 12.10 ✅ | **Langfuse Cloud and operations** | **Goal:** observable and fenced in production. **Part 1, the repo's side, done (2026-12-22):** answers link to their trace for the admin only (`Caller.sees_trace_links`; everyone still gets the trace id, which feedback needs); the admin is emailed, at most once a day, when a run used a model without a price; `doctor` gains `email` (nothing is sent) and `public-url`, both passing against production; `scripts/railway_secrets.py --only PREFIX`. **Part 2, guided (E6, E7), done (2026-12-22):** the Langfuse Cloud project `codegraph-demo` (EU, Hobby); the spend limits, set by the user and not checked from here; one live question by the admin (46 observations, $0.0064, Trace tab) and one by a user (37, $0.0056, no Trace tab), both in environment `production`. **Found by comparing the trace with the ledger, and fixed:** the graph tools' description search (`find_entity`) has a retriever of its own whose Voyage cost was traced but never counted, so that question was charged $0.0054 of its $0.0064; `codegraph.retrieval.meter` now counts each request for the question that made it, also with questions in parallel. Costs of agent runs recorded before this leave that search out where a run used it; answers and scores are unaffected. **Known:** Langfuse's total counts 5-minute cache writes twice (its cost does not). No uptime monitor. **Tasks:** `codegraph trace test` against Langfuse Cloud; links built from the Cloud URL, shown to the admin only; `doctor` checks the database, email and the public URL; an optional uptime monitor on the UI. **External (guided):** a Langfuse Cloud project (EU) and keys; provider-side spend limits for the demo's keys (Anthropic, Voyage, TypeSafe); the uptime monitor if wanted. **Depends on:** 12.9. | medium |
| 12.11 ✅ | **Go live and the end-to-end check** | **Goal:** the public demo working at `https://codegraph.autofiy.app`. **Done (2026-12-22).** **Seen in the live records:** a request, the admin's email, the approval, the user's link, the sign-in, a cited answer and the budget going down; the index restored (10,160 points); TLS; no public address but the UI's; traces in Langfuse Cloud. **Faked address:** six sign-in-link requests from one machine, each claiming another `X-Real-IP` and `X-Forwarded-For`, and the sixth was refused (unknown addresses, so no account and no email). **Restore drill:** a fresh dump of the live database by `deploy/backup.sh`, restored twice into a throwaway Postgres 17: all 11 tables equal row for row, with the same indexes, constraints and row security (a dump made on the laptop, not one read from Railway's backup volume). **Not in the live records, closed on the user's word that they checked:** a follow-up, reject, a direct invitation, revoke and restore, and the refusal at a $0.01 budget; all are covered by the unit tests. **Not seen live either:** a question charged after 12.10's cost fix. **Tasks (guided, step by step):** deploy the three services; check the bootstrap restored the index ($0); TLS valid; `api` and `qdrant` unreachable from outside; the live flow: request → admin email → approve → user email → link → a question → budget down; reject, invite and revoke; a $0.01 budget refused; a follow-up. Spend recorded in the ledger below (at most $0.10 expected). A "Public demo" section in `docs/serving.md`. **Depends on:** 12.9, 12.10. | medium |
| 12.12 ✅ | **Security review and the stage's close** | **Goal:** safe to leave running. **Done (2026-12-22):** no high-severity finding is open. **Fixed, each with a test:** (1) the public routes gave away who has access by their time (a link for a known address took 0.44 s, for an unknown one 0.07 s): both now answer no sooner than a second (`PUBLIC_ANSWER_S`); (2) one IPv6 connection holds 2^64 addresses, so the per-IP limit counts its /64; (3) access requests in someone's name used up that person's three sign-in links a day: the two are counted apart; (4) `Strict-Transport-Security` behind HTTPS and a `Content-Security-Policy` (no plugins, no framing, forms and base address our own). **Checked and sound:** tokens (256-bit, hashed, single use, spent by POST), sessions (server-side, ended by a revoke), the role on every admin route, SQL by parameters, escaped emails, sanitized answers, cookies (`Lax`, `Secure`), the forwarded IP, no secret in the branch's history, nothing sensitive in production logs, the images and CI. **Accepted:** `orjson` 3.13.0 (four advisories) and `pillow` 13.0.0 (one) have no fixed release; the app gives `orjson` only Qdrant's own answers and never calls the affected part of `pillow`, so neither is reached by a visitor's input. **Tasks:** a security review of the branch (tokens, sessions, admin routes, enumeration, form abuse, headers, the forwarded IP, SQL, the email templates, secrets in logs); fixes; the HLevelP outcome, `CLAUDE.md` and this file updated; push the branch and open the pull request. **Depends on:** 12.11. | medium |
| 12.13 ✅ | **The nightly FastAPI update** (approved by the user 2026-12-22; starts only once the site is live and the stage is merged: scheduled Actions run only from `main`, so it gets its own branch and pull request) | **Goal:** the demo follows FastAPI's releases without a hand. **Part 1, the code, done (2026-12-23):** `codegraph serve nightly` (`codegraph.serving.nightly`) and `.github/workflows/nightly-index.yml`, at 05:07 with the time zone `Asia/Jerusalem` (GitHub delays or drops jobs on the hour). What is live is Railway's own pin, so no other state is kept. The price is checked before anything is paid ($0.25 limit); the new archive is unpacked, restored and searched before it is published; the switch is confirmed from outside at the UI's new `/status`, and undone if the new release does not show up. An archive that failed at the switch is left for a person (`retry`), so it cannot take the site down every night. The API removes older bundles from its volume. The site names the served release and, when it is not the measured one, says which was measured. **Rehearsed on the real archive, 0.165.2 → 0.168.4:** 75 s, $0.068, 10,160 → 10,278 points; nothing live was touched. **Secrets (2026-12-23):** the four GitHub Actions secrets are set. Railway's project token was tried on the live project: it reaches only `codegraph-demo` production, reads the pin, and a changed variable restarted `api` (healthy in 51 s); the test variable was removed and the pin did not move. The new download token fetched the live archive with the right checksum. **Merged (PR #14), and the first watched update failed twice (2026-12-23):** (1) Railway's Wait for CI held the `api` deployment until GitHub's runs ended, the update's own included; it is now off for `api`, and the job names this case. (2) `api` refused the new index: Qdrant restores a snapshot's points over an existing collection but keeps its metadata, so the label stayed 0.165.2; the switch back trusted that label and restored nothing, leaving 0.168.4's points under it. The rehearsal had missed it by restoring into an empty collection. A forced restore now deletes the collection first, and a start also compares the point count, which repairs the live index. **Done (2026-12-23):** the fix merged (PR #15); at its start `api` put 0.165.2's 10,160 points back; then `retry` switched the site to 0.168.4 in a run of 92 s, with 10,278 points restored and `/status` naming it. The first run started by the schedule itself came on 2026-12-24, at 12:04 Israel time instead of 05:07: nothing newer, over in 24 s. **Tasks:** a scheduled GitHub Action at 05:00 Israel time all year (cron is UTC: handle the clock change); compare the newest release tag with the served one and stop at no cost when there is none; otherwise restore the current index into a temporary Qdrant, run `codegraph index --update`, check the result, pack it, publish it as a GitHub release and move `SERVE_BUNDLE_URL` and `SERVE_BUNDLE_SHA256` on Railway to it; email the admin what changed, or that it failed; any failure before the switch leaves the served index alone. The site says when the served version is not the evaluated 0.165.2. The evaluation's collection and sets are never touched. **External (guided):** the Action's secrets (Voyage, Railway, Resend). Expected cost $0.03–0.06 per release (9.7). **Depends on:** 12.11, 12.12 merged. | high |

## Ledger
| Sub-task | Run | Estimated | Actual |
|---|---|---|---|
| 12.4, 12.5 | The integration tests, run twice **by mistake** (plain `pytest` instead of CI's `-m "not integration and not repo"`): Anthropic, Jev and Voyage calls | none made beforehand | not recorded (those tests do not trace); roughly $0.05–0.15, most of it the Sonnet candidate test ("a few cents" a run) |
| 12.7 | One question through the real UI and API | under $0.01 | $0.0075 |
| 12.9–12.11 | Three questions on the live demo | about $0.03 | $0.0240 ($0.0230 charged: 12.10's uncounted search) |
| 12.13 | The nightly update rehearsed: 571,031 tokens to embed | $0.06 | $0.0683 |
| 12.13 | The first real update: built and published, not switched to | $0.0685 | $0.0683 |
