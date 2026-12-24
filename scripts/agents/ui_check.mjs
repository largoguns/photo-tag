// Visual/responsive check with Playwright: screenshots and overflow detection.
//
// Playwright is set up once with scripts/agents/setup_ui.sh (see browser.mjs). Then, with
// the dev server running on seeded data (scripts/agents/seed_demo.py):
//   node scripts/agents/ui_check.mjs http://127.0.0.1:8765 /tmp/ui-shots
//
// Reports pages with horizontal scroll and elements that overflow the viewport or whose
// text is cut without an ellipsis. Exits with status 1 when problems are found.
// UI_FLOWS=immersive,colorize runs only those flows (names without «Flows»), not the pages.
// UI_PAGES=/admin/,/gallery/ runs only those pages (plus UI_FLOWS); UI_WIDTHS=390,1440 and
// UI_VARIANTS=light-es narrow the widths and variants.
import fs from "node:fs";
import path from "node:path";

import { chromium } from "./browser.mjs";

const base = process.argv[2] || "http://127.0.0.1:8765";
const outDir = process.argv[3] || "/tmp/ui-shots";
const user = process.env.UI_USER || "demo";
const password = process.env.UI_PASSWORD || "Demo-Password-1";
// Quick runs (AGENTS.md, «Tests»): UI_WIDTHS=390,1440 UI_VARIANTS=light-es UI_PAGES=/admin/,/gallery/
const listEnv = (name) => (process.env[name] || "").split(",").map((value) => value.trim()).filter(Boolean);
const widths = listEnv("UI_WIDTHS").map(Number).length ? listEnv("UI_WIDTHS").map(Number) : [320, 360, 390, 768, 1024, 1440];
const onlyPages = listEnv("UI_PAGES");
const onlyFlows = listEnv("UI_FLOWS");
const allVariants = [
  { name: "light-es", scheme: "light", locale: "es-ES" },
  { name: "dark-en", scheme: "dark", locale: "en-GB" },
];
const variants = listEnv("UI_VARIANTS").length ? allVariants.filter((v) => listEnv("UI_VARIANTS").includes(v.name)) : allVariants;
const pages = ["/", "/gallery/", "/persons/", "/accounts/profile/", "/upload/", "/admin/", "/admin/archive/", "/admin/people/cleanup/", "/admin/people/cleanup/?tab=bin", "/admin/scan/", "/accounts/users/", "/accounts/audit/", "/ranking/", "/ranking/quiz/", "/questions/", "/questions/?box=all", "/admin/honorifics/", "/map/", "/admin/locations/", "/admin/locations/1/", "/tree/", "/tree/?mode=social&depth=2", "/tree/?view=list", "/videos/", "/videos/?source=event&origin=auto", "/videos/admin/", "/events/", "/events/?q=boda", "/events/?q=zzz", "/whats-new/", "/anecdotes/"];

async function findIssues(page) {
  return page.evaluate(() => {
    const found = [];
    const vw = document.documentElement.clientWidth;
    if (document.documentElement.scrollWidth > vw + 1) found.push(`horizontal scroll (${document.documentElement.scrollWidth}px > ${vw}px)`);
    for (const el of document.querySelectorAll("body *")) {
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden" || el.closest("dialog:not([open]), details:not([open]) > :not(summary), [hidden], .filter-bar, .event-type-strip, .video-row, .anecdote-prep-strip, .visually-hidden, .skip-link, .tree-stage, [data-tree], .leaflet-container, [data-viewer-stage], [data-visit-stage]")) continue;
      // Visually hidden on purpose (an accessible label clipped to nothing).
      if (style.clip === "rect(0px, 0px, 0px, 0px)") continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (r.right > vw + 1 || r.left < -1) found.push(`outside viewport: ${el.tagName.toLowerCase()}.${[...el.classList].join(".")} "${(el.textContent || "").trim().slice(0, 40)}"`);
      const clips = el.scrollWidth > el.clientWidth + 1 && style.overflowX !== "visible" && style.textOverflow !== "ellipsis" && !["auto", "scroll"].includes(style.overflowX);
      // Editable fields scroll their own value: a long value is not cut text.
      // Only text can be cut: an empty element that clips (an animated bar) is fine.
      if (clips && el.children.length === 0 && el.textContent.trim() && !["INPUT", "TEXTAREA"].includes(el.tagName)) found.push(`text cut: ${el.tagName.toLowerCase()}.${[...el.classList].join(".")} "${el.textContent.trim().slice(0, 40)}"`);
    }
    return [...new Set(found)].slice(0, 10);
  });
}

// Timed quiz kinds and the emojis of nicknames (spec 5.13, 5.14): start a quiz from its
// card, capture the question once the photo has sharpened a bit, answer and capture.
const quizKinds = ["hidden", "emojis", "locations"];

async function quizFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (label) => {
      const issues = await findIssues(page);
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-quiz-${label}.png`), fullPage: true });
      if (issues.length) problems.push({ variant: variant.name, width, url: `quiz ${label}`, issues });
    };
    for (const kind of quizKinds) {
      await page.goto(`${base}/ranking/quiz/`, { waitUntil: "networkidle" });
      const start = page.locator(`form:has(input[name="kind"][value="${kind}"]) button`);
      if (!(await start.count())) { problems.push({ variant: variant.name, width, url: `quiz ${kind}`, issues: ["quiz not available"] }); continue; }
      await Promise.all([page.waitForNavigation(), start.click()]);
      await page.waitForTimeout(kind === "locations" ? 300 : 4500);
      await check(`${kind}-question`);
      const selects = page.locator('select[name="match"]');
      if (await selects.count()) {
        for (let i = 0; i < await selects.count(); i++) await selects.nth(i).selectOption({ index: 1 });
        await page.click('#quiz-card form button[type="submit"]');
      } else {
        await page.click('#quiz-card button[name="option"] >> nth=0');
      }
      await page.waitForSelector(".quiz-feedback");
      await check(`${kind}-feedback`);
    }
    const person = await page.evaluate(async () => {
      const html = await (await fetch("/persons/")).text();
      const match = html.match(/href="(\/persons\/\d+\/)"/);
      return match ? match[1] : null;
    });
    if (person) {
      await page.goto(`${base}${person}?sheet=nicknames`, { waitUntil: "networkidle" });
      await page.waitForTimeout(300);
      await check("nicknames-sheet");
    }
  }
}

// Gallery ↔ «Eventos» tabs, clicked as a person would: the gallery boosts its links with
// HTMX, so a tab swapped as a fragment would leave the page blank (a real bug once).
async function tabFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "gallery tabs", issues: [issue] });
    await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
    await page.click('.gallery-tabs a[href="/events/"]');
    await page.waitForLoadState("networkidle");
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-tab-events.png`) });
    if (!page.url().endsWith("/events/")) { fail(`Eventos tab went to ${page.url()}`); continue; }
    if (!(await page.locator("#events-title").isVisible())) { fail("Eventos tab left the page blank"); continue; }
    await page.click('.gallery-tabs a[href="/gallery/"]');
    await page.waitForLoadState("networkidle");
    if (!(await page.locator("#gallery-body .filter-bar").isVisible())) fail("Fotos tab left the page blank");
  }
}

// Video creator: «Todas sus fotos», the song sheet (search, pick, chip) and renaming an event.
async function videoCreatorFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    const list = await (await fetch("/events/")).text();
    const event = list.match(/href="(\/events\/\d+\/\?d=[^"]+)"/)?.[1].replace(/&amp;/g, "&");
    const persons = await (await fetch("/persons/")).text();
    const person = persons.match(/href="\/persons\/(\d+)\/"/)?.[1];
    return { event, person };
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const shot = (name) => page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-creator-${name}.png`) });
    const check = async (name) => {
      await shot(name);
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: name, issues });
    };
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: name, issues: [issue] });
    if (found.person) {
      await page.goto(`${base}/videos/new/person/${found.person}/?combine=all`, { waitUntil: "networkidle" });
      await check("all-photos");
    }
    if (!found.event) continue;
    await page.goto(base + found.event.replace("/events/", "/videos/new/event/"), { waitUntil: "networkidle" });
    if (await page.locator('[data-open-sheet="sheet-music"]').count()) {
      await page.click('[data-open-sheet="sheet-music"]');
      await page.waitForSelector("#sheet-music[open]");
      await page.waitForTimeout(300);
      await check("music-sheet");
      await page.fill("#music-q", "bolero");
      await page.waitForTimeout(800);
      await page.waitForLoadState("networkidle");
      await check("music-search");
      const first = page.locator('#song-results input[name="music"]').first();
      if (await first.count()) {
        await first.check();
        await page.waitForLoadState("networkidle");
        await page.click("#sheet-music .music-sheet-done button");
        await page.waitForTimeout(400);
        await check("music-chosen");
        if (!(await page.locator(".video-song-chip").isVisible())) fail("music-chosen", "no chip with the chosen song");
      } else fail("music-search", "the search found no song");
    }
    await page.goto(base + found.event, { waitUntil: "networkidle" });
    if (await page.locator('[data-open-sheet="sheet-rename"]').count()) {
      await page.click(".admin-menu > summary"); // «Administrar ▾» holds it
      await page.click('[data-open-sheet="sheet-rename"]');
      await page.waitForSelector("#sheet-rename[open]");
      await page.waitForTimeout(300);
      await check("rename-sheet");
    }
  }
}

// Vetoes (docs/spec/vetoes.md): «Más opciones» at the end of the person page, with «Vetar»,
// and «Personas vetadas» in Mi perfil (open it to see the vetoed list when the demo user has
// vetoed someone).
async function vetoFlows(page, variant, problems) {
  const person = await page.evaluate(async () => {
    const html = await (await fetch("/persons/")).text();
    return html.match(/href="(\/persons\/\d+\/)"/)?.[1];
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-veto-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `veto-${name}`, issues });
    };
    if (person) {
      await page.goto(base + person, { waitUntil: "networkidle" });
      await page.locator(".person-more").scrollIntoViewIfNeeded();
      await check("person-more");
    }
    await page.goto(`${base}/accounts/profile/#setting-vetoes`, { waitUntil: "networkidle" });
    await page.evaluate(() => { document.getElementById("setting-vetoes").open = true; });
    await page.locator("#setting-vetoes").scrollIntoViewIfNeeded();
    await check("profile");
  }
}

// Person page (person-page-redesign.md): the header with its actions, «Editar datos» open
// (also on «Apodos», as a nickname chip opens it) and, on a phone, the «Familia» tab.
async function personFlows(page, variant, problems) {
  const person = await page.evaluate(async () => {
    const html = await (await fetch("/persons/")).text();
    return html.match(/href="(\/persons\/\d+\/)"/)?.[1];
  });
  if (!person) return;
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-person-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `person-${name}`, issues });
    };
    await page.goto(base + person, { waitUntil: "networkidle" });
    await check("header");
    await page.click('.person-actions [data-open-sheet="sheet-person-data"]');
    await page.waitForSelector("#sheet-person-data[open]");
    await page.waitForTimeout(300);
    await check("data-sheet");
    await page.evaluate(() => document.querySelector("#person-data-nicknames").scrollIntoView({ block: "start" }));
    await check("data-sheet-nicknames");
    await page.keyboard.press("Escape");
    const family = page.locator('[data-person-tab-button="family"]');
    if (await family.isVisible()) {
      await family.click();
      await page.waitForTimeout(200);
      await check("family-tab");
      await page.locator('[data-person-tab-button="photos"]').click();
    }
  }
}

// Events of persons (docs/spec/events.md): the event panel of a photo with «Boda» chosen
// (two person fields and the preview) and an event page with its protagonists.
async function eventPeopleFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    const gallery = await (await fetch("/gallery/")).text();
    const photo = gallery.match(/href="(\/photos\/\d+\/)[?"]/)?.[1];
    const events = await (await fetch("/events/")).text();
    let event = null;
    for (const match of events.matchAll(/href="(\/events\/\d+\/\?d=[^"]+)"/g)) {
      const url = match[1].replace(/&amp;/g, "&");
      if ((await (await fetch(url)).text()).includes("event-protagonists")) { event = url; break; }
    }
    return { photo, event };
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-people-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `people-${name}`, issues });
    };
    if (found.photo) {
      await page.goto(`${base}${found.photo}?edit=1&panel=event`, { waitUntil: "networkidle" });
      const select = page.locator("#event-type");
      if (await select.count()) {
        await page.evaluate(() => { document.getElementById("event-panel").open = true; });
        const boda = await select.locator('option[data-subjects="2"]').first().getAttribute("value");
        await select.selectOption(boda);
        await page.fill("#event-subject1", "carm");
        await page.waitForTimeout(150);
        const option = page.locator("#event-subject1-list .combobox-option").first();
        if (await option.count()) await option.click();
        await page.fill("#event-subject2", "Andrés Gil");
        await page.locator("#event-subject2").dispatchEvent("input");
        await page.locator("#event-panel").scrollIntoViewIfNeeded();
        await check("event-panel");
        const preview = page.locator("#event-panel [data-event-preview]");
        if (!(await preview.isVisible())) problems.push({ variant: variant.name, width, url: "people-event-panel", issues: ["no preview of the event name"] });
      }
    }
    if (found.event) {
      await page.goto(base + found.event, { waitUntil: "networkidle" });
      await check("event-page");
    }
  }
}

// Colour mode (docs/spec/colorize.md): the label and the correction sheet of a sepia
// photo (edit and view mode) and the «Modo de color» filter of the gallery.
async function colorModeFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    const html = await (await fetch("/gallery/?color=sepia")).text();
    return html.match(/href="(\/photos\/\d+\/)[?"]/)?.[1];
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-color-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `color-${name}`, issues });
    };
    await page.goto(`${base}/gallery/?color=sepia`, { waitUntil: "networkidle" });
    await page.click('[data-open-sheet="sheet-color"]');
    await page.waitForTimeout(200);
    await check("filter-sheet");
    if (!photo) {
      problems.push({ variant: variant.name, width, url: "color", issues: ["no sepia photo in the demo data"] });
      continue;
    }
    await page.goto(`${base}${photo}?edit=1`, { waitUntil: "networkidle" });
    if (!(await page.locator(".photo-status .badge.color-mode").isVisible())) problems.push({ variant: variant.name, width, url: "color-label", issues: ["no colour mode label"] });
    await check("label");
    const opener = page.locator('[data-open-sheet="color-mode-sheet"]');
    const box = await opener.boundingBox();
    if (box && (box.width < 44 || box.height < 44)) problems.push({ variant: variant.name, width, url: "color-button", issues: [`touch target ${box.width}x${box.height}`] });
    await opener.click();
    await page.waitForTimeout(200);
    await check("sheet");
  }
}

// Desktop filter panel (gallery-filters-desktop-redesign.md, 8): toggles with no visible
// label, all three origins clearing the filter, «Hecha con» under «Coloreada», the place
// search and the names on hover; on a phone the filter bar and its sheets as before.
async function galleryFiltersFlows(page, variant, problems) {
  await page.setViewportSize({ width: 1440, height: 900 });
  const fail = (issue) => problems.push({ variant: variant.name, width: 1440, url: "gallery-filters", issues: [issue] });
  const shot = (name) => page.locator(".gallery-filters").screenshot({ path: path.join(outDir, `${variant.name}-1440-gallery-filters-${name}.png`) });
  // A toggle sends the panel's form (boosted): wait for the gallery's answer to be swapped in.
  const toggle = async (selector) => {
    await Promise.all([page.waitForResponse((r) => r.url().includes("/gallery/") && !r.url().includes("block=") && r.request().method() === "GET"), page.click(selector)]);
    await page.waitForTimeout(400);
  };
  const summary = () => page.locator(".gallery-summary p").innerText();
  await page.evaluate(() => sessionStorage.removeItem("phototag:gallery-filters-open"));
  await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
  await shot("panel");
  const labels = await page.locator(".filter-tile").evaluateAll((tiles) => tiles.map((tile) => tile.innerText.trim()).filter((text) => !/^[\d.,]+$/.test(text)));
  if (labels.length) fail(`visible label text on toggles: ${labels.join(" | ")}`);
  const fit = await page.locator(".gallery-filters").evaluate((panel) => ({ scroll: panel.scrollHeight, client: panel.clientHeight }));
  if (fit.scroll > fit.client * 1.35) fail(`panel needs a long scroll: ${fit.scroll}px in ${fit.client}px`);
  const titles = await page.locator(".filter-tile").evaluateAll((tiles) => tiles.filter((tile) => !tile.title).length);
  if (titles) fail(`${titles} toggles without a name on hover`);
  await page.locator(".filter-tile").first().hover();

  const origins = ["scan", "mobile", "single"];
  for (const origin of origins) {
    await toggle(`.filter-tile:has(input[name="origin"][value="${origin}"])`);
  }
  const url = page.url();
  const note = await page.locator("[data-exhaustive-note]").first().innerText();
  if (url.includes("origin=")) fail(`three origins kept in the address: ${url}`);
  if (!note.includes("ninguna") && !note.includes("none")) fail("no notice after ticking the three origins");
  await shot("origins-cleared");

  await toggle('.filter-tile:has(input[name="has"][value="colorized"])');
  if (!(await page.locator('input[name="engine"]').count())) fail("«Hecha con» did not appear under «Coloreada»");
  else {
    const before = await summary();
    const google = page.locator('.filter-chip:has(input[name="engine"][value="gemini"])');
    if (await google.count()) {
      await toggle('.filter-chip:has(input[name="engine"][value="gemini"])');
      if ((await summary()) === before) fail("«IA de Google» did not change the result");
    } else fail("no «IA de Google» engine in the demo data");
  }
  await shot("engines");

  await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
  const search = page.locator("[data-place-search]");
  if (!(await search.count())) fail("no place search");
  else {
    await search.fill("gand");
    const match = page.locator("#filter-place-list li:not([hidden]) a").first();
    const text = (await match.count()) ? await match.innerText() : "";
    if (!/gand/i.test(text)) fail(`«gand» did not find a place (${text || "nothing"})`);
    else {
      await shot("place-search");
      await Promise.all([page.waitForResponse((r) => r.url().includes("location=")), match.click()]);
      await page.waitForTimeout(400);
      const chips = await page.locator('[aria-labelledby="filter-location-title"] .chip').count();
      if (!chips) fail("the chosen place shows no chip");
      await shot("place-chosen");
    }
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${base}/gallery/?status=pending`, { waitUntil: "networkidle" });
  if (!(await page.locator("#gallery-body .filter-bar").isVisible())) fail("no filter bar on the phone");
  if (await page.locator(".gallery-filters").isVisible()) fail("desktop panel visible on the phone");
  await page.click('[data-open-sheet="sheet-status"]');
  await page.waitForTimeout(250);
  if (!(await page.locator('#sheet-status [aria-current="true"]').count())) fail("status sheet marks nothing for status=pending");
  await page.screenshot({ path: path.join(outDir, `${variant.name}-390-gallery-filters-sheet.png`) });
  const issues = await findIssues(page);
  if (issues.length) problems.push({ variant: variant.name, width: 390, url: "gallery-filters-sheet", issues });
}

// Rotate left/right (docs/spec/screens.md): both buttons in the photo toolbar, in that
// order and thumb-sized, without overflow at 320 px; left then right cancels out.
async function rotateFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    const html = await (await fetch("/gallery/")).text();
    return html.match(/href="(\/photos\/\d+\/)[?"]/)?.[1];
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "rotate", issues: ["no photo in the demo data"] });
    return;
  }
  for (const width of [320, 390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "rotate", issues: [issue] });
    await page.goto(`${base}${photo}?edit=1`, { waitUntil: "networkidle" });
    const left = page.locator('.rotate-actions button[value="left"]');
    const right = page.locator('.rotate-actions button[value="right"]');
    const [a, b] = [await left.boundingBox(), await right.boundingBox()];
    if (!a || !b) { fail("rotate buttons missing"); continue; }
    if (a.x >= b.x) fail("left button is not before the right one");
    for (const box of [a, b]) if (box.width < 44 || box.height < 44) fail(`touch target ${box.width}x${box.height}`);
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "rotate", issues });
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-rotate.png`) });
    await left.click();
    await page.waitForSelector('.photo-stage .message use[href$="#i-rotate_left"]', { timeout: 5000 }).catch(() => fail("no left-turn notice"));
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-rotate-pending.png`) });
    await page.locator('.rotate-actions button[value="right"]').click();
    await page.waitForTimeout(500);
    if (await page.getByText(/Aplicando el giro|Rotating…/).count()) fail("notice left hanging after left + right");
  }
}

// Crop editor (docs/spec/scanner.md, manual crop): «Ajustar» toggles between the photo and
// the whole scan, and dragging an edge past the canvas scrolls the view and grows the box
// beyond the old 25 % margin, over the rest of the scan.
async function cropFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    for (let pk = 1; pk <= 60; pk++) {
      const href = `/photos/${pk}/`;
      const response = await fetch(`${href}crop/`);
      if (!response.ok) continue;
      const editor = await response.text();
      const json = editor.match(/<script id="crop-data" type="application\/json">(.*?)<\/script>/s)?.[1];
      if (!json || !editor.includes('data-mode="box"')) continue;
      const crop = JSON.parse(json);
      // A photo in the left half of its scan, upright: room to grow the box to the right.
      if (crop.rotation === 0 && crop.cx < crop.scanWidth / 2) return href;
    }
    return null;
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "crop", issues: ["no photo cut from a scan in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "crop", issues: [issue] });
    const shot = (name) => page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-crop-${name}.png`) });
    await page.goto(`${base}${photo}crop/`, { waitUntil: "networkidle" });
    await page.waitForTimeout(300);
    const fit = page.locator('[data-crop-zoom="fit"]');
    const label = () => fit.getAttribute("aria-label");
    const toScan = await label();
    await shot("photo");
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "crop", issues });
    await fit.click();
    if ((await label()) === toScan) fail("«Ajustar» did not switch to the whole scan");
    await shot("scan");
    await fit.click();
    if ((await label()) !== toScan) fail("«Ajustar» did not go back to the photo");

    // Grab the right edge of the box (the photo, fitted with a 25 % margin) and hold it
    // in the auto-scroll zone at the right of the canvas.
    const data = JSON.parse(await page.locator("#crop-data").textContent());
    const canvas = await page.locator("[data-crop-canvas]").boundingBox();
    const margin = 0.25 * Math.max(data.width, data.height);
    const k = Math.min(canvas.width / (data.width + 2 * margin), canvas.height / (data.height + 2 * margin));
    const edgeX = canvas.x + (canvas.width - k * data.width) / 2 + data.width * k;
    const edgeY = canvas.y + canvas.height / 2;
    await page.mouse.move(edgeX, edgeY);
    await page.mouse.down();
    await page.mouse.move(canvas.x + canvas.width - 4, edgeY, { steps: 5 });
    await page.waitForTimeout(1200);
    await shot("dragged");
    await page.mouse.up();
    const x1 = await page.evaluate(() => {
      const form = document.querySelector("[data-crop-editor] form");
      form.dispatchEvent(new Event("submit")); // fills the fields; a synthetic event does not send
      return Number(form.querySelector('[data-crop-field="x1"]').value);
    });
    if (!(x1 > data.width + margin)) fail(`the box did not grow past the old margin (x1=${x1}, photo width ${data.width})`);
    if (await page.locator("[data-crop-save]").isDisabled()) fail("save disabled after growing the box");
  }
}

