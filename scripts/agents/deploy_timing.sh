#!/usr/bin/env bash
# Where the time of a Portainer deploy goes, measured on the NAS. Read-only by default.
#
# Run it right after a «Pull and redeploy», from your computer:
#   ssh <user>@<nas> 'bash -s' < scripts/agents/deploy_timing.sh
#   ssh <user>@<nas> 'bash -s -- 90' < scripts/agents/deploy_timing.sh        # last 90 min
#   ssh <user>@<nas> 'bash -s -- 60 --build' < scripts/agents/deploy_timing.sh
#   scp scripts/agents/deploy_timing.sh <user>@<nas>:/tmp/ &&
#     ssh -t <user>@<nas> bash /tmp/deploy_timing.sh 0 --watch    # needs a terminal: Ctrl+C
# (with `sudo bash -s` if your user is not in the docker group).
#
# 1. Timeline of the deploy (Docker events): pulls, builds, containers stopped, created,
#    started and healthy. The gaps say which step was slow.
# 2. Layers of phototag:latest with their creation date: layers made in this deploy were
#    rebuilt (cache miss); old dates mean they came from the cache.
# 3. Build cache and disk usage: a pruned cache means a full rebuild every time.
# 4. Start of each container of the stack and the log of the «models» service.
# 5. Portainer's log of the deploy (git clone, compose up).
# --build: also rebuilds the image from Portainer's own copy of the repository with
#    per-step timings (tagged phototag:timing; the running stack is not touched).
# --watch: start it, then «Pull and redeploy» in Portainer, and Ctrl+C when the stack is
#    up. Every 5 s it prints the size of Portainer's copy of the repository (the git
#    clone, which leaves no Docker events) and, live, the Docker events of the deploy.
set -uo pipefail

MINUTES="${1:-60}"
BUILD="${2:-}"
PROJECT=phototag
since="$(date -d "-${MINUTES} min" +%s)"

section() { printf '\n==== %s ====\n' "$1"; }

portainer="$(docker ps --format '{{.Names}} {{.Image}}' | awk 'tolower($2) ~ /portainer/ {print $1; exit}')"
data="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$portainer" 2>/dev/null)"
# Portainer's current copy of the stack's repository (it renames the previous one *-old).
repo_dir() {
  ls -dt "$data"/compose/*/ 2>/dev/null | grep -v -- '-old/$' | while read -r dir; do
    grep -qs "^name: ${PROJECT}" "$dir/docker-compose.yml" && { echo "${dir%/}"; break; }
  done
}

if [ "$BUILD" = "--watch" ]; then
  echo "Portainer: ${portainer:-not found}  data: ${data:-?}"
  echo "Now «Pull and redeploy» in Portainer; Ctrl+C when the stack is up."
  docker events --filter type=container --filter type=image --filter type=builder \
    --format '{{.Time}}|{{.Type}}|{{.Action}}|{{index .Actor.Attributes "name"}}' |
    grep --line-buffered -Ev "exec_|\|attach\||\|resize\||\|top\|" |
    while IFS='|' read -r ts type action name; do
      printf '%s  event %-9s %-26s %s\n' "$(date -d "@$ts" '+%H:%M:%S')" "$type" "$action" "$name"
    done &
  # Ctrl+C (or the end of the ssh session) also stops the background `docker events`.
  trap 'trap - INT TERM; kill 0 2>/dev/null' INT TERM
  last=""
  while sleep 5; do
    now="$(ls -dt "$data"/compose/*/ 2>/dev/null | head -3 | while read -r d; do
      printf '%s=%s ' "$(basename "$d")" "$(du -sm "$d" 2>/dev/null | cut -f1)MB"; done)"
    [ "$now" != "$last" ] && printf '%s  repo  %s\n' "$(date '+%H:%M:%S')" "$now"
    last="$now"
  done
fi

section "Timeline of the last ${MINUTES} min (Docker events)"
docker events --since "$since" --until "$(date +%s)" \
  --format '{{.Time}}|{{.Type}}|{{.Action}}|{{index .Actor.Attributes "name"}}{{if eq .Type "image"}}{{.Actor.ID}}{{end}}' 2>/dev/null |
  grep -Ei "\|(image|builder)\||${PROJECT}|python:|postgres|tailscale" |
  grep -Ev "\|exec_(create|start|die)|\|attach\||\|resize\||\|top\|" |
  while IFS='|' read -r ts type action name; do
    printf '%s  %-9s %-28s %s\n' "$(date -d "@$ts" '+%H:%M:%S')" "$type" "$action" "$name"
  done

section "Layers of ${PROJECT}:latest (newest first)"
docker image inspect -f 'Image created: {{.Created}}  size: {{.Size}}' "${PROJECT}:latest" 2>/dev/null
docker image history --no-trunc --format '{{.CreatedAt}}\t{{.Size}}\t{{.CreatedBy}}' "${PROJECT}:latest" 2>/dev/null |
  cut -c1-170 | head -25

section "Base image"
docker image inspect -f 'python:3.12-slim pulled/created: {{.Created}}  {{index .RepoDigests 0}}' python:3.12-slim 2>/dev/null ||
  echo "python:3.12-slim not present locally (it is pulled on every build)"

section "Build cache and disk"
docker buildx du 2>/dev/null | tail -3 || true
docker system df
df -h /var/lib/docker 2>/dev/null | tail -1

section "Containers of the stack (created → started → finished)"
for id in $(docker ps -aq --filter "label=com.docker.compose.project=${PROJECT}"); do
  docker inspect -f '{{.Name}}|{{.Created}}|{{.State.StartedAt}}|{{.State.FinishedAt}}|{{.State.Status}}{{if .State.Health}} ({{.State.Health.Status}}){{end}}' "$id"
done | sort -t'|' -k3 | while IFS='|' read -r name created started finished status; do
  printf '%-28s created %s  started %s  %s\n' "${name#/}" "${created:11:8}" "${started:11:8}" "$status"
  [[ "$finished" != 0001-* ]] && printf '%-28s finished %s\n' "" "${finished:11:8}"
done

section "Log of the models service (checks and downloads)"
docker logs --timestamps "${PROJECT}-models-1" 2>&1 | tail -15

section "Web start-up (migrations)"
docker logs --timestamps "${PROJECT}-web-1" 2>&1 | grep -Ei "migrat|apply|booting|listening" | tail -10

section "Portainer's log of the deploy"
if [ -n "$portainer" ]; then
  echo "Container: $portainer"
  docker logs --since "${MINUTES}m" --timestamps "$portainer" 2>&1 | cut -c1-220 | tail -40
  echo "Copies of the repository (newest first):"
  ls -dt --full-time "$data"/compose/*/ 2>/dev/null | head -4
else
  echo "Portainer container not found:"; docker ps --format '{{.Names}} {{.Image}}'
fi

if [ "$BUILD" = "--build" ]; then
  section "Timed rebuild from Portainer's copy of the repository"
  repo="$(repo_dir)"
  if [ -z "$repo" ]; then
    echo "Portainer's copy of the repository not found under ${data}/compose"
  else
    echo "Context: $repo ($(du -sh --exclude=.git "$repo" | cut -f1) without .git)"
    start=$(date +%s)
    DOCKER_BUILDKIT=1 docker build --progress=plain --target runtime -t "${PROJECT}:timing" "$repo" 2>&1 |
      grep -E "^#[0-9]+ (\[|DONE|CACHED|transferring context)" | cut -c1-160
    echo "Total build: $(( $(date +%s) - start )) s"
  fi
fi
