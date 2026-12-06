#!/bin/sh
# Started as root only to make the data dir ours (a Home Assistant app gets a
# root-owned /data); the app itself always runs as the unprivileged `hub` user.
set -e
if [ "$(id -u)" = 0 ]; then
    mkdir -p "$DATA_DIR"
    [ "$(stat -c %u "$DATA_DIR")" = "$(id -u hub)" ] || chown -R hub:hub "$DATA_DIR"
    exec setpriv --reuid=hub --regid=hub --init-groups "$@"
fi
exec "$@"