// An event's page, «Puede que también sean de este evento» (event-matching.md, 3.2): the
// candidates show with their chips; ticking one turns the button into «Añadir 1 al evento».
async function eventCandidatesFlows(page, variant, problems) {
  const url = await page.evaluate(async () => {
    const list = await (await fetch("/events/")).text();
    const links = [...new Set([...list.matchAll(/href="(\/events\/\d+\/\?d=[^"]+)"/g)].map((m) => m[1].replace(/&amp;/g, "&")))];
    for (const href of links.slice(0, 40)) {
      if ((await (await fetch(href)).text()).includes("data-event-candidates")) return href;
    }
    return null;
  });
  if (!url) {
    problems.push({ variant: variant.name, url: "event-candidates", issues: ["no event with candidates in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "event-candidates", issues: [issue] });
    await page.goto(`${base}${url}`, { waitUntil: "networkidle" });
    const section = page.locator(".event-candidates");
    await section.scrollIntoViewIfNeeded();
    await page.locator('.event-candidate-check input[name="photo"]').first().check();
    const add = page.locator("[data-event-candidates-add]");
    if (await add.isDisabled()) fail("«Añadir» still disabled after ticking a photo");
    if (!/1/.test(await add.textContent())) fail("«Añadir» does not count the ticked photos");
    await section.screenshot({ path: path.join(outDir, `${variant.name}-${width}-event-candidates.png`) });
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "event-candidates", issues });
  }
}

// Crop editor, «Rellenar esquinas redondeadas con IA» (fix-corners-on-demand-checkbox.md):
// the checkbox is visible and clickable before touching the box, and it stays after
// dragging an edge and letting go.
async function cropCornersFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    for (let pk = 1; pk <= 60; pk++) {
      const href = `/photos/${pk}/`;
      const response = await fetch(`${href}crop/`);
      if (response.ok && (await response.text()).includes('name="corners"')) return href;
    }
    return null;
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "crop-corners", issues: ["no photo cut from a lid scan in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "crop-corners", issues: [issue] });
    const shot = (name) => page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-crop-corners-${name}.png`) });
    await page.goto(`${base}${photo}crop/`, { waitUntil: "networkidle" });
    const box = page.locator('input[name="corners"]');
    if (!(await box.isVisible())) { fail("the corners checkbox is not visible before touching the box"); continue; }
    const label = page.locator(".crop-corners-check");
    const size = await label.boundingBox();
    if (!size || size.height < 44) fail("the corners checkbox is under 44 px high");
    await label.click();
    if (!(await box.isChecked())) fail("the corners checkbox does not tick");
    await label.scrollIntoViewIfNeeded();
    await shot("ticked");
    // Drag the canvas' right edge handle a little and let go.
    const canvas = page.locator("[data-crop-canvas]");
    await canvas.scrollIntoViewIfNeeded();
    const area = await canvas.boundingBox();
    if (area) {
      const x = area.x + area.width / 2, y = area.y + area.height / 2;
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x + 20, y + 10, { steps: 5 });
      await page.mouse.up();
      await page.waitForTimeout(300);
    }
    if (!(await box.isVisible())) fail("the corners checkbox hides after dragging");
    if (!(await box.isChecked())) fail("the corners checkbox lost its tick after dragging");
    await label.scrollIntoViewIfNeeded();
    await shot("after-drag");
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "crop-corners", issues });
  }
}

// Crop editor, «Fijar punto de giro» and «Trazar línea» (docs/spec/scanner.md): the scan
// point under the pivot does not move when turning 2°, a drawn line changes the angle, and
// the saved crop (applied by the worker) is centred where the editor showed it.
async function cropPivotFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    for (let pk = 1; pk <= 60; pk++) {
      const href = `/photos/${pk}/`;
      const response = await fetch(`${href}crop/`);
      if (response.ok && (await response.text()).includes('data-mode="box"')) return href;
    }
    return null;
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "crop-pivot", issues: ["no photo cut from a scan in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "crop-pivot", issues: [issue] });
    const shot = (name) => page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-crop-pivot-${name}.png`) });
    await page.goto(`${base}${photo}crop/`, { waitUntil: "networkidle" });
    await page.waitForTimeout(300);
    const canvas = await page.locator("[data-crop-canvas]").boundingBox();
    const scanAt = (x, y) => page.evaluate(([cx, cy]) => document.querySelector("[data-crop-editor]").cropEditor.scanAt(cx, cy), [x, y]);
    const angle = () => page.evaluate(() => document.querySelector("[data-crop-editor]").cropEditor.angle());

    const pivotButton = page.locator('[data-crop-tool="pivot"]');
    await pivotButton.click();
    const px = canvas.x + canvas.width * 0.4, py = canvas.y + canvas.height * 0.45;
    await page.mouse.click(px, py);
    if ((await pivotButton.getAttribute("aria-pressed")) !== "true") fail("pivot button not pressed with a pivot");
    if (await page.locator("[data-crop-pivot-hint]").isHidden()) fail("pivot hint hidden");
    const before = await scanAt(px, py);
    for (let i = 0; i < 20; i++) await page.click('[data-crop-step="0.1"]');
    const after = await scanAt(px, py);
    const moved = Math.hypot(after[0] - before[0], after[1] - before[1]);
    if (moved > 0.5) fail(`the point under the pivot moved ${moved.toFixed(2)} scan px after turning 2°`);
    await shot("turned");
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "crop-pivot", issues });

    // A line about 3.4° below the horizontal: the angle goes up by about that much.
    const startAngle = await angle();
    await page.click('[data-crop-tool="line"]');
    const lx = canvas.x + canvas.width * 0.2, ly = canvas.y + canvas.height * 0.6, length = canvas.width * 0.5;
    await page.mouse.move(lx, ly);
    await page.mouse.down();
    await page.mouse.move(lx + length, ly + length * Math.tan((3.4 * Math.PI) / 180), { steps: 6 });
    await shot("line");
    await page.mouse.up();
    const turned = (await angle()) - startAngle;
    if (Math.abs(turned - 3.4) > 0.15) fail(`the line turned ${turned.toFixed(2)}° instead of 3.4°`);
    if ((await page.locator('[data-crop-tool="line"]').getAttribute("aria-pressed")) !== "false") fail("line tool still on");

    if (await page.locator("[data-crop-save]").isDisabled()) { fail("save disabled after the line"); continue; }
    const expected = await page.evaluate(() => {
      const editor = document.querySelector("[data-crop-editor]").cropEditor;
      return { centre: editor.boxCentre(), angle: editor.angle() };
    });
    await Promise.all([page.waitForNavigation(), page.click("[data-crop-save]")]);
    if (page.url().includes("/crop/")) { fail("save refused by the server"); continue; }
    // The worker clears the pending crop before it writes the new one: wait for the angle.
    let crop = null, off = Infinity;
    for (let i = 0; i < 30; i++) {
      const html = await page.evaluate(async (url) => (await fetch(url)).text(), `${base}${photo}crop/`);
      const json = html.match(/<script id="crop-data" type="application\/json">(.*?)<\/script>/s)?.[1];
      crop = json ? JSON.parse(json) : null;
      if (crop && Math.abs(crop.angle - expected.angle) <= 0.02) break;
      await page.waitForTimeout(3000);
    }
    if (crop) off = Math.hypot(crop.cx - expected.centre[0], crop.cy - expected.centre[1]);
    if (!crop || off > 1 || Math.abs(crop.angle - expected.angle) > 0.02) {
      fail(`saved crop (is the worker running?) centred at ${crop?.cx},${crop?.cy} @${crop?.angle}° instead of ${expected.centre.map((v) => v.toFixed(1))} @${expected.angle.toFixed(2)}°`);
    }
  }
}

// «This crop covers photo N» notice (seed_demo: a crop widened over the next photo of its
// scan): its link and a thumb-sized close button, without overflow.
async function cropCoversFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    for (let pk = 1; pk <= 60; pk++) {
      const response = await fetch(`/photos/${pk}/?edit=1`);
      if (response.ok && (await response.text()).includes("crop-covers")) return `/photos/${pk}/`;
    }
    return null;
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "crop-covers", issues: ["no covering crop in the demo data"] });
    return;
  }
  for (const width of [320, 390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "crop-covers", issues: [issue] });
    await page.goto(`${base}${photo}?edit=1`, { waitUntil: "networkidle" });
    const notice = page.locator(".crop-covers");
    if (!(await notice.locator("a").count())) fail("no link to the covered photo");
    const close = await notice.locator("button").boundingBox();
    if (!close || close.width < 44 || close.height < 44) fail(`close button ${close?.width}x${close?.height}`);
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "crop-covers", issues });
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-crop-covers.png`) });
  }
}

// Several events per photo (docs/spec/multiple-events.md): the panel with two events and
// their «Cambiar» / «Quitar», the «Cambiar» and «Añadir evento» sheets, the view-mode facts
// and the gallery chip with two event types.
async function multipleEventsFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    for (let pk = 1; pk <= 80; pk++) {
      const response = await fetch(`/photos/${pk}/?edit=1`);
      if (!response.ok) continue;
      const html = await response.text();
      if ((html.match(/class="photo-event"/g) || []).length >= 2) return `/photos/${pk}/`;
    }
    return null;
  });
  if (!found) {
    problems.push({ variant: variant.name, url: "events", issues: ["no photo with two events in the demo data"] });
    return;
  }
  for (const width of [320, 390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "events", issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-events-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `events-${name}`, issues });
    };
    await page.goto(`${base}${found}?edit=1&panel=event`, { waitUntil: "networkidle" });
    await page.locator("#event-panel").scrollIntoViewIfNeeded();
    for (const button of await page.locator(".photo-event-actions button").all()) {
      const box = await button.boundingBox();
      if (box && box.height < 44) fail(`event action ${box.width}x${box.height}`);
    }
    await check("panel");
    await page.locator('.photo-event-actions [data-open-sheet^="event-sheet-"]').first().click();
    await page.waitForTimeout(250);
    await check("change-sheet");
    await page.locator("dialog[open] form[method=dialog] button").click();
    const add = page.locator('[data-open-sheet="event-sheet-add"]');
    if (await add.count()) {
      await add.click();
      await page.waitForTimeout(250);
      // A type the photo has (without protagonists) warns that it changes that event.
      const select = page.locator("#event-sheet-add select[data-event-type]");
      const options = select.locator("option[data-replaces]");
      const replaced = (await options.count()) ? await options.first().getAttribute("value") : null;
      if (replaced) {
        await select.selectOption(replaced);
        if (!(await page.locator("#event-sheet-add [data-event-replaces]").isVisible())) fail("no «Cambiará el evento» notice");
      }
      await check("add-sheet");
      await page.locator("dialog[open] form[method=dialog] button").click();
    }
    await page.goto(`${base}${found}`, { waitUntil: "networkidle" });
    await check("view");
  }
  const types = await page.evaluate(async () => {
    const html = await (await fetch("/gallery/")).text();
    const sheet = html.split('id="sheet-event"')[1] || "";
    return [...sheet.matchAll(/name="event" value="(\d+)"/g)].map((m) => m[1]).slice(0, 2);
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    await page.goto(`${base}/gallery/?${types.map((t) => `event=${t}`).join("&")}`, { waitUntil: "networkidle" });
    await page.click('[data-open-sheet="sheet-event"]');
    await page.waitForTimeout(250);
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-events-gallery-sheet.png`) });
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "events-gallery", issues });
  }
}

// Same moment (docs/spec/photo-suggestions.md): the card in the event panel, its sheet
// (comparing a photo keeps it open) and the event created for all of them.
async function sameMomentFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    for (let pk = 1; pk <= 120; pk++) {
      const response = await fetch(`/photos/${pk}/?edit=1`);
      if (!response.ok) continue;
      if ((await response.text()).includes('class="moment-card"')) return `/photos/${pk}/`;
    }
    return null;
  });
  if (!found) {
    problems.push({ variant: variant.name, url: "moment", issues: ["no photo with a same-moment card in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "moment", issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-moment-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `moment-${name}`, issues });
    };
    await page.goto(`${base}${found}?edit=1&panel=event`, { waitUntil: "networkidle" });
    await page.locator(".moment-card").scrollIntoViewIfNeeded();
    const open = page.locator('.moment-card [data-open-sheet="moment-sheet"]');
    const box = await open.boundingBox();
    if (box && box.height < 44) fail(`card button ${box.width}x${box.height}`);
    await check("card");
    await open.click();
    await page.waitForTimeout(250);
    await check("sheet");
    const thumb = page.locator("#moment-sheet .moment-thumb[data-keep-sheet]").first();
    if (await thumb.count()) {
      await thumb.click();
      await page.waitForTimeout(600);
      if (!(await page.locator("#moment-sheet").evaluate((d) => d.open))) fail("comparing closed the sheet");
      await check("compare");
      await page.locator("#compare-sheet form[method=dialog] button").first().click();
    }
    if (width === 1440) {
      await page.fill("#moment-description", "Baño en casa de la abuela");
      const type = page.locator("#moment-event-type");
      if (!(await type.inputValue())) await type.selectOption({ index: 1 });
      await Promise.all([page.waitForResponse((r) => r.url().includes("/moment-event/")), page.locator("#moment-sheet button[type=submit]").click()]);
      await page.waitForTimeout(400);
      if (!(await page.locator(".message").first().isVisible())) fail("no message after creating the event");
      await check("created");
    }
  }
}

// «¿De cuándo es esta foto?» (photo-date-estimate.md, 8): two photos at the same height,
// rows with aligned timelines, a face of a row and the pager switching the right photo and
// the ring, «Proponer» closing the sheet; on a phone 50/50 photos, stacked rows, the footer.
async function dateEstimateFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    for (let pk = 1; pk <= 200; pk++) {
      const response = await fetch(`/photos/${pk}/?edit=1`);
      if (!response.ok) continue;
      if (!(await response.text()).includes("date-estimate-open")) continue;
      const sheet = await (await fetch(`/photos/${pk}/date-estimate/`)).text();
      if (sheet.includes("Sonia Ruiz") && sheet.includes("data-date-show")) return `/photos/${pk}/`;
    }
    return null;
  });
  if (!found) {
    problems.push({ variant: variant.name, url: "date-estimate", issues: ["no photo with «¿De cuándo es?» in the demo data"] });
    return;
  }
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "date-estimate", issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-date-estimate-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `date-estimate-${name}`, issues });
    };
    await page.goto(`${base}${found}?edit=1&panel=date`, { waitUntil: "networkidle" });
    const open = page.locator(".date-estimate-open");
    await open.scrollIntoViewIfNeeded();
    const button = await open.boundingBox();
    if (button && button.height < 44) fail(`open button ${button.width}x${button.height}`);
    await open.click();
    await page.locator("#compare-body [data-date-est]").waitFor();
    await page.waitForTimeout(500);
    const sheet = page.locator("#compare-body");
    const frames = await sheet.locator(".date-side .date-frame:visible").evaluateAll((els) => els.map((el) => el.getBoundingClientRect()).map((r) => ({ x: r.x, w: r.width, h: r.height })));
    if (frames.length !== 2) fail(`${frames.length} photos side by side`);
    else {
      if (Math.abs(frames[0].h - frames[1].h) > 1) fail(`photos of different heights ${frames[0].h} / ${frames[1].h}`);
      if (Math.abs(frames[0].w - frames[1].w) > 2) fail(`photos not 50/50: ${frames[0].w} / ${frames[1].w}`);
    }
    const rows = await sheet.locator(".date-row").count();
    if (rows !== 3) fail(`${rows} person rows`);
    const lines = await sheet.locator(".date-line").evaluateAll((els) => els.map((el) => { const r = el.getBoundingClientRect(); return { x: Math.round(r.x), w: Math.round(r.width) }; }));
    if (new Set(lines.map((l) => `${l.x}:${l.w}`)).size > 1) fail(`timelines not aligned ${JSON.stringify(lines)}`);
    if (width < 600) {
      const who = await sheet.locator(".date-row .date-who").first().boundingBox();
      const line = await sheet.locator(".date-row .date-line").first().boundingBox();
      if (who && line && line.y < who.y + who.height - 1) fail("rows not stacked on the phone");
    }
    await check("open");
    const shown = async () => sheet.locator("[data-date-item]:not([hidden])").getAttribute("data-date-item");
    const sonia = sheet.locator(".date-row", { hasText: "Sonia Ruiz" }).locator("[data-date-show]").first();
    const target = await sonia.getAttribute("data-date-show");
    const other = target === "0" ? sheet.locator(".date-row").first().locator("[data-date-show]").nth(1) : sheet.locator("[data-date-show]").first();
    await other.click();
    await sonia.click();
    if ((await shown()) !== target) fail("the face of Sonia's row did not show its photo");
    const ring = await sheet.locator(".date-point.is-shown").getAttribute("data-date-dot");
    if (ring !== target) fail(`the ring is on ${ring}, not ${target}`);
    if ((await sonia.getAttribute("aria-pressed")) !== "true") fail("aria-pressed not set");
    const total = await sheet.locator("[data-date-item]").count();
    const seen = new Set();
    for (let i = 0; i < total; i++) {
      seen.add(await shown());
      await sheet.locator('[data-date-step="1"]').click();
    }
    if (seen.size !== total) fail(`the pager showed ${seen.size} of ${total}`);
    const footer = await sheet.locator(".date-footer").boundingBox();
    if (!footer || footer.y + footer.height > (width < 600 ? 844 : 900) + 1) fail("footer not visible");
    await check("pager");
    if (width === 1440 && (await sheet.locator('[data-date-propose="year"]').count())) {
      const propose = sheet.locator('[data-date-propose="year"]');
      await Promise.all([page.waitForResponse((r) => r.url().includes("/date/") || r.request().method() === "POST"), propose.click()]);
      await page.waitForTimeout(600);
      if (await page.locator("#compare-sheet").evaluate((d) => d.open)) fail("the sheet stayed open after proposing");
      // A collaborator's proposal is listed; an administrator's is accepted at once.
      const panel = await page.locator("#date-panel").innerText();
      if (!/19\d\d/.test(panel)) fail("the Fecha panel does not show the proposed year");
      await check("proposed");
    }
  }
}

// «Comparar con tu foto» of an event (compare-accept-date-location.md): «También» with the
// similar photo's date and place, the pager switching them, and accepting without the place.
// Existing events in the description box (event_search.py): the list of the type, filtering,
// the keyboard, joining one, the notice about the years, and the batch sheet.
async function eventDescriptionFlows(page, variant, problems) {
  const hotel = "Hotel Príncipe Sol - Torremolinos";
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "event-description", issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-event-description-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `event-description-${name}`, issues });
    };
    // Photos without an event: one of another year than the hotel's and one that is not.
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    const found = await page.evaluate(async (name) => {
      const out = {};
      for (const listing of ["/gallery/?missing=event", "/gallery/?missing=event&page=2", "/gallery/"]) {
        const ids = [...new Set([...(await (await fetch(listing)).text()).matchAll(/\/photos\/(\d+)\//g)].map((m) => m[1]))];
        for (const pk of ids) {
          const html = await (await fetch(`/photos/${pk}/?edit=1&panel=event`)).text();
          if (!html.includes('id="event-description"')) continue;
          out.type = html.match(/<option value="(\d+)"[^>]*data-name="Vacaciones"/)[1];
          const list = await (await fetch(`/events/descriptions/?type=${out.type}&photo=${pk}`)).text();
          const row = list.split("<li").find((item) => item.includes(name)) || "";
          if (row.includes("data-year-warning")) out.other = out.other || pk;
          else if (row) out.photo = out.photo || pk;
          if (out.other && out.photo) return out;
        }
      }
      return out;
    }, hotel);
    if (!found.photo || !found.other) { fail("no photo to add to the hotel event in the demo data"); continue; }
    const input = page.locator("#event-description");
    const rows = page.locator("#event-description-list [data-option-label]:visible");
    const open = async (pk) => {
      await page.goto(`${base}/photos/${pk}/?edit=1&panel=event`, { waitUntil: "networkidle" });
      await page.selectOption("#event-type", found.type);
      await page.waitForSelector("#event-description-list [data-option-label]", { state: "attached" });
      await input.click();
    };
    const hotelRow = rows.filter({ hasText: hotel });
    await open(found.photo);
    const before = Number(((await hotelRow.innerText()).match(/1992 · (\d+)/) || [])[1]);
    if (!before) fail("the hotel row does not say its year and photos");
    await hotelRow.scrollIntoViewIfNeeded();
    for (const row of await rows.all()) if ((await row.boundingBox()).height < 44) fail("a row under 44 px");
    await check("list");
    await input.pressSequentially("princ");
    if ((await rows.count()) !== 1) fail(`«princ» shows ${await rows.count()} rows`);
    const create = page.locator("#event-description-list [data-event-create]");
    if (!/«princ»/.test(await create.textContent())) fail("no «Usar «princ» como evento nuevo»");
    await check("typing");
    await input.fill(hotel.toUpperCase().replace("Í", "I"));
    if (await create.count()) fail("a new event offered for the name of an existing one");
    await input.fill("princ");
    await input.press("ArrowDown");
    if (!(await input.getAttribute("aria-activedescendant"))) fail("no active option with the arrows");
    await input.press("Escape");
    if ((await input.getAttribute("aria-expanded")) !== "false") fail("Escape does not close the list");
    await input.press("ArrowDown");
    await input.press("Enter");
    if ((await input.inputValue()) !== hotel) fail(`chose «${await input.inputValue()}»`);
    await page.locator(".event-form:has(#event-description) button[type=submit]").click();
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(300);
    await page.goto(`${base}/events/${found.type}/?d=${encodeURIComponent(hotel)}`, { waitUntil: "networkidle" });
    if (!new RegExp(`\\b${before + 1} (fotos|photos)`).test(await page.locator("main").innerText())) fail(`the event does not have ${before + 1} photos`);
    await open(found.other);
    await hotelRow.click();
    const warning = page.locator("[data-event-year-warning]:visible");
    if (!(await warning.count()) || !/1992.*1985/.test(await warning.first().textContent())) fail("no notice about the years");
    await check("warning");
    // The batch sheet shares the box.
    await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
    await page.locator('[data-selection="start"]:visible').first().click();
    await page.locator(".jitem a").first().click();
    await page.click('[data-selection="tag"]');
    await page.waitForSelector("#batch-event-type");
    await page.selectOption("#batch-event-type", found.type);
    await page.waitForSelector("#batch-event-description-list [data-option-label]", { state: "attached" });
    await page.click("#batch-event-description");
    await page.waitForTimeout(200);
    const batchRow = page.locator("#batch-event-description-list [data-option-label]:visible").first();
    if (!(await batchRow.count())) fail("no events in the batch sheet");
    else {
      const [row, footer] = [await batchRow.boundingBox(), await page.locator(".batch-actions").boundingBox()];
      if (row.y + row.height > footer.y) fail("the events of the batch sheet are behind its buttons");
    }
    await check("batch");
  }
}

async function compareAlsoFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    for (let pk = 1; pk <= 120; pk++) {
      const response = await fetch(`/photos/${pk}/?edit=1&panel=event`);
      if (!response.ok) continue;
      const html = await response.text();
      const match = html.match(/hx-get="([^"]*field=event&amp;ref=[^"]*event_type=[^"]*)"/);
      if (!match) continue;
      const compare = await fetch(match[1].replaceAll("&amp;", "&"));
      if ((await compare.text()).includes("compare-also")) return `/photos/${pk}/`;
    }
    return null;
  });
  if (!found) {
    problems.push({ variant: variant.name, url: "compare-also", issues: ["no event suggestion with a dated or placed similar photo in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "compare-also", issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-compare-also-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `compare-also-${name}`, issues });
    };
    await page.goto(`${base}${found}?edit=1&panel=event`, { waitUntil: "networkidle" });
    const open = page.locator('[hx-get*="field=event&ref="][hx-get*="event_type="]').first();
    await open.scrollIntoViewIfNeeded();
    await open.click();
    await page.waitForSelector("#compare-sheet .compare-also", { state: "attached" });
    await page.waitForTimeout(300);
    const shown = page.locator("#compare-sheet [data-compare-also-group]:not([hidden])");
    if (!(await shown.locator(".compare-chip").first().isVisible())) fail("«También» chips not shown");
    for (const chip of await shown.locator(".compare-chip").all()) {
      const box = await chip.boundingBox();
      if (box && box.height < 44) fail(`chip ${box.width}x${box.height}`);
    }
    await check("open");
    const step = page.locator('#compare-sheet [data-compare-step="1"]');
    if (await step.count()) {
      const before = await shown.innerText();
      await step.click();
      const after = await page.locator("#compare-sheet [data-compare-also-group]:not([hidden])").innerText().catch(() => "");
      const enabled = await page.locator("#compare-sheet [data-compare-also-group][hidden] input:not([disabled])").count();
      if (enabled) fail(`${enabled} inputs of hidden items still enabled`);
      if (after && after === before) fail("the pager did not change «También»");
      await check("paged");
      await page.locator('#compare-sheet [data-compare-step="-1"]').click();
    }
    if (width === 1440) {
      const accept = page.locator("#compare-sheet [data-compare-accept]");
      const place = page.locator("#compare-sheet [data-compare-also-group]:not([hidden]) .compare-chip:has(input[name=with_location])");
      if (await place.count()) {
        const before = await accept.innerText();
        await place.click();
        if ((await accept.innerText()) === before) fail("the button label did not follow the chips");
        await check("toggled");
      }
      await Promise.all([
        page.waitForResponse((r) => r.url().includes("/propose/event") || r.request().method() === "POST"),
        page.locator("#compare-accept button[type=submit]").click(),
      ]);
      await page.waitForTimeout(600);
      await check("accepted");
    }
  }
}

// Old events without protagonists (docs/spec/events.md): «Sin enlazar a sus personas» with
// «Enlazar» in the photo panel, and «Eventos sin protagonistas» in Administration with
// its shared «Elegir personas» sheet.
async function unlinkedEventsFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    for (let pk = 1; pk <= 80; pk++) {
      const response = await fetch(`/photos/${pk}/?edit=1`);
      if (response.ok && (await response.text()).includes('class="event-unlinked"')) return `/photos/${pk}/`;
    }
    return null;
  });
  if (!found) problems.push({ variant: variant.name, url: "unlinked", issues: ["no old event without protagonists in the demo"] });
  for (const width of [320, 390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-unlinked-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `unlinked-${name}`, issues });
    };
    if (found) {
      await page.goto(`${base}${found}?edit=1&panel=event`, { waitUntil: "networkidle" });
      await page.locator(".event-unlinked").first().scrollIntoViewIfNeeded();
      await check("panel");
      await page.locator(".event-unlinked [data-open-sheet]").first().click();
      await page.waitForTimeout(250);
      await check("link-sheet");
      await page.locator("dialog[open] form[method=dialog] button").click();
    }
    await page.goto(`${base}/admin/unlinked-events/`, { waitUntil: "networkidle" });
    await check("admin");
    const choose = page.locator("[data-link-type]").first();
    if (await choose.count()) {
      await choose.click();
      await page.waitForTimeout(250);
      if (!(await page.locator("#sheet-link [data-event-subject='1']").isVisible())) {
        problems.push({ variant: variant.name, width, url: "unlinked-admin-sheet", issues: ["no person field in «Elegir personas»"] });
      }
      await check("admin-sheet");
      await page.locator("dialog[open] form[method=dialog] button").click();
    }
  }
}

