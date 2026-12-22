#!/usr/bin/env bash
# A smoke test of the images (Stage 10.12; 12.9 adds the production part and the backup), run in
# CI after they are built and locally:
#
#   for s in api ui backup; do docker build --target $s -t codegraph-$s:ci .; done
#   scripts/smoke_images.sh codegraph-api:ci codegraph-ui:ci codegraph-backup:ci
#
# No secrets and no model calls: Qdrant runs empty, the API gets a throwaway key list, and the
# containers run as Compose runs them (read-only root, tmpfs /tmp, no capabilities, no
# privilege gain, secrets as files; a tmpfs stands in for the cache volume). Checked: the API's /healthz 200, /readyz 503 with no index,
# a request without a key 401, the UI's page 200 and the API's health as the UI container sees
# it, both images' health checks, no secret in either container's environment, uid 10001, and
# no traceback in either container's logs.
#
# Then as production runs them (Railway, deploy/railway.md): the API started as root on a volume
# that is root's, listening on ::, with sign-in on and SQLite and logged email behind it, must
# drop to uid 10001 for good, reach a Qdrant that wants a key, and take an access request; the
# backup image, started the same way, must dump a Postgres, prune, and restore the dump.
set -euo pipefail

API_IMAGE=${1:-codegraph-api:ci}
UI_IMAGE=${2:-codegraph-ui:ci}
BACKUP_IMAGE=${3:-codegraph-backup:ci}
QDRANT_IMAGE=${QDRANT_IMAGE:-qdrant/qdrant:v1.20.3}
RUN_ID=cg-smoke-$$
NET=$RUN_ID
SECRETS=$(mktemp -d)
API_PORT=${API_PORT:-18000}
UI_PORT=${UI_PORT:-18080}
PROD_PORT=${PROD_PORT:-18001}

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    for c in api ui prod-api; do
      echo "--- logs of $RUN_ID-$c" >&2
      docker logs "$RUN_ID-$c" 2>&1 | tail -n 40 >&2 || true
    done
  fi
  docker rm -fv "$RUN_ID-qdrant" "$RUN_ID-api" "$RUN_ID-ui" "$RUN_ID-prod-qdrant" \
    "$RUN_ID-prod-api" "$RUN_ID-postgres" >/dev/null 2>&1 || true
  docker volume rm "$RUN_ID-data" "$RUN_ID-backups" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$SECRETS"
  exit "$status"
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "ok    $*"; }

