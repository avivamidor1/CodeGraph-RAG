# The production setup: Railway, Supabase, Resend (12.9)

The public demo at `https://codegraph.autofiy.app`. Railway's config files are deprecated, so its
dashboard holds the configuration and this page is its record: change both together. Values in
*italics* are secrets: they go into the dashboards and a password manager, never into git or chat.

| Service | Built from | Volume | Reached at |
|---|---|---|---|
| `qdrant` | image `qdrant/qdrant:v1.20.3` | `/qdrant/storage` | private: `qdrant.railway.internal:6333` |
| `api` | this repo, `SERVICE=api` | `/data` | private: `api.railway.internal:8000` |
| `ui` | this repo, `SERVICE=ui` | none | public: `codegraph.autofiy.app` |
| `db-backup` | this repo, `SERVICE=backup`, a cron job | `/backups` | not reachable |

The service names matter: the private addresses are made from them.

## 1. Supabase (the database)
1. Sign in at supabase.com → **New project**. Name `codegraph-demo`, plan **Free**, a region in the
   EU (use the same area for Railway in step 4). Let it generate the database password and save it
   in your password manager; the app never uses it.
2. Make the app's own password: `openssl rand -hex 24`. Save it as "codegraph_app". (Hex only, so
   it needs no escaping in a URL.)
3. **SQL Editor** → paste [supabase.sql](supabase.sql), put the password in place of
   `PASTE-PASSWORD-HERE`, **Run**. Then clear the editor and do not save the query: it holds the
   password.
4. **Database Settings → SSL Configuration**: turn on **Enforce SSL on incoming connections**, and
   download the certificate. It is public; it goes into the repo as `deploy/ca/supabase.crt`.
5. **Integrations → Data API**: turn **Enable Data API** off.
6. **Connect** (top of the page) → **Session pooler**: copy the host (`aws-…pooler.supabase.com`)
   and the project ref (the part after `postgres.` in the user). The app's URL, one line:

   `postgresql://codegraph_app.PROJECT-REF:`*`PASSWORD`*`@POOLER-HOST:5432/postgres?sslmode=verify-full&sslrootcert=/etc/codegraph/ca/supabase.crt`

**Check:** the connection from the laptop, with the certificate's local path in the URL.

## 2. Resend (email)
1. Sign up at resend.com → **Domains → Add domain** → `codegraph.autofiy.app`, region EU.
2. Add the records it shows in Cloudflare (`autofiy.app` → **DNS → Records**), each **DNS only**.
   Leave click and open tracking **off**: tracking rewrites the sign-in links.
3. **Verify DNS records**, and wait for *Verified*. As built: a DKIM TXT record, and `send` and
   `rsend` as CNAMEs to `forge.rmta.net`.
4. **API Keys → Create**: name `codegraph-api`, permission **Sending access**, this domain only.

**Check:** `uv run codegraph users test-email` arrives.

