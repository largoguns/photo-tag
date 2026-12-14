#!/usr/bin/env bash
# Redeploy the phototag stack in Portainer (Pull and redeploy) through its webhook.
# The URL comes from PHOTOTAG_DEPLOY_WEBHOOK (never in the repo). Optional: PHOTOTAG_URL
# (base URL of the app) to wait until /healthz answers again.
set -euo pipefail
: "${PHOTOTAG_DEPLOY_WEBHOOK:?PHOTOTAG_DEPLOY_WEBHOOK is not set}"

# Only what is already pushed is deployed: the branch must match its upstream.
git fetch -q
if [ -n "$(git status --porcelain)" ] || [ "$(git rev-parse @)" != "$(git rev-parse @{u})" ]; then
  echo "Uncommitted or unpushed changes: push first." >&2; exit 1
fi

requested=$(date +%s)
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST --max-time 30 "$PHOTOTAG_DEPLOY_WEBHOOK")
case "$code" in
  2??) echo "Deploy requested ($(git rev-parse --short @))." ;;
  *) echo "Webhook answered HTTP $code" >&2; exit 1 ;;
esac

# Optional: wait for the app (build + restart can take minutes). Done only when /healthz
# answers and says the worker beats and started after the request: web answering is not
# enough (a worker left «created» by a failed dependency went unnoticed).
if [ -n "${PHOTOTAG_URL:-}" ]; then
  sleep 30
  web=""
  for _ in $(seq 1 60); do
    if body=$(curl -fs --max-time 5 "$PHOTOTAG_URL/healthz"); then
      web=up
      state=$(printf '%s' "$body" | python3 -c '
import json, sys
data = json.load(sys.stdin)
since = data.get("worker_since") or 0
print("new" if data.get("worker") == "up" and since >= int(sys.argv[1]) else "old")
' "$requested" 2>/dev/null || echo old)
      if [ "$state" = new ]; then echo "App up, worker restarted."; exit 0; fi
    fi
    sleep 10
  done
  if [ -n "$web" ]; then
    echo "Web answers but the worker did not restart in ~10 min: check it in Portainer." >&2
  else
    echo "The app did not answer /healthz in ~10 min: check Portainer." >&2
  fi
  exit 1
fi
