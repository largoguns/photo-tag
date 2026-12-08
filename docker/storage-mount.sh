#!/bin/sh
# Mounts the encrypted archive in Google Drive over the host folder, so the FUSE mount
# propagates to the host and from there to web and worker (docs/spec/drive-storage.md).
#
# The host folder must already be bind-mounted on $mnt (shared propagation). rclone mounts
# on top of it. Never unmount anything that is not a FUSE: as root, `fusermount -uz`
# lazily removes the topmost mount whatever its type, and at start that is the host bind,
# which would leave rclone mounted on the bare container folder, invisible outside.
#
# MOUNTINFO and ARCHIVE_MOUNT only exist for the tests.

mnt=${ARCHIVE_MOUNT:-/mnt/phototag-archive}
mountinfo=${MOUNTINFO:-/proc/self/mountinfo}

log() { echo "storage: $*" >&2; }

# The topmost mount on $mnt is a FUSE (rclone, or a dead one left by a crash).
top_is_fuse() {
  awk -v m="$mnt" '$5 == m { t = $0 } END { exit !(t ~ / - fuse/) }' "$mountinfo"
}

# Some mount on $mnt is not a FUSE: the bind of the host folder.
has_host_bind() {
  awk -v m="$mnt" '$5 == m && $0 !~ / - fuse/ { f = 1 } END { exit !f }' "$mountinfo"
}

unmount() {
  if top_is_fuse; then
    fusermount3 -uz "$mnt" 2>/dev/null || fusermount -uz "$mnt" 2>/dev/null || true
  fi
}

if top_is_fuse; then
  log "Había un montaje de Drive anterior sobre la carpeta (quizá muerto): se desmonta y se monta de nuevo"
  unmount
fi

if ! has_host_bind; then
  log "La carpeta del host no está montada en el contenedor: no se monta Drive para no ocultarla"
  exit 1
fi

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
