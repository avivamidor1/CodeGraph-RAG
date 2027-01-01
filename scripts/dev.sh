#!/usr/bin/env bash
# Start or pause the local development environment with one command:
#
#   scripts/dev.sh up              Langfuse (if configured), Qdrant, the API and the UI, then the doctor
#   scripts/dev.sh up --db         the same without the API and the UI
#   scripts/dev.sh pause           stop this project's containers; every volume is kept
#   scripts/dev.sh pause --langfuse   stop Langfuse too
#   scripts/dev.sh status          what is running
#
# 'up' rebuilds the API and UI images first (seconds when nothing changed), so they never run old
# code; --no-build skips that. It ends with 'codegraph doctor', which makes one cheap paid call to
# each model service; --no-check skips that.
#
# Langfuse is another Compose project, and other projects may use it, so 'pause' leaves it running
# unless asked. DEV_LANGFUSE_PROJECT (the environment, else .env) is its Compose project name, as
# 'docker compose ls -a' shows it; empty: this script leaves Langfuse alone.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

usage() {
  cat <<'USAGE'
usage: scripts/dev.sh up [--db] [--no-build] [--no-check]
       scripts/dev.sh pause [--langfuse]
       scripts/dev.sh status
USAGE
}

die() {
  echo "dev: $*" >&2
  exit 1
}

bad_option() {
  echo "dev: unknown option for '$1': $2" >&2
  usage >&2
  exit 2
}

# Only this one line of .env is read: sourcing the file would put every secret in the environment.
langfuse_project() {
  if [ -n "${DEV_LANGFUSE_PROJECT+set}" ]; then
    echo "$DEV_LANGFUSE_PROJECT"
  elif [ -f .env ]; then
    sed -n 's/^DEV_LANGFUSE_PROJECT=//p' .env | tail -n 1 | tr -d "\"' \r"
  fi
}

need_docker() {
  docker info >/dev/null 2>&1 || die "Docker is not running. Start Docker Desktop, then try again."
}

# Langfuse's containers by label: its Compose file lives in another project.
langfuse_exists() {
  [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$1")" ]
}

up() {
  local db=false build=true check=true project
  for arg in "$@"; do
    case $arg in
      --db) db=true ;;
      --no-build) build=false ;;
      --no-check) check=false ;;
      *) bad_option up "$arg" ;;
    esac
  done
  need_docker

  project=$(langfuse_project)
  if [ -z "$project" ]; then
    echo "==> Langfuse: DEV_LANGFUSE_PROJECT is not set, left alone"
  elif langfuse_exists "$project"; then
    echo "==> Langfuse ($project)"
    docker compose -p "$project" start
  else
    # Tracing is optional, so this does not stop the rest.
    echo "dev: no containers of the Compose project '$project': Langfuse not started" >&2
  fi

  local args=(up -d --wait --wait-timeout 180)
  if $db; then
    echo "==> Qdrant"
    args+=(qdrant)
  else
    echo "==> Qdrant, the API and the UI"
    if $build; then args+=(--build); fi
  fi
  docker compose "${args[@]}" || die "a service did not become healthy: see 'docker compose logs'"

  if ! $db; then
    echo "==> UI: http://127.0.0.1:8080   API: http://127.0.0.1:8000"
  fi
  if $check; then
    echo "==> Health check"
    uv run codegraph doctor
  fi
}

pause() {
  local langfuse=false project
  for arg in "$@"; do
    case $arg in
      --langfuse) langfuse=true ;;
      *) bad_option pause "$arg" ;;
    esac
  done
  need_docker

  project=$(langfuse_project)
  if $langfuse && [ -z "$project" ]; then
    die "--langfuse needs DEV_LANGFUSE_PROJECT (the names: docker compose ls -a)"
  fi

  echo "==> Stopping this project's containers (data is kept)"
  docker compose stop
  if $langfuse; then
    echo "==> Stopping Langfuse ($project)"
    docker compose -p "$project" stop
  elif [ -n "$project" ]; then
    echo "Langfuse ($project) was left alone; 'pause --langfuse' stops it too."
  fi
}

status() {
  [ $# -eq 0 ] || bad_option status "$1"
  need_docker
  local project
  docker compose ps -a --format 'table {{.Service}}\t{{.Status}}'
  project=$(langfuse_project)
  if [ -n "$project" ]; then
    echo
    echo "Langfuse ($project):"
    docker compose -p "$project" ps -a --format 'table {{.Service}}\t{{.Status}}'
  fi
}

command=${1:-}
[ $# -eq 0 ] || shift
case $command in
  up) up "$@" ;;
  pause) pause "$@" ;;
  status) status "$@" ;;
  -h | --help | help) usage ;;
  *)
    usage >&2
    exit 2
    ;;
esac
