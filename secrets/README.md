# Compose secrets

The demo stack (`docker-compose.yml`, Stage 10.11) mounts one file per secret at
`/run/secrets/<name>`, read through `SECRETS_DIR` (decision D5). Everything in this folder but
this README is gitignored and never enters an image (`.dockerignore` is an allowlist).

`uv run codegraph serve init` writes the missing files and never overwrites one:

| File | Read by | Written from |
|---|---|---|
| `anthropic_api_key`, `voyage_api_key`, `typesafe_api_key`, `langfuse_public_key`, `langfuse_secret_key` | the API | this machine's settings (`.env` or the environment) |
| `app_api_keys` | the API | a JSON list of `{id, sha256, kind}`; `serve init` adds the UI key's entry, `serve key` prints more |
| `ui_api_key` | the UI | generated (a `ui` kind key) |
| `ui_storage_secret` | the UI | generated (signs the visitor's session cookie) |
| `app_database_url` (optional, 12.2) | the API | written by hand for Postgres (Supabase); without it the API keeps SQLite on its volume |
| `qdrant_api_key` (optional, 12.9) | the API | written by hand when Qdrant has a key (`QDRANT__SERVICE__API_KEY`), as in production |
| `serve_fetch_token` (optional, 12.9) | the API | written by hand for `SERVE_BOOTSTRAP=on`: a GitHub token that may only read this repository |
| `resend_api_key` (optional, 12.5) | the API | written by hand for `EMAIL_BACKEND=resend`: a Resend key with sending access only |

`production/` holds the public demo's own keys (12.9), apart from the ones above so the local stack
never uses them; `scripts/railway_secrets.py` sends them to Railway (`--only LANGFUSE`: just those named so).

To rotate a secret, delete its file and run `serve init` again (for `ui_api_key`, also delete
its entry in `app_api_keys`), then `docker compose up -d` to recreate the containers. The folder
is the owner's only (0700); the files are 0644 so the containers' user (uid 10001) can read
the bind-mounted files.