// Administración → Música (docs/spec/music-tags.md): status, tags, imported songs (with
// «Cambiar etiquetas» open), the preview of an import and a tag's form.
async function musicFlows(page, variant, problems) {
  for (const width of [320, 390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-music-${name}.png`), fullPage: true });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `music-${name}`, issues });
    };
    await page.goto(`${base}/videos/admin/music/`, { waitUntil: "networkidle" });
    await check("admin");
    const tags = page.locator(".music-song-tags > summary").first();
    if (await tags.count()) {
      await tags.click();
      await check("song-tags");
    }
    await page.goto(`${base}/videos/admin/music/import/preview/`, { waitUntil: "networkidle" });
    await check("preview");
    await page.goto(`${base}/videos/admin/music/tags/1/`, { waitUntil: "networkidle" });
    await check("tag-form");
  }
}

// Colour versions (docs/spec/colorize.md 4.1): the «Generar» sheet of a tinted photo, the
// progress of a queued one, the colour view with its notice and panel, and the gallery mark.
async function colorizeFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    const first = async (query) => (await (await fetch(`/gallery/?${query}`)).text()).match(/href="(\/photos\/\d+\/)[?"]/)?.[1];
    // The colour version with several styles, if there is one (colorize-engines.md).
    const html = await (await fetch("/gallery/?color=colorized")).text();
    let colorized = html.match(/href="(\/photos\/\d+\/)[?"]/)?.[1];
    for (let id = 1; id <= 30; id++) {
      const response = await fetch(`/photos/${id}/?v=color&edit=1`);
      if (response.ok && (await response.text()).includes("data-color-engine")) { colorized = `/photos/${id}/`; break; }
    }
    return { colorized, queued: await first("color=grayscale"), tinted: await first("color=tinted") };
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-colorize-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `colorize-${name}`, issues });
    };
    const tap = async (selector, name) => {
      const box = await page.locator(selector).first().boundingBox();
      if (!box) problems.push({ variant: variant.name, width, url: `colorize-${name}`, issues: [`missing ${selector}`] });
      else if (box.height < 44) problems.push({ variant: variant.name, width, url: `colorize-${name}`, issues: [`touch target ${Math.round(box.width)}x${Math.round(box.height)}`] });
    };
    if (found.tinted) {
      await page.goto(`${base}${found.tinted}?edit=1`, { waitUntil: "networkidle" });
      await tap('.status-actions [data-open-sheet="colorize-sheet"]', "button");
      await check("button");
      await page.click('.status-actions [data-open-sheet="colorize-sheet"]');
      await page.waitForTimeout(200);
      await check("sheet");
      // «Guiado» (colorize-engines.md): the photo to tap and the palette.
      const guided = page.locator('#colorize-sheet label.colorize-style:has([data-hints-style])');
      if (await guided.count()) {
        await guided.click();
        await page.waitForTimeout(200);
        const stage = page.locator("#colorize-sheet [data-hints-stage]");
        const box = await stage.boundingBox();
        if (!box) problems.push({ variant: variant.name, width, url: "colorize-hints", issues: ["no hints stage"] });
        else {
          await page.mouse.click(box.x + box.width * 0.4, box.y + box.height * 0.5);
          await page.click('#colorize-sheet .colorize-swatch:nth-child(5)');
          await page.mouse.click(box.x + box.width * 0.7, box.y + box.height * 0.3);
          const count = await page.locator("#colorize-sheet .colorize-hint").count();
          if (count !== 2) problems.push({ variant: variant.name, width, url: "colorize-hints", issues: [`${count} hints after two taps`] });
          await tap("#colorize-sheet .colorize-swatch", "swatch");
          await check("hints");
        }
      } else problems.push({ variant: variant.name, width, url: "colorize-hints", issues: ["no «Guiado» style offered"] });
      await page.keyboard.press("Escape");
    }
    if (found.queued) {
      await page.goto(`${base}${found.queued}?edit=1`, { waitUntil: "networkidle" });
      await check("progress");
    }
    if (found.colorized) {
      await page.goto(`${base}${found.colorized}?v=color&edit=1`, { waitUntil: "networkidle" });
      await tap(".color-switch a", "switch");
      await check("color-view");
      await page.locator(".colorized-panel").scrollIntoViewIfNeeded();
      await check("color-panel");
      // Comparing styles: the chips fade to the other version and the URL follows.
      const chips = page.locator(".colorize-style-chips .chip");
      if ((await chips.count()) > 1) {
        await tap(".colorize-style-chips .chip", "chips");
        await chips.nth(1).click();
        await page.waitForTimeout(900);
        if (!page.url().includes("engine=")) problems.push({ variant: variant.name, width, url: "colorize-styles", issues: ["the URL does not keep the style"] });
        await check("styles");
      }
    }
    await page.goto(`${base}/gallery/?color=colorized`, { waitUntil: "networkidle" });
    await check("gallery");
  }
}

// Colorize batches (docs/spec/colorize.md 4.3): the Coloreado admin screen, the batch sheet
// of an event and the one of a gallery selection.
// Event detail (docs/spec/event-detail-redesign.md): «Administrar ▾» as a dropdown on desktop
// and a bottom sheet on phones; an item closes the menu and opens its sheet, and Escape, the
// scrim (phones) or a tap outside close the menu.
async function eventDetailFlows(page, variant, problems) {
  const event = await page.evaluate(async () => {
    const events = await (await fetch("/events/")).text();
    let fallback = null;
    for (const match of events.matchAll(/href="(\/events\/\d+\/\?d=[^"]+)"/g)) {
      const url = match[1].replace(/&amp;/g, "&");
      const html = await (await fetch(url)).text();
      if (html.includes("admin-menu") && html.includes("detail-videos")) return url;
      fallback = fallback || (html.includes("admin-menu") ? url : null);
    }
    return fallback;
  });
  if (!event) { problems.push({ variant: variant.name, url: "event-detail", issues: ["no event with the admin menu"] }); return; }
  const fail = (width, name, issue) => problems.push({ variant: variant.name, width, url: `event-detail-${name}`, issues: [issue] });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-event-detail-${name}.png`), fullPage: name === "page" });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `event-detail-${name}`, issues });
    };
    await page.goto(base + event, { waitUntil: "networkidle" });
    await check("page");
    if ((await page.locator("h1").count()) !== 1) fail(width, "page", "not exactly one h1");
    await page.click(".admin-menu > summary");
    await page.waitForTimeout(250);
    await check("menu");
    const menu = await page.locator(".admin-menu .menu").evaluate((el) => {
      const r = el.getBoundingClientRect();
      return { position: getComputedStyle(el).position, bottom: r.bottom, width: r.width, rows: [...el.querySelectorAll(".menu-item")].map((i) => i.getBoundingClientRect().height) };
    });
    if (width < 600 && (menu.position !== "fixed" || Math.abs(menu.bottom - 844) > 1)) fail(width, "menu", `not a bottom sheet: ${JSON.stringify(menu)}`);
    if (width >= 600 && Math.round(menu.width) !== 340) fail(width, "menu", `dropdown is ${menu.width}px wide`);
    if (menu.rows.some((h) => h < (width < 600 ? 68 : 60))) fail(width, "menu", `rows too short: ${menu.rows}`);
    await page.keyboard.press("Escape");
    if (await page.locator(".admin-menu[open]").count()) fail(width, "menu", "Escape does not close the menu");
    await page.click(".admin-menu > summary");
    if (width < 600) await page.mouse.click(195, 80); // the scrim
    else await page.mouse.click(20, 860);
    if (await page.locator(".admin-menu[open]").count()) fail(width, "menu", "a tap outside does not close the menu");
    await page.click(".admin-menu > summary");
    const sheet = await page.locator(".admin-menu .menu-item").first().getAttribute("data-open-sheet");
    await page.locator(".admin-menu .menu-item").first().click();
    await page.waitForTimeout(300);
    if (await page.locator(".admin-menu[open]").count()) fail(width, "menu", "opening a sheet leaves the menu open");
    if (!(await page.locator(`#${sheet}[open]`).count())) fail(width, "menu", `${sheet} did not open`);
    await check("sheet");
  }
}

async function colorizeBatchFlows(page, variant, problems) {
  const event = await page.evaluate(async () => {
    const events = await (await fetch("/events/")).text();
    for (const match of events.matchAll(/href="(\/events\/\d+\/\?d=[^"]+)"/g)) {
      const url = match[1].replace(/&amp;/g, "&");
      if ((await (await fetch(url)).text()).includes("sheet-colorize-batch")) return url;
    }
    return null;
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-batch-${name}.png`), fullPage: name === "admin" });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `batch-${name}`, issues });
    };
    await page.goto(`${base}/admin/colorize/`, { waitUntil: "networkidle" });
    await check("admin");
    if (event) {
      await page.goto(base + event, { waitUntil: "networkidle" });
      await page.click(".admin-menu > summary");
      await page.click('[data-open-sheet="sheet-colorize-batch"]');
      await page.waitForTimeout(200);
      await check("event-sheet");
    }
    await page.goto(`${base}/gallery/?color=sepia`, { waitUntil: "networkidle" });
    await page.click('[data-selection="start"]');
    const items = page.locator(".jitem a");
    for (let i = 0; i < Math.min(3, await items.count()); i++) await items.nth(i).click();
    await page.click('[data-selection="colorize"]');
    await page.waitForSelector("#batch-sheet[open] .colorize-form, #batch-sheet[open] .sheet-body", { timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(200);
    await check("selection-sheet");
  }
}

// Immersive view of a complete photo (docs/spec/screens.md, «Modo vista») and the fade
// between the original and its colour version (colorize.md 4.1): controls shown and hidden
// with a tap, double tap zoom, the information (sheet / side panel), «Original / Color»,
// keyboard, swipes, «Atrás» and the fade in the editor keeping the images.
async function immersiveFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    for (let id = 1; id <= 120; id++) {
      const response = await fetch(`/photos/${id}/`);
      if (!response.ok) continue;
      const html = await response.text();
      if (html.includes('id="photo-immersive"') && html.includes('class="photo-color"')) return `/photos/${id}/`;
    }
    return null;
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "immersive", issues: ["no complete photo with a colour version in the demo data"] });
    return;
  }
  const stageState = () => page.evaluate(() => {
    const root = document.getElementById("photo-immersive");
    // Not complete, the next photo opens in the editor.
    if (!root) return { editor: true, url: location.pathname + location.search, history: history.length };
    const content = root.querySelector("[data-viewer-content]");
    const scale = Number((content.style.transform.match(/scale\(([\d.]+)\)/) || [])[1]);
    return {
      hidden: root.classList.contains("controls-hidden"),
      info: root.classList.contains("info-open"),
      color: content.classList.contains("show-color"),
      scale,
      fit: Math.min(root.querySelector("[data-viewer-stage]").clientWidth / Number(root.dataset.width), root.querySelector("[data-viewer-stage]").clientHeight / Number(root.dataset.height)),
      url: location.pathname + location.search,
      history: history.length,
    };
  });
  // A touch swipe on the photo (Pointer Events, as a finger would send them).
  const swipe = (dx, dy) => page.evaluate(([dx, dy]) => {
    const stage = document.querySelector("#photo-immersive [data-viewer-stage]");
    const r = stage.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    const options = (cx, cy) => ({ bubbles: true, pointerId: 7, pointerType: "touch", clientX: cx, clientY: cy, isPrimary: true });
    stage.dispatchEvent(new PointerEvent("pointerdown", options(x, y)));
    window.dispatchEvent(new PointerEvent("pointermove", options(x + dx, y + dy)));
    window.dispatchEvent(new PointerEvent("pointerup", options(x + dx, y + dy)));
  }, [dx, dy]);
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `immersive-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-immersive-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `immersive-${name}`, issues });
    };
    await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
    await page.goto(base + photo, { waitUntil: "networkidle", referer: `${base}/gallery/` });
    await check("controls");
    for (const selector of [".immersive-icon", ".immersive-action", ".color-switch.compact a"]) {
      for (const box of await Promise.all((await page.locator(selector).all()).map((el) => el.boundingBox()))) {
        if (box && (box.width < 44 || box.height < 44)) fail("targets", `${selector} ${Math.round(box.width)}x${Math.round(box.height)}`);
      }
    }
    const stage = await page.locator("#photo-immersive [data-viewer-stage]").boundingBox();
    const centre = { x: stage.x + stage.width / 2, y: stage.y + stage.height / 2 };
    // One tap hides the controls (after the double-tap wait), another shows them.
    await page.mouse.click(centre.x, centre.y);
    await page.waitForTimeout(500);
    if (!(await stageState()).hidden) fail("tap", "a tap did not hide the controls");
    if (await page.locator(".immersive-bar[inert]").count() !== 1) fail("tap", "hidden controls are not inert");
    await check("hidden");
    await page.mouse.click(centre.x, centre.y);
    await page.waitForTimeout(500);
    if ((await stageState()).hidden) fail("tap", "a second tap did not show the controls");
    // A double tap zooms and leaves the controls as they were.
    await page.mouse.dblclick(centre.x, centre.y);
    await page.waitForTimeout(500);
    let state = await stageState();
    if (!(state.scale > state.fit * 1.5)) fail("zoom", `double tap did not zoom (${state.scale} vs fit ${state.fit})`);
    if (state.hidden) fail("zoom", "double tap hid the controls");
    await check("zoomed");
    await page.mouse.dblclick(centre.x, centre.y);
    await page.waitForTimeout(400);
    // The information: sheet on a phone, side panel on a wide screen.
    await page.click("[data-immersive-info]");
    await page.waitForTimeout(400);
    if (!(await stageState()).info) fail("info", "«Información» did not open the panel");
    await check("info");
    await page.click("[data-immersive-info-close]");
    await page.waitForTimeout(400);
    // «Original / Color»: the fade, the URL, and back.
    await page.click('.color-switch.compact [data-color-version="color"]');
    await page.waitForTimeout(700);
    state = await stageState();
    if (!state.color || !state.url.includes("v=color")) fail("color", `no colour version after «Color» (${state.url})`);
    await check("color");
    await page.click('.color-switch.compact [data-color-version="original"]');
    await page.waitForTimeout(700);
    state = await stageState();
    if (state.color || state.url.includes("v=color")) fail("color", "«Original» did not bring the original back");
    if (width >= 840) {
      // Keyboard: h hides, Tab shows, i opens the information, Esc closes it.
      await page.keyboard.press("h");
      await page.waitForTimeout(300);
      if (!(await stageState()).hidden) fail("keys", "h did not hide the controls");
      await page.keyboard.press("Tab");
      await page.waitForTimeout(300);
      if ((await stageState()).hidden) fail("keys", "Tab did not show the controls");
      await page.keyboard.press("i");
      await page.waitForTimeout(400);
      if (!(await stageState()).info) fail("keys", "i did not open the information");
      await page.keyboard.press("Escape");
      await page.waitForTimeout(400);
      if ((await stageState()).info) fail("keys", "Esc did not close the information");
      // Pointer near the right edge: the arrow to the next photo.
      await page.mouse.move(width - 40, centre.y);
      await page.waitForTimeout(300);
      await check("arrows");
    } else {
      // Swipe up opens the information, swipe down closes it.
      await swipe(0, -200);
      await page.waitForTimeout(400);
      if (!(await stageState()).info) fail("swipe", "a swipe up did not open the information");
      await check("info-swipe");
      await swipe(0, 150);
      await page.waitForTimeout(400);
      if ((await stageState()).info) fail("swipe", "a swipe down did not close the information");
    }
    // Next photo with a swipe: replaces the history entry; «Atrás» goes to the gallery.
    const before = await stageState();
    await swipe(-200, 0);
    await page.waitForTimeout(1500);
    const after = await stageState();
    if (after.url === before.url) fail("swipe", "a swipe sideways did not change photo");
    if (after.history !== before.history) fail("swipe", "changing photo added a history entry");
    await check("next");
    if (await page.locator("#photo-immersive").count()) {
      await Promise.all([page.waitForNavigation(), page.click("[data-immersive-back]")]);
      if (!page.url().endsWith("/gallery/")) fail("back", `«Atrás» went to ${page.url()}`);
    }
    // Editing: the switch fades and HTMX brings the colour layout, keeping the images.
    await page.goto(`${base}${photo}?edit=1`, { waitUntil: "networkidle" });
    await page.evaluate(() => { document.querySelectorAll("#photo-frame img").forEach((img) => { img.dataset.kept = "1"; }); });
    await page.locator("#photo-workspace .color-switch").scrollIntoViewIfNeeded();
    await page.click('#photo-workspace .color-switch [data-color-version="color"]');
    await page.waitForTimeout(1200);
    const editor = await page.evaluate(() => ({
      layout: document.getElementById("photo-workspace").className,
      shown: document.getElementById("photo-frame").classList.contains("show-color"),
      kept: [...document.querySelectorAll("#photo-frame img")].every((img) => img.dataset.kept === "1"),
    }));
    if (!editor.layout.includes("color-mode") || !editor.shown) fail("editor", `no colour layout after the switch (${editor.layout})`);
    if (!editor.kept) fail("editor", "the frame images were replaced by the swap");
    await check("editor-color");
  }
}

