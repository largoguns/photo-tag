#!/bin/sh
# Healthcheck of «storage» (docs/spec/drive-storage.md): healthy only when Drive is
# mounted on top of the host folder, that bind is shared (so the mount reaches the host,
# web and worker) and the marker of the archive can be read.
#
# MOUNTINFO and ARCHIVE_MOUNT only exist for the tests.

mnt=${ARCHIVE_MOUNT:-/mnt/phototag-archive}
mountinfo=${MOUNTINFO:-/proc/self/mountinfo}

[ "$(awk -v m="$mnt" '$5 == m' "$mountinfo" | wc -l)" -ge 2 ] \
  && awk -v m="$mnt" '$5 == m && $0 !~ / - fuse/' "$mountinfo" | grep -q 'shared:' \
  && head -c 1 "$mnt/.phototag-archive" > /dev/null
