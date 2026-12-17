#!/bin/sh
# What the image starts (the Dockerfile's ENTRYPOINT, under tini), before main.py.
#
# Railway mounts a volume as root, and the bots run as their own user, `bots`: as root, a volume holding
# the data key and the reserve copies could not be read or written by them. So, when the container starts
# as root (this image's default; Railway's too, unless RAILWAY_RUN_UID says otherwise), this hands the
# volume -- RAILWAY_VOLUME_MOUNT_PATH, which Railway sets, or MUMU_VOLUME_PATH elsewhere -- to `bots`, then
# starts the command as `bots` with setpriv: no capabilities, none to gain (no_new_privs), its own groups.
# `/` is never handed over, whatever a setting says.
#
# HOME must follow the user. setpriv changes the user but not the environment, so HOME stayed /root, and
# libpq looks for a client certificate at $HOME/.postgresql/postgresql.crt on every SSL connection: a
# missing file is fine, but "Permission denied" (EACCES, which /root gives `bots`) is fatal. That is what
# stopped 3.0.0's first start on Railway (2026-12-17 08:04): no database. Local runs without SSL never
# looked for the file, so only a test against an SSL server shows it.
#
# Started as any other user (`--user`, RAILWAY_RUN_UID), it changes nothing and runs the command as that user.
set -e
if [ "$(id -u)" = "0" ]; then
    for path in "$RAILWAY_VOLUME_MOUNT_PATH" "$MUMU_VOLUME_PATH"; do
        case "$path" in
            ""|/) continue ;;
        esac
        if [ -d "$path" ]; then
            chown -R bots:bots "$path" 2>/dev/null || true
        fi
    done
    export HOME=/home/bots
    exec setpriv --reuid=bots --regid=bots --init-groups --no-new-privs --inh-caps=-all --bounding-set=-all "$@"
fi
exec "$@"
