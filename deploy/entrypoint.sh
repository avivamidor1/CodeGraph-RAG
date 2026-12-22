#!/bin/sh
# Runs the image's command as an unprivileged user on a volume that starts out root's (12.9).
#
# Railway mounts volumes owned by root, so a service with one is started as root
# (RAILWAY_RUN_UID=0). Then, and only then, this gives the volume's folders (APP_VOLUME_DIRS)
# to APP_UID and drops to that user for good. Started as any other user, as Compose does, it
# just runs the command.
set -eu

if [ "$(id -u)" = 0 ]; then
  uid=${APP_UID:?}
  for dir in ${APP_VOLUME_DIRS:-}; do
    mkdir -p "$dir"
    # Only what is not the user's yet: a restart does not walk the files again and again.
    find "$dir" ! -user "$uid" -exec chown -h "$uid:$uid" {} +
  done
  # Not root's home: libpq looks for certificates there and fails when it may not read it.
  export HOME=/nonexistent
  exec setpriv --reuid="$uid" --regid="$uid" --clear-groups --inh-caps=-all --no-new-privs "$@"
fi
exec "$@"