# A throwaway UI key and its entry; nothing here is a real secret.
UI_KEY="cgk_smoke_$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
UI_SHA=$(printf '%s' "$UI_KEY" | sha256sum | cut -d' ' -f1)
printf '[{"id": "smoke-ui", "sha256": "%s", "kind": "ui"}]\n' "$UI_SHA" >"$SECRETS/app_api_keys"
printf '%s\n' "$UI_KEY" >"$SECRETS/ui_api_key"
od -An -N32 -tx1 /dev/urandom | tr -d ' \n' >"$SECRETS/ui_storage_secret"
chmod 0755 "$SECRETS" && chmod 0644 "$SECRETS"/*

# shellcheck disable=SC2054  # the commas are tmpfs options, not array separators
HARDENED=(--read-only --tmpfs /tmp:size=64m,mode=1777 --cap-drop ALL
  --security-opt no-new-privileges:true)

docker network create "$NET" >/dev/null
docker run -d --name "$RUN_ID-qdrant" --network "$NET" --network-alias qdrant "$QDRANT_IMAGE" >/dev/null

docker run -d --name "$RUN_ID-api" --network "$NET" --network-alias api "${HARDENED[@]}" \
  --tmpfs /data/cache:size=64m,uid=10001,gid=10001 \
  -e SECRETS_DIR=/run/secrets -e QDRANT_URL=http://qdrant:6333 -e APP_INDEX_POLL_S=2 \
  -v "$SECRETS/app_api_keys:/run/secrets/app_api_keys:ro" \
  -p "127.0.0.1:$API_PORT:8000" "$API_IMAGE" >/dev/null

docker run -d --name "$RUN_ID-ui" --network "$NET" "${HARDENED[@]}" \
  -e SECRETS_DIR=/run/secrets -e UI_API_URL=http://api:8000 \
  -v "$SECRETS/ui_api_key:/run/secrets/ui_api_key:ro" \
  -v "$SECRETS/ui_storage_secret:/run/secrets/ui_storage_secret:ro" \
  -p "127.0.0.1:$UI_PORT:8080" "$UI_IMAGE" >/dev/null

# As production: root at the start, root's volume (a fresh named volume at /data hides nothing
# of the image but its two folders), secrets as variables, a Qdrant with a key.
docker volume create "$RUN_ID-data" >/dev/null
docker run --rm --user 0 --entrypoint sh -v "$RUN_ID-data:/v" "$API_IMAGE" \
  -c 'chown root:root /v && chmod 0755 /v'
docker run -d --name "$RUN_ID-prod-qdrant" --network "$NET" --network-alias prod-qdrant \
  -e QDRANT__SERVICE__API_KEY=smoke-key "$QDRANT_IMAGE" >/dev/null
docker run -d --name "$RUN_ID-prod-api" --network "$NET" --network-alias prod-api --user 0 \
  -v "$RUN_ID-data:/data" -e APP_HOST=:: -e APP_USER_AUTH=on -e APP_ADMIN_EMAIL=admin@example.com \
  -e APP_API_KEYS="$(cat "$SECRETS/app_api_keys")" \
  -e QDRANT_URL=http://prod-qdrant:6333 -e QDRANT_API_KEY=smoke-key -e APP_INDEX_POLL_S=2 \
  -p "127.0.0.1:$PROD_PORT:8000" "$API_IMAGE" >/dev/null
docker run -d --name "$RUN_ID-postgres" --network "$NET" --network-alias postgres \
  -e POSTGRES_PASSWORD=smoke --entrypoint docker-entrypoint.sh --user 0 \
  "$BACKUP_IMAGE" postgres >/dev/null

# Wait for an HTTP status from a URL (up to about 90 s).
wait_for() {
  local url=$1 want=$2 got=""
  for _ in $(seq 1 90); do
    got=$(curl -s -o /dev/null -w '%{http_code}' "$url" || true)
    [ "$got" = "$want" ] && return 0
    sleep 1
  done
  fail "$url gave $got, expected $want"
}

wait_for "http://127.0.0.1:$API_PORT/healthz" 200 && pass "api /healthz 200"
wait_for "http://127.0.0.1:$API_PORT/readyz" 503 && pass "api /readyz 503 with no index"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:$API_PORT/v1/ask" \
  -H 'content-type: application/json' -d '{"question": "Which functions call get_dependant?"}')
[ "$code" = 401 ] || fail "a request without a key gave $code, expected 401"
pass "api refuses a request without a key (401)"
code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$API_PORT/v1/index" \
  -H "Authorization: Bearer $UI_KEY")
[ "$code" = 200 ] || [ "$code" = 503 ] || fail "/v1/index with the key gave $code"
pass "api accepts the key (/v1/index $code)"

wait_for "http://127.0.0.1:$UI_PORT/" 200 && pass "ui / 200"
docker exec "$RUN_ID-ui" python -c "import urllib.request as u; \
assert u.urlopen('http://api:8000/healthz', timeout=5).status == 200" \
  || fail "the ui container cannot reach the api"
pass "ui reaches the api by name"

for c in api ui; do
  for _ in $(seq 1 120); do
    health=$(docker inspect -f '{{.State.Health.Status}}' "$RUN_ID-$c")
    [ "$health" = healthy ] && break
    [ "$health" = unhealthy ] && fail "$c is unhealthy"
    sleep 1
  done
  [ "$health" = healthy ] || fail "$c health is $health"
  pass "$c health check: healthy"
  if docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$RUN_ID-$c" \
    | grep -iE '^[A-Z_]*(API_KEY|SECRET|TOKEN|PASSWORD)[A-Z_]*=' | grep -vE '^(GPG_KEY|SECRETS_DIR)='; then
    fail "$c has a secret in its environment"
  fi
  [ "$(docker exec "$RUN_ID-$c" id -u)" = 10001 ] || fail "$c does not run as uid 10001"
  pass "$c runs as uid 10001 with no secret in its environment"
done

# Health checks and plain GETs must not leave tracebacks in the logs.
for c in api ui; do
  if grep -q Traceback <<<"$(docker logs "$RUN_ID-$c" 2>&1)"; then
    fail "$c logged a traceback"
  fi
done
pass "no traceback in either container's logs"

# --- as production ---
wait_for "http://127.0.0.1:$PROD_PORT/healthz" 200 && pass "started as root on root's volume: /healthz 200"
proc=$(docker exec "$RUN_ID-prod-api" cat /proc/1/status | tr '\t' ' ')
for want in 'Uid: 10001 10001 10001 10001' 'Gid: 10001 10001 10001 10001' \
  'CapEff: 0000000000000000' 'CapPrm: 0000000000000000' 'NoNewPrivs: 1'; do
  grep -qx "$want" <<<"$proc" || fail "the API's process is not unprivileged ($want)"
done
pass "the API dropped to uid 10001, with no capability and no way back"
docker exec "$RUN_ID-prod-api" test -f /data/cache/app.sqlite || fail "no store on the volume"
detail=$(curl -s "http://127.0.0.1:$PROD_PORT/v1/index" -H "Authorization: Bearer $UI_KEY")
grep -q "no usable index" <<<"$detail" || fail "the keyed Qdrant was not reached: $detail"
pass "the API reaches Qdrant with its key"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:$PROD_PORT/v1/access-requests" \
  -H "Authorization: Bearer $UI_KEY" -H 'X-Client-IP: 203.0.113.7' \
  -H 'content-type: application/json' -d '{"email": "visitor@example.com"}')
[ "$code" = 202 ] || fail "an access request gave $code, expected 202"
pass "an access request is taken (202)"

psql_() { docker exec "$RUN_ID-postgres" psql -h 127.0.0.1 -U postgres -qtA -v ON_ERROR_STOP=1 -c "$1"; }
for _ in $(seq 1 60); do psql_ 'select 1' >/dev/null 2>&1 && break; sleep 1; done
# The production shape: a role that owns the schema and nothing else, and row security on.
psql_ "create role codegraph_app login password 'smoke'; create schema codegraph authorization codegraph_app;
  set role codegraph_app; create table codegraph.t (a int primary key);
  alter table codegraph.t enable row level security; insert into codegraph.t values (1), (2)"
backup() {
  docker run --rm --user 0 --network "$NET" -v "$RUN_ID-backups:/backups" -e BACKUP_KEEP=2 \
    -e BACKUP_DATABASE_URL=postgresql://codegraph_app:smoke@postgres:5432/postgres \
    "$BACKUP_IMAGE" "$@"
}
for _ in 1 2 3; do backup >/dev/null; sleep 1; done
kept=$(backup backup.sh list)
[ "$(wc -l <<<"$kept")" -eq 2 ] || fail "the backups are not pruned to 2: $kept"
newest=${kept%% *}
psql_ "delete from codegraph.t; insert into codegraph.t values (9)"
backup backup.sh restore "$newest" >/dev/null
[ "$(psql_ 'select sum(a) from codegraph.t')" = 3 ] || fail "the restored table differs"
pass "backups are dumped, pruned to the newest 2, and restored by the app's own role"
if docker run --rm --network "$NET" -e BACKUP_DATABASE_URL=postgresql://x:y@postgres:5432/postgres \
  "$BACKUP_IMAGE" >/dev/null 2>&1; then fail "a failed dump exits 0"; fi
pass "a failed dump is a failed run"

echo "smoke test passed"
