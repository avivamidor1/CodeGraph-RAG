#!/bin/sh
# The nightly dump of the app's Postgres schema (12.9), and how to put one back.
# Supabase's free plan keeps no backups.
#
#   backup.sh                 dump to BACKUP_DIR, check it, keep the newest BACKUP_KEEP
#   backup.sh list            the dumps kept
#   backup.sh restore FILE    put FILE (a name from the list) back, all or nothing: the app's
#                             tables are replaced by the dump's. Stop the API first.
#
# BACKUP_DATABASE_URL is the API's APP_DATABASE_URL. The schema itself must exist.
set -eu

dir=${BACKUP_DIR:-/backups}
schema=${APP_DATABASE_SCHEMA:-codegraph}
keep=${BACKUP_KEEP:-7}

dumps() { find "$dir" -maxdepth 1 -name 'codegraph-*.dump' | sort -r; }

case ${1:-dump} in
  dump)
    out=$dir/codegraph-$(date -u +%Y%m%dT%H%M%SZ).dump
    part=$dir/.partial
    pg_dump --dbname="${BACKUP_DATABASE_URL:?}" --schema="$schema" --format=custom \
      --no-owner --no-privileges --file="$part"
    tables=$(pg_restore --list "$part" | grep -c 'TABLE DATA')
    mv "$part" "$out"
    # Only after a good dump, so failures never eat the old ones.
    dumps | tail -n "+$((keep + 1))" | while read -r old; do rm -- "$old"; done
    echo "backup $(basename "$out"): $tables tables, $(wc -c <"$out") bytes, $(dumps | wc -l) kept"
    ;;
  list)
    dumps | while read -r file; do echo "$(basename "$file") $(wc -c <"$file") bytes"; done
    ;;
  restore)
    file=$dir/$(basename "${2:?restore needs a file name from the list}")
    pg_restore --dbname="${BACKUP_DATABASE_URL:?}" --schema="$schema" --clean --if-exists \
      --no-owner --no-privileges --single-transaction --exit-on-error "$file"
    echo "restored $(basename "$file")"
    ;;
  *)
    echo "usage: backup.sh [dump | list | restore FILE]" >&2
    exit 2
    ;;
esac
