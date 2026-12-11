// The app's frame and its left menu on every screen (docs/spec/desktop-layout.md, 1.1):
//   < 840 px      the bottom navigation bar, avatar top right;
//   840–1199 px   the icon rail at the left, avatar top right;
//   ≥ 1200 px     the drawer (248 px) with «Para ti» (and «Administración» for administrators)
//                 and the avatar card at its foot, on every screen: none folds it back to
//                 the rail of icons (it looked like the old menu).
// Everywhere: the avatar can be seen (nothing on top), no sideways scroll, and from 1200 px
// the page title never runs under the search. With UI_ACTIVE=1 it also prints which menu
// item is active on each screen, to spot sections that light up nothing.
//
// With the dev server on seeded data and the list from screen_urls.py:
//   python scripts/agents/screen_urls.py > /tmp/screens.txt
//   node scripts/agents/shell_audit.mjs http://127.0.0.1:8765 /tmp/screens.txt /tmp/shell-shots
// UI_WIDTHS=390,1024,1440 (default 1440) and UI_USERS=demo,pablo (default demo; demo is an
// administrator, pablo a collaborator). Exits with status 1 when a screen breaks a rule.
import fs from "node:fs";
import path from "node:path";

import { chromium } from "./browser.mjs";

const base = process.argv[2] || "http://127.0.0.1:8765";
const urls = fs.readFileSync(process.argv[3] || "/tmp/screens.txt", "utf8").split("\n").map((u) => u.trim()).filter(Boolean);
const outDir = process.argv[4] || "/tmp/shell-shots";
const list = (name, fallback) => (process.env[name] || fallback).split(",").map((v) => v.trim()).filter(Boolean);
const widths = list("UI_WIDTHS", "1440").map(Number);
const users = list("UI_USERS", "demo");
const password = process.env.UI_PASSWORD || "Demo-Password-1";
fs.mkdirSync(outDir, { recursive: true });

function audit(admin) {
  const issues = [];
  const vw = document.documentElement.clientWidth, vh = window.innerHeight;
  const body = document.body;
  if (!body.classList.contains("has-nav")) return { frameless: true, issues };
  const shown = (el) => el && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().width > 0;
  const visibleAt = (el) => {
    const box = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
  };
  const compact = body.classList.contains("nav-compact");
  if (document.documentElement.scrollWidth > vw + 1) issues.push(`horizontal scroll (${document.documentElement.scrollWidth}px)`);
  const nav = document.querySelector(".nav-bar");
  const navBox = shown(nav) ? nav.getBoundingClientRect() : null;
  const avatar = document.querySelector(".top-app-bar > .user-menu > .avatar-button");
  const box = shown(avatar) ? avatar.getBoundingClientRect() : null;
  const extras = [...document.querySelectorAll(".nav-bar .nav-extra")].filter(shown);
  const adminItems = extras.filter((a) => /\/(admin|scan)/.test(a.getAttribute("href") || ""));
  const active = [...document.querySelectorAll(".nav-bar .nav-item[aria-current=page]")].filter(shown).map((a) => a.querySelector(".nav-label").textContent.trim());
  if (!box) issues.push("no avatar");
  // A window open on purpose (what's new, a celebration) covers it; that is not the frame.
  else if (!visibleAt(avatar) && !document.querySelector("dialog[open]")) issues.push("avatar hidden under something");
  if (vw < 840) {
    if (navBox && (Math.abs(navBox.bottom - vh) > 40 || navBox.top < vh / 2)) issues.push("bottom bar not at the bottom");
    if (box && (box.top > 80 || box.right < vw - 120)) issues.push("avatar not top right");
    if (extras.length) issues.push("«Para ti» shown on a phone");
  } else if (vw < 1200) {
    if (navBox && (navBox.left > 1 || Math.abs(navBox.width - 88) > 2)) issues.push(`rail not at the left (${Math.round(navBox.width)}px)`);
    if (box && (box.top > 80 || box.right < vw - 120)) issues.push("avatar not top right");
    if (extras.length) issues.push("«Para ti» shown in the rail");
  } else {
    if (compact) issues.push("folded rail instead of the drawer");
    if (!navBox || navBox.left > 1 || Math.abs(navBox.width - 248) > 2) issues.push(`side bar not 248px at the left (${navBox ? Math.round(navBox.width) : 0}px)`);
    if (box && (box.left > (navBox ? navBox.right : 320) || box.bottom < vh - 100)) issues.push(`avatar not at the foot of the side bar (${Math.round(box.left)},${Math.round(box.top)})`);
    if (!extras.length) issues.push("no «Para ti» in the drawer");
    if (admin && !adminItems.length) issues.push("no «Administración» for an administrator");
    if (!admin && adminItems.length) issues.push("«Administración» shown to a collaborator");
    const title = document.querySelector("main .page-title");
    const search = document.querySelector(".top-search");
    if (title && shown(search) && getComputedStyle(title).position === "fixed") {
      const t = title.getBoundingClientRect(), s = search.getBoundingClientRect();
      const h1 = title.querySelector("h1");
      const textRight = h1 ? Math.min(t.right, h1.getBoundingClientRect().left + h1.scrollWidth) : t.right;
      if (textRight > s.left + 1 && t.top < s.bottom) issues.push("page title runs under the search");
    }
  }
  if (active.length > 1) issues.push(`several active items: ${active.join(", ")}`);
  return { frameless: false, issues, compact, active, hasNav: !!navBox };
}

const browser = await chromium.launch();
const problems = [];
const frameless = new Set();
const noNav = new Set();
const actives = new Map();
for (const user of users) {
  for (const width of widths) {
    const page = await browser.newPage({ viewport: { width, height: 900 }, colorScheme: "dark" });
    await page.goto(`${base}/accounts/login/`);
    await page.fill("#id_username", user);
    await page.fill("#id_password", password);
    await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
    const admin = await page.evaluate(() => !!document.querySelector(".user-menu a[href*='/admin/']"));
    for (const url of urls) {
      const response = await page.goto(base + url, { waitUntil: "load" });
      if (!response || response.status() !== 200) continue; // not for this user
      await page.waitForTimeout(150);
      const found = await page.evaluate(audit, admin);
      const name = url.replace(/[^\w]+/g, "_").replace(/^_|_$/g, "") || "home";
      await page.screenshot({ path: path.join(outDir, `${user}-${width}-${name}.png`) });
      if (found.frameless) { frameless.add(url); continue; }
      if (!found.hasNav) noNav.add(`${width} ${url}`);
      if (width >= 1200 && user === users[0]) actives.set(url, found.active.join(", ") || "—");
      if (found.issues.length) problems.push(`${user} ${width} ${url}${found.compact ? " (folded rail)" : ""}: ${found.issues.join("; ")}`);
    }
    await page.close();
  }
}
await browser.close();
console.log(`${urls.length} screens × ${widths.join(", ")} px × ${users.join(", ")}`);
if (frameless.size) console.log(`Without the frame (full screen): ${[...frameless].join(" ")}`);
if (noNav.size) console.log(`Menu hidden on purpose (editors on a phone): ${[...noNav].join(" · ")}`);
if (process.env.UI_ACTIVE) for (const [url, item] of actives) console.log(`active  ${item.padEnd(16)} ${url}`);
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("The frame and the left menu are right on every screen.");