// Adding by hand a photo the detection missed (docs/spec/scanner.md): the editor over the
// whole scan with the photos already cut marked, saving (first variant only, it changes the
// data) and the «Añadiendo…» status in the review queue and the photo's scan panel.
async function addPhotoFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    const html = await (await fetch("/admin/review/")).text();
    return html.match(/href="(\/scans\/\d+\/add-photo\/)\?/)?.[1] || null;
  });
  if (!found) {
    problems.push({ variant: variant.name, url: "add-photo", issues: ["no scan in the review queue of the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `add-photo-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-add-photo-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `add-photo-${name}`, issues });
    };
    await page.goto(`${base}${found}?next=/admin/review/`, { waitUntil: "networkidle" });
    await page.waitForTimeout(300);
    await check("editor");
    const save = await page.locator("[data-crop-save]").boundingBox();
    if (!save || save.height < 44) fail("save", `«Añadir foto» ${save ? Math.round(save.height) : "missing"} px high`);
    if (await page.locator("[data-crop-save]").isDisabled()) fail("save", "the starting box is not valid");
    if (width === 1440 && variant.name === variants[0].name) {
      await Promise.all([page.waitForNavigation(), page.click("[data-crop-save]")]);
      await page.waitForTimeout(500);
      if (!page.url().includes("/admin/review/")) fail("saved", `went to ${page.url()}`);
      if (!(await page.locator(".scan-additions .message").count())) fail("saved", "no «Añadiendo…» status");
      await check("queue");
    }
    await page.goto(`${base}/admin/review/`, { waitUntil: "networkidle" });
    await check("review");
  }
}

// The review queue on a desktop (docs/spec/desktop-layout.md, 4.2): no page scroll at 1440×900
// and 1280×720 with a tall scan (ratio 0.6) and a landscape one, the whole scan in view, 5
// crops without scrolling their column (at 900 px high) and 9 scrolling inside it with the
// buttons still at the bottom; the icon-only <a> (crop) and <button> (rotate) with the same box.
async function reviewQueueFlows(page, variant, problems) {
  for (const [width, height] of [[1440, 900], [1280, 720]]) {
    await page.setViewportSize({ width, height });
    await page.goto(`${base}/admin/review/`, { waitUntil: "networkidle" });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `review-queue-${name}`, issues: [issue] });
    if (!(await page.locator(".review-scan.current .review-scan-image").count())) { fail("scan", "no scan with a preview in the demo data"); return; }
    for (const [label, ratio] of [["tall", 0.6], ["landscape", 1.5]]) {
      for (const crops of [5, 9]) {
        const result = await page.evaluate(({ ratio, crops }) => {
          const scan = document.querySelector(".review-scan.current");
          scan.querySelector(".review-scan-image").style.setProperty("--ratio", String(ratio));
          const grid = scan.querySelector(".review-crops .photo-grid");
          const cards = [...grid.querySelectorAll(".photo-card")];
          while (grid.querySelectorAll(".photo-card").length < crops) grid.append(cards[0].cloneNode(true));
          while (grid.querySelectorAll(".photo-card").length > crops) grid.lastElementChild.remove();
          const column = scan.querySelector(".review-crops");
          const image = scan.querySelector(".review-scan-image").getBoundingClientRect();
          const actions = scan.querySelector(".review-desk-actions").getBoundingClientRect();
          const card = grid.querySelector(".photo-card").getBoundingClientRect();
          const rotate = grid.querySelector(".review-card-tools button.icon-only").getBoundingClientRect();
          const crop = grid.querySelector(".review-card-tools a.icon-only");
          const cropBox = crop.getBoundingClientRect();
          const icon = crop.querySelector(".icon").getBoundingClientRect();
          return {
            pageScroll: document.scrollingElement.scrollHeight - innerHeight,
            imageInView: image.top >= 0 && image.bottom <= innerHeight + 1 && image.height > 100,
            columnScrolls: column.scrollHeight > column.clientHeight + 1,
            actionsInView: actions.bottom <= innerHeight + 1 && actions.top >= 0,
            cardHeight: Math.round(card.height),
            sameBox: Math.abs(rotate.width - cropBox.width) < 1 && Math.abs(rotate.height - cropBox.height) < 1 && Math.abs(rotate.top - cropBox.top) < 1,
            iconCentred: Math.abs(icon.left + icon.width / 2 - (cropBox.left + cropBox.width / 2)) < 1.5 && Math.abs(icon.top + icon.height / 2 - (cropBox.top + cropBox.height / 2)) < 1.5,
          };
        }, { ratio, crops });
        const name = `${label}-${crops}`;
        if (result.pageScroll > 1) fail(name, `the page scrolls ${result.pageScroll} px`);
        if (!result.imageInView) fail(name, "the scan is not entirely in view");
        if (!result.actionsInView) fail(name, "«Aceptar» / «Siguiente» are not visible at the bottom");
        if (crops === 9 && !result.columnScrolls) fail(name, "9 crops do not scroll inside their column");
        if (crops === 5 && height >= 900 && result.columnScrolls) fail(name, `5 crops scroll their column (cards ${result.cardHeight} px high)`);
        if (!result.sameBox) fail(name, "the crop link and the rotate button have different boxes");
        if (!result.iconCentred) fail(name, "the crop icon is not centred in its button");
        await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}x${height}-review-queue-${name}.png`) });
      }
    }
  }
}

// Anterior/siguiente from the filtered gallery (docs/spec/screens.md): the photo keeps the
// filters (?g=…) and the next photo is the next one of the gallery, not of the ids.
async function galleryNavFlows(page, variant, problems) {
  await page.setViewportSize({ width: 1440, height: 900 });
  const fail = (issue) => problems.push({ variant: variant.name, width: 1440, url: "gallery-nav", issues: [issue] });
  await page.goto(`${base}/gallery/?status=pending`, { waitUntil: "networkidle" });
  const links = await page.locator(".jitem a").evaluateAll((items) => items.slice(0, 3).map((a) => a.getAttribute("href")));
  if (links.length < 2) { fail("fewer than two pending photos"); return; }
  if (!links.every((href) => href.includes("?g=status%3Dpending"))) fail(`gallery links without the filters: ${links.join(" ")}`);
  await Promise.all([page.waitForNavigation(), page.click(".jitem a")]);
  const next = await page.evaluate(() => document.querySelector("[data-next-url]")?.dataset.nextUrl || "");
  if (next !== links[1]) fail(`next photo ${next} is not the gallery's ${links[1]}`);
  await page.screenshot({ path: path.join(outDir, `${variant.name}-1440-gallery-nav.png`) });
}

// Anecdotes (docs/spec/anecdotes.md): the writing sheet with a protagonist chosen, its
// preview with the names hidden, and an «Anécdotas» quiz question and its answer.
async function anecdotesFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "anecdotes", issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: name, issues });
    };
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    // Galería → Anécdotas (docs/spec/anecdote-videos.md, 5): tabs, «En preparación», the
    // video grid and the «Nueva anécdota» button.
    await page.goto(`${base}/anecdotes/`, { waitUntil: "networkidle" });
    await check("anecdotes-tab");
    // A card's text never spills into the next card (a long protagonist's chip once did).
    const spill = await page.evaluate(() => [...document.querySelectorAll(".anecdote-video-card")].some((card) => {
      const text = card.querySelector(".video-card-text");
      return text && text.getBoundingClientRect().width > card.getBoundingClientRect().width + 1;
    }));
    if (spill) fail("an anecdote card's text is wider than the card");
    // Only one ⋮ menu open at a time: opening the second closes the first. On phones it is
    // a bottom sheet over a scrim: whole width, at the bottom, and the scrim closes it.
    const menus = page.locator(".anecdote-card-menu > summary");
    if (await menus.count() > 1 && width >= 600) {
      await menus.nth(0).click();
      await menus.nth(1).click();
      if (await page.locator(".anecdote-card-menu[open]").count() !== 1) fail("two ⋮ menus open at once");
      await page.keyboard.press("Escape");
      if (await page.locator(".anecdote-card-menu[open]").count()) fail("Escape did not close the ⋮ menu");
    } else if (await menus.count()) {
      await menus.nth(0).click();
      const box = await page.locator(".anecdote-card-menu[open] .menu").boundingBox();
      if (!box || box.width < width - 2 || Math.abs(box.y + box.height - page.viewportSize().height) > 2) fail("the ⋮ menu is not a bottom sheet on phones");
      await check("anecdote-card-menu-sheet");
      await page.mouse.click(width / 2, 40);
      if (await page.locator(".anecdote-card-menu[open]").count()) fail("tapping the scrim did not close the ⋮ menu");
    }
    // «De…» (story mode): a chip that opens the person search; choosing someone filters.
    const byPerson = page.locator(".anecdote-person-menu > summary");
    if (await byPerson.count()) {
      await byPerson.click();
      await page.waitForTimeout(300);
      if (!(await page.evaluate(() => document.activeElement && document.activeElement.id === "anecdote-filter-person"))) fail("the «De…» search is not focused");
      const someone = await page.evaluate(() => JSON.parse(document.getElementById("people-data").textContent)[0].shown || "");
      await page.locator("#anecdote-filter-person").pressSequentially(someone.slice(0, 3));
      await page.waitForSelector("#anecdote-filter-person-list li", { timeout: 3000 }).catch(() => fail("no people in «De…»"));
      await check("anecdote-filter-person");
      await Promise.all([page.waitForNavigation(), page.locator("#anecdote-filter-person-list li").first().click()]);
      if (!page.url().includes("person=")) fail("«De…» did not filter");
      await check("anecdote-filter-chosen");
      await page.goto(`${base}/anecdotes/`, { waitUntil: "networkidle" });
    }
    // The player (3.6).
    if (await page.locator(".anecdote-video-open").count()) {
      await page.locator(".anecdote-video-open").first().click();
      try {
        await page.waitForSelector("#anecdote-player[open] [data-anecdote-video]", { timeout: 5000 });
        await check("anecdote-player");
      } catch (error) { fail("the player did not open"); }
      await page.keyboard.press("Escape");
    } else fail("no anecdote videos (seed the demo anecdotes)");
    // The video form and its confirmation to replace (4.3).
    const remake = page.locator('.anecdote-card-menu a[href*="/video/"]').first();
    if (await remake.count()) {
      const href = await remake.getAttribute("href");
      await page.goto(`${base}${href}`, { waitUntil: "networkidle" });
      await check("anecdote-video-form");
      const submit = page.locator("#video-submit button[type=submit]");
      if (await submit.isDisabled()) fail("the demo anecdote cannot have a video (no photo?)");
      else await submit.click();
      try {
        await page.waitForSelector("dialog[open] [data-confirm-ok]", { timeout: 3000 });
        await check("anecdote-video-confirm");
        await page.keyboard.press("Escape");
      } catch (error) { fail("replacing the video did not ask"); }
      await page.goto(`${base}/anecdotes/`, { waitUntil: "networkidle" });
    }
    // «Nueva anécdota» in three steps (1.1), with the browser's fake microphone.
    await page.click('.fab[data-open-sheet="anecdote-sheet"]');
    try {
      await page.waitForSelector("#anecdote-sheet[open] form[data-tell]", { timeout: 5000 });
    } catch (error) { fail("the telling sheet did not open"); continue; }
    await check("tell-step1");
    await page.click("#anecdote-sheet [data-narration-record]");
    try {
      await page.waitForSelector('#anecdote-sheet [data-narration][data-state="recording"]', { timeout: 5000 });
    } catch (error) { fail("recording did not start"); continue; }
    await page.waitForTimeout(1500);
    await check("tell-recording");
    await page.waitForTimeout(9500);  // over the 10 s minimum
    await page.click("#anecdote-sheet [data-narration-stop]");
    await page.waitForSelector('#anecdote-sheet [data-narration][data-state="recorded"]', { timeout: 5000 }).catch(() => fail("no recording"));
    await check("tell-recorded");
    await page.click('#anecdote-sheet [data-tell-step="1"] [data-tell-next]');
    try {
      await page.waitForSelector('#anecdote-sheet form[data-step="2"]', { timeout: 60000 });
    } catch (error) { fail(`no step 2: ${await page.locator("#anecdote-sheet [data-narration-error]").innerText()}`); continue; }
    const name = await page.evaluate(() => JSON.parse(document.getElementById("people-data").textContent)[0].name);
    if (!(await page.locator('#anecdote-sheet [data-person-chips] input[name="persons"]').count())) {
      await page.locator("#anecdote-persons").pressSequentially(name.slice(0, 3));
      await page.waitForSelector("#anecdote-persons-list li");
      await page.keyboard.press("ArrowDown");
      await page.keyboard.press("Enter");
    }
    if (!(await page.locator('#anecdote-sheet input[name="persons"]').count())) fail("no protagonist chip");
    await check("tell-step2");
    await page.click('#anecdote-sheet [data-tell-step="2"] [data-tell-next]');
    await page.waitForSelector('#anecdote-sheet form[data-step="3"]');
    if (!(await page.inputValue("#anecdote-text")).trim()) {
      await page.fill("#anecdote-text", `${name} se quedó dormido en el tren de vuelta y se despertó en la última estación, en otra provincia.`);
    }
    await page.click("#anecdote-sheet .anecdote-more > summary");
    await page.waitForTimeout(500);  // the protagonist's photos
    if (!(await page.locator("#anecdote-sheet #anecdote-mood").isVisible())) fail("no «Tono» in «Más detalles»");
    await check("tell-step3");
    // «Atrás» keeps everything.
    await page.click('#anecdote-sheet [data-tell-step="3"] [data-tell-back]');
    if (!(await page.locator('#anecdote-sheet [data-person-chips] input[name="persons"]:not([disabled])').count())) fail("«Atrás» lost the protagonists");
    await page.click('#anecdote-sheet [data-tell-step="2"] [data-tell-next]');
    await page.click('#anecdote-sheet [data-tell-step="3"] button[type="submit"]');
    try {
      await page.waitForSelector("#anecdote-sheet .quiz-anecdote", { timeout: 5000 });
    } catch (error) { fail("no preview"); continue; }
    // Story mode (ANECDOTE_GAME=false, the default): the whole text with its title block;
    // game mode: the names hidden and the game question.
    const story = (await page.locator("#anecdote-sheet #anecdote-title").count()) > 0;
    const previewText = await page.locator("#anecdote-sheet .quiz-anecdote-text").innerText();
    if (story) {
      if (previewText.includes("███")) fail("the story preview hides a name");
      if (!(await page.locator("#anecdote-sheet .anecdote-story-preview .chips li").count())) fail("no protagonists in the story preview");
    } else {
      if (!previewText.includes("███")) fail("the preview shows the name");
      if (!(await page.locator("#anecdote-sheet [data-anecdote-question]").count())) fail("no game question in the preview");
    }
    await check("anecdote-preview");
    await page.keyboard.press("Escape");

    if (story) {
      // The page of an anecdote, whole, and «Cambiar título» opening the edit sheet.
      await page.goto(`${base}/anecdotes/`, { waitUntil: "networkidle" });
      const detail = page.locator('.anecdote-card-menu a[href$="/"]').first();
      if (await detail.count()) {
        await page.goto(base + (await detail.getAttribute("href")), { waitUntil: "networkidle" });
        await check("anecdote-detail");
        const change = page.locator('button[hx-get*="focus=title"]').first();
        if (await change.count()) {
          await change.click();
          await page.waitForSelector("#anecdote-sheet[open] #anecdote-title-input", { timeout: 5000 }).catch(() => fail("«Cambiar título» did not open"));
          await check("anecdote-change-title");
          await page.keyboard.press("Escape");
        } else fail("no «Cambiar título» on the anecdote page");
      }
      // «Usar lo que contaste como texto» (anecdote-videos.md, 1.3): the warning with its
      // button on the page, and «Editar» with the transcript, the note and the old text.
      await page.goto(`${base}/anecdotes/`, { waitUntil: "networkidle" });
      const told = page.locator('.anecdote-prep-card:has(button[hx-get*="from_narration"]) a.anecdote-prep-link').first();
      if (await told.count()) {
        await page.goto(base + (await told.getAttribute("href")), { waitUntil: "networkidle" });
        await check("anecdote-far-from-told");
        await page.locator('.anecdote-far-from-told button[hx-get*="from_narration"]').click();
        await page.waitForSelector("#anecdote-sheet[open] .anecdote-from-narration", { timeout: 5000 }).catch(() => fail("«Usar lo que contaste» did not open «Editar»"));
        await page.click("#anecdote-sheet .anecdote-previous-text > summary");
        await check("anecdote-from-narration");
        await page.keyboard.press("Escape");
      } else fail("no anecdote with «Usar lo que contaste como texto» (seed one far from what was told)");
      continue;  // no anecdote quiz in story mode
    }

    // The quiz, as Pablo: the demo user's visits to person pages take those anecdotes
    // out of their quiz for 30 days (on purpose).
    const context = await page.context().browser().newContext({ colorScheme: variant.scheme, locale: variant.locale, viewport: { width, height: width < 600 ? 800 : 900 } });
    const pablo = await context.newPage();
    await pablo.goto(`${base}/accounts/login/`);
    await pablo.fill("#id_username", "pablo");
    await pablo.fill("#id_password", password);
    await Promise.all([pablo.waitForNavigation(), pablo.click('button[type="submit"]')]);
    await pablo.goto(`${base}/ranking/quiz/`, { waitUntil: "networkidle" });
    // What's new may greet him first (docs/spec/whats-new.md): close it.
    // It opens a moment after the page loads, so wait for it a little.
    await pablo.locator("#whats-new[open]").waitFor({ timeout: 1500 }).catch(() => {});
    if (await pablo.locator("#whats-new[open]").count()) await pablo.click("#whats-new .sheet-actions button");
    // So may a celebration earned in an earlier flow (docs/spec/celebrations.md): go through it.
    await pablo.locator("dialog[data-celebration][open]").waitFor({ timeout: 1500 }).catch(() => {});
    for (let step = 0; step < 10 && await pablo.locator("dialog[data-celebration][open]").count(); step += 1) {
      await pablo.locator("dialog[data-celebration][open] section:not([hidden]) [data-celebration-next]").click();
      await pablo.waitForTimeout(300);
    }
    const start = pablo.locator('form:has(input[name="kind"][value="anecdotes"]) button');
    if (!(await start.count())) { fail("the «Anécdotas» quiz is not available (seed_demo.py)"); await context.close(); continue; }
    await Promise.all([pablo.waitForNavigation(), start.click()]);
    const shoot = async (name) => {
      await pablo.screenshot({ path: path.join(outDir, `${variant.name}-${width}-${name}.png`) });
      const issues = await findIssues(pablo);
      if (issues.length) problems.push({ variant: variant.name, width, url: name, issues });
    };
    await shoot("anecdote-question");
    const choose = pablo.locator("form[data-quiz-choose]");
    if (await choose.count()) {
      const need = Number(await choose.getAttribute("data-quiz-choose"));
      const boxes = choose.locator('input[name="pick"]');
      for (let index = 0; index < need; index += 1) await boxes.nth(index).check();
      await choose.locator("[data-quiz-choose-submit]").click();
    } else {
      await pablo.click("#quiz-card button.quiz-option");
    }
    await pablo.waitForSelector(".quiz-feedback");
    await shoot("anecdote-answer");
    await context.close();
  }
}

// Inicio (docs/spec/home.md): whole-page screenshots on a phone and on desktop, and
// «Otra foto» changing «Tu siguiente paso» without reloading.
async function homeFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "home", issues: [issue] });
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    if (!(await page.locator(".memory-card, .home-welcome").count())) fail("no memory of the day");
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-home-full.png`), fullPage: true });
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "home-full", issues });
    const skip = page.locator('#home-next-step input[name="skip"]');
    if (await skip.count()) {
      const before = await skip.getAttribute("value");
      await page.click("#home-next-step form button");
      await page.waitForTimeout(600);
      const after = await page.locator('#home-next-step input[name="skip"]').getAttribute("value").catch(() => null);
      if (after === before) fail(`«Otra» did not change the next step (${before})`);
    }
  }
}

// Link segments (fix-segmented-tabs-height): every segment of Personas is as tall as the
// bar and the selected one is coloured to the bottom, also with a label forced to wrap.
async function segmentedTabsFlows(page, variant, problems) {
  for (const width of [360, 390, 1440]) {
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "persons-tabs", issues: [issue] });
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    await page.goto(`${base}/persons/`, { waitUntil: "networkidle" });
    const measure = () => page.evaluate(() => {
      const nav = document.querySelector(".persons-tabs");
      if (!nav) return null;
      const box = nav.getBoundingClientRect();
      const inner = box.height - 2; // the 1 px border
      return [...nav.querySelectorAll("a > span")].map((span) => {
        const r = span.getBoundingClientRect();
        return { text: span.textContent.trim(), height: r.height, top: r.top - box.top, inner };
      });
    });
    let spans = await measure();
    if (!spans) { fail("no persons tabs"); continue; }
    for (const span of spans) if (Math.abs(span.height - span.inner) > 1) fail(`«${span.text}» is ${span.height}px in a ${span.inner}px bar`);
    // A very long label: the other segments still match its height.
    await page.evaluate(() => { const label = document.querySelector(".persons-tabs a:last-child > span > span"); if (label) label.textContent = "🎂 Una etiqueta muy larga que tiene que partirse en varias líneas"; });
    spans = await measure();
    for (const span of spans) if (Math.abs(span.height - span.inner) > 1) fail(`long label: «${span.text.slice(0, 20)}» is ${span.height}px in a ${span.inner}px bar`);
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-persons-tabs-long.png`) });
  }
}

// Main sections without a visible title (remove-redundant-page-titles): the <h1> is
// there but hidden, and the first block starts right under the top bar.
async function pageTitlesFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    for (const url of ["/persons/", "/map/", "/tree/"]) {
      const fail = (issue) => problems.push({ variant: variant.name, width, url, issues: [issue] });
      await page.goto(base + url, { waitUntil: "networkidle" });
      const state = await page.evaluate(() => {
        const h1 = document.querySelector("main h1");
        const main = document.querySelector("main");
        const first = [...main.children].find((el) => el.tagName !== "H1" && !el.matches(".visually-hidden, script, template") && el.getBoundingClientRect().height > 0);
        const bar = document.querySelector(".top-app-bar");
        return {
          hidden: !!h1 && h1.classList.contains("visually-hidden"),
          visibleH1: !!h1 && h1.getBoundingClientRect().height > 2,
          gap: first && bar ? first.getBoundingClientRect().top - bar.getBoundingClientRect().bottom : null,
          scroll: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
        };
      });
      if (!state.hidden || state.visibleH1) fail("the page title is visible");
      if (state.gap !== null && (state.gap < 4 || state.gap > 48)) fail(`first block ${Math.round(state.gap)}px under the top bar`);
      if (state.scroll) fail("horizontal scroll");
    }
  }
}

// Images that appear smoothly (image-loading-skeletons): with images 400 ms late, the
// layout must not move (CLS < 0.02) and halfway through there are coloured boxes.
// Selection bar (fix-selection-bar-desktop): its actions are on top of the desktop top bar, with
// their text on desktop; the top bar is hidden while selecting and comes back with «✕».
async function selectionBarFlows(page, variant, problems) {
  const context = await page.context().browser().newContext({ colorScheme: variant.scheme, locale: variant.locale });
  const pablo = await context.newPage();
  await pablo.goto(`${base}/accounts/login/`);
  await pablo.fill("#id_username", "pablo");
  await pablo.fill("#id_password", password);
  await Promise.all([pablo.waitForNavigation(), pablo.click('button[type="submit"]')]);
  for (const [who, tab] of [["admin", page], ["user", pablo]]) {
    for (const width of [1440, 1000, 390]) {
      const fail = (issue) => problems.push({ variant: variant.name, width, url: `selection-bar-${who}`, issues: [issue] });
      await tab.setViewportSize({ width, height: width < 600 ? 844 : 900 });
      await tab.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
      await tab.waitForTimeout(500); // celebrations and what's new open on load: not what is checked here
      await tab.evaluate(() => document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close()));
      await tab.locator('[data-selection="start"]:visible').first().click();
      const items = tab.locator(".jitem a");
      if ((await items.count()) < 2) { fail("fewer than 2 photos"); continue; }
      await items.nth(0).click();
      await items.nth(1).click();
      await tab.screenshot({ path: path.join(outDir, `${variant.name}-${width}-selection-bar-${who}.png`) });
      const hits = await tab.evaluate(() => [...document.querySelectorAll("#selection-bar button")].map((button) => {
        const box = button.getBoundingClientRect();
        const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        return { name: button.dataset.selection, ok: Boolean(hit && button.contains(hit)), label: getComputedStyle(button.querySelector(".selection-label") || button).display, disabled: button.disabled };
      }));
      for (const hit of hits) if (!hit.ok) fail(`«${hit.name}» is covered`);
      for (const name of ["share", "download"]) if (hits.find((hit) => hit.name === name)?.disabled) fail(`«${name}» is disabled`);
      const labels = hits.filter((hit) => hit.name !== "cancel").map((hit) => hit.label);
      if (width >= 1200 && labels.some((display) => display === "none")) fail("actions without their text on desktop");
      if (width < 600 && labels.some((display) => display !== "none")) fail("actions with text on the phone");
      const admin = hits.some((hit) => hit.name === "tag");
      if (admin !== (who === "admin")) fail(`admin actions ${admin ? "shown" : "missing"}`);
      if (await tab.locator(".top-app-bar").evaluate((el) => getComputedStyle(el).visibility) !== "hidden") fail("top bar visible while selecting");
      if (admin) {
        await tab.click('[data-selection="tag"]');
        await tab.waitForSelector("#batch-sheet[open]", { timeout: 5000 }).catch(() => fail("«Etiquetar» does not open the batch sheet"));
        await tab.keyboard.press("Escape");
        await tab.waitForTimeout(300);
      }
      await tab.click('[data-selection="cancel"]');
      if (await tab.evaluate(() => document.body.classList.contains("selecting"))) fail("«✕» does not leave selection mode");
      if (await tab.locator(".top-app-bar").evaluate((el) => getComputedStyle(el).visibility) !== "visible") fail("top bar not back after «✕»");
    }
  }
  await context.close();
}