## 3. GitHub (the served index)
A Railway volume cannot be copied into, so the API downloads the index at its first start from a
release of this repository, and refuses it unless its SHA-256 is the pinned one. (The token below is
needed while the repository is private. Keep it in any case: the address is GitHub's API.)

1. Pack it (needs the local Qdrant with the served collection):
   `uv run codegraph serve bundle --out DIR --snapshot`, then
   `uv run codegraph serve pack DIR/fastapi-0124309 --out codegraph-index-fastapi-0.165.2.tar.gz`.
   The second prints `SERVE_BUNDLE_SHA256`.
2. Attach it to a release: `gh release create index-fastapi-0.165.2 FILE`. Its download address is
   `https://api.github.com/repos/avivamidor1/CodeGraph-RAG/releases/assets/ID`, with the ID from
   `gh api repos/avivamidor1/CodeGraph-RAG/releases/tags/index-fastapi-0.165.2 --jq '.assets[0].id'`.
3. The token: GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained
   tokens → Generate**: name `codegraph-railway-fetch`, **Only select repositories** →
   `CodeGraph-RAG`, permissions **Contents: Read-only** and nothing else.

As first built (the nightly update has moved the pin since: Railway's variables say what is live):
release `index-fastapi-0.165.2`, asset 921818813, SHA-256
`ca42e180195bbe952a495142534e83347a765202435c628cabb7a5797533cadc`; the token
(`codegraph-serve-fetch-2027`) expires 2027-12-22, 22:00 UTC.
A token that expires breaks a start on an empty volume or with a new pin, so every nightly update
(section 8).

## 4. Railway
**New project → Empty project**, named `codegraph-demo`. A new project matters: private names
resolve to IPv4 only in environments made after 2025-10-16. Add every secret with the variable's
⋮ menu → **Seal**. Changes are staged: press **Deploy** when a service is complete, in this order.

**As built (2026-12-22):** project `codegraph-demo`, made with the Railway CLI: four empty services,
then the region (EU West, Amsterdam; before the volumes, which follow their service's region),
the three volumes and every variable below that is not in italics. The secrets go in with
`uv run python scripts/railway_secrets.py` (`--dry-run` checks the files), run by the owner. The
sources (image, repo and branch) are connected last: connecting one starts a deploy.

### `qdrant`
**+ Create → Docker image** `qdrant/qdrant:v1.20.3`; name it `qdrant`; attach a volume at
`/qdrant/storage`. No domain.

| Variable | Value |
|---|---|
| `QDRANT__SERVICE__API_KEY` | *`openssl rand -hex 32`* |
| `QDRANT__TELEMETRY_DISABLED` | `true` |

### `api`
**+ Create → GitHub repo** `CodeGraph-RAG`; name it `api`; attach a volume at `/data`. No domain.
Settings: health check path `/healthz`, restart policy *On Failure*, 10 retries.

| Variable | Value | Why |
|---|---|---|
| `SERVICE` | `api` | the image to build |
| `RAILWAY_RUN_UID` | `0` | volumes are root's; the entrypoint hands `/data` over and drops to uid 10001 |
| `RAILWAY_DEPLOYMENT_DRAINING_SECONDS` | `60` | the default is 0, which would cut answers off at every deploy |
| `PORT` | `8000` | where Railway's health check asks |
| `APP_HOST` | `::` | every address, IPv4 and IPv6 |
| `QDRANT_URL` | `http://qdrant.railway.internal:6333` | |
| `QDRANT_API_KEY` | *the same key as `qdrant`'s* | |
| `SERVE_BOOTSTRAP` | `on` | fetch the index when it is missing |
| `SERVE_BUNDLE_URL` | the address from step 3 | |
| `SERVE_BUNDLE_SHA256` | the hash from step 3 | |
| `SERVE_FETCH_TOKEN` | *the GitHub token* | |
| `APP_DATABASE_URL` | *the URL from step 1* | |
| `APP_USER_AUTH` | `on` | only signed-in users may ask |
| `APP_ADMIN_EMAIL` | your email address | |
| `APP_PUBLIC_URL` | `https://codegraph.autofiy.app` | where emailed links point |
| `EMAIL_BACKEND` | `resend` | |
| `EMAIL_FROM` | `CodeGraph RAG <access@codegraph.autofiy.app>` | |
| `RESEND_API_KEY` | *from step 2* | |
| `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY`, `TYPESAFE_API_KEY` | *keys made for this demo, with spend limits* | |
| `APP_API_KEYS` | the JSON entry of the UI's key (its hash, not the key) | `uv run codegraph serve key --id web --kind ui` |
| `APP_MAX_QUEUED_RUNS` | `4` | with it the API opens at most 10 database connections; Supabase Free pools 15 a role |
| `APP_DOCS` | `false` | |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | *from step 6* | without them runs are not traced |
| `LANGFUSE_BASE_URL` | `https://cloud.langfuse.com` | Langfuse Cloud, EU |
| `LANGFUSE_PROJECT_ID` | the id in the project's address | trace links need no lookup |

### `ui`
**+ Create → GitHub repo** `CodeGraph-RAG`; name it `ui`. Settings: health check path `/`.

| Variable | Value |
|---|---|
| `SERVICE` | `ui` |
| `PORT` | `8080` |
| `UI_API_URL` | `http://api.railway.internal:8000` |
| `UI_API_KEY` | *the key itself, from the same `serve key`* |
| `UI_STORAGE_SECRET` | *`openssl rand -hex 32`* |
| `UI_CLIENT_IP_HEADER` | `X-Real-IP` |
| `UI_SECURE_COOKIE` | `on` |

### `db-backup`
**+ Create → GitHub repo** `CodeGraph-RAG`; name it `db-backup`; attach a volume at `/backups`.
Settings: **Cron schedule** `17 3 * * *` (UTC), restart policy *Never*.

| Variable | Value |
|---|---|
| `SERVICE` | `backup` |
| `RAILWAY_RUN_UID` | `0` |
| `BACKUP_DATABASE_URL` | *the same as `APP_DATABASE_URL`* |

It keeps the newest 7 dumps. **To restore one:** stop `api`; in `db-backup` set the start command to
`entrypoint.sh backup.sh list` and run it once, read the name in its log, then run
`entrypoint.sh backup.sh restore NAME`; clear the start command and start `api`.

**Check:** the API's log shows `restored 10160 points at 0124309`, then
`serving codegraph_serve at 0124309`; `ui` and `api` are *Active*; `db-backup` run once by hand logs
`backup codegraph-….dump: 11 tables`.

### Deploys
Each repo service: trigger branch `main` (until the pull request is merged,
`stage-12-public-demo`), with **Wait for CI** on once it is `main` for `ui` and `db-backup`, and
**off for `api`**: with it on, Railway holds every `api` deployment until GitHub's runs on that commit
end, and the nightly update is such a run, so the two wait for each other. So merge only when the
pull request's checks are green. `api` and `qdrant` are down for a
moment at each deploy, because a volume cannot be mounted twice. A redeploy of `ui` signs everyone
out (its session store is in the container).

**A new release of the index:** pack it, attach it to a new GitHub release, change
`SERVE_BUNDLE_URL` and `SERVE_BUNDLE_SHA256`, deploy `api`. The pin is what is served: the API
replaces its collection when it is another index.

## 5. The domain
1. Railway, `ui` → **Settings → Networking → + Custom Domain** → `codegraph.autofiy.app`, port 8080.
2. In Cloudflare add the CNAME and the TXT record it shows, both **DNS only** (grey cloud): a second
   proxy in front can break the page's WebSocket.
3. Wait for the green check mark in Railway (minutes, at worst hours).

As built (2026-12-22): a Let's Encrypt certificate that Railway renews; `http` redirects to `https`.

**Check:** `curl -I https://codegraph.autofiy.app` answers 200, and six sign-in-link requests for
unknown addresses from one machine, each with a different made-up `X-Real-IP`, still reach the
limit of 5 (passed 2026-12-22).

## 6. Langfuse Cloud (traces, 12.10)
The evaluation stays on the laptop's Langfuse; the demo's traces go to a project of their own, in
environment `production` (`APP_LANGFUSE_ENVIRONMENT`). Only the admin's answers link to them.

1. Sign up at `cloud.langfuse.com` (the EU region), plan **Hobby** (free). Organization and project:
   `codegraph-demo`.
2. The project's **Settings → API Keys → Create new API keys**. Save the two keys as
   `secrets/production/langfuse_public_key` and `secrets/production/langfuse_secret_key`.
3. `uv run python scripts/railway_secrets.py --only LANGFUSE`, then the two settings above; seal the
   secret key, deploy `api`.

**Check:** a question asked on the site appears in **Tracing**, environment `production`, and the
admin's answer has a **Trace** tab that opens it.

## 7. Spend limits and alerts (12.10)
A second fuse behind the app's own budgets (`APP_DEFAULT_BUDGET_USD` a user, `APP_DAILY_BUDGET_USD`
a day): a monthly limit on the demo's own
Anthropic workspace (the default workspace cannot have one), and what Voyage's and TypeSafe's
consoles offer. When a model has no price (Jev's alias moved to a new version), the admin gets an
email, at most once a day: add the price to `LLM_PRICES_PER_MTOK` and deploy `api`.

## 8. The nightly update (12.13)
The workflow `.github/workflows/nightly-index.yml` needs four repository secrets (GitHub →
**Settings → Secrets and variables → Actions**):

| Secret | What |
|---|---|
| `RAILWAY_TOKEN` | a **project token** of `codegraph-demo`, environment `production` (Railway → the project → **Settings → Tokens**); it reaches only that environment |
| `VOYAGE_API_KEY` | the demo's Voyage key, with its spend limit |
| `RESEND_API_KEY` | the demo's Resend key |
| `APP_ADMIN_EMAIL` | where the result goes |

GitHub's own token publishes the archive, so nothing else is needed there. On Railway,
`SERVE_FETCH_TOKEN` must be valid at every update: renew it before it expires, the same way as in
section 3, and send it with `uv run python scripts/railway_secrets.py --only SERVE_FETCH_TOKEN`.

The job reads and writes `SERVE_BUNDLE_URL` and `SERVE_BUNDLE_SHA256` only, but its token could do
more in that environment: treat it like a password.
