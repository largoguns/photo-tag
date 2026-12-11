// The app's frame on every screen (docs/spec/desktop-layout.md, 1): from 1200 px the side
// bar (drawer, or the folded rail on screens of images) is at the left and the avatar menu
// at its foot, never top right; the page title never runs under the search; no screen
// scrolls sideways. Screens without the frame (immersive view, then-and-now, phone scan)
// are listed apart.
//
// With the dev server on seeded data and the list from screen_urls.py:
//   python scripts/agents/screen_urls.py > /tmp/screens.txt
//   node scripts/agents/shell_audit.mjs http://127.0.0.1:8765 /tmp/screens.txt /tmp/shell-shots
// Exits with status 1 when a screen breaks a rule. UI_WIDTHS=1200,1440 (default 1440).
import fs from "node:fs";
import path from "node:path";

import { chromium } from "./browser.mjs";

const base = process.argv[2] || "http://127.0.0.1:8765";
const urls = fs.readFileSync(process.argv[3] || "/tmp/screens.txt", "utf8").split("\n").map((u) => u.trim()).filter(Boolean);
const outDir = process.argv[4] || "/tmp/shell-shots";
const widths = (process.env.UI_WIDTHS || "1440").split(",").map(Number);
fs.mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch();
const problems = [];
const frameless = [];
for (const width of widths) {
  const page = await browser.newPage({ viewport: { width, height: 900 }, colorScheme: "dark" });
  await page.goto(`${base}/accounts/login/`);
  await page.fill("#id_username", process.env.UI_USER || "demo");
  await page.fill("#id_password", process.env.UI_PASSWORD || "Demo-Password-1");
  await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
  for (const url of urls) {
    await page.goto(base + url, { waitUntil: "load" });
    await page.waitForTimeout(150);
    const found = await page.evaluate(() => {
      const issues = [];
      const vw = document.documentElement.clientWidth, vh = window.innerHeight;
      const body = document.body;
      if (!body.classList.contains("has-nav")) return { frameless: true, issues };
      if (document.documentElement.scrollWidth > vw + 1) issues.push(`horizontal scroll (${document.documentElement.scrollWidth}px)`);
      const nav = document.querySelector(".nav-bar");
      const navBox = nav && getComputedStyle(nav).display !== "none" ? nav.getBoundingClientRect() : null;
      if (!navBox || navBox.left > 1 || navBox.width > 320) issues.push("side bar not at the left");
      const avatar = document.querySelector(".top-app-bar > .user-menu > .avatar-button");
      const box = avatar && avatar.getBoundingClientRect();
      if (!box || !box.width) issues.push("no avatar");
      else if (box.left > (navBox ? navBox.right : 320) || box.bottom < vh - 100) issues.push(`avatar not at the foot of the side bar (${Math.round(box.left)},${Math.round(box.top)})`);
      else if (!avatar.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2))) issues.push("avatar hidden under something");
      const title = document.querySelector("main .page-title");
      const search = document.querySelector(".top-search");
      if (title && search && getComputedStyle(title).position === "fixed") {
        const t = title.getBoundingClientRect(), s = search.getBoundingClientRect();
        const h1 = title.querySelector("h1");
        const textRight = h1 ? Math.min(t.right, h1.getBoundingClientRect().left + h1.scrollWidth) : t.right;
        if (textRight > s.left + 1 && t.top < s.bottom) issues.push("page title runs under the search");
      }
      return { frameless: false, issues, compact: body.classList.contains("nav-compact") };
    });
    const name = url.replace(/[^\w]+/g, "_").replace(/^_|_$/g, "") || "home";
    await page.screenshot({ path: path.join(outDir, `${width}-${name}.png`) });
    if (found.frameless) frameless.push(url);
    else if (found.issues.length) problems.push(`${width} ${url}${found.compact ? " (rail)" : ""}: ${found.issues.join("; ")}`);
  }
  await page.close();
}
await browser.close();
console.log(`${urls.length} screens × ${widths.join(", ")} px`);
if (frameless.length) console.log(`Without the frame (full screen): ${[...new Set(frameless)].join(" ")}`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("Every framed screen: side bar at the left, avatar at its foot, title clear of the search.");