// «Crear evento» from the selection (event-from-selection.md), as a user who is not an
// administrator: 5 photos, the sheet with suggestions, the live count, a new event; then 2
// other photos added to an existing one (the photos already in it, dimmed).
async function eventFromSelectionFlows(page, variant, problems) {
  const context = await page.context().browser().newContext({ colorScheme: variant.scheme, locale: variant.locale });
  const tab = await context.newPage();
  tab.on("pageerror", (error) => problems.push({ variant: variant.name, url: "event-selection", issues: [`JS error: ${error.message}`] }));
  await tab.goto(`${base}/accounts/login/`);
  await tab.fill("#id_username", "pablo");
  await tab.fill("#id_password", password);
  await Promise.all([tab.waitForNavigation(), tab.click('button[type="submit"]')]);
  const count = () => tab.locator("[data-event-submit-label]").textContent();
  for (const width of [390, 1440]) {
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "event-selection", issues: [issue] });
    const check = async (name) => {
      await tab.screenshot({ path: path.join(outDir, `${variant.name}-${width}-event-selection-${name}.png`) });
      const issues = await findIssues(tab);
      if (issues.length) problems.push({ variant: variant.name, width, url: `event-selection-${name}`, issues });
    };
    const select = async (from, howMany) => {
      await tab.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
      await tab.waitForTimeout(500);
      await tab.evaluate(() => document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close()));
      await tab.locator('[data-selection="start"]:visible').first().click();
      const items = tab.locator(".jitem a");
      // The first photo from `from` on that has similar ones (the demo's same moment).
      const start = await tab.evaluate(async (first) => {
        const ids = [...document.querySelectorAll(".jitem[data-photo-id]")].map((item) => item.dataset.photoId);
        for (let i = first; i < Math.min(ids.length, first + 40); i++) {
          const html = await (await fetch(`/gallery/selection/event/?ids=${ids[i]}`)).text();
          if (html.includes("data-maybe")) return i;
        }
        return first;
      }, from);
      for (let i = start; i < start + howMany; i++) await items.nth(i).click();
      await tab.click('[data-selection="event"]');
      await tab.waitForSelector("#event-sheet[open] [data-selection-event-form]", { timeout: 8000 }).catch(() => fail("«Crear evento» does not open the sheet"));
      await tab.waitForTimeout(300);
    };
    await tab.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    await select(0, 5);
    const chosen = await tab.locator("#event-sheet input[data-chosen]:checked").count();
    if (chosen !== 5) fail(`${chosen} chosen photos ticked, not 5`);
    const maybe = tab.locator("#event-sheet input[data-maybe]");
    if (!(await maybe.count())) fail("no suggestions for the first 5 photos of the demo");
    await check("sheet");
    // The footer stays visible and, on the phone, the sheet fills the screen.
    const footer = await tab.locator("#event-sheet .selection-event-actions").boundingBox();
    if (!footer || footer.y + footer.height > (width < 600 ? 844 : 900) + 1) fail("footer not visible");
    if (width < 600) {
      const sheet = await tab.locator("#event-sheet").boundingBox();
      if (!sheet || sheet.height < 840 || sheet.width < 389) fail(`sheet not full screen (${sheet && sheet.width}x${sheet && sheet.height})`);
    }
    const before = await count();
    await tab.locator("#event-sheet li.is-chosen .moment-pick").first().click();
    if ((await count()) === before) fail("unticking a chosen photo does not change the count");
    const unticked = tab.locator("#event-sheet input[data-maybe]:not(:checked)");
    if (await unticked.count()) {
      const middle = await count();
      await unticked.first().check();
      if ((await count()) === middle) fail("ticking a suggestion does not change the count");
    }
    const reason = await tab.locator("#event-sheet [data-maybe] + .muted").first().textContent().catch(() => "");
    if ((await maybe.count()) && !reason.trim()) fail("a suggestion without its reason");
    const name = `Paseo de prueba ${width}`;
    const type = tab.locator("#selection-event-type");
    if (!(await type.inputValue())) await type.selectOption({ index: 1 });
    await tab.fill("#selection-event-description", name);
    await check("filled");
    await Promise.all([tab.waitForNavigation(), tab.locator("#event-sheet [data-event-submit]").click()]);
    await tab.waitForTimeout(400);
    if (await tab.evaluate(() => document.body.classList.contains("selecting"))) fail("selection mode still on after saving");
    const message = await tab.locator(".message").first().textContent().catch(() => "");
    if (!message.includes(name)) fail(`no message after creating the event: «${message.trim()}»`);
    await check("created");

    // Two other photos, added to an existing event: from «Sugeridos», else from the search
    // (part of the first event's name, in capitals: case is ignored).
    await select(6, 2);
    await tab.locator('#event-sheet label:has([data-event-mode][value="existing"])').click();
    let row = tab.locator("#event-sheet [data-event-suggested] [data-event-row]").first();
    if (!(await row.count())) {
      const words = (await tab.locator("#event-sheet [data-event-results] [data-event-row]").first().getAttribute("data-search")) || "";
      const query = words.split(" ").slice(-1)[0].toUpperCase();
      await tab.fill("#selection-event-search", query);
      row = tab.locator("#event-sheet [data-event-results] [data-event-row]:visible").first();
      if (!(await row.count())) { fail(`the search «${query}» finds nothing`); continue; }
    }
    const shown = await tab.locator("#event-sheet [data-event-results] [data-event-row]:visible").count();
    if (shown > 8) fail(`${shown} search results, more than 8`);
    const eventName = ((await row.locator(".existing-event-name").textContent()) || "").trim();
    await row.locator("label").click();
    await check("existing");
    const done = await tab.locator("#event-sheet [data-event-photo].is-done").count();
    const dimmedWithInput = await tab.locator("#event-sheet [data-event-photo].is-done input:not(:disabled)").count();
    if (dimmedWithInput) fail("a photo already in the event would be sent");
    if (!(await tab.locator("#event-sheet [data-event-submit]").isEnabled())) {
      if (!done) fail("«Añadir» disabled with photos ticked");
      await tab.keyboard.press("Escape");
      continue;
    }
    await Promise.all([tab.waitForNavigation(), tab.locator("#event-sheet [data-event-submit]").click()]);
    const added = await tab.locator(".message").first().textContent().catch(() => "");
    if (!added.includes(eventName)) fail(`no message after adding to «${eventName}»: «${added.trim()}»`);
  }
  await context.close();
}

async function placeholdersFlows(page, variant, problems) {
  const slow = async (route) => { await new Promise((done) => setTimeout(done, 400)); await route.continue(); };
  const pattern = /\/(photos\/\d+\/image|faces\/\d+\/image|scans\/\d+\/preview|videos\/\d+\/thumbnail)\//;
  await page.route(pattern, slow);
  const photoLink = await page.evaluate(async () => (await (await fetch("/gallery/")).text()).match(/href="(\/photos\/\d+\/)[?"]/)?.[1]);
  const personLink = await page.evaluate(async () => (await (await fetch("/persons/")).text()).match(/href="(\/persons\/\d+\/)"/)?.[1]);
  const urls = ["/", "/gallery/", photoLink, personLink].filter(Boolean);
  // Once per page: the layout shifts add up from the first paint.
  await page.addInitScript(() => {
    window.__cls = 0;
    new PerformanceObserver((list) => { for (const entry of list.getEntries()) if (!entry.hadRecentInput) window.__cls += entry.value; })
      .observe({ type: "layout-shift", buffered: true });
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    for (const url of urls) {
      const fail = (issue) => problems.push({ variant: variant.name, width, url: `${url} (slow images)`, issues: [issue] });
      await page.goto(base + url, { waitUntil: "domcontentloaded" });
      await page.waitForTimeout(200);
      const holes = await page.evaluate(() => [...document.querySelectorAll("img[data-ph]")].filter((img) => {
        const r = img.getBoundingClientRect();
        if (!r.width || r.top > innerHeight || r.bottom < 0) return false;
        const box = img.closest(".ph, [data-ph-box], [data-ph-stage]");
        return !box || getComputedStyle(box).backgroundColor === "rgba(0, 0, 0, 0)";
      }).length);
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-loading-${url.replace(/\W+/g, "_") || "home"}.png`) });
      if (holes) fail(`${holes} images without a coloured box while loading`);
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(300);
      const cls = await page.evaluate(() => window.__cls);
      if (cls >= 0.02) fail(`layout shift ${cls.toFixed(3)} (≥ 0.02)`);
    }
  }
  await page.unroute(pattern, slow);
}

// Rich notifications (docs/spec/rich-notifications.md): a push delivered to the real
// service worker (DevTools protocol) must show its kind's icon, the image and the buttons.
async function pushFlows(_page, variant, problems) {
  const fail = (issue) => problems.push({ variant: variant.name, width: 0, url: "push", issues: [issue] });
  // The headless shell has no notifications: the new headless mode («chromium» channel) does.
  const browser = await chromium.launch({ channel: "chromium" });
  try {
    await pushCheck(browser, fail);
  } finally {
    await browser.close();
  }
}

async function pushCheck(browser, fail) {
  const context = await browser.newContext();
  await context.grantPermissions(["notifications"], { origin: base });
  const page = await context.newPage();
  await page.goto(`${base}/accounts/login/`);
  await page.fill("#id_username", user);
  await page.fill("#id_password", password);
  await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const ready = await page.evaluate(async () => {
    if (!("serviceWorker" in navigator)) return false;
    await navigator.serviceWorker.register("/sw.js");
    const registration = await navigator.serviceWorker.ready;
    return Boolean(registration.active);
  });
  if (!ready) { fail("no service worker"); return; }
  const cdp = await page.context().newCDPSession(page);
  const registrations = [];
  cdp.on("ServiceWorker.workerRegistrationUpdated", (event) => registrations.push(...event.registrations));
  await cdp.send("ServiceWorker.enable");
  await page.waitForTimeout(500);
  const registration = registrations.find((r) => r.scopeURL.startsWith(base) && !r.isDeleted);
  if (!registration) { fail("no registration through the DevTools protocol"); return; }
  const payload = {
    kind: "birthdays", title: "🎂 Cumpleaños", body: "Hoy es el cumpleaños de prueba", url: "/persons/",
    tag: "phototag-birthdays", image: "/static/img/icons/icon-512.png",
    actions: [{ action: "photos", title: "Ver sus fotos", url: "/gallery/" }, { action: "video", title: "Ver su vídeo", url: "/videos/" }],
  };
  await cdp.send("ServiceWorker.deliverPushMessage", { origin: new URL(base).origin, registrationId: registration.registrationId, data: JSON.stringify(payload) });
  await page.waitForTimeout(800);
  const shown = await page.evaluate(async () => {
    const registration = await navigator.serviceWorker.ready;
    return (await registration.getNotifications()).map((n) => ({
      title: n.title, icon: n.icon, image: n.image, actions: (n.actions || []).map((a) => a.action),
      vibrate: n.vibrate ? [...n.vibrate] : [], urls: n.data && n.data.actions,
    }));
  });
  const birthday = shown.find((n) => n.title === "🎂 Cumpleaños");
  if (!birthday) { fail(`the push was not shown (${JSON.stringify(shown)})`); return; }
  if (!birthday.icon.includes("/notifications/cake")) fail(`wrong icon ${birthday.icon}`);
  if (!birthday.image.endsWith("icon-512.png")) fail("no image");
  if (birthday.actions.join() !== "photos,video") fail(`wrong buttons ${birthday.actions}`);
  if (!birthday.urls || birthday.urls.photos !== "/gallery/") fail("the buttons lost their URLs");
  if (birthday.vibrate.join() !== "100,50,100,50,200") fail(`vibration ${birthday.vibrate}`);
}

// What's new (docs/spec/whats-new.md): the window a collaborator gets after a release
// (Lucía has seen nothing in the demo) on a phone and on desktop, and the page. Marking
// it seen is intercepted, so every width and variant still gets the window.
async function whatsNewFlows(page, variant, problems) {
  const context = await page.context().browser().newContext({ colorScheme: variant.scheme, locale: variant.locale });
  const lucia = await context.newPage();
  lucia.on("pageerror", (error) => problems.push({ variant: variant.name, url: lucia.url(), issues: [`JS error: ${error.message}`] }));
  let marked = 0;
  await lucia.route("**/whats-new/seen/", (route) => { marked += 1; route.fulfill({ status: 204 }); });
  await lucia.goto(`${base}/accounts/login/`);
  await lucia.fill("#id_username", "lucia");
  await lucia.fill("#id_password", password);
  await Promise.all([lucia.waitForNavigation(), lucia.click('button[type="submit"]')]);
  for (const width of [390, 1440]) {
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "whats-new", issues: [issue] });
    await lucia.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    await lucia.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
    if (!(await lucia.locator("#whats-new[open]").count())) { fail("no window of what's new"); continue; }
    await lucia.waitForTimeout(300);
    await lucia.screenshot({ path: path.join(outDir, `${variant.name}-${width}-whats-new.png`) });
    const issues = await findIssues(lucia);
    if (issues.length) problems.push({ variant: variant.name, width, url: "whats-new", issues });
    const before = marked;
    await lucia.click("#whats-new .sheet-actions button");
    await lucia.waitForTimeout(300);
    if (await lucia.locator("#whats-new[open]").count()) fail("«Entendido» did not close it");
    if (marked === before) fail("closing it did not mark the entries seen");
  }
  await context.close();
  // The page, as the demo user: opening it marks everything seen, so not as Lucía.
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    await page.goto(`${base}/whats-new/`, { waitUntil: "networkidle" });
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-whats-new-page.png`), fullPage: true });
  }
}

// Image cache (fix-image-cache): going back to the gallery must not download its images
// again (HTTP cache or the service worker's), and signing out forgets them. Last flow:
// it signs out.
async function imageCacheFlows(page, variant, problems) {
  await page.setViewportSize({ width: 390, height: 800 });
  const fail = (issue) => problems.push({ variant: variant.name, width: 390, url: "image-cache", issues: [issue] });
  const isImage = (pathname) => /^\/(photos\/\d+\/(image|color|restored)|faces\/\d+\/image|videos\/\d+\/thumbnail)\//.test(pathname);
  const downloaded = () => page.evaluate((source) => {
    const test = new Function("pathname", `return (${source})(pathname)`);
    return performance.getEntriesByType("resource")
      .filter((entry) => test(new URL(entry.name).pathname))
      .map((entry) => ({ url: entry.name, transfer: entry.transferSize, body: entry.encodedBodySize, worker: entry.workerStart > 0 }));
  }, isImage.toString());
  await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
  await page.waitForFunction(() => navigator.serviceWorker && navigator.serviceWorker.controller, null, { timeout: 5000 }).catch(() => {});
  await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });  // now under the service worker
  await page.goto(`${base}/persons/`, { waitUntil: "networkidle" });
  await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
  const entries = await downloaded();
  if (!entries.length) { fail("no images in the gallery"); return; }
  // A full download moves the whole body; a cache hit moves nothing, a 304 only headers.
  const again = entries.filter((entry) => entry.body > 0 && entry.transfer >= entry.body);
  if (again.length) fail(`${again.length} of ${entries.length} images downloaded again: ${again.slice(0, 3).map((e) => e.url).join(" ")}`);
  const unversioned = entries.filter((entry) => !new URL(entry.url).searchParams.has("v"));
  if (unversioned.length) fail(`images without a version: ${unversioned.slice(0, 3).map((e) => e.url).join(" ")}`);
  const kept = await page.evaluate(async () => (await caches.has("phototag-images")) && (await (await caches.open("phototag-images")).keys()).length);
  if (!kept) fail("the service worker kept no images");
  await page.click(".avatar-button");
  await Promise.all([page.waitForNavigation(), page.click("form[data-logout] button")]);
  const left = await page.evaluate(async () => (await caches.has("phototag-images")) ? (await (await caches.open("phototag-images")).keys()).length : 0);
  if (left) fail(`${left} images still in the service worker after signing out`);
}

