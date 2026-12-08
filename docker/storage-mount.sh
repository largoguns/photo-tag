#!/bin/sh
# Mounts the encrypted archive in Google Drive in a subfolder of the host folder, so the
# FUSE mount propagates to the host and from there to web and worker
# (docs/spec/drive-storage.md).
#
# The host folder (HOST_ARCHIVE_MOUNT) is bind-mounted on $host with shared propagation and
# Drive goes in $host/archive. web and worker bind the same host folder, never the FUSE
# itself, so every later mount or unmount of Drive reaches them without restarting.
#
# Never unmount anything that is not a FUSE: as root, `fusermount -uz` lazily removes the
# topmost mount whatever its type.
#
# MOUNTINFO and ARCHIVE_HOST only exist for the tests.

host=${ARCHIVE_HOST:-/mnt/phototag-archive}
mnt=$host/archive
mountinfo=${MOUNTINFO:-/proc/self/mountinfo}

log() { echo "storage: $*" >&2; }

# The topmost mount on $mnt is a FUSE (rclone, or a dead one left by a crash).
top_is_fuse() {
  awk -v m="$mnt" '$5 == m { t = $0 } END { exit !(t ~ / - fuse/) }' "$mountinfo"
}

# The host folder is bind-mounted on $host.
has_host_bind() {
  awk -v m="$host" '$5 == m && $0 !~ / - fuse/ { f = 1 } END { exit !f }' "$mountinfo"
}

unmount() {
  if top_is_fuse; then
    fusermount3 -uz "$mnt" 2>/dev/null || fusermount -uz "$mnt" 2>/dev/null || true
  fi
}

if top_is_fuse; then
  log "Había un montaje de Drive anterior en la carpeta (quizá muerto): se desmonta y se monta de nuevo"
  unmount
fi

if ! has_host_bind; then
  log "La carpeta del host no está montada en el contenedor: no se monta Drive para no ocultarla"
  exit 1
fi

mkdir -p "$mnt"
rclone mount gcrypt:archive "$mnt" --config /dev/null --cache-dir /cache \
  --vfs-cache-mode full --vfs-cache-max-age 8760h --vfs-write-back 10s \
  --dir-cache-time 8760h --poll-interval 1m --drive-use-trash=true \
  --tpslimit 8 --transfers 4 --allow-other --allow-non-empty --umask 002 \
  --uid "${PUID:-1000}" --gid "${PGID:-100}" --rc --rc-addr :5572 &
pid=$!
trap 'kill -TERM $pid 2>/dev/null; wait $pid; unmount; exit 0' TERM INT
wait $pid
status=$?
unmount
exit $status
