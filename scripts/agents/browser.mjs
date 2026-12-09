// Playwright for the scripts in scripts/agents, installed once by setup_ui.sh.
//
// The package lives in scripts/agents/node_modules (pinned in package.json) and the
// browser in <repo>/.cache/ms-playwright: both survive reboots (unlike /tmp), and no
// other Playwright install on the machine can garbage-collect this browser.
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
export const repoRoot = path.resolve(here, "..", "..");
process.env.PLAYWRIGHT_BROWSERS_PATH ||= path.join(repoRoot, ".cache", "ms-playwright");

const require = createRequire(import.meta.url);
let playwright;
try {
  playwright = require("playwright");
} catch {
  console.error("Playwright is not installed. Run once: scripts/agents/setup_ui.sh");
  process.exit(2);
}

export const { chromium } = playwright;