// «Limpiar caras» (faces-cleanup) on the demo's crowd photo (seed_demo.py --crowd): the
// chip opens the mode, keep 3 (photo boxes on desktop, the grid on phones), apply, check
// the faces left and the «… caras quitadas · Deshacer» toast, and undo.
async function facesCleanupFlows(page, variant, problems) {
  const crowd = await page.evaluate(async () => {
    for (let id = 1; id <= 800; id++) {
      const response = await fetch(`/photos/${id}/?edit=1`);
      if (response.ok && (await response.text()).includes("data-clean-faces-chip")) return `/photos/${id}/?edit=1`;
    }
    return null;
  });
  if (!crowd) { problems.push({ variant: variant.name, url: "faces-cleanup", issues: ["no crowd photo (seed_demo.py --crowd)"] }); return; }
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `faces-cleanup-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-faces-cleanup-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `faces-cleanup-${name}`, issues });
    };
    await page.goto(base + crowd, { waitUntil: "networkidle" });
    const before = await page.locator(".photo-frame .face-box").count();
    await page.locator("[data-clean-faces-chip]").first().click();
    await page.waitForSelector("[data-clean-faces]");
    await page.waitForLoadState("networkidle");
    if (!page.url().includes("panel=clean-faces")) fail("enter", "the address has no ?panel=clean-faces");
    const locked = await page.locator(".clean-face.locked").count();
    await check("mode");
    // Keep 3: on desktop on the photo, on phones in the grid (the photo's boxes do not react).
    const ids = await page.locator("[data-clean-keep]").evaluateAll((inputs) => inputs.slice(0, 3).map((input) => input.value));
    for (const id of ids) {
      if (width >= 1200) await page.click(`.clean-face[data-face="${id}"]`);
      else await page.click(`.clean-crop[data-face="${id}"]`);
    }
    const keepLabel = await page.locator(`.clean-face[data-face="${ids[0]}"]`).getAttribute("aria-pressed");
    if (keepLabel !== "true") fail("toggle", "the photo's box did not follow the grid");
    const submit = page.locator("[data-clean-submit]");
    const box = await submit.boundingBox();
    if (!box || box.height < 44) fail("button", `«Quitar N caras» is ${box ? Math.round(box.height) : 0}px high`);
    const expected = before - locked - 3;
    if (!(await submit.textContent()).includes(String(expected))) fail("button", `the button does not say ${expected}: ${await submit.textContent()}`);
    await check("kept-3");
    await submit.click();
    await page.waitForSelector(".clean-toast", { timeout: 5000 }).catch(() => fail("apply", "no toast"));
    await page.waitForLoadState("networkidle");
    const left = await page.locator(".photo-frame .face-box").count();
    if (left !== locked + 3) fail("apply", `${left} faces left, expected ${locked + 3}`);
    if (page.url().includes("panel=clean-faces")) fail("apply", "the address still has the mode");
    await check("applied");
    await page.click(".clean-toast button[type=submit]");
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(300);
    const back = await page.locator(".photo-frame .face-box").count();
    if (back !== before) fail("undo", `${back} faces after undo, expected ${before}`);
  }
}

// «← Galería» from a photo (fix-gallery-return-position): scroll down, open a photo, move
// twice with the arrow, go back with the link, with the browser's Back and from a photo
// opened in a new tab: the last photo viewed is on screen, outlined, and the gallery is not
// at the top.
async function galleryReturnFlows(page, variant, problems) {
  for (const width of [1440, 390]) {
    const height = width < 600 ? 844 : 900;
    await page.setViewportSize({ width, height });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `gallery-return-${name}`, issues: [issue] });
    const photoId = () => (new URL(page.url()).pathname.match(/^\/photos\/(\d+)\//) || [])[1];
    const landed = async (name, id) => {
      await page.waitForTimeout(400);
      const state = await page.evaluate((pk) => {
        const item = document.querySelector(`.jitem[data-photo-id="${pk}"]`);
        const rect = item && item.getBoundingClientRect();
        return { y: window.scrollY, found: !!item, visible: !!rect && rect.bottom > 0 && rect.top < window.innerHeight, marked: !!item && item.classList.contains("jitem-focus") };
      }, id);
      if (!state.found) fail(name, `photo ${id} is not in the gallery page`);
      else if (!state.visible) fail(name, `photo ${id} is not on screen`);
      if (state.found && !state.marked) fail(name, `photo ${id} is not outlined`);
      if (state.y < 200) fail(name, `the gallery is at the top (scrollY ${state.y})`);
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-gallery-return-${name}.png`) });
    };
    const openAndWalk = async () => {
      await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
      for (let screen = 0; screen < 4; screen++) { await page.mouse.wheel(0, height); await page.waitForTimeout(350); }
      await page.waitForLoadState("networkidle");
      const middle = await page.evaluate(() => {
        const items = [...document.querySelectorAll(".jitem a")];
        const mid = window.innerHeight / 2;
        items.sort((a, b) => Math.abs(a.getBoundingClientRect().top - mid) - Math.abs(b.getBoundingClientRect().top - mid));
        return items[0] ? items[0].closest(".jitem").dataset.photoId : null;
      });
      if (!middle) return null;
      await Promise.all([page.waitForURL(/\/photos\/\d+\//), page.click(`.jitem[data-photo-id="${middle}"] a`)]);
      await page.waitForLoadState("networkidle");
      for (let step = 0; step < 2; step++) {
        const before = photoId();
        await page.keyboard.press("ArrowRight");
        await page.waitForFunction((pk) => !location.pathname.startsWith(`/photos/${pk}/`), before, { timeout: 5000 }).catch(() => {});
        await page.waitForLoadState("networkidle");
      }
      return photoId();
    };
    const backLink = '[data-gallery-back]:visible, [data-immersive-back]:visible';

    // 1. The «← Galería» link.
    let last = await openAndWalk();
    if (!last) { fail("data", "no photo in the gallery"); continue; }
    await Promise.all([page.waitForURL(/\/gallery\//), page.locator(backLink).first().click()]);
    await landed("link", last);

    // 2. The browser's Back.
    last = await openAndWalk();
    for (let step = 0; step < 4 && !new URL(page.url()).pathname.startsWith("/gallery/"); step++) {
      await page.goBack({ waitUntil: "load" });
    }
    await landed("back-button", last);

    // 3. A photo opened in a new tab.
    const tab = await page.context().newPage();
    await tab.setViewportSize({ width, height });
    await tab.goto(`${base}/photos/${last}/`, { waitUntil: "networkidle" });
    const href = await tab.locator(backLink).first().getAttribute("href");
    if (!href || !href.includes(`focus=${last}`)) fail("new-tab", `the gallery link has no focus: ${href}`);
    await Promise.all([tab.waitForURL(/\/gallery\//), tab.locator(backLink).first().click()]);
    const swap = page;
    page = tab;
    await landed("new-tab", last);
    page = swap;
    await tab.close();
  }
}

// Gallery image weight (fix-gallery-image-weight): with a real DPR, gallery tiles load the
// 400 or 800 thumbnail, never the 1600; colour/restored tiles are immutable; scrolling back
// up downloads nothing again. Prints the bytes moved.
async function galleryWeightFlows(page, variant, problems) {
  const tile = /^\/photos\/\d+\/(image|color|restored)\/(\d+|full)\/$/;
  for (const [width, height, dpr] of [[1440, 900, 1.5], [390, 844, 3]]) {
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "gallery-weight", issues: [issue] });
    const context = await page.context().browser().newContext({ viewport: { width, height }, deviceScaleFactor: dpr, colorScheme: variant.scheme, locale: variant.locale });
    await context.addCookies(await page.context().cookies());
    const tab = await context.newPage();
    const responses = [];
    tab.on("response", (response) => {
      const url = new URL(response.url());
      if (tile.test(url.pathname)) responses.push({ url: response.url(), path: url.pathname, status: response.status(), cache: response.headers()["cache-control"] || "" });
    });
    await tab.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
    for (let screen = 0; screen < 5; screen++) {
      await tab.mouse.wheel(0, height);
      await tab.waitForTimeout(500);
    }
    await tab.waitForLoadState("networkidle");
    const entries = await tab.evaluate(() => performance.getEntriesByType("resource").map((e) => ({ url: e.name, transfer: e.transferSize })));
    const tiles = entries.filter((e) => tile.test(new URL(e.url).pathname));
    const bySize = {};
    for (const e of tiles) { const size = new URL(e.url).pathname.split("/")[4]; bySize[size] = (bySize[size] || 0) + 1; }
    const bytes = tiles.reduce((sum, e) => sum + e.transfer, 0);
    console.log(`gallery-weight ${width}@${dpr}x: ${tiles.length} tiles ${JSON.stringify(bySize)} ${(bytes / 1024).toFixed(0)} kB`);
    if (!tiles.length) fail("no gallery tiles loaded");
    // At 3× a landscape tile alone on its row is ~1170 device px wide: Chromium (sizes=auto)
    // rightly takes the 1600 for it. Allow those few on phones, none on desktop.
    const big = (bySize["1600"] || 0) + (bySize.full || 0);
    if (bySize.full || (dpr < 2 ? big : big > tiles.length * 0.05)) fail(`gallery tiles loaded the 1600 or the original: ${JSON.stringify(bySize)}`);
    const short = responses.filter((r) => /\/(color|restored)\//.test(r.path) && r.status === 200 && !r.cache.includes("immutable"));
    if (short.length) fail(`colour/restored tiles without immutable: ${short.slice(0, 2).map((r) => r.url).join(" ")}`);
    const revalidated = responses.filter((r) => r.status === 304);
    if (revalidated.length) fail(`${revalidated.length} tiles revalidated (304)`);
    const seen = responses.length;
    await tab.evaluate(() => window.scrollTo(0, 0));
    await tab.waitForTimeout(800);
    const again = responses.slice(seen).filter((r) => responses.slice(0, seen).some((old) => old.url === r.url) && r.status !== 200);
    if (again.length) fail(`${again.length} tiles requested again when scrolling up`);
    await tab.screenshot({ path: path.join(outDir, `${variant.name}-${width}-gallery-weight.png`) });
    await context.close();
  }
}

// Voice stories (docs/spec/voice-stories.md): the stories of a complete photo from the
// indicator of the immersive view, the player, the recording sheet (with Chromium's fake
// microphone: record, stop, listen and save, first variant only) and the writing mode.
async function storiesFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    for (let id = 1; id <= 120; id++) {
      const response = await fetch(`/photos/${id}/`);
      if (!response.ok) continue;
      const html = await response.text();
      if (html.includes('id="photo-immersive"') && html.includes("immersive-stories")) return `/photos/${id}/`;
    }
    return null;
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "stories", issues: ["no complete photo with stories in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `stories-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-stories-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `stories-${name}`, issues });
    };
    const big = async (selector, name, min = 56) => {
      const box = await page.locator(selector).first().boundingBox();
      if (!box) fail(name, `missing ${selector}`);
      else if (box.height < min) fail(name, `${selector} ${Math.round(box.width)}x${Math.round(box.height)}`);
    };
    await page.goto(base + photo, { waitUntil: "networkidle" });
    await page.click(".immersive-stories");
    await page.waitForTimeout(600);
    if (!(await page.locator("#photo-immersive.info-open").count())) fail("indicator", "the indicator did not open the information");
    await page.locator("#stories").scrollIntoViewIfNeeded();
    await check("view");
    if (await page.locator("[data-story-player]").count()) await big("[data-story-play]", "play");
    await page.click("#stories .story-tell");
    await page.waitForTimeout(300);
    await big("[data-story-record]", "record", 90);
    await check("sheet");
    // Record with the fake microphone, stop, listen.
    await page.click("[data-story-record]");
    await page.waitForTimeout(2500);
    if (!(await page.locator('#story-sheet [data-story-state="recording"]').isVisible())) fail("record", "not recording");
    await check("recording");
    await page.click("[data-story-stop]");
    await page.waitForTimeout(800);
    if (!(await page.locator('#story-sheet [data-story-state="recorded"]').isVisible())) fail("record", "no recording to listen to");
    if (await page.locator("[data-story-save]").isDisabled()) fail("record", "«Guardar» disabled after recording");
    await check("recorded");
    if (width === 1440 && variant.name === variants[0].name) {
      const before = await page.locator("#stories .story-card").count();
      await page.click("[data-story-save]");
      await page.waitForTimeout(1500);
      if (await page.locator("#story-sheet[open]").count()) fail("save", "the sheet stayed open");
      if ((await page.locator("#stories .story-card").count()) !== before + 1) fail("save", "the new story is not listed");
      await check("saved");
    } else {
      // Closing with a recording asks first.
      await page.click("#story-sheet [data-story-close]");
      await page.waitForTimeout(300);
      if (!(await page.locator("#confirm-dialog[open]").count())) fail("discard", "no confirmation before discarding");
      await page.click('#confirm-dialog [value="ok"]');
      await page.waitForTimeout(300);
    }
    // Writing mode, in the editor.
    await page.goto(`${base}${photo}?edit=1`, { waitUntil: "networkidle" });
    await page.locator("#stories-panel").scrollIntoViewIfNeeded();
    await check("panel");
    await page.click("#stories .story-tell");
    await page.click('.story-modes label:has([value="write"])');
    await page.fill("[data-story-text]", "Una historia escrita.");
    if (await page.locator("[data-story-save]").isDisabled()) fail("write", "«Guardar» disabled with a written story");
    await check("write");
  }
}

// Life dates (docs/spec/life-dates.md): the «Fechas» section of a person with a birthday
// today (form by precision), the birthday card of Inicio, «Fechas incoherentes» and a
// person proposal to vote from Inicio.
async function lifeDatesFlows(page, variant, problems) {
  const person = await page.evaluate(async () => {
    const html = await (await fetch("/")).text();
    return html.match(/class="home-birthday-face" href="(\/persons\/\d+\/)"/)?.[1] || null;
  });
  if (!person) {
    problems.push({ variant: variant.name, url: "life-dates", issues: ["no birthday today in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `life-dates-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-life-dates-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `life-dates-${name}`, issues });
    };
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.locator("#birthdays").scrollIntoViewIfNeeded();
    await check("home");
    await page.goto(base + person, { waitUntil: "networkidle" });
    if (!(await page.locator(".person-life").count())) fail("person", "no dates under the name");
    await page.locator("#life-dates").evaluate((el) => { el.open = true; });
    await page.selectOption("[data-life-precision]", "day");
    if (await page.locator('[data-life-field="day"]').isHidden()) fail("form", "no day field for precision day");
    await page.locator("#life-dates").scrollIntoViewIfNeeded();
    await check("person");
    await page.goto(`${base}/admin/life-dates/`, { waitUntil: "networkidle" });
    if (!(await page.locator(".incoherent-list .list-item:not(.empty)").count())) fail("admin", "no inconsistent photo listed");
    await check("admin");
  }
}

// Then and now (docs/spec/then-and-now.md): the comparator in its three modes, the camera
// with the old photo over it (Chromium's fake camera: shoot and review, never saved) and
// the manual alignment with its points.
async function thenNowFlows(page, variant, problems) {
  // Inicio no longer has its own «Antes y ahora» section: the gallery filter finds one.
  const view = await page.evaluate(async () => {
    const html = await (await fetch("/gallery/?then_now=1")).text();
    const photo = html.match(/href="\/photos\/(\d+)\/[?"]/)?.[1];
    return photo ? `/photos/${photo}/now/` : null;
  });
  if (!view) {
    problems.push({ variant: variant.name, url: "then-now", issues: ["no then-and-now photo in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `then-now-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-then-now-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `then-now-${name}`, issues });
    };
    await page.goto(base + view, { waitUntil: "networkidle" });
    await check("slider");
    const range = page.locator("[data-comparator-range]");
    await range.focus();
    await page.keyboard.press("ArrowRight");
    const position = await page.locator("[data-comparator]").evaluate((el) => el.style.getPropertyValue("--pos"));
    if (position === "50%") fail("keys", "← → do not move the slider");
    await page.click('.comparator-modes label:has([value="fade"])');
    await check("fade");
    await page.click('.comparator-modes label:has([value="side"])');
    await check("side");
    // Manual alignment.
    const align = page.locator('a[href*="/align/"]').first();
    if (await align.count()) {
      await align.click();
      await page.waitForLoadState("networkidle");
      const point = page.locator('[data-align-side="then"] .now-align-point').first();
      const box = await point.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await page.mouse.move(box.x + 40, box.y + 30, { steps: 4 });
      if (!(await page.locator("[data-align-loupe]").isVisible())) fail("align", "no loupe while dragging");
      await check("align");
      await page.mouse.up();
    }
    // Camera with the ghost.
    const photoId = view.match(/photos\/(\d+)/)[1];
    await page.goto(`${base}/photos/${photoId}/now/new/`, { waitUntil: "networkidle" });
    await page.waitForTimeout(1500);
    if (!(await page.locator("[data-camera-stage]").isVisible())) fail("camera", "the camera did not start");
    await check("camera");
    await page.click('.now-ghost-mode label:has([value="edges"])');
    await page.waitForTimeout(300);
    await check("edges");
    await page.click("[data-camera-shutter]");
    await page.waitForTimeout(1200);
    if (!(await page.locator("[data-camera-review]").isVisible())) fail("camera", "no review after shooting");
    await check("review");
  }
}

// Restored versions (docs/spec/restore.md): the suggestion and «Restaurar», the sheet with its
// preview in the comparator (needs a worker taking the restore jobs: see the README of the
// demo), «Ajustar», the three versions with their fade, the gallery filter and the admin.
// Google's AI (docs/spec/ai-editing-gemini.md): the third mode of «Restaurar», the style of
// «Colorear» with its price, a colour version made with it and Administration → «IA de
// pago». The demo describes the engine as the worker would (seed_paid_ai); run it without a
// worker started after seeding, or the worker (without a key) hides it again.
async function paidAiFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    const first = async (query) => (await (await fetch(`/gallery/?${query}`)).text()).match(/href="(\/photos\/\d+\/)[?"]/)?.[1];
    // A black and white photo that can still be colorized («Colorear» in the actions bar).
    let mono = null;
    for (let id = 1; id <= 80 && !mono; id += 1) {
      const url = `/photos/${id}/`;
      const response = await fetch(`${url}?edit=1`);
      if (!response.ok) continue;
      const photo = await response.text();
      if (photo.includes('class="button text icon-only" data-open-sheet="colorize-sheet"')) { mono = url; break; }
    }
    return { mono: mono || (await first("color=grayscale")), made: await first("color=colorized_gemini") };
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `paid-ai-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-paid-ai-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `paid-ai-${name}`, issues });
    };
    const tap = async (selector, name) => {
      const box = await page.locator(selector).first().boundingBox();
      if (!box) fail(name, `missing ${selector}`);
      else if (box.height < 44) fail(name, `touch target ${Math.round(box.width)}x${Math.round(box.height)}`);
    };
    await page.goto(`${base}/admin/ai/`, { waitUntil: "networkidle" });
    if (!(await page.locator(".ai-admin").count())) fail("admin", "no «IA de pago» page");
    await check("admin");
    if (!found.mono) fail("data", "no black and white photo in the demo data");
    else {
      await page.goto(`${base}${found.mono}?edit=1`, { waitUntil: "networkidle" });
      const restore = page.locator('.status-actions [data-open-sheet="restore-sheet"], .restored-panel [data-open-sheet="restore-sheet"]').first();
      if (await restore.count()) {
        await restore.click();
        await page.click('#restore-sheet label:has([data-restore-mode][value="gemini"])');
        await page.waitForTimeout(300);
        await tap('#restore-sheet [data-restore-panel="gemini"] .ai-edit-actions button', "restore-buttons");
        await check("restore-sheet");
        const also = page.locator('#restore-sheet [data-ai-also]');
        if (await also.count()) {
          await page.click('#restore-sheet label:has([data-ai-also])');
          await page.waitForTimeout(200);
          if (!(await page.locator('#restore-sheet [data-ai-colour]').isVisible())) fail("restore-sheet", "no colour hint with «Restaurar y colorear»");
          await check("restore-colorize");
        }
        await page.keyboard.press("Escape");
      } else fail("restore-sheet", "no «Restaurar»");
      // «Restaurar en lote» from the gallery selection, with «Restaurar y colorear a la vez».
      await page.goto(`${base}/gallery/?color=grayscale`, { waitUntil: "networkidle" });
      await page.click('[data-selection="start"]');
      const picks = page.locator(".jitem a");
      for (let index = 0; index < Math.min(3, await picks.count()); index += 1) await picks.nth(index).click();
      await page.click('[data-selection="restore"]');
      await page.waitForSelector("#batch-sheet[open] .restore-batch-form", { timeout: 5000 }).catch(() => {});
      const gemini = page.locator('#batch-sheet label:has([data-restore-mode][value="gemini"])');
      if (await gemini.count()) {
        await gemini.click();
        await page.waitForTimeout(300);
        const also = '#batch-sheet label:has([data-ai-batch-also])';
        if (await page.locator(also).count()) {
          await tap(also, "batch-also");
          await page.click(also);
          await page.waitForTimeout(200);
          if (!(await page.locator('#batch-sheet p[data-ai-batch-total="both"]').first().isVisible())) fail("batch-also", "the total does not change with «Restaurar y colorear»");
          await check("restore-batch-colorize");
        } else fail("batch-also", "no «Restaurar y colorear a la vez» in the batch");
      } else fail("batch-also", "no Google's AI in «Restaurar en lote»");
      await page.keyboard.press("Escape");
      await page.goto(`${base}${found.mono}?edit=1`, { waitUntil: "networkidle" });
      const colour = page.locator('.status-actions [data-open-sheet="colorize-sheet"]').first();
      if (!(await colour.count())) fail("colorize-sheet", "no photo to colorize");
      else {
        await colour.click();
        await page.click('#colorize-sheet label:has([name="engine"][value="gemini"])');
        await page.waitForTimeout(300);
        if (!(await page.locator('#colorize-sheet [data-style-panel="paid"]').isVisible())) fail("colorize-sheet", "the paid panel does not show");
        await tap('#colorize-sheet [data-style-panel="paid"] .ai-edit-actions button', "colorize-buttons");
        await check("colorize-sheet");
        await page.keyboard.press("Escape");
      }
    }
    if (!found.made) fail("data", "no colour version made with Google's AI");
    else {
      await page.goto(`${base}${found.made}?edit=1&v=color&engine=gemini`, { waitUntil: "networkidle" });
      if (!(await page.locator(".ai-edit-notice").count())) fail("color-panel", "no «Hecha con IA de Google» notice");
      await check("color-panel");
    }
  }
}

// Websites for the family (docs/spec/family-sites.md): Administration (list, review tabs,
// form) and, with UI_SITE (the generated folder served on its own, e.g. `python -m
// http.server` in DATA_DIR/export/webs), the static site: home, person, viewer with versions
// and faces, tree.
async function familySiteFlows(page, variant, problems) {
  const site = process.env.UI_SITE || "";
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `family-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-family-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `family-${name}`, issues });
    };
    await page.goto(`${base}/admin/family-sites/`, { waitUntil: "networkidle" });
    await check("list");
    const card = page.locator(".family-sites a.card").first();
    if (!(await card.count())) fail("data", "no website in the demo data");
    else {
      const url = await card.getAttribute("href");
      for (const tab of ["resumen", "circulo", "fuera", "fotos", "nombres", "excluidas"]) {
        await page.goto(`${base}${url}?tab=${tab}`, { waitUntil: "networkidle" });
        await check(`review-${tab}`);
      }
      await page.goto(`${base}${url}edit/`, { waitUntil: "networkidle" });
      await check("form");
    }
    if (!site) continue;
    await page.goto(`${site}/index.html`, { waitUntil: "networkidle" });
    await check("site-home");
    await page.goto(`${site}/personas/index.html`, { waitUntil: "networkidle" });
    await check("site-people");
    const person = page.locator(".people a.person").first();
    if (await person.count()) {
      await person.click();
      await page.waitForLoadState("networkidle");
      await check("site-person");
      const photo = page.locator(".grid a").first();
      if (await photo.count()) {
        await photo.click();
        await page.waitForLoadState("networkidle");
        await check("site-photo");
        const faces = page.locator("[data-faces]");
        if (await faces.count()) {
          await faces.click();
          if (!(await page.locator(".boxes").isVisible())) fail("site-photo", "«Mostrar caras» shows nothing");
          await check("site-faces");
        }
      }
    }
    await page.goto(`${site}/arbol.html`, { waitUntil: "networkidle" });
    if (!(await page.locator(".tree svg .node").count())) fail("site-tree", "no one in the tree");
    await check("site-tree");
  }
}

// Downloads and versions made outside (docs/spec/external-versions.md): «Descargar» in the
// bar, the ⋮ sheet, «Editar con IA», «Subir versiones hechas fuera» and the preview
// (needs a worker taking the light queue: it fits the uploaded image).
async function externalFlows(page, variant, problems) {
  const target = await page.evaluate(async () => {
    for (let id = 1; id <= 80; id += 1) {
      const response = await fetch(`/photos/${id}/`);
      if (response.ok && (await response.text()).includes("data-download-current")) return `/photos/${id}/`;
    }
    return null;
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `external-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-external-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `external-${name}`, issues });
    };
    if (!target) { fail("data", "no photo with «Descargar»"); continue; }
    await page.goto(`${base}${target}`, { waitUntil: "networkidle" });
    await check("bar");
    await page.locator("[data-open-sheet='photo-more-sheet']").first().click();
    await page.waitForTimeout(300);
    await check("more");
    await page.keyboard.press("Escape");
    await page.goto(`${base}${target}?edit=1`, { waitUntil: "networkidle" });
    await page.locator("[data-open-sheet='photo-more-sheet']").first().click();
    await page.locator("#photo-more-sheet button[data-open-sheet='ai-chat-sheet']").click();
    await page.locator("#ai-chat-sheet [data-ai-chat]").waitFor({ timeout: 10000 }).catch(() => fail("ai-chat", "no panel"));
    await check("ai-chat");
    await page.keyboard.press("Escape");
    await page.locator("[data-open-sheet='photo-more-sheet']").first().click();
    await page.locator("#photo-more-sheet button[data-open-sheet='external-sheet']").click();
    await page.locator("#external-sheet [data-external-form]").waitFor({ timeout: 10000 }).catch(() => fail("upload", "no form"));
    await check("upload");
    const image = await page.evaluate(async (url) => {
      const blob = await (await fetch(url)).blob();
      const buffer = new Uint8Array(await blob.arrayBuffer());
      return Array.from(buffer);
    }, `${target}image/1600/`);
    await page.locator("#external-sheet input[name='restored']").setInputFiles({ name: "restaurada.jpg", mimeType: "image/jpeg", buffer: Buffer.from(image) });
    await page.locator("#external-sheet [data-external-form] button[type='submit']").click();
    try {
      await page.locator("#external-sheet [data-comparator]").first().waitFor({ timeout: 30000 });
      await page.waitForTimeout(500);
      await check("preview");
      await page.locator("#external-sheet button", { hasText: /Descartar|Discard/ }).click();
    } catch (error) {
      fail("preview", "no preview within 90 s (is a worker taking the light queue?)");
    }
  }
}

// Levels with stars and celebrations (gamification.md, celebrations.md). Run as a
// collaborator (UI_USER=maria) after giving her points and pending celebrations, e.g. with
// `manage.py shell` (see scripts/agents/README.md): the window with every screen in turn,
// with and without «Reducir movimiento», and the ring with stars in the menu, profile and
// ranking.
async function celebrationFlows(page, variant, problems) {
  // Nothing is marked seen while checking: every pass shows the same celebrations.
  await page.route("**/celebrations/*/seen/", (route) => route.fulfill({ status: 204 }));
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `celebration-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-celebration-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `celebration-${name}`, issues });
    };
    for (const motion of ["no-preference", "reduce"]) {
      await page.emulateMedia({ reducedMotion: motion });
      await page.goto(`${base}/`, { waitUntil: "networkidle" });
      const dialog = page.locator("dialog[data-celebration][open]");
      if (!(await dialog.count())) { fail("window", "no celebration window (seed some first)"); break; }
      let step = 0;
      while (await dialog.count()) {
        await page.waitForTimeout(motion === "reduce" ? 200 : 1300);
        await check(`${motion}-${step}`);
        if (motion === "reduce") break; // seen once is enough without motion
        await dialog.locator("section:not([hidden]) [data-celebration-next]").click();
        step += 1;
        if (step > 6) break;
      }
      if (motion === "reduce") await page.keyboard.press("Escape");
    }
    await page.emulateMedia({ reducedMotion: "no-preference" });
    for (const [name, url] of [["profile", "/accounts/profile/"], ["ranking", "/ranking/"]]) {
      await page.goto(`${base}${url}`, { waitUntil: "networkidle" });
      for (const open of ["dialog[data-celebration][open]", "dialog[data-whats-new][open]"]) {
        if (await page.locator(open).count()) {
          await page.keyboard.press("Escape");
          await page.waitForTimeout(300);
        }
      }
      if (!(await page.locator(".level-ring.stars-1, .level-ring.stars-2").count())) fail(name, "no ring with stars");
      await check(name);
    }
  }
}

// Mi perfil → Fotos: the best version or always the originals (docs/spec/display.md).
async function galleryPrefsFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    await page.goto(`${base}/accounts/profile/`, { waitUntil: "networkidle" });
    await page.click("#setting-photos summary");
    await page.locator("#setting-photos").scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-gallery-prefs.png`) });
    const issues = await findIssues(page);
    for (const name of ["prefer_original"]) {
      const box = await page.locator(`#setting-photos label:has([name="${name}"])`).boundingBox();
      if (!box || box.height < 44) issues.push(`touch target ${name} ${box ? Math.round(box.height) : "missing"}`);
    }
    if (issues.length) problems.push({ variant: variant.name, width, url: "gallery-prefs", issues });
  }
}

// «Archivo y copias», its own page (docs/spec/drive-storage.md): the whole card on the
// phone (parts one under the other, full-width buttons) and the computer (three columns).
async function archiveCardFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    await page.goto(`${base}/admin/archive/`, { waitUntil: "networkidle" });
    const card = page.locator("#backup-card");
    await card.scrollIntoViewIfNeeded();
    await card.screenshot({ path: path.join(outDir, `${variant.name}-${width}-archive-card.png`) });
    const issues = await findIssues(page);
    const buttons = card.locator(".backup-actions button");
    for (let index = 0; index < await buttons.count(); index += 1) {
      const box = await buttons.nth(index).boundingBox();
      if (!box || box.height < 44) issues.push(`archive button ${index} ${box ? Math.round(box.height) : "missing"}`);
    }
    const columns = await card.locator(".archive-sections").evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(" ").length);
    if (width >= 900 && columns !== 3) issues.push(`archive sections in ${columns} columns`);
    if (issues.length) problems.push({ variant: variant.name, width, url: "archive-card", issues });
  }
}

