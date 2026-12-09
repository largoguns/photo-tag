#!/usr/bin/env bash
# One-time setup of Playwright for ui_check.mjs and notification_icons.mjs.
# Idempotent: does nothing when the package and the browser are already there.
#
#   scripts/agents/setup_ui.sh
#
# Package: scripts/agents/node_modules (version pinned in package.json).
# Browser: <repo>/.cache/ms-playwright (git-ignored, kept across reboots and isolated
# from other Playwright installs, which delete browsers they do not use).
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$root/.cache/ms-playwright}"

if [ ! -d "$here/node_modules/playwright" ]; then
  echo "Installing the playwright package…"
  (cd "$here" && npm install --no-audit --no-fund)
fi

version="$(node -p "require('$here/node_modules/playwright/package.json').version")"
image="mcr.microsoft.com/playwright:v$version-noble"

if ! ls "$PLAYWRIGHT_BROWSERS_PATH"/chromium_headless_shell-*/chrome-linux/headless_shell >/dev/null 2>&1; then
  mkdir -p "$PLAYWRIGHT_BROWSERS_PATH"
  if command -v docker >/dev/null && docker image inspect "$image" >/dev/null 2>&1; then
    # The official image of the same version already has the browser: no download (the
    # one of `playwright install` has been seen to hang while unpacking under WSL).
    echo "Copying the headless browser from $image…"
    docker run --rm --user "$(id -u):$(id -g)" -v "$PLAYWRIGHT_BROWSERS_PATH":/out "$image" \
      sh -c 'cp -r /ms-playwright/chromium_headless_shell-* /out/'
  else
    echo "Downloading the headless browser into $PLAYWRIGHT_BROWSERS_PATH…"
    (cd "$here" && npx playwright install chromium-headless-shell)
  fi
fi

echo "Playwright ready: node scripts/agents/ui_check.mjs http://127.0.0.1:8765 /tmp/ui-shots"
