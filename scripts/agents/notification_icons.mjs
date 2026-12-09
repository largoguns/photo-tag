// Icons of the push notifications (docs/spec/rich-notifications.md), from the symbols of
// static/img/icons.svg (Material Symbols Rounded):
//   static/notifications/<symbol>.png        192 × 192, white glyph on the brand's circle
//   static/notifications/<symbol>-badge.png   96 × 96, white glyph on transparent (Android
//                                             status bar: only the alpha counts)
// The symbols are those of notifications/services/payloads.py (KINDS[*].icon).
//
//   scripts/agents/setup_ui.sh        # once (see browser.mjs)
//   node scripts/agents/notification_icons.mjs
import fs from "node:fs";
import path from "node:path";

import { chromium } from "./browser.mjs";

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..", "..");
const sprite = fs.readFileSync(path.join(root, "static/img/icons.svg"), "utf8");
const kinds = fs.readFileSync(path.join(root, "notifications/services/payloads.py"), "utf8");
const symbols = [...new Set([...kinds.matchAll(/Kind\(\s*"[^"]*",\s*(?:_\("[^"]*"\)|"[^"]*"),\s*"([a-z_]+)"/g)].map((m) => m[1]))];
const BRAND = "#1f5fbf";
const outDir = path.join(root, "static/notifications");
fs.mkdirSync(outDir, { recursive: true });

function symbol(name) {
  const match = sprite.match(new RegExp(`<symbol id="i-${name}" viewBox="([^"]+)">([\\s\\S]*?)</symbol>`));
  if (!match) throw new Error(`No symbol i-${name} in static/img/icons.svg`);
  return { viewBox: match[1], body: match[2] };
}

function page(name, size, badge) {
  const { viewBox, body } = symbol(name);
  const glyph = Math.round(size * (badge ? 0.9 : 0.58));
  const background = badge ? "transparent" : BRAND;
  return `<!doctype html><html><body style="margin:0;background:transparent">
    <div id="icon" style="width:${size}px;height:${size}px;border-radius:50%;background:${background};
         display:grid;place-items:center">
      <svg width="${glyph}" height="${glyph}" viewBox="${viewBox}" fill="#ffffff">${body}</svg>
    </div></body></html>`;
}

const browser = await chromium.launch();
const context = await browser.newContext({ deviceScaleFactor: 1 });
const tab = await context.newPage();
for (const name of symbols) {
  for (const [size, badge, suffix] of [[192, false, ""], [96, true, "-badge"]]) {
    await tab.setContent(page(name, size, badge));
    await tab.locator("#icon").screenshot({ path: path.join(outDir, `${name}${suffix}.png`), omitBackground: true });
  }
  console.log(`✓ ${name}`);
}
await browser.close();