// Administration home by areas (docs/spec/admin-home-redesign.md): rows of 64 px or more,
// alert chips with a 44 px touch zone, three columns of blocks at 1440 px. Then deleting
// people (docs/spec/delete-persons.md): «Limpiar personas» and the confirmation sheet.
// Eye colour (docs/spec/eye-color.md): the «Ojos» sheet of a coloured version, the
// section of a person, the Administration module and the review of a batch.
async function eyeFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    for (let id = 1; id <= 30; id++) {
      const html = await (await fetch(`/photos/${id}/?v=color`)).text();
      if (html.includes("data-eye-open")) return { photo: `/photos/${id}/` };
    }
    return {};
  });
  const review = await page.evaluate(async () => (await (await fetch("/admin/eye-color/")).text()).match(/href="(\/admin\/eye-color\/batches\/\d+\/)"/)?.[1]);
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-eyes-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `eyes-${name}`, issues });
    };
    if (found.photo) {
      await page.goto(`${base}${found.photo}?v=color&eyes=1`, { waitUntil: "networkidle" });
      await page.waitForTimeout(400);
      await check("sheet");
      const row = page.locator("#eye-sheet [data-eye-row]").first();
      if (await row.count()) {
        const choice = row.locator('input[value="color"]');
        if (await choice.count()) { await choice.check({ force: true }); await page.waitForTimeout(200); await check("sheet-color"); }
      }
      await page.goto(`${base}${found.photo}?v=color&edit=1`, { waitUntil: "networkidle" });
      await check("photo");
    } else problems.push({ variant: variant.name, width, url: "eyes", issues: ["no coloured version with «Ojos»"] });
    for (const [name, url] of [["person", "/persons/1/"], ["person-manual", "/persons/2/"], ["admin", "/admin/eye-color/"], ["review", review]]) {
      if (!url) continue;
      await page.goto(base + url, { waitUntil: "networkidle" });
      if (name.startsWith("person")) await page.locator("#eye-color").scrollIntoViewIfNeeded().catch(() => {});
      await check(name);
    }
  }
}

async function adminHomeFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    await page.goto(`${base}/admin/`, { waitUntil: "networkidle" });
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-admin-home.png`), fullPage: true });
    const issues = await findIssues(page);
    const rows = page.locator(".admin-row");
    for (let index = 0; index < await rows.count(); index += 1) {
      const box = await rows.nth(index).boundingBox();
      if (!box || box.height < 64) issues.push(`admin row ${index} ${box ? Math.round(box.height) : "missing"}`);
    }
    const chips = page.locator("a.admin-alert");
    for (let index = 0; index < await chips.count(); index += 1) {
      const box = await chips.nth(index).boundingBox();
      if (!box || box.height < 36) issues.push(`alert chip ${index} ${box ? Math.round(box.height) : "missing"}`);
    }
    const columns = await page.locator(".admin-blocks").evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(" ").length);
    if (width >= 1440 && columns !== 3) issues.push(`admin blocks in ${columns} columns`);
    if (width < 600 && columns !== 1) issues.push(`admin blocks in ${columns} columns on the phone`);

    await page.goto(`${base}/admin/people/cleanup/`, { waitUntil: "networkidle" });
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-people-cleanup.png`), fullPage: true });
    issues.push(...await findIssues(page));
    const person = page.locator(".cleanup-item a[href*='/persons/']").first();
    if (await person.count()) {
      await page.goto(`${base}${await person.getAttribute("href")}`, { waitUntil: "networkidle" });
      const menu = page.locator('[data-open-sheet="sheet-delete"], [hx-target="#sheet-delete-body"]').first();
      if (await menu.count()) {
        await page.evaluate(() => document.querySelector("#sheet-delete")?.showModal());
        await page.locator("#sheet-delete-body").evaluate(async (el) => {
          const url = document.querySelector('[hx-target="#sheet-delete-body"]').getAttribute("hx-get");
          el.innerHTML = await (await fetch(url)).text();
        });
        await page.waitForTimeout(200);
        await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-person-delete-sheet.png`) });
        issues.push(...await findIssues(page));
      } else issues.push("no «Eliminar persona» in the person menu");
    }
    if (issues.length) problems.push({ variant: variant.name, width, url: "admin-home", issues });
  }
}

// Scanning with the phone (docs/spec/mobile-scan.md): the card in «Subir» (phone and
// computer), the capture screen with Chromium's fake camera (tips, frame, the five shots by
// hand, review, «Usar» queues and uploads the batch), the phone's own camera sheet, the
// summary and the batch in «Mis subidas».
async function mobileScanFlows(page, variant, problems) {
  for (const width of [390, 1440]) {
    const phone = width < 600;
    const context = await page.context().browser().newContext({
      colorScheme: variant.scheme, locale: variant.locale, hasTouch: phone, isMobile: phone,
      viewport: { width, height: phone ? 844 : 900 }, extraHTTPHeaders: { "Accept-Language": variant.locale },
    });
    await context.addCookies(await page.context().cookies());
    const tab = await context.newPage();
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `mobile-scan-${name}`, issues: [issue] });
    const check = async (name) => {
      await tab.screenshot({ path: path.join(outDir, `${variant.name}-${width}-mobile-scan-${name}.png`) });
      const issues = await findIssues(tab);
      if (issues.length) problems.push({ variant: variant.name, width, url: `mobile-scan-${name}`, issues });
    };
    const tap = async (selector, name) => {
      const box = await tab.locator(selector).first().boundingBox();
      if (!box) fail(name, `missing ${selector}`);
      else if (box.height < 44 || box.width < 44) fail(name, `touch target ${selector} ${Math.round(box.width)}x${Math.round(box.height)}`);
    };
    await tab.goto(`${base}/upload/`, { waitUntil: "networkidle" });
    await tab.waitForTimeout(300);
    const offered = await tab.locator("[data-ms-card-phone]").isVisible();
    if (phone && !offered) fail("card", "the phone does not offer the capture");
    if (!phone && !(await tab.locator("[data-ms-card-desktop]").isVisible())) fail("card", "the computer does not say «Ábrelo desde el móvil»");
    await check("card");
    await tab.goto(`${base}/upload/mobile/`, { waitUntil: "networkidle" });
    await tab.waitForTimeout(400);
    if (!(await tab.locator("[data-ms-tips]").isVisible())) fail("tips", "the tips do not open the first time");
    await check("tips");
    await tab.click("[data-ms-tips] form[method=dialog].actions button");
    await check("start");
    await tap("[data-ms-exit]", "start");
    await tap("[data-ms-begin]", "start");
    await tap("[data-ms-system-open]", "start");
    await tab.click("[data-ms-begin]");
    await tab.waitForTimeout(1500);
    if (!(await tab.locator("[data-ms-stage]").isVisible())) fail("camera", "the camera did not start");
    await check("camera");
    await tap("[data-ms-shutter]", "camera");
    await tap("[data-ms-skip]", "camera");
    for (let shot = 0; shot < 5; shot += 1) {
      await tab.click("[data-ms-shutter]");
      await tab.waitForTimeout(700);
      if (shot === 1) await check("corner");
    }
    if (!(await tab.locator("[data-ms-review]").isVisible())) fail("review", "no review after five shots");
    await check("review");
    // «Usar» fires on its own after 2 s: click it only if it is still there.
    if (await tab.locator("[data-ms-use]").isVisible()) await tab.click("[data-ms-use]").catch(() => {});
    await tab.waitForTimeout(2500);
    const counter = await tab.locator("[data-ms-counter]").textContent();
    if (!/1/.test(counter || "")) fail("queued", `counter says «${counter}»`);
    await check("queued");
    await tab.click("[data-ms-system-open]");
    await tab.waitForTimeout(300);
    await check("system");
    await tab.click("[data-ms-system] .sheet-header button");
    await tab.click(".ms-controls [data-ms-finish]");
    await tab.waitForTimeout(300);
    await check("summary");
    await tab.goto(`${base}/upload/`, { waitUntil: "networkidle" });
    await check("my-uploads");
    await context.close();
  }
}

// Photo view (docs/spec/screens.md): one page scroll on desktop, the actions bar for the
// role (UI_USER), the arrows over the photo with a mouse, and drawing a face: the
// confirmation stays in sight next to the box (desktop) or above the nav (phone), the box
// keeps its corners, and Esc cancels and returns the focus to «Dibujar cara».
async function photoViewFlows(page, variant, problems) {
  const photo = await page.evaluate(async () => {
    const html = await (await fetch("/gallery/")).text();
    return [...html.matchAll(/href="(\/photos\/\d+\/)[?"]/g)].map((m) => m[1]).find((url, i, all) => i === Math.min(2, all.length - 1));
  });
  if (!photo) {
    problems.push({ variant: variant.name, url: "photo-view", issues: ["no photo in the demo data"] });
    return;
  }
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (issue) => problems.push({ variant: variant.name, width, url: "photo-view", issues: [issue] });
    const shot = (name) => page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-photo-view-${name}.png`) });
    await page.goto(`${base}${photo}?edit=1`, { waitUntil: "networkidle" });
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: "photo-view", issues });
    for (const box of await page.locator(".status-actions .button").evaluateAll((els) => els.map((el) => el.getBoundingClientRect()).filter((r) => r.width))) {
      if (box.height < 44 || box.width < 44) fail(`touch target ${Math.round(box.width)}x${Math.round(box.height)}`);
    }
    if (await page.locator(".photo-toolbar").count()) fail("the old photo toolbar is still there");
    const panels = await page.locator(".photo-panels").evaluate((el) => getComputedStyle(el).overflowY);
    if (panels !== "visible") fail(`the side panel scrolls on its own (${panels})`);
    await shot("bar");
    if (width >= 840) {
      // Headless Chromium has no mouse (hover: none): apply the desktop-with-mouse rules.
      await page.evaluate(() => {
        for (const sheet of document.styleSheets) {
          for (const rule of sheet.cssRules) if (rule.media && /hover: hover/.test(rule.media.mediaText)) rule.media.mediaText = "all";
        }
      });
      await page.hover("#photo-frame");
      await page.waitForTimeout(250);
      const next = page.locator(".photo-nav").first();
      if (!(await next.count())) fail("no arrows over the photo");
      else if (!(await next.isVisible()) || Number(await next.evaluate((el) => getComputedStyle(el).opacity)) < 1) fail("the arrows do not show on hover");
      await shot("arrows");
    }
    const draw = page.locator('[data-action="draw-face"]');
    if (!(await draw.count())) { fail("no «Dibujar cara» in the bar"); continue; }
    await draw.click();
    if ((await draw.getAttribute("aria-pressed")) !== "true") fail("«Dibujar cara» is not pressed");
    if (await page.locator(".photo-nav:visible").count()) fail("the arrows show while drawing");
    const frame = await page.locator("#photo-frame").boundingBox();
    await page.mouse.move(frame.x + frame.width * 0.3, frame.y + frame.height * 0.3);
    await page.mouse.down();
    await page.mouse.move(frame.x + frame.width * 0.5, frame.y + frame.height * 0.55, { steps: 6 });
    await page.mouse.up();
    await page.waitForTimeout(250);
    const dialog = page.locator("#add-face-dialog");
    if (!(await dialog.isVisible())) { fail("the confirmation did not open"); continue; }
    const d = await dialog.boundingBox();
    const r = await page.locator(".draw-rect").boundingBox();
    if (d.y < 0 || d.y + d.height > (width < 600 ? 844 : 900) || d.x < 0 || d.x + d.width > width) fail("the confirmation is off screen");
    const overlaps = d.x < r.x + r.width && r.x < d.x + d.width && d.y < r.y + r.height && r.y < d.y + d.height;
    if (width >= 840 && overlaps) fail("the confirmation covers the box");
    if (!(await page.evaluate(() => document.activeElement?.matches("[data-draw-confirm]")))) fail("the focus is not on the confirm button");
    await shot("draw");
    // Drag the bottom-right corner: the box grows and the confirmation stays open.
    const handle = await page.locator('.draw-handle[data-corner="se"]').boundingBox();
    await page.mouse.move(handle.x + handle.width / 2, handle.y + handle.height / 2);
    await page.mouse.down();
    await page.mouse.move(handle.x + 30, handle.y + 20, { steps: 4 });
    await page.mouse.up();
    await page.waitForTimeout(150);
    const grown = await page.locator(".draw-rect").boundingBox();
    if (!(grown.width > r.width + 10)) fail("dragging a corner does not resize the box");
    if (!(await dialog.isVisible())) fail("the confirmation closed while adjusting the box");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(150);
    if (await dialog.isVisible()) fail("Esc does not cancel");
    if (await page.locator(".draw-rect").isVisible()) fail("the box stays after cancelling");
    if (!(await page.evaluate(() => document.activeElement?.matches('[data-action="draw-face"]')))) fail("the focus does not return to «Dibujar cara»");
  }
}

// The best version everywhere and the switch of the large photos (docs/spec/display.md):
// on the data of «seed_demo.py --versions», where every photo has the three versions. With
// DJANGO_DEBUG=1 the images say which one they are (X-Display-Kind).
async function versionsFlows(page, variant, problems) {
  const context = page.context();
  await context.grantPermissions(["microphone"], { origin: base });
  let width = 390;
  const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `versions-${name}`, issues: [issue] });
  const check = async (name) => {
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-versions-${name}.png`) });
    // Under an open sheet, the photo page's toolbar scrolls sideways on its own.
    const issues = (await findIssues(page)).filter((issue) => !/toolbar-|rotate-actions|\.tool\b|svg\.icon|: use\.|span\. "(Compartir|Descargar)"/.test(issue));
    if (issues.length) problems.push({ variant: variant.name, width, url: `versions-${name}`, issues });
  };
  const size = async (value) => {
    width = value;
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
  };
  const open = async (url) => { await page.goto(`${base}${url}`, { waitUntil: "networkidle" }); };
  const kindOf = (url) => page.evaluate(async (address) => (await fetch(address)).headers.get("X-Display-Kind"), url);
  const pillKind = (scope) => page.locator(`${scope} [data-version-next]`).first().getAttribute("data-kind");
  const tapPill = async (scope, name) => {
    const pill = page.locator(`${scope} [data-version-next]`).first();
    const box = await pill.boundingBox();
    if (!box || box.height < 44 || box.width < 44) fail(name, `pill ${box ? `${Math.round(box.width)}x${Math.round(box.height)}` : "missing"}`);
    await pill.click();
    await page.waitForTimeout(700);
  };
  // Three taps go through every version and come back; the image is the one the pill says.
  const cycle = async (scope, name) => {
    const seen = [];
    for (let step = 0; step < 3; step += 1) {
      await tapPill(scope, name);
      const kind = await pillKind(scope);
      seen.push(kind);
      const src = await page.locator(`${scope} [data-version-img]`).first().evaluate((img) => img.currentSrc);
      if (!src.includes(`/${kind}/`)) fail(name, `the pill says ${kind} and the image is ${src}`);
    }
    if (new Set(seen).size !== 3) fail(name, `three taps: ${seen.join(" → ")}`);
  };

  const found = await page.evaluate(async () => {
    const links = {};
    for (let id = 1; id <= 90 && !(links.compare && links.date && links.view); id += 1) {
      const edit = await fetch(`/photos/${id}/?edit=1`);
      if (!edit.ok) continue;
      const html = await edit.text();
      if (!html.includes('data-kinds="color restored original"')) continue;
      if (!links.compare && html.includes("data-compare-open") && /hx-get="[^"]*\/compare\//.test(html)) links.compare = `/photos/${id}/?edit=1`;
      if (!links.date) {
        const sheet = await (await fetch(`/photos/${id}/date-estimate/`)).text();
        if (sheet.includes("data-date-item")) links.date = `/photos/${id}/`;
      }
      links.view = links.view || `/photos/${id}/`;
      links.person = links.person || html.match(/href="(\/persons\/\d+\/)"/)?.[1];
      links.event = links.event || html.match(/href="(\/events\/\d+\/\?d=[^"]+)"/)?.[1]?.replace(/&amp;/g, "&");
    }
    return links;
  });
  if (!found.view) { fail("data", "no photo with the three versions: seed_demo.py --versions"); return; }

  // 1. The best version, wherever a photo is.
  for (const url of ["/gallery/", "/", found.person, found.event].filter(Boolean)) {
    await open(url);
    const images = await page.evaluate(() => [...document.querySelectorAll('main img[src*="/photos/"][src*="/image/"]')].slice(0, 4).map((img) => img.currentSrc || img.src));
    if (!images.length) fail("best", `no photos in ${url}`);
    for (const src of images) if (await kindOf(src) !== "color") fail("best", `${url}: ${src} is ${await kindOf(src)}`);
  }

  for (const value of [390, 1440]) {
    await size(value);
    // 2. Inicio: the two large photos.
    await open("/");
    await check("home");
    for (const scope of [".home-memory", ".home-step"]) if (await page.locator(`${scope} [data-version-next]`).count()) await cycle(scope, "home");
    // 3. The comparison: one switch per side, and the viewer over it.
    if (found.compare) {
      await open(found.compare);
      await page.evaluate(() => document.querySelector('[data-compare-open][hx-get*="/compare/"]').click());
      await page.locator("#compare-body [data-version-switch]").first().waitFor({ timeout: 10000 });
      await page.waitForTimeout(500);
      await check("compare");
      if (await page.locator("#compare-body .compare-side:first-child [data-version-next]").count()) {
        const other = "#compare-body .compare-side:last-child";
        const before = await pillKind(other);
        await tapPill("#compare-body .compare-side:first-child", "compare");
        if (await pillKind(other) !== before) fail("compare", "a side changes the other one");
        await cycle(other, "compare");
        await page.locator("#compare-body [data-compare-zoom]").first().click();
        await page.waitForTimeout(400);
        const mine = await pillKind("#compare-body .compare-side:first-child");
        if (await pillKind("#photo-viewer") !== mine) fail("viewer", "it opens with another version");
        await page.locator('#photo-viewer [data-viewer="zoom-in"]').click();
        const zoom = () => page.evaluate(() => document.querySelector("#photo-viewer [data-viewer-content]").style.transform);
        const place = await zoom();
        await tapPill("#photo-viewer", "viewer");
        if (await zoom() !== place) fail("viewer", "the zoom moves with the version");
        await check("viewer");
        await page.locator('#photo-viewer [data-viewer="close"]').click();
        if (await pillKind("#compare-body .compare-side:first-child") === mine) fail("viewer", "the side does not follow the viewer");
      }
    }
    // 4. «¿De cuándo es esta foto?», its content as the sheet gets it.
    if (found.date) {
      await open(`${found.date}?edit=1`);
      const opener = page.locator('[data-compare-open][hx-get*="date-estimate"]').first();
      if (await opener.count()) {
        await opener.evaluate((button) => button.click());
        await page.locator(".date-side [data-version-next]").first().waitFor({ timeout: 10000 });
        await page.waitForTimeout(500);
        await check("date");
        await cycle(".date-side:last-child .date-item:not([hidden])", "date");
      }
    }
    // 5. The photo page: its viewer changes the page too; the immersive view, its control.
    await open(`${found.view}?edit=1`);
    const shown = () => page.evaluate(() => ["color", "restored"].find((kind) => document.getElementById("photo-frame").classList.contains(`show-${kind}`)) || "original");
    const box = await page.locator("#photo-frame").boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height - 12);
    await page.waitForTimeout(400);
    if (await page.locator("#photo-viewer[open]").count()) {
      await tapPill("#photo-viewer", "page-viewer");
      const wanted = await pillKind("#photo-viewer");
      await page.locator('#photo-viewer [data-viewer="close"]').click();
      await page.waitForTimeout(600);
      if (await shown() !== wanted) fail("page-viewer", `the viewer said ${wanted} and the page shows ${await shown()}`);
    } else fail("page-viewer", "the viewer does not open");
    await page.evaluate(() => sessionStorage.clear());
    await open(found.view);
    if (await page.locator("#photo-immersive").count()) {
      await page.locator('.immersive-bar [data-color-version="original"]').click();
      await page.waitForTimeout(700);
      await check("immersive");
      // The gallery follows the choice of the session.
      const id = found.view.match(/\d+/)[0];
      await open("/gallery/");
      const tile = page.locator(`img[src*="/photos/${id}/image/"]`).first();
      if (await tile.count() && !(await tile.getAttribute("src")).includes("/original/")) fail("session", "the gallery does not follow the choice");
    }
    await page.evaluate(() => sessionStorage.clear());
  }

  // 6. A visit without connection: every version is on the phone; changing it keeps the zoom.
  await size(390);
  await open("/visits/new/");
  if (!(await page.locator(".visit-ready").count())) {
    await page.locator('.visit-choice:has([name="person"])').first().click();
    await page.locator(".visit-ready").waitFor({ timeout: 15000 });
  }
  await page.waitForTimeout(400);
  if (await page.locator(".visit-photo").count() < 2) {
    await page.click('[data-open-sheet="visit-picker"]');
    await page.locator('[hx-get*="who=all"]').click();
    await page.waitForTimeout(600);
    for (const index of [0, 1]) await page.locator(".visit-pick").nth(index).click();
    await page.click('.visit-picker-bar [type="submit"]');
    await page.waitForFunction(() => document.querySelectorAll(".visit-photo").length > 1);
    await page.waitForTimeout(400);
  }
  await check("prepare");
  await page.click(".visit-ready button");
  await page.waitForURL(/\/visits\/\d+\/$/);
  await page.waitForTimeout(800);
  if (await page.locator("[data-visit-mic]").isVisible()) await page.click("[data-visit-mic]");
  try {
    await page.waitForFunction(() => document.querySelectorAll('[data-visit-check][data-state="ok"]').length === 3, null, { timeout: 45000 });
  } catch (error) {
    fail("visit", `checks: ${await page.locator(".visit-checks").innerText()}`);
    return;
  }
  await context.setOffline(true);
  await page.reload();
  await page.locator("[data-visit-start]").click();
  await page.locator("[data-visit-mode]").waitFor();
  await page.waitForTimeout(900);
  await check("visit");
  const overlaps = await page.evaluate(() => {
    const rect = (selector) => document.querySelector(selector).getBoundingClientRect();
    const pill = rect(".visit-version");
    return [".visit-faces", ".visit-hint", ".visit-pill"].filter((selector) => {
      const other = rect(selector);
      return pill.left < other.right && pill.right > other.left && pill.top < other.bottom && pill.bottom > other.top;
    }).concat(pill.height < 48 ? [`height ${pill.height}`] : []);
  });
  if (overlaps.length) fail("visit", `the pill is over ${overlaps.join(", ")}`);
  const state = () => page.evaluate(() => { const image = document.querySelector("[data-visit-image]"); return { place: image.style.transform, src: image.getAttribute("src"), loaded: image.complete && image.naturalWidth > 0 }; });
  const everyVersion = async (name) => {
    const seen = new Set();
    for (let step = 0; step < 3; step += 1) {
      const before = await state();
      await page.click(".visit-version");
      await page.waitForTimeout(500);
      const after = await state();
      if (after.place !== before.place) fail(name, "the zoom or the place changes with the version");
      if (after.src === before.src || !after.loaded) fail(name, `the version does not load without connection: ${after.src}`);
      seen.add(after.src);
    }
    if (seen.size !== 3) fail(name, `${seen.size} versions of 3`);
  };
  const face = page.locator("[data-visit-faces] button[data-face]").first();
  if (await face.count()) {
    await face.click();
    await page.waitForTimeout(600);
  }
  await everyVersion("visit-zoom");
  await check("visit-zoom");
  await page.click(".visit-whole");
  await page.waitForTimeout(600);
  const counter = () => page.locator("[data-visit-counter]").innerText();
  const first = await counter();
  await page.mouse.move(280, 400);
  await page.mouse.down();
  await page.mouse.move(80, 404, { steps: 8 });
  await page.mouse.up();
  await page.waitForTimeout(500);
  if (await counter() === first) fail("visit", "the photo does not change");
  await everyVersion("visit-next");
  await context.setOffline(false);
}

// A visit from beginning to end (docs/spec/visits.md): prepared, kept on the phone, done
// without connection, uploaded and reviewed. The worker's part is run here, with the
// demo's database (UI_MANAGE, by default «python manage.py») and a canned answer of the AI.
async function visitsFlows(page, variant, problems) {
  const context = page.context();
  await context.grantPermissions(["microphone"], { origin: base });
  const phone = { width: 390, height: 844 };
  const fail = (name, issue, width = 390) => problems.push({ variant: variant.name, width, url: `visits-${name}`, issues: [issue] });
  const check = async (name, width = 390) => {
    await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-visits-${name}.png`) });
    const issues = await findIssues(page);
    if (issues.length) problems.push({ variant: variant.name, width, url: `visits-${name}`, issues });
  };
  const both = async (name) => {
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
      await page.waitForTimeout(250);
      await check(name, width);
    }
  };
  const big = async (selector, name, min = 44) => {
    const box = await page.locator(selector).first().boundingBox();
    if (!box) fail(name, `missing ${selector}`);
    else if (box.height < min || box.width < min) fail(name, `${selector} ${Math.round(box.width)}x${Math.round(box.height)}`);
  };

  // 1. Prepare it, with three photos.
  await page.setViewportSize(phone);
  await page.goto(`${base}/visits/new/`, { waitUntil: "networkidle" });
  await page.locator('.visit-choice:has([name="person"])').first().click();
  await page.locator(".visit-ready").waitFor({ timeout: 15000 });
  await page.waitForTimeout(400);
  while (await page.locator(".visit-photo").count() > 3) {
    const before = await page.locator(".visit-photo").count();
    await page.locator('.visit-photo [value="remove"]').last().click();
    await page.waitForFunction((count) => document.querySelectorAll(".visit-photo").length < count, before);
  }
  if (await page.locator(".visit-photo").count() < 3) {
    await page.click('[data-open-sheet="visit-picker"]');
    await page.locator('[hx-get*="who=all"]').click();
    await page.waitForTimeout(600);
    await check("picker");
    const missing = 3 - await page.locator(".visit-photo").count();
    for (let index = 0; index < missing; index += 1) await page.locator(".visit-pick").nth(index).click();
    await page.click('.visit-picker-bar [type="submit"]');
    await page.waitForFunction(() => document.querySelectorAll(".visit-photo").length === 3);
  }
  await page.waitForTimeout(400);
  if (await page.locator("dialog[open]").count()) fail("picker", "the sheet stayed open after adding the photos");
  await big('.visit-photo [value="up"]', "prepare");
  await both("prepare");
  await page.click(".visit-ready button");
  await page.waitForURL(/\/visits\/\d+\/$/);
  const url = page.url();
  const id = url.match(/visits\/(\d+)/)[1];

  // «Antes de salir»: the three checks.
  // The test browser may have the microphone granted already: then the button goes away by itself.
  await page.waitForTimeout(800);
  if (await page.locator("[data-visit-mic]").isVisible()) await page.click("[data-visit-mic]");
  try {
    await page.waitForFunction(() => document.querySelectorAll('[data-visit-check][data-state="ok"]').length === 3, null, { timeout: 30000 });
  } catch (error) {
    fail("before", `checks: ${await page.locator(".visit-checks").innerText()}`);
    return;
  }
  await both("before");

  // 2. Without connection: the page itself opens, and the whole visit works.
  await context.setOffline(true);
  await page.reload();
  await page.locator("[data-visit-start]").click();
  await page.locator("[data-visit-mode]").waitFor();
  await page.waitForTimeout(1200);
  const painted = () => page.evaluate(() => { const image = document.querySelector("[data-visit-image]"); return image.complete && image.naturalWidth > 0; });
  if (!await painted()) fail("offline", "the photo is not shown without connection");
  await check("mode");
  const scale = () => page.evaluate(() => new DOMMatrix(getComputedStyle(document.querySelector("[data-visit-image]")).transform).a);
  const counter = () => page.locator("[data-visit-counter]").innerText();
  await big("[data-visit-faces] button", "mode", 56);
  await big("[data-visit-menu-open]", "mode");
  const face = page.locator("[data-visit-faces] button[data-face]").first();
  if (await face.count()) {
    await face.click();
    await page.waitForTimeout(600);
    if (await scale() <= 1.05) fail("zoom", "tapping a face does not zoom");
    await check("face");
    await page.click(".visit-whole");
    await page.waitForTimeout(600);
    if (await scale() !== 1) fail("zoom", "the whole photo does not come back");
  } else fail("zoom", "no faces in the first photo of the demo");
  const swipe = async () => {
    await page.mouse.move(280, 400);
    await page.mouse.down();
    await page.mouse.move(180, 402, { steps: 4 });
    await page.mouse.move(80, 404, { steps: 4 });
    await page.mouse.up();
    await page.waitForTimeout(500);
  };
  const first = await counter();
  await swipe();
  if (await counter() === first) fail("swipe", "the photo does not change");
  await swipe();
  if (!/^3/.test(await counter())) fail("swipe", `after two swipes: ${await counter()}`);
  if (!await painted()) fail("offline", "the third photo is not shown without connection");
  await page.mouse.move(195, 300);
  await page.mouse.down();
  await page.waitForTimeout(750);
  if (!await page.locator("[data-visit-toast]").isVisible()) fail("mark", "a long press marks nothing");
  await page.mouse.up();
  await page.click("[data-visit-hint]");
  await page.waitForTimeout(200);
  if (await page.locator("[data-visit-questions] li").count() < 2) fail("questions", "less than two questions");
  await check("questions");
  await page.click("[data-visit-panel-close]");
  // Past the first ten seconds, there is more than one piece.
  await page.waitForTimeout(9000);
  await page.click("[data-visit-menu-open]");
  await page.waitForTimeout(400);
  await check("menu");
  await page.click("[data-visit-end]");
  await page.click('[data-visit-confirm] [value="ok"]');
  await page.locator("[data-visit-upload]").waitFor();
  await page.waitForTimeout(600);
  await check("waiting");

  // 3. Back home: it uploads by itself, and the worker leaves it for the review.
  await context.setOffline(false);
  try {
    await page.locator("[data-visit-done]").waitFor({ timeout: 30000 });
  } catch (error) {
    fail("upload", `not uploaded: ${await page.locator("[data-visit-upload-text]").innerText()}`);
    return;
  }
  await check("uploaded");
  const left = await page.evaluate(async (visit) => ({
    caches: (await caches.keys()).filter((key) => key === `visit-${visit}`),
    databases: (await indexedDB.databases()).filter((item) => item.name === `visit-${visit}-audio`),
  }), id);
  if (left.caches.length || left.databases.length) fail("upload", "something was left on the phone");
  const { execFileSync } = await import("node:child_process");
  const manage = (process.env.UI_MANAGE || "python manage.py").split(" ");
  try {
    execFileSync(manage[0], [...manage.slice(1), "shell", "-c", `exec(open("scripts/agents/demo_visit.py").read())`], { env: { ...process.env, DEMO_VISIT: id }, stdio: "pipe" });
  } catch (error) {
    fail("worker", String(error.stderr || error).slice(-400));
    return;
  }
  await page.goto(`${base}/visits/${id}/`, { waitUntil: "networkidle" });
  if (!page.url().endsWith("/review/")) { fail("review", `the visit is not ready: ${page.url()}`); return; }
  if (await page.locator(".visit-block").count() !== 3) fail("review", `${await page.locator(".visit-block").count()} blocks`);
  await both("review");

  // 4. Accept one suggestion, send, and there it is.
  await big(".visit-yes", "review");
  await page.locator(".visit-yes").first().click();
  await page.locator('.visit-suggestion.is-accepted').first().waitFor();
  await check("accepted");
  // The fake microphone is silent for a while: the first photo with a voice, not the first one.
  const spoken = page.locator(".visit-block").filter({ has: page.locator(".visit-keep") }).first();
  const photo = await spoken.locator(".visit-block-photo a").getAttribute("href");
  await spoken.locator(".visit-keep label").first().click();
  await page.waitForTimeout(500);
  await page.click('form[action$="/send/"] button');
  await page.waitForLoadState("networkidle");
  await both("done");
  const told = await page.evaluate(async (href) => (await (await fetch(`${href}stories/`)).text()), photo);
  if (!/Contada por|Told by/.test(told)) fail("done", "the photo does not say who told it");
  await page.goto(`${base}/visits/`, { waitUntil: "networkidle" });
  await both("list");
}

