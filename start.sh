#!/bin/sh
# The image's entry point. A host mounts a volume as root, so when started as root this hands the volume to the
# bots' user, then starts the command as that user with no privileges.
set -e
if [ "$(id -u)" = "0" ]; then
    for path in "$RAILWAY_VOLUME_MOUNT_PATH" "$VOLUME_PATH"; do
        case "$path" in
            ""|/) continue ;;
        esac
        if [ -d "$path" ]; then
            chown -R bots:bots "$path" 2>/dev/null || true
        fi
    done
    # libpq looks in $HOME for a certificate, and /root would be refused.
    export HOME=/home/bots
    exec setpriv --reuid=bots --regid=bots --init-groups --no-new-privs --inh-caps=-all --bounding-set=-all "$@"
fi
exec "$@"
