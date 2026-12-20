#!/usr/bin/env bash
# A smoke test of the two images (Stage 10.12), run in CI after they are built and locally:
#
#   docker build --target api -t codegraph-api:ci . && docker build --target ui -t codegraph-ui:ci .
#   scripts/smoke_images.sh codegraph-api:ci codegraph-ui:ci
#
# No secrets and no model calls: Qdrant runs empty, the API gets a throwaway key list, and the
# containers run as Compose runs them (read-only root, tmpfs /tmp, no capabilities, no
# privilege gain, secrets as files; a tmpfs stands in for the cache volume). Checked: the API's /healthz 200, /readyz 503 with no index,
# a request without a key 401, the UI's page 200 and the API's health as the UI container sees
# it, both images' health checks, no secret in either container's environment, uid 10001, and
# no traceback in either container's logs.
set -euo pipefail

API_IMAGE=${1:-codegraph-api:ci}
UI_IMAGE=${2:-codegraph-ui:ci}
QDRANT_IMAGE=${QDRANT_IMAGE:-qdrant/qdrant:v1.20.3}
RUN_ID=cg-smoke-$$
NET=$RUN_ID
SECRETS=$(mktemp -d)
API_PORT=${API_PORT:-18000}
UI_PORT=${UI_PORT:-18080}

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    for c in api ui; do
      echo "--- logs of $RUN_ID-$c" >&2
      docker logs "$RUN_ID-$c" 2>&1 | tail -n 40 >&2 || true
    done
  fi
  docker rm -f "$RUN_ID-qdrant" "$RUN_ID-api" "$RUN_ID-ui" >/dev/null 2>&1 || true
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
  if docker logs "$RUN_ID-$c" 2>&1 | grep -q Traceback; then
    fail "$c logged a traceback"
  fi
done
pass "no traceback in either container's logs"

echo "smoke test passed"