async function restoreFlows(page, variant, problems) {
  const found = await page.evaluate(async () => {
    const first = async (query) => (await (await fetch(`/gallery/?${query}`)).text()).match(/href="(\/photos\/\d+\/)[?"]/)?.[1];
    return { toRestore: await first("color=to_restore") };
  });
  const three = await page.evaluate(async () => {
    const html = await (await fetch("/gallery/?color=restored")).text();
    for (const [, url] of html.matchAll(/href="(\/photos\/\d+\/)[?"]/g)) {
      const photo = await (await fetch(`${url}?edit=1`)).text();
      if (photo.includes("--count: 3")) return url;
    }
    return null;
  });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const fail = (name, issue) => problems.push({ variant: variant.name, width, url: `restore-${name}`, issues: [issue] });
    const check = async (name) => {
      await page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-restore-${name}.png`) });
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: `restore-${name}`, issues });
    };
    const tap = async (selector, name) => {
      const box = await page.locator(selector).first().boundingBox();
      if (!box) fail(name, `missing ${selector}`);
      else if (box.height < 44) fail(name, `touch target ${Math.round(box.width)}x${Math.round(box.height)}`);
    };
    if (!found.toRestore) fail("data", "no photo «Para restaurar» in the demo data");
    else {
      await page.goto(`${base}${found.toRestore}?edit=1`, { waitUntil: "networkidle" });
      await tap('.status-actions [data-open-sheet="restore-sheet"]', "button");
      await check("box");
      await page.click('.status-actions [data-open-sheet="restore-sheet"]');
      try {
        await page.locator("#restore-sheet [data-comparator]").waitFor({ timeout: 20000 });
      } catch (error) {
        fail("preview", "no preview within 20 s (is a worker taking the restore jobs?)");
      }
      await page.waitForTimeout(400);
      await check("sheet");
      await page.click('#restore-sheet label:has([data-restore-preset][value="custom"])');
      await page.waitForTimeout(200);
      await tap('#restore-sheet [data-restore-options] .checkbox', "option");
      await page.locator('#restore-sheet [data-restore-panel="classic"] .actions').scrollIntoViewIfNeeded();
      await check("adjust");
      // «Con IA · de noche» (docs/spec/restore-ai.md): only with the models measured (README).
      if (await page.locator("#restore-sheet [data-restore-mode][value='ai']").count()) {
        await page.click('#restore-sheet label:has([data-restore-mode][value="ai"])');
        await page.waitForTimeout(200);
        if (!(await page.locator("#restore-sheet .restore-ai-honesty").isVisible())) fail("ai", "no honesty note");
        await tap('#restore-sheet [data-restore-panel="ai"] .actions button', "ai-buttons");
        await check("ai-mode");
        await page.click('#restore-sheet label:has([name="ai_preset"][value="custom"])');
        await page.waitForTimeout(200);
        // «Mejorar caras» not measured yet: no slider, but the sheet says why.
        if (await page.locator('#restore-sheet [name="ai_fidelity"]').count()) await tap('#restore-sheet [name="ai_fidelity"]', "fidelity");
        else if (!(await page.locator("#restore-sheet .restore-ai-unavailable").isVisible())) fail("ai", "a step is missing without saying why");
        await page.locator('#restore-sheet [data-restore-panel="ai"] .actions').scrollIntoViewIfNeeded();
        await check("ai-adjust");
      } else fail("data", "no AI mode: put the models in REMOTE_MODELS_DIR before seeding");
      await page.keyboard.press("Escape");
    }
    // A photo marked for tonight and a version «Restaurada con IA».
    const queued = await page.evaluate(async () => (await (await fetch("/gallery/?color=restore_queue")).text()).match(/href="(\/photos\/\d+\/)[?"]/)?.[1]);
    if (queued) {
      await page.goto(`${base}${queued}?edit=1`, { waitUntil: "networkidle" });
      await page.locator("#restore-box").scrollIntoViewIfNeeded();
      if (!(await page.locator(".restore-ai-queued").count())) fail("ai-queued", "no «Se restaurará esta noche»");
      await tap(".restore-ai-queued-actions button", "ai-queued");
      await check("ai-queued");
    } else fail("data", "no photo in the night queue");
    const ai = await page.evaluate(async () => (await (await fetch("/gallery/?color=restored_ai")).text()).match(/href="(\/photos\/\d+\/)[?"]/)?.[1]);
    if (ai) {
      await page.goto(`${base}${ai}?edit=1&v=restored`, { waitUntil: "networkidle" });
      await page.locator(".restored-panel").scrollIntoViewIfNeeded();
      if (!(await page.locator(".restored-panel .restore-ai-faces").count())) fail("ai-panel", "no warning about rebuilt faces");
      await check("ai-panel");
    } else fail("data", "no photo restored with AI");
    if (three) {
      await page.goto(`${base}${three}?edit=1&v=restored`, { waitUntil: "networkidle" });
      await tap(".color-switch a", "switch");
      await check("three-versions");
      await page.click('.color-switch [data-color-version="color"]');
      await page.waitForTimeout(900);
      if (!page.url().includes("v=color")) fail("switch", "the URL does not follow the version");
      if (!(await page.locator("#photo-frame.show-color").count())) fail("switch", "the colour version is not shown");
      await page.click('.color-switch [data-color-version="restored"]');
      await page.waitForTimeout(900);
      if (!(await page.locator("#photo-frame.show-restored").count())) fail("switch", "the restored version is not shown");
      await page.locator(".restored-panel").scrollIntoViewIfNeeded();
      await check("restored-panel");
    } else fail("data", "no photo with three versions in the demo data");
    await page.goto(`${base}/gallery/?color=restored`, { waitUntil: "networkidle" });
    await check("gallery");
    await page.goto(`${base}/admin/colorize/`, { waitUntil: "networkidle" });
    await check("admin");
  }
}

fs.mkdirSync(outDir, { recursive: true });
// A fake microphone for the voice stories (and no permission prompt).
// (and camera: then and now).
const browser = await chromium.launch({ args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] });
const problems = [];

for (const variant of variants) {
  const context = await browser.newContext({ colorScheme: variant.scheme, locale: variant.locale, extraHTTPHeaders: { "Accept-Language": variant.locale } });
  const page = await context.newPage();
  // A script error stops the page's behaviour without changing how it looks: report it.
  page.on("pageerror", (error) => problems.push({ variant: variant.name, url: page.url(), issues: [`JS error: ${error.message} ${(error.stack || "").split("\n")[1] || ""}`] }));
  await page.goto(`${base}/accounts/login/`);
  await page.fill("#id_username", user);
  await page.fill("#id_password", password);
  await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
  const flows = {
    quiz: quizFlows, tab: tabFlows, videoCreator: videoCreatorFlows, veto: vetoFlows, person: personFlows, eventPeople: eventPeopleFlows,
    colorMode: colorModeFlows, rotate: rotateFlows, crop: cropFlows, cropCorners: cropCornersFlows, eventCandidates: eventCandidatesFlows, cropPivot: cropPivotFlows, cropCovers: cropCoversFlows,
    multipleEvents: multipleEventsFlows, unlinkedEvents: unlinkedEventsFlows, music: musicFlows,
    colorize: colorizeFlows, colorizeBatch: colorizeBatchFlows, immersive: immersiveFlows,
    addPhoto: addPhotoFlows, galleryNav: galleryNavFlows, galleryFilters: galleryFiltersFlows, stories: storiesFlows, lifeDates: lifeDatesFlows,
    thenNow: thenNowFlows, restore: restoreFlows, paidAi: paidAiFlows, familySites: familySiteFlows, external: externalFlows, celebrations: celebrationFlows, mobileScan: mobileScanFlows, galleryPrefs: galleryPrefsFlows, archiveCard: archiveCardFlows, adminHome: adminHomeFlows, home: homeFlows, push: pushFlows, anecdotes: anecdotesFlows, whatsNew: whatsNewFlows, imageCache: imageCacheFlows, galleryWeight: galleryWeightFlows, galleryReturn: galleryReturnFlows, facesCleanup: facesCleanupFlows,
    photoView: photoViewFlows, eyes: eyeFlows, eventDetail: eventDetailFlows, reviewQueue: reviewQueueFlows,
    segmentedTabs: segmentedTabsFlows, pageTitles: pageTitlesFlows, placeholders: placeholdersFlows, selectionBar: selectionBarFlows, eventFromSelection: eventFromSelectionFlows, sameMoment: sameMomentFlows, eventDescription: eventDescriptionFlows, compareAlso: compareAlsoFlows, dateEstimate: dateEstimateFlows, visits: visitsFlows, versions: versionsFlows,
  };
  if (onlyPages.length) {
    // Only these pages (and the flows in UI_FLOWS, if any): a change that touches a few screens.
    for (const width of widths) {
      await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
      for (const url of onlyPages) {
        await page.goto(base + url, { waitUntil: "networkidle" });
        const issues = await findIssues(page);
        const name = `${variant.name}-${width}-${url.replace(/\W+/g, "_") || "home"}.png`;
        await page.screenshot({ path: path.join(outDir, name), fullPage: false });
        if (issues.length) problems.push({ variant: variant.name, width, url, issues });
      }
    }
  }
  if (onlyFlows.length || onlyPages.length) {
    for (const name of onlyFlows) await flows[name](page, variant, problems);
    await context.close();
    continue;
  }
  const photoLink = await page.evaluate(async () => {
    const html = await (await fetch("/gallery/")).text();
    const match = html.match(/href="(\/photos\/\d+\/)[?"]/);
    return match ? match[1] : null;
  });
  // The photo and its crop editor (spec 3.6), which must fit the screen without scrolling.
  // Memory videos: a person with a video, its «Crear vídeo» form and the video page.
  const videoUrls = await page.evaluate(async () => {
    const html = await (await fetch("/persons/")).text();
    const persons = [...new Set([...html.matchAll(/href="(\/persons\/\d+\/)"/g)].map((m) => m[1]))];
    for (const url of persons.slice(0, 60)) {
      const person = await (await fetch(url)).text();
      const video = person.match(/href="(\/videos\/\d+\/)"/);
      const create = person.match(/href="(\/videos\/new\/person\/\d+\/)"/);
      if (video && create) {
        // «Combinar con» turns the person form into a person + theme one.
        const form = await (await fetch(create[1])).text();
        const combine = form.match(/href="(\/videos\/new\/person\/\d+\/\?combine=\d+)"/);
        return combine ? [url, create[1], combine[1], video[1]] : [url, create[1], video[1]];
      }
    }
    return [];
  });
  // An event page (from a photo's event link), its «Crear vídeo» form and one of its
  // videos. The gallery loads photos lazily, so photo pages are tried by id.
  // Every event found is checked (a small one shows «not enough photos»), plus one video.
  const eventUrls = await page.evaluate(async () => {
    const events = new Set();
    const types = new Set();
    for (let id = 1; id <= 120; id++) {
      const response = await fetch(`/photos/${id}/`);
      if (!response.ok) continue;
      const html = await response.text();
      const match = html.match(/href="(\/events\/\d+\/\?d=[^"]+)"/);
      if (match) events.add(match[1].replace(/&amp;/g, "&"));
      const type = html.match(/href="\/events\/types\/(\d+)\/"/);
      if (type) types.add(type[1]);
    }
    // Event type pages (themes) and their «Crear vídeo» form by chapters.
    const urls = [...types].flatMap((pk) => [`/events/types/${pk}/`, `/videos/new/event-type/${pk}/`]);
    let video = null;
    for (const eventUrl of events) {
      urls.push(eventUrl, eventUrl.replace("/events/", "/videos/new/event/"));
      video = video || (await (await fetch(eventUrl)).text()).match(/href="(\/videos\/\d+\/)"/)?.[1];
    }
    return video ? [...urls, video] : urls;
  });
  const urls = [...(photoLink ? [...pages, photoLink, `${photoLink}crop/`] : pages), ...videoUrls, ...eventUrls];
  // A photo whose event, date or location panel shows suggestions from similar photos.
  const suggestedPhoto = await page.evaluate(async () => {
    const gallery = await (await fetch("/gallery/")).text();
    const links = [...new Set([...gallery.matchAll(/href="(\/photos\/\d+\/)[?"]/g)].map((m) => m[1]))];
    for (const url of links.slice(0, 40)) {
      const html = await (await fetch(url)).text();
      const panel = ["event", "date", "location"].find((name) => {
        const start = html.indexOf(`id="${name}-panel"`);
        const end = html.indexOf("</details>", start);
        return start > 0 && html.slice(start, end).includes("scene-suggestion");
      });
      if (panel) return { url, panel };
    }
    return null;
  });

  for (const width of widths) {
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    for (const url of urls) {
      await page.goto(base + url, { waitUntil: "networkidle" });
      const issues = await findIssues(page);
      const name = `${variant.name}-${width}-${url.replace(/\W+/g, "_") || "home"}.png`;
      await page.screenshot({ path: path.join(outDir, name), fullPage: false });
      if (issues.length) problems.push({ variant: variant.name, width, url, issues });
    }
  }
  // Overlays only render when opened: capture them on a phone and a desktop width.
  for (const width of [360, 390, 1440]) {
    await page.setViewportSize({ width, height: width < 600 ? 800 : 900 });
    const shot = (name) => page.screenshot({ path: path.join(outDir, `${variant.name}-${width}-overlay-${name}.png`) });
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.click(".avatar-button");
    await shot("user-menu");
    await page.goto(`${base}/gallery/`, { waitUntil: "networkidle" });
    await page.click('[data-open-sheet="sheet-person"]');
    await shot("person-sheet");
    await page.keyboard.press("Escape");
    await page.click('[data-selection="start"]');
    const items = page.locator(".jitem a");
    if (await items.count() > 1) { await items.nth(0).click(); await items.nth(1).click(); }
    await shot("gallery-selection");
    // Batch tagging (administrators, spec 5.5): bottom sheet on a phone, side panel on desktop.
    if (await page.locator('[data-selection="tag"]').count()) {
      await page.click('[data-selection="tag"]');
      await page.waitForSelector("#batch-sheet[open]");
      await page.waitForTimeout(300);
      await shot("batch-sheet");
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: "batch-sheet", issues });
      await page.keyboard.press("Escape");
    }
    await page.click('[data-selection="cancel"]');
    // Event, date and location suggested from similar photos (spec 5.18), in an open panel.
    if (suggestedPhoto) {
      await page.goto(`${base}${suggestedPhoto.url}?panel=${suggestedPhoto.panel}`, { waitUntil: "networkidle" });
      await page.locator(`#${suggestedPhoto.panel}-panel`).scrollIntoViewIfNeeded();
      await shot("photo-suggestions");
      const issues = await findIssues(page);
      if (issues.length) problems.push({ variant: variant.name, width, url: "photo-suggestions", issues });
    }
    if (photoLink) {
      // The full-screen viewer is the editor's (complete photos zoom in the immersive view).
      await page.goto(`${base}${photoLink}?edit=1`, { waitUntil: "networkidle" });
      await page.click("#photo-frame", { position: { x: 12, y: 12 } }); // a tap on the photo, off any face
      await page.waitForTimeout(300);
      await shot("viewer");
      if (await page.locator('[data-viewer="faces"]').count()) await page.click('[data-viewer="faces"]'); // only photos with faces
      await page.click('[data-viewer="zoom-in"]');
      await page.waitForTimeout(200);
      await shot("viewer-zoom-faces");
    }
  }
  for (const flow of Object.values(flows)) await flow(page, variant, problems);
  await context.close();
}
await browser.close();

if (problems.length) {
  for (const p of problems) console.log(`✗ ${p.variant} ${p.width}px ${p.url}\n    ${p.issues.join("\n    ")}`);
  process.exit(1);
}
console.log(`✓ No overflow found. Screenshots in ${outDir}`);
