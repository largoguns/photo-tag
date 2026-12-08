#!/bin/sh
# Healthcheck of «storage» (docs/spec/drive-storage.md): healthy only when the host folder
# is bind-mounted with shared propagation (so Drive reaches the host, web and worker), Drive
# is mounted in its «archive» subfolder and the marker of the archive can be read.
#
# MOUNTINFO and ARCHIVE_HOST only exist for the tests.

host=${ARCHIVE_HOST:-/mnt/phototag-archive}
mnt=$host/archive
mountinfo=${MOUNTINFO:-/proc/self/mountinfo}

awk -v m="$host" '$5 == m && $0 !~ / - fuse/' "$mountinfo" | grep -q 'shared:' \
  && awk -v m="$mnt" '$5 == m { t = $0 } END { exit !(t ~ / - fuse/) }' "$mountinfo" \
  && head -c 1 "$mnt/.phototag-archive" > /dev/null
