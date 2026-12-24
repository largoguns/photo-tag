// PhotoTag — small vanilla JS layer on top of server-rendered pages and HTMX.
// Pointer Events make mouse, pen and touch behave the same. Event delegation keeps
// everything working after HTMX swaps parts of the page.
(function () {
  "use strict";

  const SWIPE_MIN_X = 60;
  const SWIPE_MAX_Y = 50;
  const TAP_MAX_MOVE = 10;
  const MIN_BOX = 12; // px on screen
  const DISMISS_DAYS = 30;

  function ready(fn) {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn);
    else fn();
  }

  // The sticky section titles of the gallery go right under the filter bar, which may take
  // one line or several (wrapped chips with a mouse): keep --filter-bar-h up to date.
  ready(() => {
    const bar = document.querySelector(".filter-bar");
    if (!bar || !window.ResizeObserver) return;
    const update = () => document.documentElement.style.setProperty("--filter-bar-h", `${bar.offsetHeight}px`);
    new ResizeObserver(update).observe(bar);
    update();
  });

  // From 840 px the photo of the editor fits the window together with the rest of its stage
  // (header, toolbar, notices, strip), whatever they take: --stage-chrome is that height.
  // Setting it changes only the frame, so the next measure gives the same value and stops.
  const fittedStages = new WeakSet();
  function fitPhotoStage() {
    const stage = document.querySelector(".photo-stage");
    if (!stage || fittedStages.has(stage) || !window.ResizeObserver) return;
    fittedStages.add(stage);
    new ResizeObserver(() => {
      const frame = stage.querySelector(":scope > .photo-frame");
      if (frame) stage.style.setProperty("--stage-chrome", `${Math.ceil(stage.offsetHeight - frame.offsetHeight)}px`);
    }).observe(stage);
  }
  ready(fitPhotoStage);
  document.addEventListener("htmx:afterSettle", fitPhotoStage);

  // --- Images that appear smoothly (docs/spec/ui.md, «Imágenes») -------------------------
  // An img[data-ph] sits in a box (.ph, [data-ph-box] or [data-ph-stage]) that shows its colour or a
  // tiny preview: one listener in the capture phase marks the box when the image arrives
  // (it fades in) or fails (a broken-image icon). Images already in the cache are marked
  // straight away, so they do not blink.
  const PH_BOX = ".ph, [data-ph-box], [data-ph-stage]";
  function phMark(img, failed) {
    const box = img.closest(PH_BOX);
    if (!box) return;
    if (!failed) { box.classList.remove("failed"); box.classList.add("loaded"); return; }
    if (box.classList.contains("failed")) return;
    box.classList.add("failed");
    const sprite = (document.querySelector("svg.icon use")?.getAttribute("href") || "").split("#")[0];
    if (sprite) box.insertAdjacentHTML("beforeend", `<svg class="icon ph-broken" aria-hidden="true"><use href="${sprite}#i-broken_image"></use></svg>`);
  }
  function phEvent(event) {
    const img = event.target;
    if (img instanceof HTMLImageElement && img.hasAttribute("data-ph")) phMark(img, event.type === "error");
  }
  document.addEventListener("load", phEvent, true);
  document.addEventListener("error", phEvent, true);
  function phReady(root) {
    (root || document).querySelectorAll("img[data-ph]").forEach((img) => {
      if (!img.complete) return;
      if (img.naturalWidth > 0) phMark(img, false);
      else if (img.currentSrc) phMark(img, true);
    });
  }
  window.PhotoTag = window.PhotoTag || {};
  window.PhotoTag.phReady = phReady;
  ready(() => phReady());
  // After a swap too: a kept image (hx-preserve) must not fade out with its new box.
  document.addEventListener("htmx:afterSwap", () => phReady());
  document.addEventListener("htmx:afterSettle", () => phReady());

  function storageGet(key) {
    try { return window.localStorage.getItem(key); } catch (error) { return null; }
  }

  function storageSet(key, value) {
    try { window.localStorage.setItem(key, value); } catch (error) { /* private mode */ }
  }

  function recentlyDismissed(key) {
    const at = Number(storageGet(key));
    return at > 0 && Date.now() - at < DISMISS_DAYS * 86400000;
  }

  function csrfToken() {
    const field = document.querySelector("[name=csrfmiddlewaretoken]");
    if (field) return field.value;
    try { return JSON.parse(document.body.getAttribute("hx-headers"))["X-CSRFToken"]; } catch (error) { return ""; }
  }

  // --- Feature usage (docs/spec/feature-usage.md) ------------------------------------
  // What the server cannot see (full screen, the colour fade, swiping…): names declared in
  // phototag/features.json, kept in memory and sent in a batch every 30 s and when the
  // page is hidden. Never what photo or text.
  const usageQueue = [];
  function flushUsage() {
    const url = document.body && document.body.dataset.usageUrl;
    if (!url || !usageQueue.length) return;
    const body = new FormData();
    body.append("csrfmiddlewaretoken", csrfToken());
    body.append("events", JSON.stringify(usageQueue.splice(0, 50)));
    if (navigator.sendBeacon && navigator.sendBeacon(url, body)) return;
    fetch(url, { method: "POST", credentials: "same-origin", body, keepalive: true }).catch(() => {});
  }
  window.PhotoTag = window.PhotoTag || {};
  window.PhotoTag.track = (name) => { if (usageQueue.length < 200) usageQueue.push(name); };
  const track = (name) => window.PhotoTag.track(name);
  setInterval(flushUsage, 30000);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") flushUsage(); });
  window.addEventListener("pagehide", flushUsage);
  document.addEventListener("click", (event) => {
    if (!event.target.closest) return;
    if (event.target.closest(".memory-card")) track("home.memory");
    else if (event.target.closest(".home-birthdays a")) track("home.birthday");
  }, true);

  // Accent- and case-insensitive comparison key (mirrors catalog/services/names.py).
  function nameKey(value) {
    return String(value).normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/\s+/g, " ").trim().toLowerCase();
  }

  // Loose search: every typed word appears somewhere ("ari" → "María", "lop mar" → "María López").
  function looseMatch(query, text) {
    const haystack = nameKey(text);
    return nameKey(query).split(" ").filter(Boolean).every((word) => haystack.includes(word));
  }

  const PARTICLES = new Set(["de", "del", "la", "las", "los", "y", "e"]);
  function capitalizeWord(word) {
    if (!word) return word;
    const letters = word.replace(/[^\p{L}]/gu, "");
    const mixed = /\p{Lu}/u.test(letters.slice(1)) && letters !== letters.toUpperCase();
    return word[0].toUpperCase() + (mixed ? word.slice(1) : word.slice(1).toLowerCase());
  }
  function normalizeName(value) {
    return String(value).split(/\s+/).filter(Boolean).map((word, index) => {
      if (index > 0 && PARTICLES.has(word.toLowerCase())) return word.toLowerCase();
      return word.split(/([-'’])/).map((part, i) => (i % 2 ? part : capitalizeWord(part))).join("");
    }).join(" ");
  }

  // No page zoom (iOS ignores user-scalable=no); the app's own gestures zoom by themselves.
  document.addEventListener("gesturestart", (event) => event.preventDefault());

  // --- App shell: elevated top bar and floating nav that hides on scroll -------
  let lastScrollY = window.scrollY;
  let scrollTicking = false;
  window.addEventListener("scroll", () => {
    if (scrollTicking) return;
    scrollTicking = true;
    window.requestAnimationFrame(() => {
      const y = window.scrollY;
      document.body.classList.toggle("scrolled", y > 4);
      if (y > lastScrollY + 8 && y > 80) document.body.classList.add("nav-hidden");
      else if (y < lastScrollY - 8) document.body.classList.remove("nav-hidden");
      lastScrollY = y;
      scrollTicking = false;
    });
  }, { passive: true });

  // Menus in a <details> (the user menu, «Administrar ▾», the ⋮ of an anecdote video): close
  // when tapping outside (so opening another one closes the first), on their scrim (the
  // <details> itself, as a bottom sheet on phones), on their close button or pressing Escape.
  const OPEN_MENUS = ".user-menu[open], details.menu-host[open], details.anecdote-card-menu[open]";
  document.addEventListener("click", (event) => {
    document.querySelectorAll(OPEN_MENUS).forEach((menu) => {
      const closer = event.target.closest && event.target.closest("[data-close-menu]");
      if (!menu.contains(event.target) || event.target === menu || (closer && menu.contains(closer))) {
        menu.removeAttribute("open");
      }
    });
  });
  // A menu with a search field (Galería → Anécdotas, «De…»): ready to type when it opens.
  document.addEventListener("toggle", (event) => {
    const menu = event.target;
    if (!menu.open || !menu.matches || !menu.matches("details.menu-host")) return;
    const field = menu.querySelector("input[type=text]");
    if (field) field.focus();
  }, true);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    document.querySelectorAll(OPEN_MENUS).forEach((menu) => {
      menu.removeAttribute("open");
      menu.querySelector("summary").focus();
    });
  });

  // --- Photo page: face selection -----------------------------------------------
  function workspace() { return document.getElementById("photo-workspace"); }
  function frameOf(el) { return el && el.closest ? el.closest(".photo-frame") : null; }

  function selectFace(faceId) {
    const ws = workspace();
    if (!ws) return;
    ws.querySelectorAll(".face-box.selected").forEach((b) => b.classList.remove("selected"));
    ws.querySelectorAll(".face-panel.highlight").forEach((p) => p.classList.remove("highlight"));
    const box = ws.querySelector(`.face-box[data-face="${faceId}"]`);
    const panel = document.getElementById(`face-panel-${faceId}`);
    if (box) box.classList.add("selected");
    if (panel) {
      panel.open = true;
      panel.classList.add("highlight");
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
      const input = panel.querySelector("input[name=name]");
      if (input && window.matchMedia("(pointer: fine)").matches) input.focus({ preventScroll: true });
    }
  }

  // --- «Limpiar caras» (faces-cleanup) ------------------------------------------------
  // The grid's checkboxes («keep») are the state; the photo's boxes, the counters and the
  // «Quitar N caras» button follow them. Tapping a box on the photo toggles its checkbox.
  function cleanRoot() { return document.querySelector("[data-clean-faces]"); }

  function cleanSync() {
    const root = cleanRoot();
    if (!root) return;
    const scope = workspace() || document;
    const inputs = [...root.querySelectorAll("[data-clean-keep]")];
    inputs.forEach((input) => {
      const keep = input.checked;
      scope.querySelectorAll(`.clean-face[data-face="${input.value}"], .clean-box[data-face="${input.value}"], .clean-crop[data-face="${input.value}"]`).forEach((el) => {
        el.classList.toggle("kept", keep);
        el.classList.toggle("quit", !keep);
        if (el.matches(".clean-face")) {
          el.setAttribute("aria-pressed", keep ? "true" : "false");
          el.setAttribute("aria-label", keep ? el.dataset.labelKeep : el.dataset.labelQuit);
        }
      });
    });
    const quit = inputs.filter((input) => !input.checked).length;
    const keep = root.querySelectorAll(".clean-crop").length - quit;
    root.querySelectorAll('[data-clean-count="keep"]').forEach((el) => { el.textContent = String(keep); });
    root.querySelectorAll('[data-clean-count="quit"]').forEach((el) => { el.textContent = String(quit); });
    const submit = root.querySelector("[data-clean-submit]");
    if (submit) {
      submit.textContent = (quit === 1 ? root.dataset.submitOne : root.dataset.submitOther).replace(/\d+/, String(quit));
      submit.disabled = quit === 0;
    }
  }

  function cleanSet(ids, keep) {
    const root = cleanRoot();
    if (!root) return;
    root.querySelectorAll("[data-clean-keep]").forEach((input) => {
      if (!ids || ids.includes(input.value)) input.checked = keep;
    });
    cleanSync();
  }

  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-clean-keep]")) cleanSync();
  });

  document.addEventListener("click", (event) => {
    const quick = event.target.closest("[data-clean-quick]");
    if (!quick) return;
    const root = cleanRoot();
    const inputs = [...root.querySelectorAll("[data-clean-keep]")];
    if (quick.dataset.cleanQuick === "all") cleanSet(null, true);
    else if (quick.dataset.cleanQuick === "none") cleanSet(null, false);
    else {
      // The grid goes from the largest face down: keep its first N.
      const largest = inputs.slice(0, Number(root.dataset.largest) || 0).map((input) => input.value);
      cleanSet(null, false);
      cleanSet(largest, true);
    }
  });

  ready(cleanSync);
  document.addEventListener("htmx:afterSettle", cleanSync);

  document.addEventListener("click", (event) => {
    const box = event.target.closest(".face-box");
    if (box && box.matches(".clean-face")) {
      const input = cleanRoot() && cleanRoot().querySelector(`[data-clean-keep][value="${box.dataset.face}"]`);
      if (input && !box.disabled) { input.checked = !input.checked; cleanSync(); }
      return;
    }
    if (box) { selectFace(box.dataset.face); return; }

    const summary = event.target.closest(".face-panel > summary");
    if (summary) {
      const panel = summary.parentElement;
      const faceBox = workspace().querySelector(`.face-box[data-face="${panel.dataset.face}"]`);
      if (faceBox) faceBox.classList.toggle("selected", !panel.open);
    }

    const action = event.target.closest("[data-action]");
    if (!action) return;
    if (action.dataset.action === "draw-face") toggleDrawMode();
    if (action.dataset.action === "cancel-draw") cancelDraw();
  });

  // --- Photo page: drawing a new face, swipe and tap-to-zoom ---------------------
  let draw = null;
  let gesture = null;

  function toggleDrawMode(force) {
    const ws = workspace();
    const frame = ws && ws.querySelector(".photo-frame");
    if (!frame) return;
    const on = force !== undefined ? force : !frame.classList.contains("drawing");
    frame.classList.toggle("drawing", on);
    ws.querySelectorAll('[data-action="draw-face"]').forEach((button) => button.setAttribute("aria-pressed", on ? "true" : "false"));
    const hint = ws.querySelector(".draw-hint");
    if (hint) hint.hidden = !on;
    if (!on) {
      hideRect(frame);
      const dialog = ws.querySelector("#add-face-dialog");
      if (dialog && dialog.open) dialog.close();
    }
  }

  function hideRect(frame) {
    const rect = frame.querySelector(".draw-rect");
    if (rect) rect.hidden = true;
  }

  function cancelDraw() {
    const ws = workspace();
    if (!ws) return;
    toggleDrawMode(false);
    // The visible one (the desktop stage head or the panel's toolbar).
    const button = [...ws.querySelectorAll('[data-action="draw-face"]')].find((b) => b.offsetParent !== null);
    if (button) button.focus({ preventScroll: true });
  }

  // The confirmation of a drawn face (#add-face-dialog): a bottom sheet on the phone (CSS)
  // and, with room, a small panel beside the box that never covers it.
  function placeDrawDialog(frame) {
    const dialog = workspace().querySelector("#add-face-dialog");
    const rect = frame.querySelector(".draw-rect");
    if (!dialog || !dialog.open || !rect) return;
    dialog.style.left = dialog.style.top = "";
    if (!window.matchMedia("(min-width: 840px)").matches) return;
    const box = rect.getBoundingClientRect();
    const w = dialog.offsetWidth;
    const h = dialog.offsetHeight;
    const gap = 12;
    const margin = 8;
    let left = box.right + gap;
    let top = box.top;
    if (left + w > window.innerWidth - margin) {
      left = box.left;
      top = box.bottom + gap;
      if (top + h > window.innerHeight - margin) top = box.top - h - gap;
    }
    left = Math.min(Math.max(left, margin), window.innerWidth - w - margin);
    top = Math.min(Math.max(top, margin), window.innerHeight - h - margin);
    dialog.style.left = left + "px";
    dialog.style.top = top + "px";
  }

  function drawDialogOpen() {
    const ws = workspace();
    const dialog = ws && ws.querySelector("#add-face-dialog");
    return dialog && dialog.open ? dialog : null;
  }

  ["scroll", "resize"].forEach((type) => window.addEventListener(type, () => {
    const dialog = drawDialogOpen();
    if (dialog) placeDrawDialog(workspace().querySelector(".photo-frame"));
  }, { passive: true }));

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && drawDialogOpen()) {
      event.preventDefault();
      cancelDraw();
    }
  });

  // A tap outside the dialog and the photo cancels; on the photo it adjusts the box.
  document.addEventListener("pointerdown", (event) => {
    const dialog = drawDialogOpen();
    if (!dialog || dialog.contains(event.target) || event.target.closest(".photo-frame")) return;
    if (event.target.closest('[data-action="draw-face"]')) return;
    cancelDraw();
  }, true);

  function localPoint(frame, event) {
    const r = frame.getBoundingClientRect();
    return {
      x: Math.min(Math.max(event.clientX - r.left, 0), r.width),
      y: Math.min(Math.max(event.clientY - r.top, 0), r.height),
    };
  }

  function updateRect(frame, a, b) {
    const rect = frame.querySelector(".draw-rect");
    rect.hidden = false;
    rect.style.left = Math.min(a.x, b.x) + "px";
    rect.style.top = Math.min(a.y, b.y) + "px";
    rect.style.width = Math.abs(a.x - b.x) + "px";
    rect.style.height = Math.abs(a.y - b.y) + "px";
  }

  document.addEventListener("pointerdown", (event) => {
    const frame = frameOf(event.target);
    if (!frame) return;
    if (frame.classList.contains("drawing")) {
      event.preventDefault();
      frame.setPointerCapture(event.pointerId);
      // A corner of the box: move it, the opposite one stays where it is.
      const handle = event.target.closest(".draw-handle");
      if (handle) {
        const rect = frame.querySelector(".draw-rect");
        const left = rect.offsetLeft;
        const top = rect.offsetTop;
        const corner = handle.dataset.corner;
        const start = {
          x: corner.includes("w") ? left + rect.offsetWidth : left,
          y: corner.includes("n") ? top + rect.offsetHeight : top,
        };
        draw = { frame, start, pointerId: event.pointerId };
        return;
      }
      const p = localPoint(frame, event);
      draw = { frame, start: p, pointerId: event.pointerId };
      updateRect(frame, p, p);
      return;
    }
    if (event.target.closest(".photo-nav")) return; // the arrows are links, not taps
    gesture = { frame, x: event.clientX, y: event.clientY, pointerId: event.pointerId };
  });

  document.addEventListener("pointermove", (event) => {
    if (!draw || event.pointerId !== draw.pointerId) return;
    event.preventDefault();
    updateRect(draw.frame, draw.start, localPoint(draw.frame, event));
  });

  document.addEventListener("pointerup", (event) => {
    if (draw && event.pointerId === draw.pointerId) {
      finishDraw(draw.frame, draw.start, localPoint(draw.frame, event));
      draw = null;
      return;
    }
    if (!gesture || event.pointerId !== gesture.pointerId) return;
    const dx = event.clientX - gesture.x;
    const dy = event.clientY - gesture.y;
    const frame = gesture.frame;
    gesture = null;
    if (event.target.closest(".face-box") || frame.classList.contains("cleaning")) return;
    if (Math.abs(dx) >= SWIPE_MIN_X && Math.abs(dy) <= SWIPE_MAX_Y) {
      const url = dx < 0 ? frame.dataset.nextUrl : frame.dataset.prevUrl;
      if (url) window.location.href = url;
    } else if (Math.abs(dx) < TAP_MAX_MOVE && Math.abs(dy) < TAP_MAX_MOVE && !frame.classList.contains("locked")) {
      openViewer(); // tap on the photo (not on a face): full screen with zoom
    }
  });

  document.addEventListener("pointercancel", () => {
    if (draw) hideRect(draw.frame);
    draw = null;
    gesture = null;
  });

  function finishDraw(frame, a, b) {
    const r = frame.getBoundingClientRect();
    const w = Math.abs(a.x - b.x);
    const h = Math.abs(a.y - b.y);
    if (w < MIN_BOX || h < MIN_BOX) { hideRect(frame); return; }
    // Screen pixels → photo pixels (the frame keeps the photo's aspect ratio).
    const sx = Number(frame.dataset.width) / r.width;
    const sy = Number(frame.dataset.height) / r.height;
    const form = workspace().querySelector("#add-face-form");
    form.elements.x.value = Math.round(Math.min(a.x, b.x) * sx);
    form.elements.y.value = Math.round(Math.min(a.y, b.y) * sy);
    form.elements.w.value = Math.round(w * sx);
    form.elements.h.value = Math.round(h * sy);
    const dialog = form.closest("dialog");
    const opening = !dialog.open;
    // Not modal: the box stays reachable to adjust its corners while it is open.
    if (opening) dialog.show();
    placeDrawDialog(frame);
    if (opening) dialog.querySelector("[data-draw-confirm]").focus({ preventScroll: true });
  }

  // --- Photo page: full-screen viewer with its own pinch/pan zoom -----------------
  // The same zoom serves the immersive view of complete photos (#photo-immersive): both
  // have a [data-viewer-stage] with a [data-viewer-content] sized to the photo's pixels.
  const viewer = { el: null, scale: 1, fit: 1, x: 0, y: 0, pointers: new Map(), pinch: null, lastTap: 0, multi: false };
  const MAX_ZOOM = 8;

  function partsOf(el) {
    if (!el) return null;
    return {
      el,
      stage: el.querySelector("[data-viewer-stage]"),
      content: el.querySelector("[data-viewer-content]"),
      width: Number(el.dataset.width),
      height: Number(el.dataset.height),
      immersive: el.id === "photo-immersive",
    };
  }

  // The open full-screen viewer, else the immersive view.
  function viewerParts() {
    const dialog = document.getElementById("photo-viewer");
    if (dialog && dialog.open) return partsOf(dialog);
    return partsOf(document.getElementById("photo-immersive") || dialog);
  }

  function applyTransform() {
    const parts = viewerParts();
    if (!parts) return;
    const w = parts.width * viewer.scale;
    const h = parts.height * viewer.scale;
    const sw = parts.stage.clientWidth;
    const sh = parts.stage.clientHeight;
    // Keep the photo centred when smaller than the screen, and its edges in view otherwise.
    viewer.x = w <= sw ? (sw - w) / 2 : Math.min(0, Math.max(sw - w, viewer.x));
    viewer.y = h <= sh ? (sh - h) / 2 : Math.min(0, Math.max(sh - h, viewer.y));
    parts.content.style.transform = `translate(${viewer.x}px, ${viewer.y}px) scale(${viewer.scale})`;
    parts.content.style.setProperty("--zoom", viewer.scale);
    // Zoomed in the immersive view: the full-size files replace the 1600 px ones.
    if (parts.immersive && viewer.scale > viewer.fit * 1.3) {
      parts.content.querySelectorAll("img[data-full-src]").forEach((img) => {
        const full = img.dataset.fullSrc;
        delete img.dataset.fullSrc;
        const loader = new Image();
        loader.onload = () => { img.removeAttribute("srcset"); img.src = full; };
        loader.src = full;
      });
    }
  }

  function resetViewer() {
    const parts = viewerParts();
    if (!parts || !parts.width) return;
    const pw = parts.width;
    const ph = parts.height;
    parts.content.style.width = `${pw}px`;
    parts.content.style.height = `${ph}px`;
    viewer.fit = Math.min(parts.stage.clientWidth / pw, parts.stage.clientHeight / ph);
    viewer.scale = viewer.fit;
    viewer.x = 0;
    viewer.y = 0;
    applyTransform();
  }

  function zoomAt(factor, cx, cy) {
    const next = Math.min(viewer.fit * MAX_ZOOM, Math.max(viewer.fit, viewer.scale * factor));
    const ratio = next / viewer.scale;
    viewer.x = cx - (cx - viewer.x) * ratio;
    viewer.y = cy - (cy - viewer.y) * ratio;
    viewer.scale = next;
    applyTransform();
  }

  // View mode (spec 5.5): pointing at, focusing or touching a name marks that face (a
  // touch, for a moment).
  let highlightTimer = null;
  function highlightFace(faceId) {
    clearTimeout(highlightTimer);
    document.querySelectorAll(".face-box.highlight").forEach((box) => box.classList.remove("highlight"));
    if (!faceId) return;
    const box = document.querySelector(`.face-box[data-face="${faceId}"]`);
    if (box) box.classList.add("highlight");
  }
  ["mouseover", "focusin", "touchstart"].forEach((type) => document.addEventListener(type, (event) => {
    const chip = event.target.closest && event.target.closest("[data-highlight-face]");
    if (!chip) return;
    highlightFace(chip.dataset.highlightFace);
    if (type === "touchstart") highlightTimer = setTimeout(() => highlightFace(null), 1500);
  }, { passive: true }));
  ["mouseout", "focusout"].forEach((type) => document.addEventListener(type, (event) => {
    if (event.target.closest && event.target.closest("[data-highlight-face]")) highlightFace(null);
  }));

  // Shows the version on screen (original or colour, colorize.md 4.1).
  function openViewer() {
    const parts = partsOf(document.getElementById("photo-viewer"));
    const frame = document.getElementById("photo-frame");
    if (!parts || !frame || frame.classList.contains("drawing") || parts.el.open) return;
    ownPhotoInViewer(parts);
    track("photo.fullscreen");
    const version = shownVersion(frame);
    viewerSource = frame;
    lookOnlyViewer(parts, version);
    const img = parts.content.querySelector("img");
    if (img.dataset.version !== version) {
      img.src = versionUrl(frame, version);
      img.dataset.version = version;
      delete img.dataset.full;
    }
    paintPill(parts.el.querySelector("[data-version-next]"), version, kindsOf(frame));
    parts.el.showModal();
    resetViewer();
    history.pushState({ photoViewer: true }, "");
    loadFull(img, versionUrl(frame, version, "full"));
  }

  // What gives the viewer its photo and its versions: the frame of the page or the figure
  // that was tapped (docs/spec/display.md).
  let viewerSource = null;

  // No face boxes in the version view (to look at it); a version shown while cataloguing
  // keeps them (photo-page-preferred-version.md).
  function lookOnlyViewer(parts, version) {
    const lookOnly = version !== "original" && viewerSource.classList.contains("is-variant-view");
    parts.el.classList.toggle("color", lookOnly);
    if (lookOnly) parts.el.classList.remove("show-faces");
  }

  function loadFull(img, url) {
    if (!url || img.dataset.full) return;
    const version = img.dataset.version;
    const full = new Image();
    full.onload = () => { if (img.dataset.version === version) { img.src = full.src; img.dataset.full = "1"; } };
    full.src = url;
  }

  // The viewer's pill: the next version of what it shows, with the same zoom. The page's own
  // photo follows when the viewer closes; any other one, at once.
  function nextInViewer(pill) {
    const parts = partsOf(document.getElementById("photo-viewer"));
    const img = parts.content.querySelector("img");
    const own = viewerSource.hasAttribute("data-color-frame");
    const kind = nextKind(viewerSource, pill.dataset.kind);
    paintPill(pill, kind, kindsOf(viewerSource));
    img.dataset.version = own ? kind : `other-${kind}`;
    delete img.dataset.full;
    if (own) {
      lookOnlyViewer(parts, kind);
      rememberDisplay(viewerSource, kind);
    } else {
      chooseVersion(viewerSource, kind);
    }
    pill.classList.add("loading");
    fadeTo(img, versionUrl(viewerSource, kind)).then((done) => {
      if (pill.dataset.kind !== kind) return; // switched again meanwhile
      pill.classList.remove("loading");
      if (done && own) loadFull(img, versionUrl(viewerSource, kind, "full"));
    });
  }

  // Comparing a suggestion (suggestions-faces-withdraw-compare.md, 3.2): the same viewer,
  // with its zoom, shows another photo; the next openViewer() puts the page's photo back.
  function openViewerWith(src, width, height, source) {
    const parts = partsOf(document.getElementById("photo-viewer"));
    if (!parts || parts.el.open || !width || !height) return;
    const el = parts.el;
    if (!el.dataset.ownWidth) {
      el.dataset.ownWidth = el.dataset.width;
      el.dataset.ownHeight = el.dataset.height;
      el.dataset.ownColor = el.classList.contains("color") ? "1" : "";
    }
    el.dataset.width = width;
    el.dataset.height = height;
    el.classList.add("color", "other-photo"); // no face boxes of the page's photo
    const img = parts.content.querySelector("img");
    img.src = src;
    img.dataset.version = "other";
    delete img.dataset.full;
    viewerSource = source;
    paintPill(el.querySelector("[data-version-next]"), source ? source.dataset.kind : "original", source ? kindsOf(source) : []);
    el.showModal();
    resetViewer();
    history.pushState({ photoViewer: true }, "");
  }

  function ownPhotoInViewer(parts) {
    const el = parts.el;
    if (!el.dataset.ownWidth) return;
    el.dataset.width = el.dataset.ownWidth;
    el.dataset.height = el.dataset.ownHeight;
    el.classList.toggle("color", el.dataset.ownColor === "1");
    el.classList.remove("other-photo");
    delete el.dataset.ownWidth;
    delete el.dataset.ownHeight;
    delete el.dataset.ownColor;
    parts.width = Number(el.dataset.width);
    parts.height = Number(el.dataset.height);
  }

  document.addEventListener("click", (event) => {
    if (!event.target.closest) return;
    // Opening the sheet: what was compared before goes while the new one loads.
    const opener = event.target.closest("[data-compare-open]");
    const body = document.getElementById("compare-body");
    if (opener && body) {
      body.replaceChildren(Object.assign(document.createElement("p"), { className: "muted compare-loading", textContent: body.dataset.loading }));
      // «¿De cuándo es esta foto?» (photo-date-estimate.md) brings its own title.
      const title = document.getElementById("compare-sheet-title");
      if (title) title.textContent = opener.dataset.compareTitle || title.dataset.defaultTitle || title.textContent;
      return;
    }
    const zoom = event.target.closest("[data-compare-zoom]");
    if (zoom) {
      openViewerWith(zoom.dataset.src, Number(zoom.dataset.width), Number(zoom.dataset.height), zoom.closest("[data-version-switch]"));
      return;
    }
    // ‹ › through the other photos or faces of the suggestion.
    const step = event.target.closest("[data-compare-step]");
    const pager = step && step.closest("[data-compare-pager]");
    if (!pager) return;
    const items = [...pager.querySelectorAll("[data-compare-item]")];
    const current = items.findIndex((item) => !item.hidden);
    const next = (current + Number(step.dataset.compareStep) + items.length) % items.length;
    items.forEach((item, index) => { item.hidden = index !== next; });
    // «También»: only the shown photo's date and place go with «Sí, es este evento».
    const sheet = pager.closest("#compare-body") || document;
    sheet.querySelectorAll("[data-compare-also-group]").forEach((group, index) => {
      group.hidden = index !== next;
      group.querySelectorAll("input").forEach((input) => { input.disabled = group.hidden; });
    });
    compareAcceptLabel(sheet);
    const index = pager.querySelector("[data-compare-index]");
    if (index) index.textContent = String(next + 1);
  });

  // «¿De cuándo es esta foto?» (photo-date-estimate.md, 5): the pager and the faces of each
  // person's row show a dated photo on the right; the ring on the timeline and the boxes on
  // the left follow it.
  function showDateItem(sheet, index) {
    const items = [...sheet.querySelectorAll("[data-date-item]")];
    if (!items.length) return;
    const next = (index + items.length) % items.length;
    items.forEach((item, i) => { item.hidden = i !== next; });
    sheet.querySelectorAll("[data-date-head]").forEach((head, i) => { head.hidden = i !== next; });
    sheet.querySelectorAll("[data-date-dot]").forEach((dot) => { dot.classList.toggle("is-shown", Number(dot.dataset.dateDot) === next); });
    sheet.querySelectorAll("[data-date-show]").forEach((button) => { button.setAttribute("aria-pressed", String(Number(button.dataset.dateShow) === next)); });
    const row = items[next].dataset.row;
    sheet.querySelectorAll("[data-date-box]").forEach((box) => {
      box.classList.toggle("is-current", box.dataset.dateBox === row);
      box.classList.toggle("is-dim", box.dataset.dateBox !== row);
    });
    const count = sheet.querySelector("[data-date-index]");
    if (count) count.textContent = String(next + 1);
  }
  document.addEventListener("click", (event) => {
    if (!event.target.closest) return;
    const sheet = event.target.closest("[data-date-est]");
    if (!sheet) return;
    const show = event.target.closest("[data-date-show]");
    if (show) {
      showDateItem(sheet, Number(show.dataset.dateShow));
      return;
    }
    const step = event.target.closest("[data-date-step]");
    if (!step) return;
    const items = [...sheet.querySelectorAll("[data-date-item]")];
    const current = items.findIndex((item) => !item.hidden);
    showDateItem(sheet, current + Number(step.dataset.dateStep));
  });

  // «Sí, es este evento» says what goes with it: «Sí, con la fecha», «Sí, con fecha y lugar»…
  function compareAcceptLabel(scope) {
    const button = scope.querySelector("[data-compare-accept]");
    if (!button) return;
    const on = (kind) => Boolean(scope.querySelector(`[data-compare-also-group]:not([hidden]) input[data-also="${kind}"]:checked`));
    const date = on("date");
    const place = on("location");
    const key = date && place ? "labelBoth" : date ? "labelDate" : place ? "labelLocation" : "labelNone";
    button.textContent = button.dataset[key];
  }
  document.addEventListener("change", (event) => {
    if (!event.target.matches("[data-also]")) return;
    compareAcceptLabel(event.target.closest("#compare-body") || document);
  });

  function closeViewer(fromHistory) {
    const parts = partsOf(document.getElementById("photo-viewer"));
    if (!parts || !parts.el.open) return;
    parts.el.close();
    viewer.pointers.clear();
    if (!fromHistory && history.state && history.state.photoViewer) history.back();
    // The version chosen in the viewer stays on the page.
    const pill = parts.el.querySelector("[data-version-next]");
    if (viewerSource && viewerSource.isConnected && viewerSource.hasAttribute("data-color-frame")) setVersion(viewerSource, pill.dataset.kind);
  }

  window.addEventListener("popstate", () => closeViewer(true));
  window.addEventListener("resize", () => {
    const p = viewerParts();
    if (p && p.immersive) layoutImmersive();
    else if (p && p.el.open) resetViewer();
  });

  document.addEventListener("click", (event) => {
    const control = event.target.closest("[data-viewer]");
    const parts = viewerParts();
    if (!control || !parts) return;
    const centre = [parts.stage.clientWidth / 2, parts.stage.clientHeight / 2];
    const action = control.dataset.viewer;
    if (action === "close") closeViewer(false);
    if (action === "zoom-in") zoomAt(1.6, ...centre);
    if (action === "zoom-out") zoomAt(1 / 1.6, ...centre);
    if (action === "faces") {
      const on = !parts.el.classList.contains("show-faces");
      parts.el.classList.toggle("show-faces", on);
      control.setAttribute("aria-pressed", on ? "true" : "false");
    }
  });

  document.addEventListener("cancel", (event) => {
    if (event.target.id === "photo-viewer") { event.preventDefault(); closeViewer(false); }
  }, true);

  function stagePoint(stage, event) {
    const r = stage.getBoundingClientRect();
    return { x: event.clientX - r.left, y: event.clientY - r.top };
  }

  document.addEventListener("pointerdown", (event) => {
    const stage = event.target.closest("[data-viewer-stage]");
    if (!stage) return;
    viewer.pointers.set(event.pointerId, { ...stagePoint(stage, event), startX: event.clientX, startY: event.clientY });
    stage.classList.add("dragging");
    if (viewer.pointers.size > 1) viewer.multi = true; // a pinch is neither a tap nor a swipe
    if (viewer.pointers.size === 2) {
      const [a, b] = [...viewer.pointers.values()];
      viewer.pinch = {
        distance: Math.hypot(a.x - b.x, a.y - b.y),
        scale: viewer.scale,
        mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
        origin: { x: viewer.x, y: viewer.y },
      };
    }
  });

  window.addEventListener("pointermove", (event) => {
    if (!viewer.pointers.has(event.pointerId)) return;
    const parts = viewerParts();
    const previous = viewer.pointers.get(event.pointerId);
    const point = stagePoint(parts.stage, event);
    viewer.pointers.set(event.pointerId, { ...previous, ...point });
    if (viewer.pointers.size === 2 && viewer.pinch) {
      const [a, b] = [...viewer.pointers.values()];
      const p = viewer.pinch;
      const scale = Math.min(viewer.fit * MAX_ZOOM, Math.max(viewer.fit,
        p.scale * Math.hypot(a.x - b.x, a.y - b.y) / (p.distance || 1)));
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      // Keep the photo point under the fingers' midpoint fixed while scaling.
      viewer.x = mid.x - (p.mid.x - p.origin.x) * (scale / p.scale);
      viewer.y = mid.y - (p.mid.y - p.origin.y) * (scale / p.scale);
      viewer.scale = scale;
      applyTransform();
    } else if (viewer.pointers.size === 1) {
      viewer.x += point.x - previous.x;
      viewer.y += point.y - previous.y;
      applyTransform();
    }
  });

  function endViewerPointer(event) {
    const pointer = viewer.pointers.get(event.pointerId);
    if (!pointer) return;
    viewer.pointers.delete(event.pointerId);
    if (viewer.pointers.size < 2) viewer.pinch = null;
    const parts = viewerParts();
    const multi = viewer.multi;
    if (viewer.pointers.size === 0) {
      viewer.multi = false;
      if (parts) parts.stage.classList.remove("dragging");
    }
    if (event.type !== "pointerup" || !parts) return;
    if (parts.immersive) {
      if (!multi) immersiveRelease(parts, pointer, event);
      return;
    }
    const moved = Math.hypot(event.clientX - pointer.startX, event.clientY - pointer.startY);
    if (moved > TAP_MAX_MOVE) return;
    const face = document.elementFromPoint(event.clientX, event.clientY);
    const faceButton = face && face.closest(".viewer-face");
    if (faceButton && parts.el.classList.contains("show-faces")) {
      closeViewer(false);
      selectFace(faceButton.dataset.face);
      return;
    }
    // Double tap toggles between "fit" and 2.5×.
    const now = Date.now();
    if (now - viewer.lastTap < 300) {
      const point = stagePoint(parts.stage, event);
      if (viewer.scale > viewer.fit * 1.05) resetViewer();
      else zoomAt(2.5, point.x, point.y);
      viewer.lastTap = 0;
    } else {
      viewer.lastTap = now;
    }
  }
  window.addEventListener("pointerup", endViewerPointer);
  window.addEventListener("pointercancel", endViewerPointer);

  document.addEventListener("wheel", (event) => {
    const stage = event.target.closest && event.target.closest("[data-viewer-stage]");
    if (!stage) return;
    event.preventDefault();
    const point = stagePoint(stage, event);
    zoomAt(Math.exp(-event.deltaY * 0.0015), point.x, point.y);
  }, { passive: false });

  // --- Immersive view of a complete photo (docs/spec/screens.md, «Modo vista») -------------
  // Full screen over black. A tap hides or shows the controls (resolved after 250 ms so it
  // is not the first half of a double tap, which zooms); swipes change photo (sideways),
  // open the information (up) or close it / go back (down). The state of the controls and
  // of the panel is kept from one photo to the next.
  const IMMERSIVE_TAP_MS = 250;
  const INFO_KEY = "phototag:immersive-info";
  const immersive = { hidden: false, info: false, tapTimer: null, loading: false, cameFromApp: null };
  const wideScreen = window.matchMedia("(min-width: 840px)");

  function immersiveRoot() { return document.getElementById("photo-immersive"); }

  function setControls(hidden, announce = true) {
    const root = immersiveRoot();
    if (!root) return;
    immersive.hidden = hidden;
    root.classList.toggle("controls-hidden", hidden);
    root.querySelectorAll("[data-immersive-controls]").forEach((el) => {
      el.inert = hidden;
      if (hidden) el.setAttribute("aria-hidden", "true");
      else el.removeAttribute("aria-hidden");
    });
    // Focus never stays on a control that cannot be seen.
    const active = document.activeElement;
    if (hidden && active && active.closest && active.closest("[data-immersive-controls]")) {
      root.querySelector("[data-viewer-stage]").focus({ preventScroll: true });
    }
    const status = root.querySelector("[data-immersive-status]");
    if (announce && status) status.textContent = hidden ? root.dataset.hiddenText : root.dataset.shownText;
  }

  function layoutImmersive() {
    const root = immersiveRoot();
    if (!root) return;
    const panel = root.querySelector("#immersive-info");
    const sheet = immersive.info && !wideScreen.matches;
    root.style.setProperty("--info-h", sheet && panel ? `${panel.offsetHeight}px` : "0px");
    resetViewer();
  }

  function setInfo(open, { focus = false, remember = true } = {}) {
    const root = immersiveRoot();
    const panel = root && root.querySelector("#immersive-info");
    if (!panel) return;
    immersive.info = open;
    root.classList.toggle("info-open", open);
    panel.inert = !open;
    panel.setAttribute("aria-hidden", open ? "false" : "true");
    root.querySelectorAll("[data-immersive-info]").forEach((b) => b.setAttribute("aria-expanded", open ? "true" : "false"));
    if (remember && wideScreen.matches) storageSet(INFO_KEY, open ? "1" : "0");
    layoutImmersive();
    if (open && focus) panel.focus({ preventScroll: true });
    else if (!open && panel.contains(document.activeElement)) {
      const opener = root.querySelector("[data-immersive-info]");
      if (opener && !immersive.hidden) opener.focus({ preventScroll: true });
      else root.querySelector("[data-viewer-stage]").focus({ preventScroll: true });
    }
  }

  // «Atrás»: where the user came from (gallery with its position, a person, an event…),
  // or the gallery when the photo was opened from a link.
  function immersiveBack() {
    const root = immersiveRoot();
    if (!root) return;
    if (backToGallery()) return;
    if (immersive.cameFromApp) history.back();
    else window.location.href = root.dataset.galleryUrl;
  }

  // Next or previous photo in place, replacing the history entry so «Atrás» does not walk
  // back through every photo seen. A photo that is not complete opens in the editor.
  async function immersiveGo(direction) {
    const root = immersiveRoot();
    const url = root && (direction === "next" ? root.dataset.nextUrl : root.dataset.prevUrl);
    if (!url || immersive.loading) return;
    immersive.loading = true;
    root.classList.add("navigating");
    try {
      const response = await fetch(url, { credentials: "same-origin" });
      const doc = response.ok && !response.redirected
        ? new DOMParser().parseFromString(await response.text(), "text/html") : null;
      const next = doc && doc.getElementById("photo-immersive");
      if (!next) { window.location.replace(url); return; }
      document.title = doc.title;
      root.replaceWith(next);
      phReady(next); // a prefetched photo is already here: no fade from its preview
      history.replaceState(history.state, "", url);
      setupImmersive(next);
      trackGalleryReturn("pop"); // same entry: the last photo viewed is this one now
      if (window.htmx) window.htmx.process(next);
    } catch (error) {
      window.location.replace(url);
    } finally {
      immersive.loading = false;
    }
  }

  function setupImmersive(root) {
    if (immersive.cameFromApp === null) {
      let same = false;
      try {
        const from = new URL(document.referrer);
        same = from.origin === window.location.origin && !from.pathname.includes("/login");
      } catch (error) { same = false; }
      immersive.cameFromApp = same && history.length > 1;
      immersive.info = wideScreen.matches && storageGet(INFO_KEY) === "1";
    }
    viewer.lastTap = 0;
    setControls(immersive.hidden, false);
    setInfo(immersive.info, { remember: false });
  }

  // Opens the information at one of its sections (the stories, from their indicator or a
  // notification's #stories).
  function openInfoAt(id) {
    if (!immersive.info) setInfo(true);
    const section = document.getElementById(id);
    if (section) window.requestAnimationFrame(() => section.scrollIntoView({ behavior: "smooth", block: "start" }));
  }

  function immersiveTap() {
    if (immersive.info && !wideScreen.matches) setInfo(false);
    else setControls(!immersive.hidden);
  }

  function immersiveRelease(parts, pointer, event) {
    const dx = event.clientX - pointer.startX;
    const dy = event.clientY - pointer.startY;
    const zoomed = viewer.scale > viewer.fit * 1.05;
    if (!zoomed && Math.abs(dx) >= SWIPE_MIN_X && Math.abs(dx) > Math.abs(dy) * 1.5) {
      track("immersive.swipe");
      immersiveGo(dx < 0 ? "next" : "prev");
      return;
    }
    if (!zoomed && event.pointerType !== "mouse" && Math.abs(dy) >= SWIPE_MIN_X && Math.abs(dy) > Math.abs(dx) * 1.5) {
      if (dy < 0) setInfo(true);
      else if (immersive.info) setInfo(false);
      else immersiveBack();
      return;
    }
    if (Math.hypot(dx, dy) > TAP_MAX_MOVE) return;
    const now = Date.now();
    if (now - viewer.lastTap < IMMERSIVE_TAP_MS) {
      clearTimeout(immersive.tapTimer);
      viewer.lastTap = 0;
      const point = stagePoint(parts.stage, event);
      if (zoomed) resetViewer();
      else zoomAt(2.5, point.x, point.y);
      return;
    }
    viewer.lastTap = now;
    clearTimeout(immersive.tapTimer);
    immersive.tapTimer = setTimeout(() => { viewer.lastTap = 0; immersiveTap(); }, IMMERSIVE_TAP_MS);
  }

  document.addEventListener("click", (event) => {
    if (!immersiveRoot()) return;
    const info = event.target.closest("[data-immersive-info]");
    if (info) {
      const target = info.dataset.infoTarget;
      if (target) { openInfoAt(target); return; }
      setInfo(!immersive.info, { focus: event.detail === 0 });
      return;
    }
    if (event.target.closest("[data-immersive-info-close]")) { setInfo(false); return; }
    const back = event.target.closest("[data-immersive-back]");
    if (back) { event.preventDefault(); immersiveBack(); return; }
    const go = event.target.closest("[data-immersive-go]");
    if (go) { event.preventDefault(); immersiveGo(go.dataset.immersiveGo); }
  });

  // The side arrows appear when a mouse is near an edge (touch screens swipe instead).
  document.addEventListener("pointermove", (event) => {
    const root = immersiveRoot();
    if (!root || event.pointerType !== "mouse") return;
    const width = root.clientWidth - (immersive.info && wideScreen.matches ? 360 : 0);
    const edge = Math.min(160, width * 0.2);
    root.classList.toggle("near-prev", event.clientX < edge);
    root.classList.toggle("near-next", event.clientX > width - edge && event.clientX <= width);
  });

  // Keyboard (desktop): Esc back (or closes the information), i information, h controls,
  // ← → photos. With the controls hidden, moving the focus shows them again.
  const SHOWING_KEYS = ["Tab", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"];
  document.addEventListener("keydown", (event) => {
    const root = immersiveRoot();
    if (!root || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    if (document.querySelector("dialog[open]")) return;
    if (event.target.closest && event.target.closest("input, select, textarea, [contenteditable]")) return;
    if (immersive.hidden && SHOWING_KEYS.includes(event.key)) { setControls(false); return; }
    if (event.key === "Escape") {
      event.preventDefault();
      if (immersive.info) setInfo(false);
      else immersiveBack();
    } else if (event.key === "i" || event.key === "I") {
      setInfo(!immersive.info, { focus: true });
    } else if (event.key === "h" || event.key === "H") {
      setControls(!immersive.hidden);
    } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      immersiveGo(event.key === "ArrowRight" ? "next" : "prev");
    }
  });

  // The information sheet (phone) closes with a swipe down from its top.
  let sheetSwipe = null;
  document.addEventListener("touchstart", (event) => {
    const panel = event.target.closest && event.target.closest("#immersive-info");
    if (!panel || wideScreen.matches) return;
    const body = panel.querySelector(".immersive-info-body");
    sheetSwipe = { y: event.touches[0].clientY, x: event.touches[0].clientX, atTop: !body || body.scrollTop <= 0 };
  }, { passive: true });
  document.addEventListener("touchend", (event) => {
    if (!sheetSwipe) return;
    const touch = event.changedTouches[0];
    const dy = touch.clientY - sheetSwipe.y;
    const dx = touch.clientX - sheetSwipe.x;
    if (sheetSwipe.atTop && dy >= SWIPE_MIN_X && dy > Math.abs(dx) * 1.5) setInfo(false);
    sheetSwipe = null;
  }, { passive: true });

  ready(() => {
    const root = immersiveRoot();
    if (!root) return;
    setupImmersive(root);
    if (window.location.hash === "#stories") openInfoAt("stories");
  });
  wideScreen.addEventListener("change", () => { if (immersiveRoot()) setInfo(immersive.info, { remember: false }); });

  // --- «Original · Restaurada · Color» (colorize.md 4.1, restore.md): the versions fade
  // into each other (400 ms) without reloading. In the version view (?v=color,
  // ?v=restored, look-only) the URL keeps the version and, when editing, the rest of the
  // page follows with HTMX once the fade is over, keeping the images. Otherwise the switch
  // only changes the image shown (photo-page-preferred-version.md): the choice is kept for
  // the photo during the session and sent with the workspace's requests (X-Photo-Display),
  // so the server answers with the same image.
  const COLOR_FADE_MS = 400;
  const displayKey = (id) => `phototag:display:${id}`;

  function rememberDisplay(frame, version) {
    if (!frame.dataset.photoId) return;
    try { sessionStorage.setItem(displayKey(frame.dataset.photoId), version); } catch { /* private mode */ }
    followVersion(document, frame.dataset.photoId, version, frame);
  }

  function rememberedDisplay(id) {
    try { return id ? sessionStorage.getItem(displayKey(id)) : null; } catch { return null; }
  }
  const VARIANTS = ["restored", "color"];
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  // Several colour styles (colorize-engines.md): one image each, the current one marked.
  function versionImage(frame, version) {
    if (version === "color") return frame.querySelector(".photo-color[data-current]") || frame.querySelector(".photo-color");
    return frame.querySelector(`.photo-${version}`);
  }

  function shownVersion(frame) {
    return VARIANTS.find((v) => frame.classList.contains(`show-${v}`) && versionImage(frame, v)) || "original";
  }

  function showVersion(scope, frame, version, control) {
    const img = versionImage(frame, version);
    const variantView = frame.classList.contains("is-variant-view");
    rememberDisplay(frame, version);
    const token = (frame.colorToken || 0) + 1;
    frame.colorToken = token;
    frame.dataset.wanted = version;
    scope.querySelectorAll(".color-switch").forEach((sw) => {
      sw.dataset.active = version;
      sw.querySelectorAll("[data-color-version]").forEach((b) => {
        const on = b.dataset.colorVersion === version;
        b.setAttribute("aria-pressed", on ? "true" : "false");
        if (on) sw.style.setProperty("--index", b.dataset.index || "0");
        b.classList.remove("loading");
      });
    });
    const url = new URL(window.location.href);
    if (variantView) {
      if (version !== "original") url.searchParams.set("v", version);
      else url.searchParams.delete("v");
      if (version === "color" && img && frame.querySelectorAll(".photo-color").length > 1) url.searchParams.set("engine", img.dataset.engine);
      else url.searchParams.delete("engine");
      history.replaceState(history.state, "", url);
    }
    const start = () => {
      if (frame.colorToken !== token) return; // switched again meanwhile
      if (control) control.classList.remove("loading");
      VARIANTS.forEach((v) => {
        frame.classList.toggle(`show-${v}`, v === version);
        scope.classList.toggle(v === "color" ? "color-on" : `${v}-on`, v === version);
      });
      frame.querySelectorAll(".photo-original, .photo-restored, .photo-color").forEach((each) => {
        if (each === img || (version === "original" && each.classList.contains("photo-original"))) each.removeAttribute("aria-hidden");
        else each.setAttribute("aria-hidden", "true");
      });
      if (!variantView || scope.id !== "photo-workspace" || !window.htmx) return;
      setTimeout(() => {
        if (frame.colorToken !== token) return;
        window.htmx.ajax("GET", url.pathname + url.search, { target: "#photo-workspace", swap: "outerHTML" });
      }, reducedMotion.matches ? 0 : COLOR_FADE_MS + 20);
    };
    if (img && version !== "original" && !(img.complete && img.naturalWidth)) {
      if (control) control.classList.add("loading");
      img.addEventListener("load", start, { once: true });
      img.addEventListener("error", () => { if (control) control.classList.remove("loading"); }, { once: true });
    } else {
      start();
    }
  }

  document.addEventListener("click", (event) => {
    const control = event.target.closest("[data-color-version]");
    if (!control) return;
    const scope = control.closest("#photo-immersive, #photo-workspace");
    const frame = scope && scope.querySelector("[data-color-frame]");
    const version = control.dataset.colorVersion;
    // The version is not on this page (no image for it): follow the link.
    if (!frame || (version !== "original" && !versionImage(frame, version))) return;
    event.preventDefault();
    const wanted = frame.dataset.wanted || shownVersion(frame);
    if (wanted === version) return;
    track("photo.version");
    showVersion(scope, frame, version, control.closest(".color-switch") ? control : null);
  });

  // The style chips of the colour version: the chosen style's image fades in over the
  // other (the same 400 ms) and becomes the current one.
  document.addEventListener("click", (event) => {
    const chip = event.target.closest && event.target.closest("[data-color-engine]");
    if (!chip) return;
    const scope = chip.closest("#photo-immersive, #photo-workspace");
    const frame = scope && scope.querySelector("[data-color-frame]");
    const img = frame && frame.querySelector(`.photo-color[data-engine="${chip.dataset.colorEngine}"]`);
    if (!img) return; // not on this page: follow the link
    event.preventDefault();
    if (img.hasAttribute("data-current") && frame.classList.contains("show-color")) return;
    frame.querySelectorAll(".photo-color").forEach((each) => each.toggleAttribute("data-current", each === img));
    if (frame.dataset.srcColor !== undefined) {
      frame.dataset.srcColor = img.getAttribute("src");
      frame.dataset.fullColor = img.dataset.fullUrl || img.dataset.fullSrc || "";
    }
    scope.querySelectorAll("[data-color-engine]").forEach((each) => {
      each.setAttribute("aria-pressed", each.dataset.colorEngine === chip.dataset.colorEngine ? "true" : "false");
    });
    showVersion(scope, frame, "color", null);
  });

  // The image a redrawn workspace shows is the server's (the same as before an edit): it
  // appears without fading, and the preserved images take the current style from the new
  // render, not from the old page (photo-page-preferred-version.md).
  let swappedCurrent; // the id of the colour image the new render marks as current
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.target.id !== "photo-workspace" || !event.detail.shouldSwap) return;
    const html = event.detail.serverResponse;
    if (typeof html !== "string") return;
    // The frame arrives as text: mark it before it is inserted, so nothing fades.
    event.detail.serverResponse = html.replace(/(<div class="photo-frame)([^"]*")/, "$1 is-instant$2");
    const current = html.match(/<img id="(photo-color-\d+)"[^>]*data-current/);
    swappedCurrent = current ? current[1] : "";
  });
  document.addEventListener("htmx:afterSwap", (event) => {
    const frame = document.querySelector("#photo-workspace #photo-frame");
    if (!frame || swappedCurrent === undefined) return;
    const current = swappedCurrent;
    swappedCurrent = undefined;
    // htmx keeps the old classes until it settles: no fading meanwhile either.
    frame.classList.add("is-instant");
    frame.querySelectorAll(".photo-color").forEach((img) => img.toggleAttribute("data-current", img.id === current));
  });
  document.addEventListener("htmx:afterSettle", () => {
    const frame = document.querySelector("#photo-workspace #photo-frame.is-instant");
    if (frame) requestAnimationFrame(() => requestAnimationFrame(() => frame.classList.remove("is-instant")));
  });

  // The switch's choice goes with every request of the workspace about this photo; a
  // request for another photo's page does not take it along.
  document.addEventListener("htmx:configRequest", (event) => {
    const frame = document.querySelector("#photo-workspace [data-color-frame], #photo-immersive [data-color-frame]");
    const chosen = frame && rememberedDisplay(frame.dataset.photoId);
    if (!chosen) return;
    const elt = event.detail.elt;
    const target = event.detail.target;
    if (!(elt.closest && elt.closest("#photo-workspace, #photo-immersive")) && !(target && target.id === "photo-workspace")) return;
    const page = new URL(event.detail.path, window.location.href).pathname.match(/\/photos\/(\d+)\/$/);
    if (page && page[1] !== frame.dataset.photoId) return;
    event.detail.headers["X-Photo-Display"] = chosen;
  });

  // A reload keeps the choice too: the page opens on the preferred version, and the image
  // chosen earlier in the session replaces it without fading.
  function applyRememberedDisplay() {
    const frame = document.querySelector("#photo-workspace [data-color-frame], #photo-immersive [data-color-frame]");
    if (!frame || frame.classList.contains("is-variant-view")) return;
    const chosen = rememberedDisplay(frame.dataset.photoId);
    if (!chosen || chosen === shownVersion(frame) || (chosen !== "original" && !versionImage(frame, chosen))) return;
    const scope = frame.closest("#photo-workspace, #photo-immersive");
    frame.classList.add("is-instant");
    showVersion(scope, frame, chosen, null);
    requestAnimationFrame(() => requestAnimationFrame(() => frame.classList.remove("is-instant")));
  }

  // --- The version switch of every large photo (docs/spec/display.md) --------------------
  // [data-version-switch] is around the photo and says where each version is (data-src-,
  // data-srcset- and data-full- color/restored/original); the pill [data-version-next]
  // shows the next one on the same <img>. The choice is the photo page's (displayKey), so
  // every place that shows the photo during the session follows it. The photo page and the
  // immersive view hold all their images and keep their own control (showVersion).
  const kindsOf = (el) => (el.dataset.kinds || "original").split(" ");
  const capital = (kind) => kind.charAt(0).toUpperCase() + kind.slice(1);
  const versionUrl = (el, kind, what = "src") => el.dataset[what + capital(kind)] || "";
  const nextKind = (el, kind) => {
    const kinds = kindsOf(el);
    return kinds[(kinds.indexOf(kind) + 1) % kinds.length];
  };

  function paintPill(pill, kind, kinds) {
    if (!pill) return;
    const name = (each) => pill.dataset[`label${capital(each)}`];
    const next = kinds[(kinds.indexOf(kind) + 1) % kinds.length] || kind;
    pill.hidden = kinds.length < 2;
    pill.dataset.kind = kind;
    pill.classList.remove("loading");
    pill.querySelector("[data-version-label]").textContent = name(kind);
    pill.setAttribute("aria-label", pill.dataset.label.replace("%(now)s", name(kind)).replace("%(next)s", name(next)));
  }
  window.PhotoTag.paintVersionPill = paintPill; // visit.js

  // The new version over the old one, which fades out on top. Resolves to false if it could
  // not be loaded or another one was chosen meanwhile.
  function fadeTo(img, src, srcset) {
    const token = (img.versionToken || 0) + 1;
    img.versionToken = token;
    return new Promise((done) => {
      const next = new Image();
      next.onerror = () => done(false);
      next.onload = () => {
        if (img.versionToken !== token) { done(false); return; }
        if (!reducedMotion.matches && img.animate && img.offsetWidth) fadeOut(img);
        if (srcset) img.srcset = srcset;
        img.src = src;
        done(true);
      };
      if (srcset) { next.sizes = img.sizes; next.srcset = srcset; }
      next.src = src;
    });
  }
  window.PhotoTag.fadeTo = fadeTo; // visit.js

  function fadeOut(img) {
    const style = getComputedStyle(img);
    const ghost = img.cloneNode();
    [...ghost.attributes].forEach(({ name }) => { if (name === "id" || name.startsWith("data-")) ghost.removeAttribute(name); });
    ghost.alt = "";
    ghost.setAttribute("aria-hidden", "true");
    Object.assign(ghost.style, {
      position: "absolute", left: `${img.offsetLeft}px`, top: `${img.offsetTop}px`, right: "auto", bottom: "auto",
      width: `${img.offsetWidth}px`, height: `${img.offsetHeight}px`, maxWidth: "none", maxHeight: "none", margin: "0",
      objectFit: style.objectFit, objectPosition: style.objectPosition, pointerEvents: "none",
    });
    img.after(ghost);
    const gone = () => ghost.remove();
    ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 250, easing: "ease-in-out" }).finished.then(gone, gone);
  }

  function setVersion(el, kind, { instant = false } = {}) {
    if (!kindsOf(el).includes(kind)) return;
    if (el.hasAttribute("data-color-frame")) {
      const scope = el.closest("#photo-workspace, #photo-immersive");
      if (scope && (el.dataset.wanted || shownVersion(el)) !== kind && (kind === "original" || versionImage(el, kind))) showVersion(scope, el, kind, null);
      return;
    }
    if (el.dataset.kind === kind) return;
    const before = el.dataset.kind;
    el.dataset.kind = kind;
    const pill = el.querySelector("[data-version-next]");
    const zoom = el.querySelector("[data-compare-zoom]");
    paintPill(pill, kind, kindsOf(el));
    if (zoom) zoom.dataset.src = versionUrl(el, kind);
    const img = el.querySelector("[data-version-img]");
    if (!img) return;
    const src = versionUrl(el, kind);
    const srcset = versionUrl(el, kind, "srcset");
    if (instant) {
      img.versionToken = (img.versionToken || 0) + 1;
      img.srcset = srcset;
      img.src = src;
      return;
    }
    if (pill) pill.classList.add("loading");
    const token = (img.versionToken || 0) + 1;
    fadeTo(img, src, srcset).then((done) => {
      if (img.versionToken !== token) return; // switched again meanwhile
      if (pill) pill.classList.remove("loading");
      if (done) return;
      // It could not be loaded: the photo on screen is still the one from before.
      el.dataset.kind = before;
      paintPill(pill, before, kindsOf(el));
      if (zoom) zoom.dataset.src = versionUrl(el, before);
    });
  }

  function chooseVersion(el, kind) {
    setVersion(el, kind);
    rememberDisplay(el, kind);
  }

  // The rest of the places inside `root` that show the photo: the large ones switch and the
  // small ones (the gallery, lists, cards), which show the best version, ask for that one.
  // The ones that ask for a version by its own address stay as they are.
  function followVersion(root, id, kind, source) {
    root.querySelectorAll(`[data-version-switch][data-photo-id="${id}"]`).forEach((el) => {
      if (el === source || el.classList.contains("is-variant-view")) return;
      if (source || !(el.hasAttribute("data-color-frame") || el.hasAttribute("data-version-given"))) setVersion(el, kind, { instant: true });
    });
    const address = new RegExp(`(/photos/${id}/image/\\d+/)(?:(?:color|restored|original)/)?`, "g");
    root.querySelectorAll(`img[src*="/photos/${id}/image/"]`).forEach((img) => {
      if (!img.dataset.follows && /\/image\/\w+\/(color|restored|original)\//.test(img.getAttribute("src"))) return;
      if (img.dataset.follows === kind) return;
      img.dataset.follows = kind;
      ["srcset", "src"].forEach((name) => {
        const value = img.getAttribute(name);
        if (value) img.setAttribute(name, value.replace(address, `$1${kind}/`));
      });
    });
  }

  function applyChoices(root) {
    const prefix = displayKey("");
    let keys = [];
    try { keys = Object.keys(sessionStorage).filter((key) => key.startsWith(prefix)); } catch { /* private mode */ }
    keys.forEach((key) => {
      const id = key.slice(prefix.length);
      const kind = rememberedDisplay(id);
      if (/^\d+$/.test(id) && ["color", "restored", "original"].includes(kind)) followVersion(root, id, kind, null);
    });
  }
  ready(() => { applyChoices(document); applyRememberedDisplay(); });
  window.addEventListener("pageshow", (event) => { if (event.persisted) { applyChoices(document); applyRememberedDisplay(); } });
  document.addEventListener("htmx:load", (event) => { if (event.detail.elt.parentElement) applyChoices(event.detail.elt.parentElement); });

  document.addEventListener("click", (event) => {
    const pill = event.target.closest && event.target.closest("[data-version-next]");
    if (!pill) return;
    const el = pill.closest("[data-version-switch]");
    const inViewer = pill.closest("#photo-viewer");
    if (!el && !inViewer) return; // a visit has its own (visit.js)
    event.preventDefault();
    track("photo.version");
    if (inViewer) nextInViewer(pill);
    else chooseVersion(el, nextKind(el, el.dataset.kind));
  });

  // --- Flash messages fade out by themselves; tapping one closes it sooner -------------
  const MESSAGE_MS = { error: 10000, warning: 10000 };
  function scheduleMessages() {
    document.querySelectorAll(".messages .message:not([data-dismiss])").forEach((message) => {
      message.dataset.dismiss = "scheduled";
      const kind = [...message.classList].find((c) => c.startsWith("message-"));
      const close = () => {
        if (message.classList.contains("leaving")) return;
        message.classList.add("leaving");
        window.setTimeout(() => {
          message.remove(); // the box stays: #messages is updated out of band
        }, 250);
      };
      window.setTimeout(close, MESSAGE_MS[kind ? kind.slice(8) : ""] || 5000);
      message.addEventListener("click", close);
    });
  }
  ready(scheduleMessages);
  document.addEventListener("htmx:afterSettle", scheduleMessages);

  // --- Date proposal form ----------------------------------------------------------
  document.addEventListener("change", (event) => {
    if (!event.target.matches("[data-date-precision]")) return;
    const form = event.target.closest("form");
    const exact = event.target.value === "exact";
    form.querySelector('[data-date-field="year"]').hidden = exact;
    form.querySelector('[data-date-field="exact"]').hidden = !exact;
  });

  // --- Event proposal: «Otro…» reveals the field for the new event (reviewed by an admin) --
  // Events of persons (birthdays, weddings…): the type's data-subjects (1 or 2) swaps the
  // description for person fields, and the preview shows the name it will get.
  function syncEventForm(select) {
    const form = select.closest("form");
    const field = form.querySelector("[data-event-name]");
    if (field) {
      const isNew = select.value === "new";
      field.hidden = !isNew;
      field.querySelector("input").required = isNew;
      if (isNew && document.activeElement === select) field.querySelector("input").focus();
    }
    const option = select.selectedOptions[0];
    const subjects = Number((option && option.dataset.subjects) || 0);
    // A type without protagonists the photo already has: the new one replaces it.
    const replaces = form.querySelector("[data-event-replaces]");
    if (replaces) {
      const replaced = (option && option.dataset.replaces) || "";
      replaces.hidden = !replaced;
      replaces.textContent = replaced ? replaces.dataset.template.replace("%s", replaced) : "";
    }
    const description = form.querySelector("[data-event-description]");
    if (description) {
      description.hidden = subjects > 0;
      description.querySelector("input").disabled = subjects > 0;
    }
    form.querySelectorAll("[data-event-subject]").forEach((subject) => {
      const position = Number(subject.dataset.eventSubject);
      const shown = position <= subjects;
      subject.hidden = !shown;
      subject.querySelectorAll("input").forEach((input) => { input.disabled = !shown; });
      subject.querySelector("input[type=text]").required = shown;
      const label = subject.querySelector("label");
      label.textContent = subjects === 1 ? label.dataset.labelOne : label.dataset.labelTwo;
    });
    updateEventPreview(form);
  }

  function updateEventPreview(form) {
    const preview = form.querySelector("[data-event-preview]");
    const select = form.querySelector("select[data-event-type]");
    if (!preview || !select) return;
    const option = select.selectedOptions[0];
    const subjects = Number((option && option.dataset.subjects) || 0);
    // A namesake shows how many photos it has («María · 12 fotos»), as in the list.
    // Read here: this runs when the page loads, before the combobox code is set up.
    let people = [];
    try { people = JSON.parse((document.getElementById("people-data") || {}).textContent || "[]"); } catch (error) { people = []; }
    people.forEach((item) => { item.shownKey = nameKey(item.shown || item.name); });
    const texts = document.getElementById("combobox-texts");
    const photosText = (count) => {
      const template = texts && texts.dataset[count === 1 ? "onePhoto" : "photos"];
      return template ? template.replace("%s", String(count)) : String(count);
    };
    const names = [...form.querySelectorAll("[data-event-subject]:not([hidden])")]
      .map((subject) => {
        const name = normalizeName(subject.querySelector("input[type=text]").value);
        const id = (subject.querySelector('input[name$="_id"]') || {}).value;
        const person = name && id && people.find((item) => String(item.id) === id);
        const namesakes = person ? people.filter((item) => item.shownKey === person.shownKey).length : 0;
        return namesakes > 1 ? `${name} · ${photosText(person.photos || 0)}` : name;
      })
      .filter(Boolean);
    preview.hidden = !subjects || names.length !== subjects;
    preview.textContent = preview.hidden ? "" : `${option.dataset.name} de ${names.join(" y ")}`;
  }

  document.addEventListener("change", (event) => {
    if (event.target.matches("select[data-event-type]")) syncEventForm(event.target);
  });
  document.addEventListener("input", (event) => {
    const subject = event.target.closest && event.target.closest("[data-event-subject]");
    if (subject) updateEventPreview(subject.closest("form"));
  });

  // Without JS the field stays visible; with JS it only shows for «Otro…».
  function initEventForms(root) {
    // Only the selects: batch suggestions carry data-event-type too (the value they fill).
    root.querySelectorAll("select[data-event-type]").forEach(syncEventForm);
  }
  ready(() => initEventForms(document));

  // Song sheet (docs/spec/music-tags.md): «Quitar filtros» unticks every tag chip.
  document.addEventListener("click", (event) => {
    const clear = event.target.closest("[data-clear-music-tags]");
    if (!clear) return;
    const group = clear.closest(".music-tag-filter");
    group.querySelectorAll('input[name="tag"]').forEach((input) => { input.checked = false; });
    group.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // «Eventos sin protagonistas» (Administración): one sheet for every row. «Elegir personas»
  // fills it with that event (type, description) and empty protagonist fields.
  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-link-type]");
    const form = opener && document.querySelector("[data-link-form]");
    if (!form) return;
    form.querySelector('[name="d"]').value = opener.dataset.linkDescription;
    const select = form.querySelector("select[data-event-type]");
    const option = select.querySelector("option");
    option.value = opener.dataset.linkType;
    option.dataset.subjects = opener.dataset.linkSubjects;
    option.dataset.name = opener.dataset.linkName;
    select.value = option.value;
    const title = document.querySelector("[data-link-title]");
    if (title) title.textContent = opener.dataset.linkDescription;
    form.querySelectorAll("[data-person-combobox]").forEach((input) => {
      input.value = "";
      setPersonFields(input, "", "");
    });
    syncEventForm(select);
  });
  document.addEventListener("htmx:afterSwap", (event) => initEventForms(event.target));

  // Opening a sheet on one of its blocks (data-sheet-focus, ?section=): a field gets the
  // focus, a <details> opens, and the sheet scrolls to it (person-page-redesign.md, 2).
  function focusInSheet(target) {
    if (!target) return;
    if (target.tagName === "DETAILS") target.open = true;
    target.scrollIntoView({ block: "start" });
    if (target.matches("input, select, textarea, button")) target.focus({ preventScroll: true });
  }
  // Sheets marked data-autoopen (the person page after saving) open by themselves, on the
  // block that was saved (data-autoopen-section).
  function openAutoSheets() {
    document.querySelectorAll("dialog[data-autoopen]:not([open])").forEach((dialog) => {
      dialog.removeAttribute("data-autoopen");
      if (typeof dialog.showModal === "function") dialog.showModal();
      const section = dialog.dataset.autoopenSection;
      if (section) focusInSheet(dialog.querySelector(`[id="${CSS.escape(section)}"]`));
    });
  }
  ready(openAutoSheets);
  document.addEventListener("htmx:afterSettle", openAutoSheets);

  // Relationship sheet: the activity field only for "activity mate" (visible without JS).
  function syncRelationForm(select) {
    // «Lo crio» / «Criado por»: what it means, under the picker (family-tree.md).
    const hint = select.closest("form").querySelector("[data-relation-guardian-hint]");
    if (hint) hint.hidden = !["guardian", "ward"].includes(select.value);
    const field = select.closest("form").querySelector("[data-relation-activity]");
    if (!field) return;
    const needed = select.value === "activity_mate";
    field.hidden = !needed;
    field.querySelector("input").required = needed;
  }
  // «Madre», «Tía»… once the person chosen has a sex; «La crio» agrees with the person of
  // the page instead (family-tree.md). The value sent is still the role.
  function genderRoles(form, personId) {
    const select = form && form.querySelector("[data-relation-role]");
    if (!select) return;
    const chosen = personId ? comboboxItems("people").find((item) => String(item.id) === String(personId)) : null;
    const otherSex = (chosen && chosen.sex) || "";
    select.querySelectorAll("option[data-generic]").forEach((option) => {
      const sex = option.dataset.agrees === "subject" ? (chosen ? select.dataset.subjectSex : "") : otherSex;
      option.textContent = option.dataset[sex] || option.dataset.generic;
    });
  }
  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-relation-role]")) syncRelationForm(event.target);
  });
  function initRelationForms(root) {
    root.querySelectorAll("[data-relation-role]").forEach(syncRelationForm);
  }
  ready(() => initRelationForms(document));
  document.addEventListener("htmx:afterSwap", () => initRelationForms(document));

  // --- Keyboard navigation on desktop ----------------------------------------------
  document.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.target.closest("input, select, textarea, [contenteditable], dialog, [role=\"tab\"]")) return;
    const frame = document.querySelector(".photo-frame");
    if (!frame) return;
    if (event.key === "Escape") cancelDraw();
    const url = event.key === "ArrowRight" ? frame.dataset.nextUrl
      : event.key === "ArrowLeft" ? frame.dataset.prevUrl : null;
    if (url) window.location.href = url;
  });

  // --- Autocomplete of persons and locations (accent-insensitive, prefers existing) ---
  // Persons: <input data-person-combobox>, data in #people-data ({name, shown, nicknames,
  // avatar}; `name` is the value sent). Locations: <input data-combobox="locations">,
  // data in #locations-data ({name}), kept as typed instead of normalized as a name.
  const COMBOBOX = "[data-person-combobox], [data-combobox]";
  const comboboxCache = {};
  function comboboxSource(input) { return input.dataset.combobox || "people"; }
  function comboboxItems(source) {
    // Not kept while empty: the data may come later in a sheet loaded with HTMX.
    if (comboboxCache[source] && comboboxCache[source].length) return comboboxCache[source];
    const data = document.getElementById(`${source}-data`);
    let items = [];
    try { items = data ? JSON.parse(data.textContent) : []; } catch (error) { items = []; }
    items.forEach((item) => { item.key = nameKey(item.name); item.shownKey = nameKey(item.shown || item.name); });
    comboboxCache[source] = items;
    return items;
  }
  function comboboxNormalize(input, value) {
    return comboboxSource(input) === "people" ? normalizeName(value) : String(value).replace(/\s+/g, " ").trim();
  }
  // How an item matches: by its name (or shown name), by a nickname, or not at all.
  function comboboxMatch(query, item) {
    if (looseMatch(query, `${item.name} ${item.shown || ""}`)) return { item, hint: "" };
    const nickname = (item.nicknames || []).find((text) => looseMatch(query, text));
    return nickname ? { item, hint: nickname } : null;
  }

  function comboboxList(input) { return document.getElementById(input.getAttribute("aria-controls")); }

  function closeCombobox(input) {
    const list = comboboxList(input);
    if (list) { list.hidden = true; list.innerHTML = ""; }
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function renderCombobox(input) {
    const list = comboboxList(input);
    const query = nameKey(input.value);
    if (!list || !query) { closeCombobox(input); return; }
    const source = comboboxSource(input);
    const items = comboboxItems(source);
    const startsWith = (m) => m.item.key.startsWith(query) || m.item.shownKey.startsWith(query);
    const matches = items
      .map((item) => comboboxMatch(query, item))
      .filter(Boolean)
      .sort((a, b) => Number(!startsWith(a)) - Number(!startsWith(b)) || a.item.shownKey.localeCompare(b.item.shownKey))
      .slice(0, 8);
    list.innerHTML = "";
    const add = (label, value, avatar, extraClass) => {
      const option = document.createElement("li");
      option.className = `combobox-option${extraClass ? " " + extraClass : ""}`;
      option.id = `${list.id}-${list.children.length}`;
      option.setAttribute("role", "option");
      option.dataset.value = value;
      if (avatar === null) {
        // Locations: no picture.
      } else if (avatar) {
        const img = document.createElement("img");
        img.src = avatar; img.alt = ""; img.loading = "lazy";
        option.appendChild(img);
      } else {
        const initial = document.createElement("span");
        initial.className = "avatar-mini";
        initial.setAttribute("aria-hidden", "true");
        initial.textContent = value.slice(0, 1).toUpperCase();
        option.appendChild(initial);
      }
      const text = document.createElement("span");
      text.textContent = label;
      option.appendChild(text);
      list.appendChild(option);
      return option;
    };
    const avatars = source === "people";
    const texts = document.getElementById("combobox-texts");
    const text = (name, value) => (texts && texts.dataset[name] ? texts.dataset[name].replace("%s", value) : value);
    // Names repeat in a family: namesakes in the list show how many photos each one has.
    const shownCount = {};
    matches.forEach(({ item }) => { shownCount[item.shownKey] = (shownCount[item.shownKey] || 0) + 1; });
    matches.forEach(({ item, hint }) => {
      let label = (item.pet ? "🐾 " : "") + (item.shown || item.name) + (hint ? ` · ${hint}` : "");
      if (avatars && shownCount[item.shownKey] > 1) {
        label += ` · ${item.photos === 1 ? text("onePhoto", "1") : text("photos", String(item.photos || 0))}`;
      }
      const option = add(label, item.name, avatars ? item.avatar : null);
      if (item.id) option.dataset.personId = item.id;
    });
    const normalized = comboboxNormalize(input, input.value);
    const exists = normalized && items.some((item) => item.key === nameKey(normalized));
    // Only persons already in the catalogue (a story's teller and mentions).
    const existingOnly = "personMulti" in input.dataset || "personExisting" in input.dataset;
    if (existingOnly) {
      // nothing to create
    } else if (normalized && !exists) {
      const template = document.getElementById("combobox-create-template");
      const label = template ? template.textContent.replace("%s", normalized) : normalized;
      add(label, normalized, avatars ? "" : null, "create");
    } else if (exists && avatars) {
      // Someone else with the same name: a new person on purpose.
      add(text("namesake", normalized), normalized, "", "create").dataset.newPerson = "1";
    }
    list.hidden = list.children.length === 0;
    input.setAttribute("aria-expanded", list.hidden ? "false" : "true");
  }

  function moveComboboxSelection(input, step) {
    const list = comboboxList(input);
    if (!list || list.hidden) return;
    const options = [...list.querySelectorAll('[role="option"]:not([hidden])')];
    if (!options.length) return;
    const current = options.findIndex((o) => o.getAttribute("aria-selected") === "true");
    const next = (current + step + options.length) % options.length;
    options.forEach((o, i) => o.setAttribute("aria-selected", i === next ? "true" : "false"));
    input.setAttribute("aria-activedescendant", options[next].id);
    options[next].scrollIntoView({ block: "nearest" });
  }

  // The person chosen travels as `person_id` (names repeat), or `new_person` for a namesake
  // created on purpose; typing again forgets both. With data-person-field="subject1" (two
  // persons in one form, a wedding) they are `subject1_id` and `subject1_new`.
  function setPersonFields(input, personId, newPerson) {
    if (!input.form || comboboxSource(input) !== "people") return;
    const prefix = input.dataset.personField;
    const names = prefix ? [`${prefix}_id`, `${prefix}_new`] : ["person_id", "new_person"];
    [[names[0], personId], [names[1], newPerson]].forEach(([name, value]) => {
      let field = input.form.querySelector(`input[type="hidden"][name="${name}"]`);
      if (!field && value) {
        field = document.createElement("input");
        field.type = "hidden"; field.name = name;
        input.form.appendChild(field);
      }
      if (field) field.value = value;
    });
    genderRoles(input.form, personId);
  }

  // data-person-multi (persons a story mentions): each choice becomes a removable chip with
  // a hidden «persons» input, and the field empties for the next one.
  function addPersonChip(input, option) {
    const list = input.closest("fieldset").querySelector("[data-person-chips]");
    const id = option.dataset.personId;
    // data-person-max: an optional maximum of chips.
    const max = Number(input.dataset.personMax || 0);
    const full = max && list && list.querySelectorAll("li").length >= max;
    if (list && id && !full && !list.querySelector(`input[name="persons"][value="${id}"]`)) {
      const item = document.createElement("li");
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip selected";
      chip.dataset.chipRemove = "";
      const hidden = document.createElement("input");
      hidden.type = "hidden"; hidden.name = "persons"; hidden.value = id;
      chip.append(hidden, document.createTextNode(option.dataset.value));
      const close = (input.closest("dialog") || document).querySelector("template[data-chip-close]")
        || document.querySelector("#story-chip-close");
      if (close) chip.insertAdjacentHTML("beforeend", close.innerHTML);
      item.appendChild(chip);
      list.appendChild(item);
      if (input.form) input.form.dispatchEvent(new CustomEvent("persons-changed", { bubbles: true }));
    }
    input.value = "";
    closeCombobox(input);
    input.focus();
  }
  document.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-chip-remove]");
    if (!chip) return;
    const form = chip.closest("form");
    chip.closest("li").remove();
    if (form) form.dispatchEvent(new CustomEvent("persons-changed", { bubbles: true }));
  });

  function chooseOption(input, option) {
    if ("eventCombobox" in input.dataset) { chooseEventOption(input, option); return; }
    if ("personMulti" in input.dataset) { addPersonChip(input, option); return; }
    input.value = option.dataset.value;
    setPersonFields(input, option.dataset.personId || "", option.dataset.newPerson || "");
    closeCombobox(input);
    input.focus();
    const subject = input.closest("[data-event-subject]");
    if (subject) updateEventPreview(subject.closest("form"));
    // Galería → Anécdotas, «De…»: the anecdotes of the person chosen.
    const filter = input.closest("[data-anecdote-person-filter]");
    if (filter && option.dataset.personId) {
      filter.querySelector("[data-person-value]").value = option.dataset.personId;
      filter.submit();
    }
  }

  document.addEventListener("input", (event) => {
    if (event.target.matches(COMBOBOX)) {
      setPersonFields(event.target, "", "");
      renderCombobox(event.target);
    }
  });

  document.addEventListener("keydown", (event) => {
    const input = event.target;
    if (!input.matches || !input.matches(COMBOBOX)) return;
    if (event.key === "ArrowDown") { event.preventDefault(); moveComboboxSelection(input, 1); }
    else if (event.key === "ArrowUp") { event.preventDefault(); moveComboboxSelection(input, -1); }
    else if (event.key === "Escape") closeCombobox(input);
    else if (event.key === "Enter") {
      const list = comboboxList(input);
      const selected = list && !list.hidden && list.querySelector('[aria-selected="true"]');
      if (selected) { event.preventDefault(); chooseOption(input, selected); }
    }
  });

  // Choose on the option's own click. Choosing on pointerdown closed the list at once and
  // the click then landed on whatever was underneath (a vote or reject button).
  // pointerdown only keeps the focus in the input, so the list stays open until then.
  document.addEventListener("pointerdown", (event) => {
    if (event.target.closest(".combobox-option")) event.preventDefault();
  });
  document.addEventListener("click", (event) => {
    const option = event.target.closest(".combobox-option");
    if (!option) return;
    event.preventDefault();
    event.stopPropagation();
    const input = document.querySelector(`[aria-controls="${option.parentElement.id}"]`);
    if (input) chooseOption(input, option);
  });

  document.addEventListener("focusout", (event) => {
    if (event.target.matches && event.target.matches(COMBOBOX)) {
      window.setTimeout(() => closeCombobox(event.target), 150);
    }
  });

  // --- Existing events in the description box of the event forms (_event_description.html) ---
  // The server sends the events of the chosen type, in their order, as rows of the list
  // (event_search.py); here they are filtered and one is taken with its exact description, so
  // the photo joins that event. Typing something else is still a new event.
  const EVENT_COMBOBOX = "[data-event-combobox]";
  const EVENT_OPTIONS = 8; // rows shown while typing
  const eventRows = (input) => [...comboboxList(input).querySelectorAll("[data-option-label]")];
  const eventTypeOf = (input) => {
    const select = input.form && input.form.querySelector("select[data-event-type]");
    return select && /^\d+$/.test(select.value) ? select.value : "";
  };
  // Mirrors event_key (catalog/models.py): the same event, any case and spacing.
  const eventKey = (value) => String(value).split(/\s+/).filter(Boolean).join(" ").toLowerCase();

  function closeEventOptions(input) {
    const list = comboboxList(input);
    if (list) list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  // `all`: every event, whatever the box says (opening it on an event already chosen).
  function renderEventOptions(input, all) {
    const list = comboboxList(input);
    if (!eventTypeOf(input)) { closeEventOptions(input); return; }
    const query = nameKey(input.value);
    const rows = eventRows(input);
    const same = rows.some((row) => nameKey(row.dataset.optionLabel) === query);
    const filter = query && !(all && same);
    let shown = 0;
    rows.forEach((row) => {
      row.hidden = !!filter && (shown >= EVENT_OPTIONS || !looseMatch(query, row.dataset.optionLabel));
      if (!row.hidden) shown += 1;
    });
    const title = list.querySelector("[data-suggested-title]");
    if (title) title.hidden = !rows.some((row) => "suggested" in row.dataset && !row.hidden);
    list.querySelectorAll("[data-event-create]").forEach((row) => row.remove());
    if (query && !same) {
      const text = input.value.replace(/\s+/g, " ").trim();
      const create = document.createElement("li");
      create.className = "combobox-option create";
      create.id = `${list.id}-create`;
      create.setAttribute("role", "option");
      create.dataset.eventCreate = text;
      const label = document.createElement("span");
      label.textContent = input.dataset.createLabel.replace("%s", () => text);
      create.appendChild(label);
      list.appendChild(create);
      shown += 1;
    }
    list.querySelectorAll('[role="option"]').forEach((row) => row.setAttribute("aria-selected", "false"));
    input.removeAttribute("aria-activedescendant");
    list.hidden = shown === 0;
    list.scrollTop = 0;
    input.setAttribute("aria-expanded", list.hidden ? "false" : "true");
    // Just opened (not while typing): not left below the fold or behind the sheet's buttons.
    if (all && !list.hidden) list.scrollIntoView({ block: "nearest" });
  }

  // «Este evento es de 1992 y la foto es de 1985»: a notice, it can be saved anyway.
  function syncEventWarning(input) {
    const warning = input.closest("[data-event-description]").querySelector("[data-event-year-warning]");
    const key = eventKey(input.value);
    const row = key && eventRows(input).find((item) => item.dataset.key === key);
    warning.textContent = (row && row.dataset.yearWarning) || "";
    warning.hidden = !warning.textContent;
  }

  function openEventOptions(input) {
    const list = comboboxList(input);
    if (!eventTypeOf(input)) return;
    // Not loaded yet for this type: «Cambiar» opens with its type already chosen.
    if (list.dataset.loadedType !== eventTypeOf(input)) window.htmx.trigger(list, "event-options");
    else renderEventOptions(input, true);
  }

  function chooseEventOption(input, option) {
    if (option.dataset.eventCreate) input.value = option.dataset.eventCreate;
    else {
      input.value = option.dataset.optionLabel; // verbatim: the same event
      track("event.pick_existing");
    }
    syncEventWarning(input);
    input.focus();
    closeEventOptions(input);
  }

  document.addEventListener("htmx:afterSwap", (event) => {
    const list = event.target;
    if (!list.matches || !list.matches(".event-options")) return;
    const input = document.querySelector(`[aria-controls="${list.id}"]`);
    if (!input) return;
    list.dataset.loadedType = eventTypeOf(input);
    eventRows(input).forEach((row, index) => { row.id = `${list.id}-${index}`; });
    syncEventWarning(input);
    if (document.activeElement === input) renderEventOptions(input, true);
  });
  document.addEventListener("change", (event) => {
    if (event.target.matches("select[data-event-type]")) {
      const input = event.target.form && event.target.form.querySelector(EVENT_COMBOBOX);
      if (!input) return;
      const list = comboboxList(input); // the rows of the other type
      list.innerHTML = "";
      delete list.dataset.loadedType;
      closeEventOptions(input);
      syncEventWarning(input);
    } else if (event.target.matches(EVENT_COMBOBOX)) syncEventWarning(event.target);
  });
  document.addEventListener("focusin", (event) => {
    if (event.target.matches(EVENT_COMBOBOX) && comboboxList(event.target).hidden) openEventOptions(event.target);
  });
  document.addEventListener("click", (event) => {
    // Already focused with the list closed (just after choosing): a tap opens it again.
    if (event.target.matches(EVENT_COMBOBOX) && comboboxList(event.target).hidden) openEventOptions(event.target);
  });
  document.addEventListener("input", (event) => {
    if (!event.target.matches(EVENT_COMBOBOX)) return;
    renderEventOptions(event.target, false);
    syncEventWarning(event.target);
  });
  document.addEventListener("keydown", (event) => {
    const input = event.target;
    if (!input.matches || !input.matches(EVENT_COMBOBOX)) return;
    const list = comboboxList(input);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.hidden) openEventOptions(input);
      moveComboboxSelection(input, event.key === "ArrowDown" ? 1 : -1);
    } else if (event.key === "Escape" && !list.hidden) {
      event.preventDefault(); // closes the list, not the sheet it is in
      closeEventOptions(input);
    } else if (event.key === "Enter" && !list.hidden) {
      const selected = list.querySelector('[aria-selected="true"]');
      if (selected) { event.preventDefault(); chooseEventOption(input, selected); }
    }
  });
  // In a sheet the list pushes what is below: closing it between pressing and releasing
  // «Guardar» would move the button away, so it waits for the release.
  let pointerIsDown = false;
  document.addEventListener("pointerdown", () => { pointerIsDown = true; }, true);
  ["pointerup", "pointercancel"].forEach((type) => document.addEventListener(type, () => { pointerIsDown = false; }, true));
  document.addEventListener("focusout", (event) => {
    if (!event.target.matches || !event.target.matches(EVENT_COMBOBOX)) return;
    const input = event.target;
    const close = () => window.setTimeout(() => {
      if (document.activeElement !== input) closeEventOptions(input);
    }, 150);
    if (pointerIsDown) document.addEventListener("pointerup", close, { once: true });
    else close();
  });

  // Normalize the name before sending ("adri" → "Adri"); the server does it too.
  document.addEventListener("submit", (event) => {
    const inputs = event.target.querySelectorAll ? event.target.querySelectorAll(COMBOBOX) : [];
    inputs.forEach((input) => { input.value = comboboxNormalize(input, input.value); });
  }, true);

  // --- Gallery filter sheets ---------------------------------------------------------
  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-open-sheet]");
    if (opener) {
      const sheet = document.getElementById(opener.dataset.openSheet);
      // A button whose dialog is not on the page does nothing (photo-view-edit-redesign.md 1.2).
      if (!sheet) {
        console.warn(`data-open-sheet: no #${opener.dataset.openSheet} on this page`);
        return;
      }
      // Opened from a menu: the menu closes behind the sheet. A panel of the photo
      // (events: «Cambiar», «Añadir evento») stays open.
      const menu = opener.closest("details[open]:not(.panel)");
      if (menu) menu.removeAttribute("open");
      if (sheet && typeof sheet.showModal === "function") sheet.showModal();
      // A nickname chip: straight to «Apodos»; «Añadir relación»: the form, open.
      const field = opener.dataset.sheetFocus && document.getElementById(opener.dataset.sheetFocus);
      if (field) focusInSheet(field);
      return;
    }
    // Tapping the backdrop closes sheets and the confirmation dialog.
    const dialog = event.target;
    if (dialog.tagName === "DIALOG" && dialog.open && !dialog.classList.contains("viewer")) {
      const r = dialog.getBoundingClientRect();
      const inside = event.clientX >= r.left && event.clientX <= r.right && event.clientY >= r.top && event.clientY <= r.bottom;
      if (!inside && !(dialog.id === "anecdote-player" && holdForAfter(dialog))) dialog.close("cancel");
    }
  });

  document.addEventListener("input", (event) => {
    if (!event.target.matches("[data-sheet-search]")) return;
    const query = nameKey(event.target.value);
    event.target.closest("dialog, [data-search-scope]").querySelectorAll("[data-option-label]").forEach((item) => {
      item.hidden = !!query && !looseMatch(query, item.dataset.optionLabel);
    });
  });

  // Range inputs show their value next to the label (colour intensity), in the page's locale.
  document.addEventListener("input", (event) => {
    if (!event.target.matches("[data-range-value]")) return;
    const output = event.target.closest("form").querySelector("[data-range-output]");
    if (output) output.textContent = Number(event.target.value).toLocaleString(document.documentElement.lang || undefined);
  });

  // --- Sharing photos (device share sheet, or download as a fallback) -------------------
  // Files are fetched first; if that takes long enough for the browser to drop the tap's
  // "user activation", sharing is refused, so the button turns into "Share now" and the
  // second tap shares the files that are already downloaded.
  const preparedShares = new WeakMap();

  async function photoFiles(ids, fileUrl) {
    return Promise.all(ids.map(async (id) => {
      // no-cache: a cached copy may predate a veto (faces blurred for this user). `fileUrl`:
      // another version of a single photo (its clean download), instead of the original.
      const response = await fetch(fileUrl || `/photos/${id}/image/full/`, { credentials: "same-origin", cache: "no-cache" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return new File([await response.blob()], `PhotoTag-${id}.jpg`, { type: "image/jpeg" });
    }));
  }

  function canShareFiles() {
    if (!navigator.canShare || !window.File) return false;
    try {
      return navigator.canShare({ files: [new File([""], "x.jpg", { type: "image/jpeg" })] });
    } catch (error) {
      return false;
    }
  }

  function logShare(url, ids) {
    const body = new URLSearchParams({ ids: ids.join(",") });
    fetch(url, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrfToken() }, body }).catch(() => {});
  }

  async function sharePhotos(button, ids, downloadUrl, logUrl, fileUrl) {
    if (!ids.length) return;
    if (!canShareFiles()) {
      window.location.href = downloadUrl; // desktop browsers: JPEG or ZIP download
      return;
    }
    const label = button.querySelector("span");
    const originalText = label ? label.textContent : "";
    const key = `${ids.join(",")}|${fileUrl || ""}`;
    let files = preparedShares.get(button);
    if (!files || files.key !== key) {
      button.disabled = true;
      try {
        files = await photoFiles(ids, fileUrl);
        files.key = key;
        preparedShares.set(button, files);
      } catch (error) {
        button.disabled = false;
        window.location.href = downloadUrl;
        return;
      }
      button.disabled = false;
    }
    try {
      await navigator.share({ files });
      logShare(logUrl, ids);
      preparedShares.delete(button);
      button.classList.remove("ready");
      if (label) label.textContent = originalText;
    } catch (error) {
      if (error.name === "NotAllowedError") {
        // Files are ready now: the next tap shares them straight away.
        const holder = button.closest("[data-ready-text]");
        const ready = button.dataset.readyText || (holder && holder.dataset.readyText) || "";
        if (label) label.textContent = ready;
        else if (ready) { button.title = ready; button.setAttribute("aria-label", ready); }
        button.classList.add("ready");
      } else if (error.name !== "AbortError") {
        window.location.href = downloadUrl;
      }
    }
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-share-photos]");
    if (!button) return;
    sharePhotos(button, [button.dataset.sharePhotos], button.dataset.downloadUrl, button.dataset.logUrl);
  });

  // --- Gallery: blocks loaded near the screen and freed far from it ----------------------
  // Like Google Photos: the page only has the skeleton (one empty section per block with
  // the sum of its aspect ratios); blocks within ~2 screens are fetched and those beyond
  // ~4 screens are emptied, keeping their measured height so the scroll never jumps.
  let gallery = null;
  const GALLERY_ANCHOR_KEY = "phototag:gallery-anchor";

  function galleryBase(href) {
    const url = new URL(href, window.location.href);
    url.searchParams.delete("anchor");
    url.searchParams.delete("focus");
    return url.pathname + url.search;
  }

  // {base, photo, top, depth}: the gallery a photo was opened from, the photo shown now
  // (the last one viewed), its height on screen when it was opened, and how many history
  // entries back that gallery is (docs/spec/screens.md, «Volver desde una foto»).
  function galleryEntry() {
    try { return JSON.parse(sessionStorage.getItem(GALLERY_ANCHOR_KEY) || "null"); } catch (error) { return null; }
  }

  function saveGalleryEntry(entry) {
    try { sessionStorage.setItem(GALLERY_ANCHOR_KEY, JSON.stringify(entry)); } catch (error) { /* private mode */ }
  }

  // A brief outline on the photo the user comes back to.
  function markGalleryItem(item) {
    item.classList.remove("jitem-focus");
    void item.offsetWidth; // restart the fade when it lands twice
    item.classList.add("jitem-focus");
    window.setTimeout(() => item.classList.remove("jitem-focus"), 1200);
  }

  // Put photo `id` on screen: at `top` if known (where it was when opened), else centred.
  // False when that photo is not in the page.
  function landOnGalleryPhoto(root, id, top) {
    const item = id && root.querySelector(`.jitem[data-photo-id="${CSS.escape(String(id))}"]`);
    if (!item) return false;
    if ("scrollRestoration" in history) history.scrollRestoration = "manual";
    window.requestAnimationFrame(() => {
      const rect = item.getBoundingClientRect();
      const offset = typeof top === "number" ? rect.top - top : rect.top + rect.height / 2 - (window.innerHeight || 800) / 2;
      window.scrollBy(0, offset);
      markGalleryItem(item);
    });
    return true;
  }

  // The same gallery opened around a photo (?focus=), when the page in the history does
  // not have it (the last photo viewed is in a block that is not loaded).
  function galleryFocusUrl(id) {
    const url = new URL(window.location.href);
    url.searchParams.delete("anchor");
    url.searchParams.set("focus", id);
    return url.pathname + url.search;
  }

  function initGallery(root) {
    if (!root || root.dataset.ready) return;
    root.dataset.ready = "1";
    const blocks = [...root.querySelectorAll(".gallery-block")];
    if (!blocks.length) { gallery = null; return; }
    const GAP = 3, MAX_IN_FLIGHT = 2;
    const queue = new Set();
    let inFlight = 0;
    let factor = 1; // learnt from loaded blocks: real height / estimate
    const samples = [];
    const viewport = () => window.innerHeight || 800;
    const isLoaded = (block) => block.hasAttribute("data-loaded");

    function estimate(block) {
      const width = root.clientWidth || 360;
      const row = currentRowHeight();
      const rows = Math.max(1, Math.ceil(((Number(block.dataset.ratio) || 1) * row) / width));
      return Math.round(rows * (row + GAP) * factor);
    }

    function reserve(block) {
      if (isLoaded(block)) { block.style.minHeight = ""; return; }
      block.style.minHeight = `${block.dataset.measured ? Number(block.dataset.measured) : estimate(block)}px`;
    }

    // The first block that starts on screen (below the top bar): whatever
    // grows above it, including a block half hidden at the top, is compensated.
    function screenAnchor() {
      const line = 80;
      // Blocks only: section titles are sticky and stay put while things move.
      return blocks.find((block) => block.getBoundingClientRect().top >= line)
        || blocks.find((block) => block.getBoundingClientRect().bottom > line) || null;
    }

    function distance(block) {
      const rect = block.getBoundingClientRect();
      if (rect.bottom < 0) return -rect.bottom;
      if (rect.top > viewport()) return rect.top - viewport();
      return 0;
    }

    function pump() {
      while (inFlight < MAX_IN_FLIGHT && queue.size) {
        const next = [...queue].sort((a, b) => distance(a) - distance(b))[0];
        queue.delete(next);
        if (!next.isConnected || isLoaded(next) || distance(next) > viewport() * 3) continue;
        load(next);
      }
    }

    function load(block) {
      if (isLoaded(block) || block.dataset.loading) return;
      block.dataset.loading = "1";
      inFlight += 1;
      fetch(root.dataset.blockUrl + block.dataset.block, { headers: { "HX-Request": "true" }, credentials: "same-origin" })
        .then((response) => (response.ok ? response.text() : Promise.reject(response.status)))
        .then((html) => {
          // Keep what is on screen in place while a block above it grows or shrinks.
          const anchor = screenAnchor();
          const anchorTop = anchor ? anchor.getBoundingClientRect().top : 0;
          const estimated = block.dataset.measured ? 0 : block.offsetHeight / factor;
          block.innerHTML = html;
          block.setAttribute("data-loaded", "");
          block.style.minHeight = "";
          if (anchor && anchor !== block) window.scrollBy(0, anchor.getBoundingClientRect().top - anchorTop);
          if (estimated) learn(block.offsetHeight / estimated);
          if (distance(block) > viewport() * 4) unload(block); // went far while loading
          renderSelection();
          scheduleRail();
          settleJump();
        })
        .catch(() => {})
        .finally(() => {
          delete block.dataset.loading;
          inFlight -= 1;
          pump();
        });
    }

    // Better estimates for blocks not loaded yet, only below the screen: nothing visible moves.
    function learn(ratio) {
      samples.push(ratio);
      if (samples.length > 12) samples.shift();
      factor = samples.reduce((a, b) => a + b, 0) / samples.length;
      blocks.forEach((block) => {
        if (!isLoaded(block) && !block.dataset.measured && block.getBoundingClientRect().top > viewport()) reserve(block);
      });
    }

    // After a fast scroll: free what ended up far and fetch what ended up near (the
    // observers only report edge crossings, and the queue skipped blocks passed by).
    function sweep() {
      blocks.forEach((block) => {
        if (isLoaded(block) && distance(block) > viewport() * 4) unload(block);
        else if (!isLoaded(block) && distance(block) <= viewport() * 2) queue.add(block);
      });
      pump();
    }
    let sweepTimer = null;
    window.addEventListener("scroll", () => {
      window.clearTimeout(sweepTimer);
      sweepTimer = window.setTimeout(() => { if (root.isConnected) sweep(); }, 250);
    }, { passive: true });

    function unload(block) {
      if (!isLoaded(block)) return;
      const height = block.offsetHeight;
      block.dataset.measured = String(height);
      block.style.minHeight = `${height}px`;
      block.innerHTML = ""; // the images go: the browser frees their memory
      block.removeAttribute("data-loaded");
    }

    // Placeholders follow the width and the row height; keep the top item in place.
    function relayout(keepAnchor = true) {
      const probe = keepAnchor && document.elementFromPoint(root.getBoundingClientRect().left + 10, 90);
      const anchor = probe && probe.closest ? probe.closest(".gallery-block, .gallery-section-title") : null;
      const before = anchor ? anchor.getBoundingClientRect().top : 0;
      blocks.forEach((block) => { delete block.dataset.measured; reserve(block); });
      if (anchor) window.scrollBy(0, anchor.getBoundingClientRect().top - before);
      scheduleRail();
    }

    blocks.forEach(reserve);
    const near = new IntersectionObserver((entries) => {
      entries.forEach((entry) => { if (entry.isIntersecting) queue.add(entry.target); else queue.delete(entry.target); });
      pump();
    }, { rootMargin: "200% 0px" });
    const far = new IntersectionObserver((entries) => {
      entries.forEach((entry) => { if (!entry.isIntersecting) unload(entry.target); });
    }, { rootMargin: "400% 0px" });
    blocks.forEach((block) => { near.observe(block); far.observe(block); });

    let lastWidth = root.clientWidth;
    let resizeTimer = null;
    window.addEventListener("resize", () => {
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => {
        if (!root.isConnected || root.clientWidth === lastWidth) return;
        lastWidth = root.clientWidth;
        relayout();
      }, 150);
    });

    // Back from a photo: the page came with that block (?anchor=i) or around the photo
    // (?focus=id): the last photo viewed, where it was or centred, with a brief outline.
    const saved = galleryEntry();
    const same = saved && saved.base === galleryBase(window.location.href);
    const focus = root.dataset.focus;
    const target = focus || (same ? saved.photo : null);
    const top = same && saved.photo === target ? saved.top : null;
    if (target && !landOnGalleryPhoto(root, target, top)) {
      if (!focus) window.location.replace(galleryFocusUrl(target));
      else {
        // No longer in these filters: where it would be.
        const block = root.querySelector(`.gallery-block[data-block="${root.dataset.anchor}"]`);
        if (block) window.requestAnimationFrame(() => block.scrollIntoView({ block: "start" }));
      }
    }

    gallery = { relayout, blocks, root, sweep };
    scheduleRail();
  }

  // Remember where a photo was opened from (block and position on screen).
  document.addEventListener("click", (event) => {
    const link = event.target.closest("[data-gallery] .jitem a");
    if (!link || document.body.classList.contains("selecting")) return;
    const item = link.closest(".jitem");
    const block = link.closest(".gallery-block");
    const url = new URL(window.location.href);
    url.searchParams.set("anchor", block.dataset.block);
    url.searchParams.delete("focus");
    history.replaceState(history.state, "", url.pathname + url.search);
    saveGalleryEntry({
      base: galleryBase(url.href), photo: item.dataset.photoId, top: item.getBoundingClientRect().top, depth: null,
    });
  });

  // Back from the browser's cache (bfcache): the page is as it was left. Land on the last
  // photo viewed (it may not be the one opened) and wake the blocks and the rail.
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted || !gallery || !gallery.root.isConnected) return;
    const saved = galleryEntry();
    if (saved && saved.base === galleryBase(window.location.href) && saved.photo) {
      const item = gallery.root.querySelector(`.jitem[data-photo-id="${CSS.escape(String(saved.photo))}"]`);
      if (!item) { window.location.replace(galleryFocusUrl(saved.photo)); return; }
      const rect = item.getBoundingClientRect();
      const visible = rect.bottom > 0 && rect.top < (window.innerHeight || 800);
      if (visible) markGalleryItem(item);
      else landOnGalleryPhoto(gallery.root, saved.photo, null);
    }
    gallery.sweep();
    scheduleRail();
  });

  // --- From a photo: «← Galería» takes you back to your place ---------------------------
  // The link's href opens the gallery around the photo (?focus=), which works without JS
  // and in a new tab. When the gallery is right behind in the history (opened from it, then
  // arrows, the strip, swipes…), going back instead lets the browser restore the page as
  // it was. Each photo entry stores in history.state how many entries back the gallery is.
  function galleryBackSource() {
    return document.querySelector("[data-gallery-back]") || document.querySelector("#photo-immersive[data-gallery-url]");
  }

  function shownPhotoId(source) {
    const href = source.matches("[data-gallery-back]") ? source.getAttribute("href") : source.dataset.galleryUrl;
    return new URL(href, window.location.href).searchParams.get("focus");
  }

  function setGalleryDepth(depth) {
    history.replaceState({ ...(history.state || {}), galleryDepth: depth }, "");
  }

  // how: "load" (a page load), "push" (an HTMX navigation added an entry) or "pop" (back
  // or forward inside the photo page).
  function trackGalleryReturn(how = "load") {
    const source = galleryBackSource();
    const entry = galleryEntry();
    if (!source || !entry) return;
    const state = history.state || {};
    let depth = typeof state.galleryDepth === "number" ? state.galleryDepth : null;
    if (how === "push") {
      depth = typeof entry.depth === "number" ? entry.depth + 1 : null;
      setGalleryDepth(depth);
    } else if (how === "load" && !("galleryDepth" in state)) {
      let from = null;
      try { from = new URL(document.referrer); } catch (error) { from = null; }
      if (from && from.origin === window.location.origin) {
        if (galleryBase(from.href) === entry.base) depth = 1;
        else if (typeof entry.depth === "number" && /^\/photos\/\d+\//.test(from.pathname)) depth = entry.depth + 1;
      }
      setGalleryDepth(depth);
    }
    const photo = shownPhotoId(source);
    if (photo && photo !== entry.photo) { entry.photo = photo; entry.top = null; }
    entry.depth = depth;
    saveGalleryEntry(entry);
  }

  // True when it went back in the history (the caller does nothing else).
  function backToGallery() {
    const depth = history.state && history.state.galleryDepth;
    if (typeof depth !== "number" || depth < 1 || !galleryEntry()) return false;
    history.go(-depth);
    return true;
  }

  ready(() => trackGalleryReturn("load"));
  document.addEventListener("htmx:pushedIntoHistory", () => trackGalleryReturn("push"));
  window.addEventListener("popstate", () => window.setTimeout(() => trackGalleryReturn("pop"), 0));
  document.addEventListener("click", (event) => {
    const link = event.target.closest("[data-gallery-back]");
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (backToGallery()) event.preventDefault();
  });

  // --- Gallery: year rail to jump anywhere (Google Photos style fast scroller) --------------
  let railFrame = null;
  let railHideTimer = null;

  function scheduleRail() {
    if (railFrame) return;
    railFrame = window.requestAnimationFrame(() => { railFrame = null; positionRail(); });
  }

  function railParts() {
    const rail = document.querySelector("[data-year-rail]");
    return rail ? { rail, thumb: rail.querySelector(".year-rail-thumb"), bubble: rail.querySelector(".year-rail-bubble") } : null;
  }

  function scrollRange() {
    return Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
  }

  // Where a section starts on the page. Titles are sticky (a stuck title reports where it
  // is stuck), so measure the section's first block instead.
  function sectionTop(title) {
    const first = title.nextElementSibling || title;
    return first.getBoundingClientRect().top + window.scrollY - title.offsetHeight;
  }

  function sectionAt(y) {
    let current = null;
    document.querySelectorAll(".gallery-section-title").forEach((title) => {
      if (sectionTop(title) <= y + 100) current = title;
    });
    return current || document.querySelector(".gallery-section-title");
  }

  // Place each year on the rail where its section starts; hide labels that would overlap.
  function positionRail() {
    const parts = railParts();
    if (!parts) return;
    const height = parts.rail.clientHeight;
    let lastTop = -Infinity;
    parts.rail.querySelectorAll("[data-rail-section]").forEach((link) => {
      const title = document.getElementById(`section-${link.dataset.railSection}`);
      if (!title) return;
      const top = Math.min(1, sectionTop(title) / scrollRange()) * height; // same scale as dragging
      link.parentElement.style.top = `${top}px`;
      const visible = top - lastTop >= 22;
      link.parentElement.classList.toggle("crowded", !visible);
      if (visible) lastTop = top;
    });
    updateRailThumb(parts);
  }

  function updateRailThumb(parts) {
    const fraction = Math.min(1, window.scrollY / scrollRange());
    parts.thumb.style.top = `${fraction * (parts.rail.clientHeight - parts.thumb.offsetHeight)}px`;
    // The year you are in stays highlighted in the list (desktop hover).
    const current = sectionAt(window.scrollY);
    const key = current ? current.dataset.section : "";
    parts.rail.querySelectorAll("[data-rail-section]").forEach((link) => {
      link.toggleAttribute("aria-current", link.dataset.railSection === key);
    });
  }

  function showRail(parts, label) {
    parts.rail.classList.add("active");
    if (label) { parts.bubble.hidden = false; parts.bubble.textContent = label; parts.bubble.style.top = parts.thumb.style.top; }
    window.clearTimeout(railHideTimer);
    railHideTimer = window.setTimeout(() => { parts.rail.classList.remove("active"); parts.bubble.hidden = true; }, 1500);
  }

  window.addEventListener("scroll", () => {
    const parts = railParts();
    if (!parts) return;
    updateRailThumb(parts);
    const title = sectionAt(window.scrollY);
    showRail(parts, title ? title.textContent.trim() : "");
  }, { passive: true });

  // A tap on a year jumps to it; moving the pointer drags along the whole gallery.
  let railDrag = null;
  document.addEventListener("pointerdown", (event) => {
    const rail = event.target.closest("[data-year-rail]");
    if (!rail) return;
    railDrag = { rail, startY: event.clientY, moved: false, link: event.target.closest("[data-rail-section]") };
    rail.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  function dragRail(event) {
    const box = railDrag.rail.getBoundingClientRect();
    const fraction = Math.min(1, Math.max(0, (event.clientY - box.top) / box.height));
    window.scrollTo(0, fraction * scrollRange());
    railDrag.rail.classList.add("dragging");
  }
  // After a jump the blocks around load and their real heights replace the estimates;
  // keep the chosen year at the top until things settle or the user scrolls again.
  let jumpTarget = null;
  function settleJump() {
    if (!jumpTarget) return;
    if (Date.now() > jumpTarget.until || !jumpTarget.title.isConnected) { jumpTarget = null; return; }
    const top = sectionTop(jumpTarget.title) - 64;
    if (Math.abs(window.scrollY - top) > 2) window.scrollTo(0, top);
  }
  function jumpToSection(key) {
    const title = document.getElementById(`section-${key}`);
    if (!title) return;
    jumpTarget = { title, until: Date.now() + 2500 };
    settleJump();
  }
  ["wheel", "touchmove", "keydown"].forEach((type) => window.addEventListener(type, () => { jumpTarget = null; }, { passive: true }));
  document.addEventListener("pointermove", (event) => {
    if (!railDrag) return;
    if (!railDrag.moved && Math.abs(event.clientY - railDrag.startY) < 6) return;
    railDrag.moved = true;
    dragRail(event);
  });
  ["pointerup", "pointercancel"].forEach((type) => document.addEventListener(type, (event) => {
    if (!railDrag) return;
    if (type === "pointerup" && !railDrag.moved) {
      if (railDrag.link) jumpToSection(railDrag.link.dataset.railSection);
      else dragRail(event); // a tap on the bar itself
    }
    railDrag.rail.classList.remove("dragging");
    railDrag = null;
  }));
  // Keyboards (and the links' own click) still work: jump by script, not by anchor.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("[data-rail-section]");
    if (!link) return;
    event.preventDefault();
    if (event.detail === 0) jumpToSection(link.dataset.railSection); // Enter key
  });

  // Hovering the rail (desktop): the list of years shows, the current one highlighted.
  document.addEventListener("pointerover", (event) => {
    const rail = event.target.closest && event.target.closest("[data-year-rail]");
    if (rail) { const parts = railParts(); parts.bubble.hidden = true; updateRailThumb(parts); }
  });

  ready(() => initGallery(document.querySelector("[data-gallery]")));
  document.addEventListener("htmx:afterSettle", () => initGallery(document.querySelector("[data-gallery]")));
  window.addEventListener("resize", scheduleRail);

  // --- Gallery selection mode ------------------------------------------------------------
  const selection = new Set();
  const LONG_PRESS_MS = 500;
  let pressTimer = null;
  let pressStart = null;
  let suppressClick = false;

  function selectionBar() { return document.getElementById("selection-bar"); }

  function renderSelection(message) {
    const bar = selectionBar();
    if (!bar) return;
    document.querySelectorAll(".jitem[data-photo-id]").forEach((item) => {
      item.classList.toggle("selected", selection.has(item.dataset.photoId));
    });
    const count = selection.size;
    // Administrators can select more photos (batch tagging) than can be shared at once.
    const shareMax = Number(bar.dataset.shareMax || bar.dataset.max);
    let text = count === 1 ? bar.dataset.one : bar.dataset.many.replace("%s", count);
    if (count > shareMax && bar.dataset.shareLimit) text += ` · ${bar.dataset.shareLimit}`;
    bar.querySelector("[data-selection-count]").textContent = message ? `${text} · ${message}` : text;
    bar.querySelectorAll('[data-selection="share"], [data-selection="download"]').forEach((b) => { b.disabled = count === 0 || count > shareMax; });
    bar.querySelectorAll('[data-selection="tag"], [data-selection="event"], [data-selection="colorize"], [data-selection="restore"], [data-selection="eyes"]').forEach((b) => { b.disabled = count === 0; });
  }

  function startSelection(firstId) {
    const bar = selectionBar();
    if (!bar) return;
    document.body.classList.add("selecting");
    bar.hidden = false;
    if (firstId) selection.add(firstId);
    renderSelection();
  }

  function endSelection() {
    selection.clear();
    document.body.classList.remove("selecting");
    const bar = selectionBar();
    if (bar) bar.hidden = true;
    renderSelection();
  }

  function toggleSelected(id) {
    const bar = selectionBar();
    if (selection.has(id)) selection.delete(id);
    else if (selection.size >= Number(bar.dataset.max)) { renderSelection(bar.dataset.limit); return; }
    else selection.add(id);
    renderSelection();
  }

  // Batch tagging (administrators) and «Crear evento» (everyone): the sheet is loaded for
  // the current selection (data-batch-sheet: its dialog, #batch-sheet by default).
  function openBatchSheet(button) {
    const id = button.dataset.batchSheet || "batch-sheet";
    const sheet = document.getElementById(id);
    if (!sheet || !window.htmx || !selection.size) return;
    const url = `${button.dataset.batchUrl}?ids=${[...selection].join(",")}`;
    button.disabled = true;
    window.htmx.ajax("GET", url, { target: `#${id}-content`, swap: "innerHTML" }).then(() => {
      button.disabled = false;
      const next = sheet.querySelector("[data-batch-next]");
      if (next) next.value = window.location.pathname + window.location.search;
      const eventForm = sheet.querySelector("[data-selection-event-form]");
      if (eventForm) refreshEventSheet(eventForm);
      if (typeof sheet.showModal === "function" && !sheet.open) sheet.showModal();
    }, () => { button.disabled = false; });
  }

  // A suggestion in the batch sheet fills its field; nothing is saved until «Guardar».
  document.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-batch-fill]");
    if (!chip) return;
    const form = chip.closest("form");
    const kind = chip.dataset.batchFill;
    const set = (selector, value) => {
      const field = form.querySelector(selector);
      if (!field) return;
      field.value = value;
      field.dispatchEvent(new Event("change", { bubbles: true }));
    };
    if (kind === "event") {
      set('[name="event_type"]', chip.dataset.eventType);
      set('[name="description"]', chip.dataset.description || "");
    } else if (kind === "date") {
      set('[name="precision"]', chip.dataset.precision);
      set('[name="year"]', chip.dataset.year);
    } else {
      set('[name="location"]', chip.dataset.location);
    }
    chip.closest("ul").querySelectorAll("[data-batch-fill]").forEach((other) => {
      other.setAttribute("aria-pressed", String(other === chip));
    });
  });

  function selectionUrls() {
    const bar = selectionBar();
    const ids = [...selection];
    return { ids, download: `${bar.dataset.downloadUrl}?ids=${ids.join(",")}`, log: bar.dataset.logUrl };
  }

  document.addEventListener("click", (event) => {
    const control = event.target.closest("[data-selection]");
    if (control) {
      const action = control.dataset.selection;
      if (action === "start") startSelection();
      if (action === "cancel") endSelection();
      if (action === "download") window.location.href = selectionUrls().download;
      if (action === "tag" || action === "event" || action === "colorize" || action === "restore") openBatchSheet(control);
      // «Corregir ojos» (docs/spec/eye-color.md, 7): the module, with these photos chosen.
      if (action === "eyes") window.location.href = `${control.dataset.eyesUrl}?photos=${[...selection].join(",")}#eye-launch-title`;
      if (action === "share") {
        const { ids, download, log } = selectionUrls();
        sharePhotos(control, ids, download, log);
      }
      return;
    }
    const item = event.target.closest(".jitem[data-photo-id]");
    if (!item) return;
    if (suppressClick) { event.preventDefault(); suppressClick = false; return; }
    if (document.body.classList.contains("selecting")) {
      event.preventDefault();
      toggleSelected(item.dataset.photoId);
    }
  });

  // Long press on a photo starts selecting (like Google Photos). Only with one finger:
  // a second finger means a pinch, which must not select.
  const pressPointers = new Set();
  function cancelPress() {
    if (pressTimer) { window.clearTimeout(pressTimer); pressTimer = null; }
  }
  document.addEventListener("pointerdown", (event) => {
    if (event.isPrimary) pressPointers.clear(); // no other finger is down
    pressPointers.add(event.pointerId);
    if (pressPointers.size > 1) { cancelPress(); return; }
    const item = event.target.closest(".jitem[data-photo-id]");
    if (!item || document.body.classList.contains("selecting")) return;
    pressStart = { x: event.clientX, y: event.clientY };
    pressTimer = window.setTimeout(() => {
      pressTimer = null;
      if (pressPointers.size !== 1) return;
      suppressClick = true;
      startSelection(item.dataset.photoId);
      if (navigator.vibrate) navigator.vibrate(20);
    }, LONG_PRESS_MS);
  });
  document.addEventListener("pointermove", (event) => {
    if (pressTimer && pressStart && Math.hypot(event.clientX - pressStart.x, event.clientY - pressStart.y) > 10) {
      window.clearTimeout(pressTimer);
      pressTimer = null;
    }
  });
  ["pointerup", "pointercancel"].forEach((type) => document.addEventListener(type, (event) => {
    pressPointers.delete(event.pointerId);
    cancelPress();
  }));
  document.addEventListener("gesturestart", cancelPress); // iOS pinch
  document.addEventListener("contextmenu", (event) => {
    if (event.target.closest(".jitem")) event.preventDefault();
  });
  document.addEventListener("keydown", (event) => {
    // Escape in an open sheet (batch tagging) only closes the sheet: the selection stays.
    if (event.key !== "Escape" || document.querySelector("dialog[open]")) return;
    if (document.body.classList.contains("selecting")) endSelection();
  });
  // New pages from infinite scroll keep the marks; a new filter starts over.
  document.addEventListener("htmx:afterSwap", (event) => {
    if (event.target.id === "gallery-body") endSelection();
    else renderSelection();
  });

  // --- Gallery zoom: pinch to change the row height (Google Photos style) -------------
  const ROW_KEY = "phototag:gallery-row-h";
  const ROW_MIN = 64;
  const ROW_MAX = 360;
  const galleryPointers = new Map();
  let galleryPinch = null;

  function currentRowHeight() {
    return parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--row-h")) || 120;
  }

  // Keep the photo under the fingers in place while the rows reflow.
  function setRowHeight(px, anchorX, anchorY) {
    const height = Math.round(Math.min(ROW_MAX, Math.max(ROW_MIN, px)));
    const anchor = anchorY !== undefined && document.elementFromPoint(anchorX, anchorY);
    const item = anchor && anchor.closest ? anchor.closest(".jitem") : null;
    const before = item ? item.getBoundingClientRect().top : 0;
    document.documentElement.style.setProperty("--row-h", `${height}px`);
    if (gallery) gallery.relayout(false); // placeholders follow the new row height
    if (item) window.scrollBy(0, item.getBoundingClientRect().top - before);
    storageSet(ROW_KEY, String(height));
  }

  ready(() => {
    const saved = Number(storageGet(ROW_KEY));
    if (saved >= ROW_MIN && saved <= ROW_MAX) document.documentElement.style.setProperty("--row-h", `${saved}px`);
  });

  const nativeGestures = "ongesturechange" in window; // iOS Safari reports the scale itself

  document.addEventListener("pointerdown", (event) => {
    if (nativeGestures || event.pointerType !== "touch" || !event.target.closest("[data-gallery-zoom]")) return;
    galleryPointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (galleryPointers.size === 2) {
      const [a, b] = [...galleryPointers.values()];
      galleryPinch = { distance: Math.hypot(a.x - b.x, a.y - b.y), row: currentRowHeight() };
      if (pressTimer) { window.clearTimeout(pressTimer); pressTimer = null; } // not a long press
    }
  });
  document.addEventListener("pointermove", (event) => {
    if (!galleryPointers.has(event.pointerId)) return;
    galleryPointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (galleryPinch && galleryPointers.size === 2) {
      const [a, b] = [...galleryPointers.values()];
      const scale = Math.hypot(a.x - b.x, a.y - b.y) / (galleryPinch.distance || 1);
      setRowHeight(galleryPinch.row * scale, (a.x + b.x) / 2, (a.y + b.y) / 2);
      suppressClick = true;
    }
  });
  ["pointerup", "pointercancel"].forEach((type) => document.addEventListener(type, (event) => {
    galleryPointers.delete(event.pointerId);
    if (galleryPointers.size < 2) galleryPinch = null;
  }));

  let gestureRow = null;
  document.addEventListener("gesturestart", (event) => {
    if (event.target.closest && event.target.closest("[data-gallery-zoom]")) gestureRow = currentRowHeight();
  });
  document.addEventListener("gesturechange", (event) => {
    if (gestureRow === null) return;
    event.preventDefault();
    setRowHeight(gestureRow * event.scale, event.clientX, event.clientY);
  });
  document.addEventListener("gestureend", () => { gestureRow = null; });

  // Desktop: Ctrl + wheel (also what a trackpad pinch sends).
  document.addEventListener("wheel", (event) => {
    if (!event.ctrlKey || !event.target.closest || !event.target.closest("[data-gallery-zoom]")) return;
    event.preventDefault();
    setRowHeight(currentRowHeight() * Math.exp(-event.deltaY * 0.01), event.clientX, event.clientY);
  }, { passive: false });

  // --- Confirmation dialog (replaces window.confirm) -------------------------------
  // Plain forms use data-confirm="…"; HTMX forms use hx-confirm="…". Both may add
  // data-confirm-ok (button label) and data-confirm-variant="danger".
  function askConfirmation(message, source) {
    const dialog = document.getElementById("confirm-dialog");
    if (!dialog || typeof dialog.showModal !== "function") {
      return Promise.resolve(window.confirm(message));
    }
    const ok = dialog.querySelector("[data-confirm-ok]");
    if (!ok.dataset.defaultLabel) ok.dataset.defaultLabel = ok.textContent;
    const settings = source ? source.closest("[data-confirm-ok], [data-confirm-variant]") : null;
    ok.textContent = (settings && settings.dataset.confirmOk) || ok.dataset.defaultLabel;
    ok.classList.toggle("danger-fill", !!settings && settings.dataset.confirmVariant === "danger");
    dialog.querySelector("#confirm-message").textContent = message;
    dialog.returnValue = "";

    const opener = document.activeElement;
    dialog.showModal();
    ok.focus();
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => {
        if (opener && typeof opener.focus === "function") opener.focus({ preventScroll: true });
        resolve(dialog.returnValue === "ok");
      }, { once: true });
    });
  }

  // A button may ask on its own (data-confirm on the submitter), e.g. «Restaurar ahora»
  // with what it costs (docs/spec/ai-editing-gemini.md); it goes before HTMX's handler.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    const submitter = event.submitter;
    if (!submitter || !submitter.dataset || !submitter.dataset.confirm) return;
    if (form.dataset.submitterConfirmed === "true") { delete form.dataset.submitterConfirmed; return; }
    event.preventDefault();
    event.stopImmediatePropagation();
    askConfirmation(submitter.dataset.confirm, submitter).then((accepted) => {
      if (!accepted) return;
      form.dataset.submitterConfirmed = "true";
      if (typeof form.requestSubmit === "function") form.requestSubmit(submitter);
      else form.submit();
    });
  }, true);

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.matches("form[data-confirm]") || form.hasAttribute("hx-confirm")) return;
    if (form.dataset.confirmed === "true") { delete form.dataset.confirmed; return; }
    event.preventDefault();
    // HTMX 2 sends boosted forms even when the submit was prevented: stop it reaching them.
    event.stopImmediatePropagation();
    const submitter = event.submitter;
    askConfirmation(form.dataset.confirm, form).then((accepted) => {
      if (!accepted) return;
      form.dataset.confirmed = "true";
      // data-confirm-field: a hidden field that says «confirmed» to the server too
      // (replacing an anecdote's video, docs/spec/anecdote-videos.md).
      const field = form.dataset.confirmField && form.elements[form.dataset.confirmField];
      if (field) {
        field.value = "1";
        track("anecdote.video_replace");
      }
      if (typeof form.requestSubmit === "function") form.requestSubmit(submitter || undefined);
      else form.submit();
    });
  }, true);

  document.addEventListener("htmx:confirm", (event) => {
    if (!event.detail.question) return;
    event.preventDefault();
    askConfirmation(event.detail.question, event.detail.elt).then((accepted) => {
      if (accepted) event.detail.issueRequest(true);
    });
  });

  // --- Upload page ----------------------------------------------------------------
  function formatSize(bytes) {
    return bytes > 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.ceil(bytes / 1024)} KB`;
  }

  function listFiles(form, files) {
    const list = form.querySelector("[data-file-list]");
    list.innerHTML = "";
    [...files].forEach((file) => {
      const item = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = file.name;
      const status = document.createElement("span");
      status.className = "muted";
      status.textContent = formatSize(file.size);
      item.append(name, status);
      list.appendChild(item);
    });
    list.hidden = files.length === 0;
  }

  ready(() => {
    const form = document.getElementById("upload-form");
    if (!form) return;
    const input = form.querySelector('input[type="file"]');
    const zone = form.querySelector(".dropzone");
    const progress = form.querySelector("[data-upload-progress]");
    const message = form.querySelector("[data-upload-message]");

    // No kind by default (fix-photo-origin-detection.md, 4): «Subir» waits for one.
    const showKind = () => {
      const chosen = form.querySelector('input[name="kind"]:checked');
      form.querySelectorAll("[data-kind-hint]").forEach((hint) => {
        hint.hidden = Boolean(chosen) && hint.dataset.kindHint !== chosen.value;
      });
      const missing = form.querySelector("[data-kind-missing]");
      if (missing) missing.hidden = Boolean(chosen);
      form.querySelector("[data-upload-submit]").disabled = !chosen;
    };
    showKind();
    form.addEventListener("change", (event) => {
      if (event.target === input) listFiles(form, input.files);
      if (event.target.name === "kind") showKind();
    });
    ["dragenter", "dragover"].forEach((type) => zone.addEventListener(type, (event) => {
      event.preventDefault();
      zone.classList.add("dragover");
    }));
    ["dragleave", "drop"].forEach((type) => zone.addEventListener(type, () => zone.classList.remove("dragover")));
    zone.addEventListener("drop", (event) => {
      event.preventDefault();
      input.files = event.dataTransfer.files;
      listFiles(form, input.files);
    });

    form.addEventListener("submit", (event) => {
      if (!input.files.length) return;
      event.preventDefault();
      const button = form.querySelector('[type="submit"]');
      const request = new XMLHttpRequest();
      request.open("POST", form.action || window.location.href);
      request.setRequestHeader("Accept", "application/json");
      request.setRequestHeader("X-CSRFToken", csrfToken());
      request.upload.addEventListener("progress", (e) => {
        if (e.lengthComputable) progress.value = Math.round((100 * e.loaded) / e.total);
      });
      request.addEventListener("load", () => {
        let results = [];
        try { results = JSON.parse(request.responseText).results || []; } catch (error) { results = []; }
        if (request.status !== 200 || !results.length) {
          message.textContent = form.dataset.errorText;
          message.hidden = false;
          button.disabled = false;
          return;
        }
        const items = form.querySelectorAll("[data-file-list] li");
        results.forEach((result, i) => {
          if (items[i]) items[i].lastChild.textContent = result.message;
        });
        window.setTimeout(() => window.location.reload(), 1500);
      });
      request.addEventListener("error", () => {
        message.textContent = form.dataset.errorText;
        message.hidden = false;
        button.disabled = false;
      });
      button.disabled = true;
      progress.hidden = false;
      progress.value = 0;
      message.textContent = form.dataset.uploadingText;
      message.hidden = false;
      request.send(new FormData(form));
    });
  });

  // --- Progressive Web App: service worker and install prompt -----------------------
  // Service workers need a secure context (HTTPS via Tailscale Funnel, or localhost).
  if ("serviceWorker" in navigator && window.isSecureContext) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    });
    // Signing out: the service worker forgets the images it kept (sw.js, "clear-images").
    document.addEventListener("submit", (event) => {
      if (event.target.matches && event.target.matches("form[data-logout]")) {
        const worker = navigator.serviceWorker.controller;
        if (worker) worker.postMessage({ type: "clear-images" });
      }
    });
  }

  // --- Anecdotes (docs/spec/anecdotes.md) and other sheet forms ---------------------
  // «¿Quién la cuenta?»: «Otra persona» shows the name field.
  document.addEventListener("change", (event) => {
    if (!event.target.matches || !event.target.matches("[data-teller]")) return;
    const form = event.target.form;
    const field = form && form.querySelector("[data-teller-field]");
    if (!field) return;
    const other = event.target.value === "person" && event.target.checked;
    field.hidden = !other;
    if (other) field.querySelector("input").focus();
  });
  // --- «Crear evento» from the gallery selection (event-from-selection.md) -------------
  // Everything is counted from the ticks: the button, «N de M», and the date and place
  // offered (the event's own when adding to an existing one, else the one most share).
  const EVENT_RESULTS = 8;
  function sheetFill(template, count) { return String(template || "").replace("%s", String(count)); }
  function mostCommon(values) {
    const counts = new Map();
    values.filter(Boolean).forEach((value) => counts.set(value, (counts.get(value) || 0) + 1));
    let best = "";
    counts.forEach((count, value) => { if (!best || count > counts.get(best)) best = value; });
    return { value: best, agree: counts.size === 1 };
  }
  function eventPlaces() {
    const data = document.getElementById("event-sheet-places");
    try { return data ? JSON.parse(data.textContent) : {}; } catch (error) { return {}; }
  }
  function setExtra(form, kind, value, text, missing, agree) {
    const box = form.querySelector(`[data-extra="${kind}"]`);
    if (!box) return;
    const check = box.querySelector("[data-extra-check]");
    const show = !!value && missing > 0;
    box.hidden = !show;
    check.disabled = !show;
    if (box.dataset.value !== value) {
      // A new value: ticked by default only when every photo agrees (as the moment sheet).
      if (box.dataset.value !== undefined) check.checked = agree;
      box.dataset.value = value;
    }
    box.querySelector("[data-extra-value]").textContent = text;
    const many = kind === "date" ? [form.dataset.dateOne, form.dataset.dateMany] : [form.dataset.placeOne, form.dataset.placeMany];
    box.querySelector("[data-extra-count]").textContent = sheetFill(missing === 1 ? many[0] : many[1], missing);
    if (kind === "date") {
      const [precision, year] = (value || ":").split(":");
      box.querySelector("[data-extra-precision]").value = precision;
      box.querySelector("[data-extra-year]").value = year;
    } else {
      check.value = value;
    }
  }
  function refreshEventSheet(form) {
    const existing = form.querySelector('[data-event-mode][value="existing"]').checked;
    form.querySelectorAll("[data-mode-panel]").forEach((panel) => {
      const on = panel.dataset.modePanel === (existing ? "existing" : "new");
      panel.hidden = !on;
      panel.disabled = !on;
    });
    const picked = existing ? form.querySelector('input[name="existing"]:checked') : null;
    const key = picked ? picked.dataset.key : "";
    // The photos already in the chosen event are dimmed and not sent.
    form.querySelectorAll("[data-event-photo]").forEach((item) => {
      const box = item.querySelector('input[name="photos"]');
      const done = !!key && (box.dataset.events || "").split("|").includes(key);
      item.classList.toggle("is-done", done);
      box.disabled = done;
      const label = item.querySelector(".moment-done-label");
      if (label) label.hidden = !done;
    });
    const ticked = [...form.querySelectorAll('input[name="photos"]:checked:not(:disabled)')];
    const chosen = form.querySelector("[data-chosen-count]");
    if (chosen) chosen.textContent = String(ticked.filter((box) => box.hasAttribute("data-chosen")).length);
    const missingDate = ticked.filter((box) => box.dataset.hasDate === "0").length;
    const missingPlace = ticked.filter((box) => box.dataset.hasLocation === "0").length;
    const places = eventPlaces();
    if (existing) {
      const date = picked ? picked.dataset.date : "";
      const place = picked ? picked.dataset.location : "";
      setExtra(form, "date", date, picked ? picked.dataset.dateText : "", missingDate, true);
      setExtra(form, "place", place, places[place] || "", missingPlace, true);
    } else {
      const date = mostCommon(ticked.map((box) => box.dataset.date));
      const dateBox = ticked.find((box) => box.dataset.date === date.value);
      setExtra(form, "date", date.value, dateBox ? dateBox.dataset.dateText : "", missingDate, date.agree);
      const place = mostCommon(ticked.map((box) => box.dataset.location));
      setExtra(form, "place", place.value, places[place.value] || "", missingPlace, place.agree);
    }
    const toggle = form.querySelector("[data-toggle-maybe]");
    if (toggle) {
      const maybe = [...form.querySelectorAll("input[data-maybe]:not(:disabled)")];
      toggle.textContent = maybe.length && maybe.every((box) => box.checked) ? form.dataset.untickAll : form.dataset.tickAll;
    }
    const count = ticked.length;
    const label = form.querySelector("[data-event-submit-label]");
    const texts = existing ? [form.dataset.addOne, form.dataset.addMany] : [form.dataset.createOne, form.dataset.createMany];
    label.textContent = sheetFill(count === 1 ? texts[0] : texts[1], count);
    const named = existing
      ? !!picked
      : !!(form.elements.event_type.value && form.elements.description.value.trim());
    form.querySelector("[data-event-submit]").disabled = count === 0 || !named;
  }
  ["change", "input"].forEach((type) => document.addEventListener(type, (event) => {
    const form = event.target.closest && event.target.closest("[data-selection-event-form]");
    if (form && !event.target.matches("[data-event-search]")) refreshEventSheet(form);
  }));
  document.addEventListener("click", (event) => {
    const toggle = event.target.closest && event.target.closest("[data-toggle-maybe]");
    if (!toggle) return;
    const form = toggle.closest("[data-selection-event-form]");
    const maybe = [...form.querySelectorAll("input[data-maybe]:not(:disabled)")];
    const tick = !maybe.every((box) => box.checked);
    maybe.forEach((box) => { box.checked = tick; });
    refreshEventSheet(form);
  });
  // «Buscar evento»: accents and case ignored, at most 8 rows; empty, «Sugeridos».
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-event-search]")) return;
    const form = event.target.closest("[data-selection-event-form]");
    const query = nameKey(event.target.value);
    const suggested = form.querySelector("[data-event-suggested]");
    const results = form.querySelector("[data-event-results]");
    if (suggested) suggested.hidden = !!query;
    results.hidden = !query && !!suggested;
    let shown = 0;
    results.querySelectorAll("[data-event-row]").forEach((row) => {
      const show = (!query || looseMatch(query, row.dataset.search)) && shown < EVENT_RESULTS;
      row.hidden = !show;
      if (show) shown += 1;
    });
    form.querySelector("[data-event-none]").hidden = shown > 0 || (!query && !!suggested);
  });

  // «Crear evento para este momento»: the button counts the photo plus the ticked ones.
  document.addEventListener("change", (event) => {
    const form = event.target.closest && event.target.closest("[data-moment-form]");
    if (!form || event.target.name !== "photos") return;
    const count = form.querySelectorAll('input[name="photos"]:checked').length + 1;
    form.querySelectorAll("[data-moment-count]").forEach((el) => { el.textContent = String(count); });
  });
  // A «Cancelar» inside a form that is not method="dialog".
  document.addEventListener("click", (event) => {
    const button = event.target.closest && event.target.closest("[data-close-dialog]");
    if (button && button.closest("dialog")) button.closest("dialog").close();
  });
  // A form in a sheet that changes the page behind it: once done, the sheet goes away.
  document.addEventListener("htmx:afterRequest", (event) => {
    const form = event.detail.elt;
    if (event.detail.successful && form.matches && form.matches("form[data-close-after]") && form.closest("dialog")) form.closest("dialog").close();
  });
  // Characters typed in a textarea with data-counter («123 / 1500»).
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("textarea[data-counter]")) return;
    const counter = document.querySelector(`[data-counter-for="${event.target.id}"]`);
    if (counter) counter.textContent = `${event.target.value.length} / ${event.target.maxLength}`;
  });
  // Quiz «¿Quiénes son? Elige N»: «Comprobar» only with exactly N chosen.
  function syncQuizChoose(form) {
    const need = Number(form.dataset.quizChoose);
    const chosen = form.querySelectorAll('input[name="pick"]:checked').length;
    const submit = form.querySelector("[data-quiz-choose-submit]");
    if (submit) submit.disabled = chosen !== need;
  }
  document.addEventListener("change", (event) => {
    const form = event.target.closest && event.target.closest("form[data-quiz-choose]");
    if (form) syncQuizChoose(form);
  });
  document.querySelectorAll("form[data-quiz-choose]").forEach(syncQuizChoose);
  document.body.addEventListener("htmx:afterSwap", (event) => {
    event.target.querySelectorAll("form[data-quiz-choose]").forEach(syncQuizChoose);
  });

  // Quiz «De pequeño a mayor» (docs/spec/quiz-eyes.md, 3): tap a child's eyes, then a
  // grown-up's (or drag one onto the other); the selects of the form (which also work on
  // their own) keep the pairs and each grown-up strip shows the numbers matched to it.
  function eyesParts(node) {
    const card = node.closest && node.closest("#quiz-card");
    if (!card) return null;
    const form = card.querySelector("form[data-eyes-form]");
    const board = card.querySelector("[data-eyes-board]");
    return form && board ? { card, form, board } : null;
  }
  function eyesSync(parts) {
    const selects = [...parts.form.querySelectorAll("select[data-eyes-select]")];
    parts.board.querySelectorAll("[data-eyes-grown]").forEach((button) => {
      const numbers = selects
        .filter((select) => select.value === button.dataset.eyesGrown)
        .map((select) => Number(select.dataset.eyesSelect) + 1);
      button.querySelector("[data-eyes-matched]").textContent = numbers.join(" · ");
      button.classList.toggle("matched", numbers.length > 0);
    });
    parts.board.querySelectorAll("[data-eyes-young]").forEach((button) => {
      const select = selects[Number(button.dataset.eyesYoung)];
      button.classList.toggle("matched", Boolean(select && select.value));
    });
  }
  function eyesPair(parts, young, grown) {
    const select = parts.form.querySelector(`select[data-eyes-select="${young}"]`);
    if (!select) return;
    select.value = String(grown);
    parts.board.querySelectorAll("[data-eyes-young]").forEach((button) => {
      button.setAttribute("aria-pressed", "false");
    });
    eyesSync(parts);
    // The next child still without a pair is picked, so three taps on grown-ups finish it.
    const next = [...parts.form.querySelectorAll("select[data-eyes-select]")].find((s) => !s.value);
    if (next) {
      const button = parts.board.querySelector(`[data-eyes-young="${next.dataset.eyesSelect}"]`);
      if (button) button.setAttribute("aria-pressed", "true");
    }
  }
  document.addEventListener("click", (event) => {
    const button = event.target.closest && event.target.closest("[data-eyes-young], [data-eyes-grown]");
    const parts = button && eyesParts(button);
    if (!parts) return;
    if (button.dataset.eyesYoung !== undefined) {
      parts.board.querySelectorAll("[data-eyes-young]").forEach((other) => {
        other.setAttribute("aria-pressed", String(other === button));
      });
      return;
    }
    const active = parts.board.querySelector('[data-eyes-young][aria-pressed="true"]');
    const free = [...parts.form.querySelectorAll("select[data-eyes-select]")].find((s) => !s.value);
    const young = active ? active.dataset.eyesYoung : free && free.dataset.eyesSelect;
    if (young !== undefined) eyesPair(parts, young, button.dataset.eyesGrown);
  });
  document.addEventListener("dragstart", (event) => {
    const button = event.target.closest && event.target.closest("[data-eyes-young]");
    if (button && event.dataTransfer) {
      event.dataTransfer.setData("text/plain", button.dataset.eyesYoung);
      event.dataTransfer.effectAllowed = "link";
    }
  });
  document.addEventListener("dragover", (event) => {
    if (event.target.closest && event.target.closest("[data-eyes-grown]")) event.preventDefault();
  });
  document.addEventListener("drop", (event) => {
    const button = event.target.closest && event.target.closest("[data-eyes-grown]");
    const parts = button && eyesParts(button);
    if (!parts || !event.dataTransfer) return;
    event.preventDefault();
    const young = event.dataTransfer.getData("text/plain");
    if (young !== "") eyesPair(parts, young, button.dataset.eyesGrown);
  });
  document.addEventListener("change", (event) => {
    if (!event.target.matches || !event.target.matches("select[data-eyes-select]")) return;
    const parts = eyesParts(event.target);
    if (parts) eyesSync(parts);
  });
  function eyesStart() {
    const board = document.querySelector("#quiz-card [data-eyes-board]");
    const parts = board && eyesParts(board);
    if (!parts) return;
    const first = parts.board.querySelector("[data-eyes-young]");
    if (first) first.setAttribute("aria-pressed", "true");
    eyesSync(parts);
  }
  eyesStart();
  document.body.addEventListener("htmx:afterSwap", eyesStart);

  // --- Celebrations (docs/spec/celebrations.md) ------------------------------------------
  // A new level or badge: a full-screen window, one screen each (the level first). The ring
  // fills with the new belt, confetti falls for 2.5 s, each screen accepted is marked seen
  // (sendBeacon, so it arrives while navigating away). With «Reducir movimiento», only a fade.
  const calmMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  function confetti(dialog, colour) {
    const canvas = dialog.querySelector(".celebration-confetti");
    if (!canvas || calmMotion.matches) return;
    const context = canvas.getContext("2d");
    const ratio = window.devicePixelRatio || 1;
    canvas.width = canvas.clientWidth * ratio;
    canvas.height = canvas.clientHeight * ratio;
    const colours = [colour, "#f5c518", "#ffe082", colour];
    const pieces = Array.from({ length: 120 }, () => ({
      x: Math.random() * canvas.width, y: -Math.random() * canvas.height * 0.5,
      vx: (Math.random() - 0.5) * 2 * ratio, vy: (2 + Math.random() * 3) * ratio,
      size: (5 + Math.random() * 6) * ratio, turn: Math.random() * Math.PI, spin: (Math.random() - 0.5) * 0.3,
      colour: colours[Math.floor(Math.random() * colours.length)],
    }));
    const started = performance.now();
    const frame = (now) => {
      context.clearRect(0, 0, canvas.width, canvas.height);
      const left = 2500 - (now - started);
      if (left <= 0 || !dialog.open) return;
      context.globalAlpha = Math.min(1, left / 500);
      pieces.forEach((p) => {
        p.x += p.vx; p.y += p.vy; p.turn += p.spin;
        context.save(); context.translate(p.x, p.y); context.rotate(p.turn);
        context.fillStyle = p.colour; context.fillRect(-p.size / 2, -p.size / 4, p.size, p.size / 2);
        context.restore();
      });
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }
  function fillRing(screen) {
    const ring = screen.querySelector("[data-celebration-ring]");
    if (!ring) return;
    if (!ring.hasAttribute("data-fill") || calmMotion.matches) { ring.style.setProperty("--p", "100"); return; }
    const started = performance.now();
    const step = (now) => {
      const t = Math.min(1, (now - started) / 1000);
      ring.style.setProperty("--p", String(Math.round(100 * (1 - (1 - t) ** 3))));
      if (t < 1) requestAnimationFrame(step); else screen.classList.add("filled");
    };
    ring.style.setProperty("--p", "0");
    requestAnimationFrame(step);
  }
  function setupCelebration(dialog) {
    if (!dialog || dialog.dataset.ready || typeof dialog.showModal !== "function") return;
    dialog.dataset.ready = "true";
    const screens = Array.from(dialog.querySelectorAll("[data-celebration-screen]"));
    let current = 0;
    const markSeen = (screen) => {
      if (!screen || screen.dataset.seen) return;
      screen.dataset.seen = "true";
      const body = new FormData();
      body.append("csrfmiddlewaretoken", csrfToken());
      const url = dialog.dataset.seenUrl.replace(/\/0\/seen\/$/, `/${screen.dataset.id}/seen/`);
      if (!(navigator.sendBeacon && navigator.sendBeacon(url, body))) {
        fetch(url, { method: "POST", credentials: "same-origin", body, keepalive: true }).catch(() => {});
      }
    };
    const show = (index) => {
      current = index;
      screens.forEach((screen, i) => { screen.hidden = i !== index; });
      const screen = screens[index];
      screen.classList.remove("filled");
      fillRing(screen);
      confetti(dialog, getComputedStyle(screen).getPropertyValue("--to") || "#f5c518");
      if (navigator.vibrate && !calmMotion.matches) { try { navigator.vibrate(60); } catch (error) { /* not allowed */ } }
      const title = screen.querySelector(".celebration-title");
      if (title) title.focus();
    };
    dialog.addEventListener("click", (event) => {
      if (event.target.closest("[data-celebration-next]")) {
        markSeen(screens[current]);
        if (current + 1 < screens.length) show(current + 1); else dialog.close();
      } else if (event.target.closest("[data-celebration-progress]")) {
        markSeen(screens[current]);
      }
    });
    dialog.addEventListener("cancel", () => markSeen(screens[current]));
    dialog.addEventListener("close", () => { markSeen(screens[current]); document.dispatchEvent(new CustomEvent("celebration:closed")); });
    dialog.showModal();
    show(0);
  }
  // After an action that earned one (the response says «HX-Trigger: celebration»): never
  // in the middle of a quiz game, nor over another open window.
  document.addEventListener("celebration", () => {
    if (document.querySelector("[data-celebration-wait]") || document.querySelector("dialog[data-celebration][open]")) return;
    fetch("/celebrations/next/", { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then((response) => (response.status === 200 ? response.text() : ""))
      .then((html) => {
        if (!html) return;
        document.querySelectorAll("dialog[data-celebration]").forEach((old) => old.remove());
        document.body.insertAdjacentHTML("beforeend", html);
        setupCelebration(document.querySelector("dialog[data-celebration]:not([data-ready])"));
      })
      .catch(() => {});
  });

  // --- What's new (docs/spec/whats-new.md) -------------------------------------------
  // Shown once on a full page; closing it in any way (Entendido, ✕, Esc, the backdrop or
  // «Probar») marks the entries seen. sendBeacon still arrives while navigating away. A
  // celebration goes first: what's new waits for it to close.
  function openWhatsNew() {
  const whatsNew = document.querySelector("dialog[data-whats-new]");
  if (whatsNew && typeof whatsNew.showModal === "function") {
    let marked = false;
    const markSeen = () => {
      if (marked) return;
      marked = true;
      const body = new FormData();
      body.append("csrfmiddlewaretoken", csrfToken());
      body.append("seq", whatsNew.dataset.seq);
      if (!(navigator.sendBeacon && navigator.sendBeacon(whatsNew.dataset.seenUrl, body))) {
        fetch(whatsNew.dataset.seenUrl, { method: "POST", credentials: "same-origin", body, keepalive: true }).catch(() => {});
      }
    };
    whatsNew.addEventListener("close", markSeen);
    whatsNew.querySelectorAll("[data-whats-new-try]").forEach((link) => link.addEventListener("click", markSeen));
    whatsNew.showModal();
    const title = whatsNew.querySelector("h2");
    if (title) title.focus();
  }
  }
  const pageCelebration = document.querySelector("dialog[data-celebration]");
  if (pageCelebration) {
    document.addEventListener("celebration:closed", openWhatsNew, { once: true });
    setupCelebration(pageCelebration);
  } else {
    openWhatsNew();
  }

  // --- Photo view: prefetch the previous and next photos -------------------------------
  // Only on connections without data saving, so swiping shows them at once.
  function prefetchNeighbours(root) {
    if (navigator.connection && navigator.connection.saveData) return;
    root.querySelectorAll("[data-prefetch]").forEach((el) => {
      el.dataset.prefetch.split(" ").filter(Boolean).forEach((href) => {
        if (document.head.querySelector(`link[rel="prefetch"][href="${CSS.escape(href)}"]`)) return;
        const link = document.createElement("link");
        link.rel = "prefetch";
        link.as = "image";
        link.href = href;
        document.head.appendChild(link);
      });
    });
  }
  prefetchNeighbours(document);
  document.body.addEventListener("htmx:afterSwap", (event) => prefetchNeighbours(event.target));

  const INSTALL_DISMISS_KEY = "phototag:install-dismissed-at";
  const PUSH_DISMISS_KEY = "phototag:push-prompt-dismissed-at";
  const INSTALL_PROMPT_WAIT_MS = 2500;
  let deferredInstall = null;

  function isInstalled() {
    return window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  }

  // Which install flow the user agent supports: "ios", "android" or null (desktop).
  function mobilePlatform() {
    const ua = navigator.userAgent || "";
    // iPadOS reports itself as a Mac; touch support gives it away.
    if (/iPhone|iPad|iPod/i.test(ua) || (/Macintosh/i.test(ua) && navigator.maxTouchPoints > 1)) {
      return "ios";
    }
    const mobile = navigator.userAgentData ? navigator.userAgentData.mobile : /Mobi/i.test(ua);
    return /Android/i.test(ua) || mobile ? "android" : null;
  }

  function showBanner(id) {
    const banner = document.getElementById(id);
    if (!banner) return null;
    banner.hidden = false;
    document.body.classList.add("has-banner");
    return banner;
  }

  function hideBanner(id) {
    const banner = document.getElementById(id);
    if (banner) banner.hidden = true;
    if (!document.querySelector(".banner:not([hidden])")) document.body.classList.remove("has-banner");
  }

  function showInstallBanner(mode) {
    const banner = showBanner("install-banner");
    if (!banner) return;
    banner.querySelectorAll("[data-install-hint]").forEach((hint) => {
      hint.hidden = hint.dataset.installHint !== mode;
    });
    banner.querySelector('[data-install-action="install"]').hidden = mode !== "prompt";
  }

  function hideInstallBanner(remember) {
    hideBanner("install-banner");
    if (remember) storageSet(INSTALL_DISMISS_KEY, String(Date.now()));
  }

  // «Instalar la app» in the avatar menu: always reachable, even after «Ahora no».
  function installMode() {
    if (isInstalled()) return null;
    if (deferredInstall) return "prompt";
    return mobilePlatform();
  }

  function syncInstallMenu() {
    const item = document.querySelector("[data-install-open]");
    if (item) item.hidden = !installMode();
  }

  function promptInstall() {
    const prompt = deferredInstall;
    deferredInstall = null;
    prompt.prompt();
    prompt.userChoice.then((choice) => {
      hideInstallBanner(choice.outcome !== "accepted");
      syncInstallMenu();
    });
  }

  // Chromium fires this when the app is installable; keep it to prompt later.
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    deferredInstall = event;
    syncInstallMenu();
    if (mobilePlatform() && !isInstalled() && !recentlyDismissed(INSTALL_DISMISS_KEY)) showInstallBanner("prompt");
  });

  window.addEventListener("appinstalled", () => {
    deferredInstall = null;
    hideInstallBanner(false);
    syncInstallMenu();
  });

  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-install-open]");
    if (opener) {
      opener.closest("details")?.removeAttribute("open");
      const mode = installMode();
      if (mode === "prompt") promptInstall();
      else if (mode) showInstallBanner(mode); // the steps, even if dismissed before
      return;
    }
    const action = event.target.closest("[data-install-action]");
    if (!action) return;
    if (action.dataset.installAction === "dismiss") {
      hideInstallBanner(true);
      return;
    }
    if (deferredInstall) promptInstall();
  });

  ready(() => {
    syncInstallMenu();
    const platform = mobilePlatform();
    if (!platform || isInstalled() || recentlyDismissed(INSTALL_DISMISS_KEY)) return;
    if (platform === "ios") {
      showInstallBanner("ios"); // iOS has no install prompt: explain the Share menu.
      return;
    }
    // Android: wait for Chromium's prompt; otherwise (e.g. Firefox) explain the menu.
    window.setTimeout(() => {
      if (!deferredInstall && !isInstalled()) showInstallBanner("android");
    }, INSTALL_PROMPT_WAIT_MS);
  });

  // --- Push notifications -------------------------------------------------------------
  function base64UrlToBytes(value) {
    const padded = value + "=".repeat((4 - (value.length % 4)) % 4);
    const binary = window.atob(padded.replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(binary, (char) => char.charCodeAt(0));
  }

  function pushSupported() {
    return "serviceWorker" in navigator && "PushManager" in window
      && "Notification" in window && window.isSecureContext;
  }

  async function pushRegistration() {
    return (await navigator.serviceWorker.getRegistration("/"))
      || navigator.serviceWorker.register("/sw.js");
  }

  async function postJSON(url, body) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
      body: JSON.stringify(body || {}),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }

  // Ask permission (must follow a tap: iOS requires it) and register this device.
  async function subscribeDevice(publicKey, subscribeUrl) {
    if (await Notification.requestPermission() !== "granted") return false;
    const registration = await pushRegistration();
    const subscription = (await registration.pushManager.getSubscription())
      || await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: base64UrlToBytes(publicKey) });
    await postJSON(subscribeUrl, subscription.toJSON());
    return true;
  }

  async function currentPushState() {
    if (!pushSupported()) return mobilePlatform() === "ios" && !isInstalled() ? "ios-install" : "unsupported";
    if (Notification.permission === "denied") return "denied";
    const registration = await pushRegistration();
    return (await registration.pushManager.getSubscription()) ? "on" : "off";
  }

  // Installed app without notifications on this device: offer to turn them on.
  ready(async () => {
    const { pushKey, subscribeUrl } = document.body.dataset;
    if (!pushKey || !isInstalled() || !pushSupported() || recentlyDismissed(PUSH_DISMISS_KEY)) return;
    if (document.getElementById("push-card")) return; // the profile card already offers it
    try {
      if (await currentPushState() !== "off") return;
    } catch (error) {
      return;
    }
    const banner = showBanner("push-banner");
    if (!banner) return;
    banner.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-push-banner]");
      if (!button) return;
      if (button.dataset.pushBanner === "dismiss") {
        storageSet(PUSH_DISMISS_KEY, String(Date.now()));
        hideBanner("push-banner");
        return;
      }
      button.disabled = true;
      try {
        if (await subscribeDevice(pushKey, subscribeUrl)) hideBanner("push-banner");
        else { storageSet(PUSH_DISMISS_KEY, String(Date.now())); hideBanner("push-banner"); }
      } catch (error) {
        banner.querySelector("[data-push-banner-error]").hidden = false;
        button.disabled = false;
      }
    });
  });

  function showPushState(card, state, message) {
    card.querySelectorAll("[data-push-state]").forEach((el) => { el.hidden = el.dataset.pushState !== state; });
    card.querySelector('[data-push-action="enable"]').hidden = state !== "off";
    card.querySelector('[data-push-action="disable"]').hidden = state !== "on";
    card.querySelector('[data-push-action="test"]').hidden = state !== "on";
    const note = card.querySelector("[data-push-message]");
    note.textContent = message || "";
    note.hidden = !message;
  }

  ready(async () => {
    const card = document.getElementById("push-card");
    if (!card) return;
    try {
      showPushState(card, await currentPushState());
    } catch (error) {
      showPushState(card, "unsupported");
    }

    card.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-push-action]");
      if (!button) return;
      button.disabled = true;
      try {
        const action = button.dataset.pushAction;
        if (action === "enable") {
          if (!await subscribeDevice(card.dataset.vapidKey, card.dataset.subscribeUrl)) {
            showPushState(card, "denied");
            return;
          }
          window.location.reload(); // refresh the device list
        } else if (action === "disable") {
          const registration = await pushRegistration();
          const subscription = await registration.pushManager.getSubscription();
          if (subscription) {
            await postJSON(card.dataset.unsubscribeUrl, { endpoint: subscription.endpoint });
            await subscription.unsubscribe();
          }
          window.location.reload();
        } else if (action === "test") {
          const result = await postJSON(card.dataset.testUrl);
          showPushState(card, "on", result.message);
        }
      } catch (error) {
        showPushState(card, await currentPushState().catch(() => "unsupported"), card.dataset.errorText);
      } finally {
        button.disabled = false;
      }
    });
  });

  // Re-select the highlighted face after HTMX swaps the workspace.
  document.addEventListener("htmx:afterSwap", () => {
    const selected = document.querySelector(".face-box.selected");
    if (selected) {
      const panel = document.getElementById(`face-panel-${selected.dataset.face}`);
      if (panel) panel.classList.add("highlight");
    }
  });

  // --- Crop editor: move the edges over the original scan and straighten -------------
  // Same geometry as scanner/services/recrop.py: view = photo as shown (already turned);
  // scan point = centre + R(angle)·(u, v) with (u, v) relative to the crop centre.
  // Perspective mode instead shows the whole original (turned like the photo) with four
  // free corners, kept in scan pixels and in on-screen order (TL, TR, BR, BL).
  function initCropEditor(root) {
    const data = JSON.parse(document.getElementById("crop-data").textContent);
    const canvas = root.querySelector("[data-crop-canvas]");
    const image = root.querySelector("[data-crop-preview]");
    const slider = root.querySelector("[data-crop-angle]");
    const angleOut = root.querySelector("[data-crop-angle-value]");
    const outside = root.querySelector("[data-crop-outside]");
    const save = root.querySelector("[data-crop-save]");
    const form = root.querySelector("form");
    const ctx = canvas.getContext("2d");
    const W = data.width, H = data.height, r = ((data.rotation % 360) + 360) % 360;
    const Wu = r % 180 ? H : W, Hu = r % 180 ? W : H;
    const margin = 0.25 * Math.max(W, H);
    const HANDLE = 22; // px on screen
    let box = { x0: 0, y0: 0, x1: W, y1: H };
    let base = { ...box }; // box chosen by hand; straightening shrinks a copy of it
    let view = { k: 1, ox: 0, oy: 0 };
    let drag = null;
    // Zoom on top of the fitted view: screen = centre + (fitted - centre) * zoom + pan.
    let zoom = 1, pan = [0, 0], panning = null, pinch = null;
    const pointers = new Map();
    const MAX_ZOOM = 8;
    const SW = data.scanWidth || image.naturalWidth, SH = data.scanHeight || image.naturalHeight;
    const TW = r % 180 ? SH : SW, TH = r % 180 ? SW : SH; // the original, turned
    const initialQuad = data.quad ? data.quad.map((p) => [...p]) : [[0, 0], [SW, 0], [SW, SH], [0, SH]];
    let quad = initialQuad.map((p) => [...p]);
    let full = { k: 1, ox: 0, oy: 0 };
    let mode = root.dataset.mode === "quad" ? "quad" : "box";
    const badQuad = root.querySelector("[data-crop-bad-quad]");
    const detectNone = root.querySelector("[data-crop-detect-none]");
    const angle = () => data.angle + Number(slider.value);
    const rad = (deg) => (deg * Math.PI) / 180;

    // Geometry in static/js/crop_geometry.js. A pivot ({view, scan}) makes the scan point
    // under it stay still on screen while straightening; null: turn around the crop centre.
    const geo = window.PhotoTagCropGeometry.create({
      W, H, rotation: r, inset: data.inset, w: data.w, h: data.h, cx: data.cx, cy: data.cy,
    });
    let pivot = null;
    let tool = null; // "pivot": the next tap places it; "line": dragging draws a line
    let line = null; // {from, to} in canvas pixels while drawing
    const PIVOT_RADIUS = 12, MIN_LINE = 24; // px on screen
    const mapping = () => geo.mapping(pivot);
    const toScan = (x, y, deg) => geo.toScan(x, y, deg, pivot);
    // Inverse of toScan: view point of a scan point.
    const fromScan = (X, Y, deg) => geo.fromScan(X, Y, deg, pivot);

    // Bounding box, in view coordinates, of the whole scan turned like the photo.
    function scanBounds(deg) {
      const points = [[0, 0], [SW, 0], [SW, SH], [0, SH]].map(([X, Y]) => fromScan(X, Y, deg));
      const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
      return { x0: Math.min(...xs), y0: Math.min(...ys), x1: Math.max(...xs), y1: Math.max(...ys) };
    }

    // The box may go anywhere on the scan (even over another detected photo: detection is
    // only a help); the view follows with zoom, pan and auto-scroll.
    function valid(b, deg) {
      if (b.x1 - b.x0 < data.minSide || b.y1 - b.y0 < data.minSide) return false;
      if (!data.scanWidth) {
        // Scan size unknown: stay within what the canvas shows, so every edge can be grabbed.
        const { k, ox, oy, width, height } = view;
        return !(b.x0 < -ox / k || b.y0 < -oy / k || b.x1 > (width - ox) / k || b.y1 > (height - oy) / k);
      }
      return [[b.x0, b.y0], [b.x1, b.y0], [b.x1, b.y1], [b.x0, b.y1]].every(([x, y]) => {
        const [sx, sy] = toScan(x, y, deg);
        return sx >= -1 && sy >= -1 && sx <= data.scanWidth + 1 && sy <= data.scanHeight + 1;
      });
    }

    function resize() {
      const dpr = window.devicePixelRatio || 1;
      const width = canvas.clientWidth, height = canvas.clientHeight;
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      const k = Math.min(width / (W + 2 * margin), height / (H + 2 * margin));
      view = { k, ox: (width - k * W) / 2, oy: (height - k * H) / 2, dpr, width, height };
      const pad = 16;
      const kf = Math.min((width - 2 * pad) / TW, (height - 2 * pad) / TH);
      full = { k: kf, ox: (width - kf * TW) / 2, oy: (height - kf * TH) / 2 };
      keepInRange();
      draw();
    }

    // --- Perspective mode -----------------------------------------------------------
    function turnScan(X, Y) {
      if (r === 90) return [SH - Y, X];
      if (r === 180) return [SW - X, SH - Y];
      if (r === 270) return [Y, SW - X];
      return [X, Y];
    }

    function unturnScan(tx, ty) {
      if (r === 90) return [ty, SH - tx];
      if (r === 180) return [SW - tx, SH - ty];
      if (r === 270) return [SW - ty, tx];
      return [tx, ty];
    }

    function eff(fitted) {
      const cx = view.width / 2, cy = view.height / 2;
      return { k: fitted.k * zoom, ox: cx + (fitted.ox - cx) * zoom + pan[0], oy: cy + (fitted.oy - cy) * zoom + pan[1] };
    }

    // In box mode the zoom goes below the fitted view (1) until the whole scan fits.
    function minZoom() {
      if (mode !== "box" || !view.width) return 1;
      const b = scanBounds(angle()), pad = 16;
      const fit = Math.min(
        (view.width - 2 * pad) / ((b.x1 - b.x0) * view.k),
        (view.height - 2 * pad) / ((b.y1 - b.y0) * view.k),
      );
      return Math.max(0.02, Math.min(1, fit));
    }

    // Pan that puts the centre of the scan in the middle of the canvas at zoom `z`.
    function scanCentrePan(z) {
      const b = scanBounds(angle());
      const bx = (b.x0 + b.x1) / 2, by = (b.y0 + b.y1) / 2;
      return [-(view.ox - view.width / 2 + bx * view.k) * z, -(view.oy - view.height / 2 + by * view.k) * z];
    }

    // Box mode: the middle of the canvas never leaves the scan.
    function clampPan() {
      if (mode !== "box") return;
      const b = scanBounds(angle()), e = eff(view);
      const cx = view.width / 2, cy = view.height / 2;
      const sx0 = e.ox + b.x0 * e.k, sx1 = e.ox + b.x1 * e.k;
      const sy0 = e.oy + b.y0 * e.k, sy1 = e.oy + b.y1 * e.k;
      if (sx0 > cx) pan[0] -= sx0 - cx; else if (sx1 < cx) pan[0] += cx - sx1;
      if (sy0 > cy) pan[1] -= sy0 - cy; else if (sy1 < cy) pan[1] += cy - sy1;
    }

    function keepInRange() {
      const low = minZoom();
      if (zoom < low) { zoom = low; pan = scanCentrePan(low); }
      clampPan();
    }

    function zoomAt(factor, px, py) {
      const low = minZoom();
      const next = Math.max(low, Math.min(MAX_ZOOM, zoom * factor));
      const cx = view.width / 2, cy = view.height / 2;
      if (mode === "quad" && next === 1) pan = [0, 0];
      else if (mode === "box" && next === low && low < 1) pan = scanCentrePan(next);
      else pan = [
        px - cx - (px - cx - pan[0]) * (next / zoom),
        py - cy - (py - cy - pan[1]) * (next / zoom),
      ];
      zoom = next;
      clampPan();
      draw();
    }

    // «Ajustar» toggles between the photo (as the editor opens) and the whole scan.
    const atPhoto = () => zoom === 1 && pan[0] === 0 && pan[1] === 0;
    function framePhoto() { zoom = 1; pan = [0, 0]; draw(); }
    function frameScan() { zoom = minZoom(); pan = scanCentrePan(zoom); clampPan(); draw(); }
    const fitButton = root.querySelector('[data-crop-zoom="fit"]');
    function syncFitButton() {
      if (!fitButton) return;
      const labels = fitButton.dataset;
      const label = mode !== "box" ? labels.labelScreen : atPhoto() ? labels.labelScan : labels.labelPhoto;
      fitButton.setAttribute("aria-label", label);
      fitButton.title = label;
    }

    const toCanvas = ([X, Y]) => {
      const [tx, ty] = turnScan(X, Y), f = eff(full);
      return [f.ox + tx * f.k, f.oy + ty * f.k];
    };
    const fromCanvas = (cx, cy) => { const f = eff(full); return unturnScan((cx - f.ox) / f.k, (cy - f.oy) / f.k); };

    function drawOriginal(transform) {
      ctx.save();
      transform();
      if (r === 90) { ctx.translate(SH, 0); ctx.rotate(Math.PI / 2); }
      else if (r === 180) { ctx.translate(SW, SH); ctx.rotate(Math.PI); }
      else if (r === 270) { ctx.translate(0, SW); ctx.rotate(-Math.PI / 2); }
      const s = image.naturalWidth / SW;
      ctx.scale(1 / s, 1 / s);
      ctx.drawImage(image, 0, 0);
      ctx.restore();
    }

    function validQuad(points) {
      for (let i = 0; i < 4; i++) {
        const [ax, ay] = points[i], [bx, by] = points[(i + 1) % 4], [cx, cy] = points[(i + 2) % 4];
        if ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax) <= 0) return false; // convex, clockwise
        if (Math.hypot(bx - ax, by - ay) < data.minSide) return false;
      }
      return points.every(([x, y]) => x >= -1 && y >= -1 && x <= SW + 1 && y <= SH + 1);
    }

    function drawQuad() {
      const { dpr, width, height } = view;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);
      drawOriginal(() => { const f = eff(full); ctx.translate(f.ox, f.oy); ctx.scale(f.k, f.k); });
      const corners = quad.map(toCanvas);
      ctx.fillStyle = "rgba(0, 0, 0, 0.55)";
      ctx.beginPath();
      ctx.rect(0, 0, width, height);
      corners.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
      ctx.closePath();
      ctx.fill("evenodd");
      drawOthers(toCanvas);
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 2;
      ctx.beginPath();
      corners.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
      ctx.closePath();
      ctx.stroke();
      ctx.fillStyle = "#fff";
      for (const [x, y] of corners) { ctx.beginPath(); ctx.arc(x, y, 9, 0, 2 * Math.PI); ctx.fill(); }
      if (drag && drag.corner !== undefined) drawLoupe(corners[drag.corner]);
    }

    // Magnified view around the corner being dragged, away from the finger.
    function drawLoupe([px, py]) {
      const radius = 64, zoom = 3;
      const lx = px < view.width / 2 ? view.width - radius - 12 : radius + 12, ly = radius + 12;
      ctx.save();
      ctx.beginPath();
      ctx.arc(lx, ly, radius, 0, 2 * Math.PI);
      ctx.clip();
      ctx.fillStyle = "#111";
      ctx.fillRect(lx - radius, ly - radius, 2 * radius, 2 * radius);
      drawOriginal(() => {
        ctx.translate(lx, ly); ctx.scale(zoom, zoom); ctx.translate(-px, -py);
        const f = eff(full);
        ctx.translate(f.ox, f.oy); ctx.scale(f.k, f.k);
      });
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(lx - 10, ly); ctx.lineTo(lx + 10, ly); ctx.moveTo(lx, ly - 10); ctx.lineTo(lx, ly + 10);
      ctx.stroke();
      ctx.restore();
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(lx, ly, radius, 0, 2 * Math.PI); ctx.stroke();
    }

    // The other photos already cut from this scan, so the box is not drawn over one by
    // mistake (and a missed photo is easy to spot). Detection is only a help: it may.
    function drawOthers(toScreen) {
      if (!data.others || !data.others.length) return;
      ctx.save();
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.font = "600 12px system-ui, sans-serif";
      ctx.textBaseline = "top";
      for (const other of data.others) {
        const points = other.corners.map(toScreen);
        ctx.beginPath();
        points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
        ctx.closePath();
        ctx.fillStyle = "rgba(138, 180, 255, 0.18)";
        ctx.fill();
        ctx.strokeStyle = "rgba(138, 180, 255, 0.9)";
        ctx.stroke();
        const [lx, ly] = points.reduce((a, b) => (b[1] < a[1] || (b[1] === a[1] && b[0] < a[0]) ? b : a));
        const label = other.label, tw = ctx.measureText(label).width;
        ctx.fillStyle = "rgba(0, 0, 0, 0.6)";
        ctx.fillRect(lx + 4, ly + 4, tw + 8, 18);
        ctx.fillStyle = "#fff";
        ctx.fillText(label, lx + 8, ly + 7);
      }
      ctx.restore();
    }

    function hitCorner(cx, cy) {
      let best = -1, distance = HANDLE * 1.5;
      quad.map(toCanvas).forEach(([x, y], i) => {
        const d = Math.hypot(x - cx, y - cy);
        if (d < distance) { best = i; distance = d; }
      });
      return best;
    }

    function draw() {
      if (mode === "quad") drawQuad(); else drawBox();
      syncFitButton();
    }

    function drawBox() {
      const { dpr, width, height } = view;
      const { k, ox, oy } = eff(view);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);
      ctx.save();
      ctx.translate(ox, oy);
      ctx.scale(k, k);
      if (r === 90) { ctx.translate(Hu, 0); ctx.rotate(Math.PI / 2); }
      else if (r === 180) { ctx.translate(Wu, Hu); ctx.rotate(Math.PI); }
      else if (r === 270) { ctx.translate(0, Wu); ctx.rotate(-Math.PI / 2); }
      const { origin, offset } = mapping();
      ctx.translate(data.w / 2 - data.inset + offset[0], data.h / 2 - data.inset + offset[1]);
      ctx.rotate(-rad(angle()));
      ctx.translate(-origin[0], -origin[1]);
      const s = image.naturalWidth / (data.scanWidth || image.naturalWidth);
      ctx.scale(1 / s, 1 / s);
      ctx.drawImage(image, 0, 0);
      ctx.restore();

      // Dim everything outside the crop, then the frame, thirds and handles.
      const x = ox + box.x0 * k, y = oy + box.y0 * k;
      const w = (box.x1 - box.x0) * k, h = (box.y1 - box.y0) * k;
      ctx.fillStyle = "rgba(0, 0, 0, 0.55)";
      ctx.beginPath();
      ctx.rect(0, 0, width, height);
      ctx.rect(x, y, w, h);
      ctx.fill("evenodd");
      drawOthers(([X, Y]) => {
        const [vx, vy] = fromScan(X, Y, angle());
        return [ox + vx * k, oy + vy * k];
      });
      ctx.strokeStyle = "rgba(255, 255, 255, 0.45)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const f of [1 / 3, 2 / 3]) {
        ctx.moveTo(x + w * f, y); ctx.lineTo(x + w * f, y + h);
        ctx.moveTo(x, y + h * f); ctx.lineTo(x + w, y + h * f);
      }
      ctx.stroke();
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 2;
      ctx.strokeRect(x, y, w, h);
      ctx.fillStyle = "#fff";
      for (const [hx, hy] of [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]) {
        ctx.beginPath(); ctx.arc(hx, hy, 7, 0, 2 * Math.PI); ctx.fill();
      }
      for (const [hx, hy, horizontal] of [[x + w / 2, y, true], [x + w / 2, y + h, true], [x, y + h / 2, false], [x + w, y + h / 2, false]]) {
        if (horizontal) ctx.fillRect(hx - 14, hy - 3, 28, 6);
        else ctx.fillRect(hx - 3, hy - 14, 6, 28);
      }
      if (pivot) drawPivot(pivotScreen());
      if (line) drawLine(line);
    }

    const pivotScreen = () => {
      const e = eff(view);
      return [e.ox + pivot.view[0] * e.k, e.oy + pivot.view[1] * e.k];
    };

    // A 24 px target: a dark outline under a white one shows on light and dark photos.
    function drawPivot([px, py]) {
      ctx.save();
      for (const [style, width] of [["rgba(0, 0, 0, 0.75)", 4], ["#fff", 2]]) {
        ctx.strokeStyle = style;
        ctx.lineWidth = width;
        ctx.beginPath();
        ctx.arc(px, py, PIVOT_RADIUS - 3, 0, 2 * Math.PI);
        ctx.moveTo(px - PIVOT_RADIUS, py); ctx.lineTo(px - 4, py);
        ctx.moveTo(px + 4, py); ctx.lineTo(px + PIVOT_RADIUS, py);
        ctx.moveTo(px, py - PIVOT_RADIUS); ctx.lineTo(px, py - 4);
        ctx.moveTo(px, py + 4); ctx.lineTo(px, py + PIVOT_RADIUS);
        ctx.stroke();
      }
      ctx.restore();
    }

    function drawLine({ from, to }) {
      ctx.save();
      ctx.lineWidth = 2;
      for (const [style, dash] of [["rgba(0, 0, 0, 0.75)", []], ["#fff", [8, 6]]]) {
        ctx.strokeStyle = style;
        ctx.setLineDash(dash);
        ctx.beginPath(); ctx.moveTo(...from); ctx.lineTo(...to); ctx.stroke();
      }
      ctx.setLineDash([]);
      for (const [hx, hy] of [from, to]) {
        ctx.fillStyle = "#fff";
        ctx.strokeStyle = "rgba(0, 0, 0, 0.75)";
        ctx.beginPath(); ctx.arc(hx, hy, 7, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
      }
      ctx.restore();
    }

    // Largest copy of the hand-picked box, scaled about its centre, that fits the scan.
    function fitToAngle() {
      if (valid(base, angle())) { box = { ...base }; return; }
      const mx = (base.x0 + base.x1) / 2, my = (base.y0 + base.y1) / 2;
      const scaled = (f) => ({
        x0: mx - (mx - base.x0) * f, x1: mx + (base.x1 - mx) * f,
        y0: my - (my - base.y0) * f, y1: my + (base.y1 - my) * f,
      });
      let lo = 0, hi = 1;
      for (let i = 0; i < 14; i++) {
        const mid = (lo + hi) / 2;
        if (valid(scaled(mid), angle())) lo = mid; else hi = mid;
      }
      if (valid(scaled(lo), angle())) box = scaled(lo);
    }

    function sync() {
      for (const el of root.querySelectorAll("[data-crop-for]")) el.hidden = el.dataset.cropFor !== mode;
      if (mode === "quad") {
        const ok = validQuad(quad);
        outside.hidden = true;
        badQuad.hidden = ok;
        save.disabled = !ok;
        draw();
        return;
      }
      badQuad.hidden = true;
      syncTools();
      keepInRange();
      const ok = valid(box, angle());
      outside.hidden = ok;
      save.disabled = !ok;
      angleOut.textContent = `${formatDegrees(Number(slider.value))}°`;
      draw();
    }

    // «Fijar punto de giro» and «Trazar línea» (box mode only).
    const pivotButton = root.querySelector('[data-crop-tool="pivot"]');
    const lineButton = root.querySelector('[data-crop-tool="line"]');
    const pivotHint = root.querySelector("[data-crop-pivot-hint]");
    const lineHint = root.querySelector("[data-crop-line-hint]");
    const lineMax = root.querySelector("[data-crop-line-max]");
    function syncTools() {
      pivotButton.setAttribute("aria-pressed", String(Boolean(pivot) || tool === "pivot"));
      lineButton.setAttribute("aria-pressed", String(tool === "line"));
      pivotHint.hidden = !pivot;
      lineHint.hidden = tool !== "line";
      canvas.classList.toggle("crop-canvas-tool", Boolean(tool));
    }

    function placePivot(x, y) {
      pivot = geo.anchor(x, y, angle(), pivot);
      if (tool === "pivot") tool = null;
    }

    // Back to turning around the crop centre without anything moving on screen: the box
    // takes its coordinates under the standard mapping and the view follows it.
    function removePivot() {
      if (tool === "pivot") tool = null;
      if (!pivot) return;
      const shifted = geo.standardBox(box, angle(), pivot);
      const dx = shifted.x0 - box.x0, dy = shifted.y0 - box.y0, k = eff(view).k;
      box = shifted;
      base = { x0: base.x0 + dx, y0: base.y0 + dy, x1: base.x1 + dx, y1: base.y1 + dy };
      pan = [pan[0] - dx * k, pan[1] - dy * k];
      pivot = null;
    }

    function hitPivot(cx, cy) {
      if (!pivot) return false;
      const [px, py] = pivotScreen();
      return Math.hypot(px - cx, py - cy) <= HANDLE;
    }

    const formatDegrees = (value) => value.toLocaleString(document.documentElement.lang || undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });

    // Turn so that the drawn line ends up horizontal or vertical, around its midpoint.
    function finishLine() {
      const { from, to } = line;
      line = null;
      const dx = to[0] - from[0], dy = to[1] - from[1];
      if (Math.hypot(dx, dy) < MIN_LINE) { draw(); return; }
      const e = eff(view);
      const mx = ((from[0] + to[0]) / 2 - e.ox) / e.k, my = ((from[1] + to[1]) / 2 - e.oy) / e.k;
      placePivot(mx, my);
      track("crop.line");
      const wanted = Number(slider.value) + window.PhotoTagCropGeometry.lineTilt(dx, dy);
      const max = Number(slider.max);
      slider.value = Math.max(-max, Math.min(max, wanted)).toFixed(1);
      lineMax.hidden = Math.abs(wanted) <= max + 1e-9;
      tool = null;
      fitToAngle();
      sync();
    }

    function setTool(name) {
      line = null;
      if (name === "pivot") {
        if (pivot || tool === "pivot") removePivot(); else tool = "pivot";
      }
      else tool = tool === name ? null : name;
      sync();
    }

    function pointerView(event) {
      const rect = canvas.getBoundingClientRect();
      const v = eff(view);
      return [(event.clientX - rect.left - v.ox) / v.k, (event.clientY - rect.top - v.oy) / v.k];
    }

    function hit(x, y) {
      const tol = HANDLE / eff(view).k;
      const inY = y > box.y0 - tol && y < box.y1 + tol, inX = x > box.x0 - tol && x < box.x1 + tol;
      const edges = {
        x0: inY && Math.abs(x - box.x0) < tol,
        x1: inY && Math.abs(x - box.x1) < tol,
        y0: inX && Math.abs(y - box.y0) < tol,
        y1: inX && Math.abs(y - box.y1) < tol,
      };
      if (edges.x0 && edges.x1) edges[Math.abs(x - box.x0) < Math.abs(x - box.x1) ? "x1" : "x0"] = false;
      if (edges.y0 && edges.y1) edges[Math.abs(y - box.y0) < Math.abs(y - box.y1) ? "y1" : "y0"] = false;
      if (Object.values(edges).some(Boolean)) return edges;
      if (x > box.x0 && x < box.x1 && y > box.y0 && y < box.y1) return { move: true };
      return null;
    }

    function moved(start, edges, dx, dy) {
      const b = { ...start };
      if (edges.move) { b.x0 += dx; b.x1 += dx; b.y0 += dy; b.y1 += dy; return b; }
      if (edges.x0) b.x0 = Math.min(start.x0 + dx, start.x1 - data.minSide);
      if (edges.x1) b.x1 = Math.max(start.x1 + dx, start.x0 + data.minSide);
      if (edges.y0) b.y0 = Math.min(start.y0 + dy, start.y1 - data.minSide);
      if (edges.y1) b.y1 = Math.max(start.y1 + dy, start.y0 + data.minSide);
      return b;
    }

    function canvasPoint(event) {
      const rect = canvas.getBoundingClientRect();
      return [event.clientX - rect.left, event.clientY - rect.top];
    }

    function startPan(event) {
      if (mode === "quad" && zoom <= 1) return; // box mode: the scan goes on beyond the view
      panning = { x: event.clientX, y: event.clientY, pan: [...pan] };
      canvas.setPointerCapture(event.pointerId);
      canvas.style.cursor = "grabbing";
    }

    canvas.addEventListener("pointerdown", (event) => {
      pointers.set(event.pointerId, [event.clientX, event.clientY]);
      if (pointers.size === 2) { // two fingers: zoom, whatever was being dragged
        const [a, b] = [...pointers.values()];
        pinch = { distance: Math.hypot(a[0] - b[0], a[1] - b[1]), zoom };
        drag = null;
        panning = null;
        if (line) { line = null; draw(); }
        return;
      }
      if (mode === "quad") {
        const corner = hitCorner(...canvasPoint(event));
        if (corner < 0) { startPan(event); return; }
        drag = { corner };
        canvas.setPointerCapture(event.pointerId);
        event.preventDefault();
        draw();
        return;
      }
      const point = canvasPoint(event);
      if (tool === "line") {
        line = { from: point, to: point };
        canvas.setPointerCapture(event.pointerId);
        event.preventDefault();
        return;
      }
      const [x, y] = pointerView(event);
      if (tool === "pivot" || hitPivot(...point)) {
        if (tool === "pivot") { placePivot(x, y); track("crop.pivot"); sync(); }
        drag = { pivot: true };
        canvas.setPointerCapture(event.pointerId);
        event.preventDefault();
        return;
      }
      const edges = hit(x, y);
      if (!edges) { startPan(event); return; }
      drag = { edges, x, y, start: { ...box } };
      canvas.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    canvas.addEventListener("pointermove", (event) => {
      if (pointers.has(event.pointerId)) pointers.set(event.pointerId, [event.clientX, event.clientY]);
      if (pinch && pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        const rect = canvas.getBoundingClientRect();
        const distance = Math.hypot(a[0] - b[0], a[1] - b[1]);
        zoomAt((pinch.zoom * distance) / pinch.distance / zoom, (a[0] + b[0]) / 2 - rect.left, (a[1] + b[1]) / 2 - rect.top);
        return;
      }
      if (panning) {
        pan = [panning.pan[0] + event.clientX - panning.x, panning.pan[1] + event.clientY - panning.y];
        clampPan();
        draw();
        return;
      }
      if (mode === "quad") {
        if (!drag) {
          canvas.style.cursor = hitCorner(...canvasPoint(event)) >= 0 ? "grab" : zoom > 1 ? "move" : "default";
          return;
        }
        const [X, Y] = fromCanvas(...canvasPoint(event));
        quad[drag.corner] = [Math.max(0, Math.min(SW, X)), Math.max(0, Math.min(SH, Y))];
        sync();
        return;
      }
      if (line) { line.to = canvasPoint(event); draw(); return; }
      if (drag && drag.pivot) { placePivot(...pointerView(event)); draw(); return; }
      if (!drag) {
        if (tool) { canvas.style.cursor = "crosshair"; return; }
        if (hitPivot(...canvasPoint(event))) { canvas.style.cursor = "grab"; return; }
        const edges = hit(...pointerView(event));
        const cursor = !edges ? "grab" : edges.move ? "move"
          : (edges.x0 && edges.y0) || (edges.x1 && edges.y1) ? "nwse-resize"
          : (edges.x1 && edges.y0) || (edges.x0 && edges.y1) ? "nesw-resize"
          : edges.x0 || edges.x1 ? "ew-resize" : "ns-resize";
        canvas.style.cursor = cursor;
        return;
      }
      lastPointer = { clientX: event.clientX, clientY: event.clientY };
      dragTo(lastPointer);
      if (!autoScroll) autoScroll = requestAnimationFrame(autoScrollStep);
    });

    function dragTo(point) {
      const [x, y] = pointerView(point);
      const dx = x - drag.x, dy = y - drag.y;
      // Go as far as possible towards the pointer without leaving the scan.
      let lo = 0, hi = 1;
      if (valid(moved(drag.start, drag.edges, dx, dy), angle())) lo = 1;
      else for (let i = 0; i < 10; i++) {
        const mid = (lo + hi) / 2;
        if (valid(moved(drag.start, drag.edges, dx * mid, dy * mid), angle())) lo = mid; else hi = mid;
      }
      const candidate = moved(drag.start, drag.edges, dx * lo, dy * lo);
      if (valid(candidate, angle()) || !valid(drag.start, angle())) box = candidate;
      sync();
    }

    // Dragging near the edge of the canvas scrolls the view that way, faster the closer the
    // pointer gets, so an edge of the box can be taken beyond what the canvas shows.
    const EDGE_ZONE = 32, MAX_SCROLL = 14; // px, px per frame
    let autoScroll = null, lastPointer = null;
    function edgeSpeed(p, size) {
      if (p < EDGE_ZONE) return -MAX_SCROLL * Math.min(1, (EDGE_ZONE - p) / EDGE_ZONE);
      if (p > size - EDGE_ZONE) return MAX_SCROLL * Math.min(1, (p - size + EDGE_ZONE) / EDGE_ZONE);
      return 0;
    }
    function autoScrollStep() {
      autoScroll = null;
      if (!drag || mode !== "box" || !lastPointer || pinch) return;
      const rect = canvas.getBoundingClientRect();
      const vx = edgeSpeed(lastPointer.clientX - rect.left, rect.width);
      const vy = edgeSpeed(lastPointer.clientY - rect.top, rect.height);
      if (!vx && !vy) return;
      const before = [...pan], previous = { ...box };
      pan = [pan[0] - vx, pan[1] - vy];
      clampPan();
      if (Math.abs(pan[0] - before[0]) < 0.01 && Math.abs(pan[1] - before[1]) < 0.01) return;
      dragTo(lastPointer);
      // Barely moved with the view (only the rounding of dragTo's search): the box is
      // against the edge of the scan, so stop where it is.
      const grown = Math.max(...["x0", "y0", "x1", "y1"].map((key) => Math.abs(box[key] - previous[key])));
      if (grown * eff(view).k < 0.5 * Math.max(Math.abs(vx), Math.abs(vy))) {
        box = previous;
        pan = before;
        sync();
        return;
      }
      autoScroll = requestAnimationFrame(autoScrollStep);
    }

    const endDrag = (event) => {
      pointers.delete(event.pointerId);
      if (pointers.size < 2) pinch = null;
      panning = null;
      if (line) { finishLine(); return; }
      if (drag && mode === "box" && !drag.pivot) base = { ...box };
      drag = null;
      if (autoScroll) cancelAnimationFrame(autoScroll);
      autoScroll = lastPointer = null;
      draw();
    };
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      const [x, y] = canvasPoint(event);
      zoomAt(event.deltaY < 0 ? 1.15 : 1 / 1.15, x, y);
    }, { passive: false });
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);

    slider.addEventListener("input", () => {
      lineMax.hidden = true; fitToAngle(); sync();
    });
    root.addEventListener("keydown", (event) => {
      if (mode !== "box") return;
      if (event.key === "Escape" && (line || tool || pivot)) {
        if (line) { line = null; draw(); }
        else if (tool === "line") tool = null;
        else removePivot();
        event.preventDefault();
        sync();
        return;
      }
      if (event.target !== canvas || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === "p" || event.key === "P") {
        const e = eff(view);
        placePivot((view.width / 2 - e.ox) / e.k, (view.height / 2 - e.oy) / e.k);
        track("crop.pivot");
        event.preventDefault();
        sync();
        return;
      }
      const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
      if (pivot && arrows[event.key]) {
        const step = (event.shiftKey ? 20 : 4) / eff(view).k, [sx, sy] = arrows[event.key];
        placePivot(pivot.view[0] + sx * step, pivot.view[1] + sy * step);
        event.preventDefault();
        draw();
      }
    });
    root.addEventListener("click", (event) => {
      const step = event.target.closest("[data-crop-step]");
      if (step) {
        lineMax.hidden = true;
        const value = Number(slider.value) + Number(step.dataset.cropStep);
        slider.value = Math.max(Number(slider.min), Math.min(Number(slider.max), value)).toFixed(1);
        fitToAngle();
        sync();
      }
      if (event.target.closest("[data-crop-reset]")) {
        box = { x0: 0, y0: 0, x1: W, y1: H };
        base = { ...box };
        slider.value = "0";
        pivot = null;
        tool = null;
        line = null;
        lineMax.hidden = true;
        quad = initialQuad.map((p) => [...p]);
        sync();
      }
      const zoomButton = event.target.closest("[data-crop-zoom]");
      if (zoomButton) {
        const action = zoomButton.dataset.cropZoom;
        if (action === "fit") {
          if (mode === "box" && !atPhoto()) framePhoto();
          else if (mode === "box") frameScan();
          else { zoom = 1; pan = [0, 0]; draw(); }
        }
        else zoomAt(action === "in" ? 1.5 : 1 / 1.5, view.width / 2, view.height / 2);
      }
      const toolButton = event.target.closest("[data-crop-tool]");
      if (toolButton) setTool(toolButton.dataset.cropTool);
      const detect = event.target.closest("[data-crop-detect]");
      if (detect) {
        detect.disabled = true;
        detectNone.hidden = true;
        fetch(data.detectUrl, { headers: { Accept: "application/json" } })
          .then((response) => response.json())
          .then((result) => {
            if (result.quad) quad = result.quad;
            else detectNone.hidden = false;
            sync();
          })
          .catch(() => { detectNone.hidden = false; })
          .finally(() => { detect.disabled = false; });
      }
    });
    root.addEventListener("change", (event) => {
      if (!event.target.matches("[data-crop-mode]")) return;
      removePivot();
      tool = null;
      line = null;
      lineMax.hidden = true;
      mode = event.target.value;
      zoom = 1;
      pan = [0, 0];
      drag = null;
      sync();
    });
    form.addEventListener("submit", () => {
      form.querySelector('[data-crop-field="mode"]').value = mode;
      quad.forEach(([x, y], i) => {
        form.querySelector(`[data-crop-field="q${i}x"]`).value = x.toFixed(1);
        form.querySelector(`[data-crop-field="q${i}y"]`).value = y.toFixed(1);
      });
      // The server expects the box under the standard mapping (turning around the crop centre).
      const saved = geo.standardBox(box, angle(), pivot);
      for (const key of ["x0", "y0", "x1", "y1"]) {
        form.querySelector(`[data-crop-field="${key}"]`).value = saved[key].toFixed(1);
      }
      form.querySelector('[data-crop-field="angle"]').value = angle().toFixed(2);
    });
    // For scripts/agents/ui_check.mjs: the scan point under a point of the page, and under
    // the centre of the box (what the saved crop is centred on).
    root.cropEditor = {
      scanAt: (clientX, clientY) => toScan(...pointerView({ clientX, clientY }), angle()),
      boxCentre: () => toScan((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2, angle()),
      angle,
    };
    window.addEventListener("resize", resize);
    resize();
    // A photo added by hand: start from the whole scan, to find the one that is missing.
    if (data.adding) frameScan();
    sync();
  }

  // --- Profile: on wide windows every section is open, with an index that follows -----
  ready(() => {
    const root = document.querySelector("[data-settings]");
    if (!root) return;
    const sections = [...root.querySelectorAll("details.setting")];
    const links = [...root.querySelectorAll("[data-settings-link]")];
    const wide = window.matchMedia("(min-width: 840px)");
    const remembered = new Map(sections.map((s) => [s, s.open]));

    function apply() {
      root.classList.toggle("settings-wide", wide.matches);
      for (const section of sections) section.open = wide.matches ? true : remembered.get(section);
    }
    // Wide: the headers are titles, not toggles. Narrow: remember what the user opened.
    root.addEventListener("click", (event) => {
      if (wide.matches && event.target.closest("details.setting > summary")) event.preventDefault();
    });
    for (const section of sections) {
      section.addEventListener("toggle", () => { if (!wide.matches) remembered.set(section, section.open); });
    }
    wide.addEventListener("change", apply);
    apply();

    if ("IntersectionObserver" in window && links.length) {
      const observer = new IntersectionObserver((items) => {
        const visible = items.filter((item) => item.isIntersecting);
        if (!visible.length) return;
        const id = visible[0].target.id;
        for (const link of links) link.setAttribute("aria-current", link.hash === `#${id}` ? "true" : "false");
      }, { rootMargin: "-20% 0px -60% 0px" });
      sections.forEach((section) => observer.observe(section));
    }
  });

  ready(() => {
    const root = document.querySelector("[data-crop-editor]");
    if (!root) return;
    const image = root.querySelector("[data-crop-preview]");
    if (image.complete && image.naturalWidth) initCropEditor(root);
    else image.addEventListener("load", () => initCropEditor(root), { once: true });
  });

  // --- Family tree / relationship network: pan and zoom of the drawing (5.12) -----------
  // Same model as the photo viewer: a stage with a transformed content, pinch and wheel
  // zoom around a point, drag to move. Tapping a node opens its sheet; dragging does not.
  const PAN_MIN = 0.25;
  const PAN_MAX = 3;
  const panZoom = { root: null, scale: 1, x: 0, y: 0, pointers: new Map(), pinch: null, moved: 0 };

  function panApply() {
    const content = panZoom.root && panZoom.root.querySelector("[data-pan-content]");
    if (content) content.style.transform = `translate(${panZoom.x}px, ${panZoom.y}px) scale(${panZoom.scale})`;
    document.querySelectorAll("[data-pan-zoom-level]").forEach((out) => { out.textContent = `${Math.round(panZoom.scale * 100)} %`; });
  }

  function panZoomAt(factor, cx, cy) {
    const next = Math.min(PAN_MAX, Math.max(PAN_MIN, panZoom.scale * factor));
    const ratio = next / panZoom.scale;
    panZoom.x = cx - (cx - panZoom.x) * ratio;
    panZoom.y = cy - (cy - panZoom.y) * ratio;
    panZoom.scale = next;
    panApply();
  }

  // Start readable (never below 60 %), with the central person as close to the middle as
  // possible while keeping the drawing inside the canvas: a drawing that fits is centred.
  function panAxis(canvas, size, focus, scale) {
    const drawn = size * scale;
    if (drawn <= canvas) return (canvas - drawn) / 2;
    return Math.min(0, Math.max(canvas - drawn, canvas / 2 - focus * scale));
  }

  function panCenter() {
    const root = panZoom.root;
    if (!root) return;
    const svg = root.querySelector("svg");
    const focus = root.querySelector("[data-node-focus]");
    const width = Number(svg.getAttribute("width"));
    const height = Number(svg.getAttribute("height"));
    const fit = Math.min(root.clientWidth / width, root.clientHeight / height);
    panZoom.scale = Math.min(1, Math.max(0.6, fit));
    const fx = focus ? Number(focus.dataset.nodeX) : width / 2;
    const fy = focus ? Number(focus.dataset.nodeY) : height / 2;
    panZoom.x = panAxis(root.clientWidth, width, fx, panZoom.scale);
    panZoom.y = panAxis(root.clientHeight, height, fy, panZoom.scale);
    panApply();
  }

  function initPanZoom() {
    const root = document.querySelector("[data-pan-zoom]");
    if (root === panZoom.root) return;
    panZoom.root = root;
    panZoom.pointers.clear();
    panZoom.pinch = null;
    if (root) panCenter();
  }
  ready(initPanZoom);
  document.addEventListener("htmx:afterSettle", initPanZoom);
  window.addEventListener("resize", () => { if (panZoom.root) panCenter(); });

  function panPoint(event) {
    const r = panZoom.root.getBoundingClientRect();
    return { x: event.clientX - r.left, y: event.clientY - r.top };
  }

  document.addEventListener("pointerdown", (event) => {
    if (!panZoom.root || !panZoom.root.contains(event.target) || event.target.closest(".tree-controls, .tree-legend")) return;
    panZoom.pointers.set(event.pointerId, panPoint(event));
    panZoom.moved = 0;
    panZoom.root.classList.add("dragging");
    if (panZoom.pointers.size === 2) {
      const [a, b] = [...panZoom.pointers.values()];
      panZoom.pinch = {
        distance: Math.hypot(a.x - b.x, a.y - b.y),
        scale: panZoom.scale,
        mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
        origin: { x: panZoom.x, y: panZoom.y },
      };
    }
  });

  window.addEventListener("pointermove", (event) => {
    if (!panZoom.pointers.has(event.pointerId)) return;
    const previous = panZoom.pointers.get(event.pointerId);
    const point = panPoint(event);
    panZoom.pointers.set(event.pointerId, point);
    panZoom.moved += Math.hypot(point.x - previous.x, point.y - previous.y);
    if (panZoom.pointers.size === 2 && panZoom.pinch) {
      const [a, b] = [...panZoom.pointers.values()];
      const p = panZoom.pinch;
      const scale = Math.min(PAN_MAX, Math.max(PAN_MIN, p.scale * Math.hypot(a.x - b.x, a.y - b.y) / (p.distance || 1)));
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      panZoom.x = mid.x - (p.mid.x - p.origin.x) * (scale / p.scale);
      panZoom.y = mid.y - (p.mid.y - p.origin.y) * (scale / p.scale);
      panZoom.scale = scale;
      panApply();
    } else if (panZoom.pointers.size === 1) {
      panZoom.x += point.x - previous.x;
      panZoom.y += point.y - previous.y;
      panApply();
    }
  });

  function endPan(event) {
    if (!panZoom.pointers.delete(event.pointerId)) return;
    if (panZoom.pointers.size < 2) panZoom.pinch = null;
    if (panZoom.pointers.size === 0 && panZoom.root) panZoom.root.classList.remove("dragging");
  }
  window.addEventListener("pointerup", endPan);
  window.addEventListener("pointercancel", endPan);

  document.addEventListener("wheel", (event) => {
    if (!panZoom.root || !panZoom.root.contains(event.target)) return;
    event.preventDefault();
    const point = panPoint(event);
    panZoomAt(Math.exp(-event.deltaY * 0.0015), point.x, point.y);
  }, { passive: false });

  document.addEventListener("click", (event) => {
    const control = event.target.closest("[data-pan-zoom-action]");
    if (control && panZoom.root) {
      const action = control.dataset.panZoomAction;
      const cx = panZoom.root.clientWidth / 2;
      const cy = panZoom.root.clientHeight / 2;
      if (action === "in") panZoomAt(1.4, cx, cy);
      if (action === "out") panZoomAt(1 / 1.4, cx, cy);
      if (action === "center") panCenter();
      return;
    }
    const node = event.target.closest("[data-node]");
    if (!node) return;
    // A drag that ends on a node is not a tap; a tap opens the node sheet (the link,
    // which centres the tree on that person, is the fallback without JS).
    event.preventDefault();
    event.stopPropagation();
    if (event.detail !== 0 && panZoom.moved > TAP_MAX_MOVE) return;  // detail 0: keyboard
    // Desktop (desktop-layout.md 3.3): a click selects the node and fills the side panel;
    // a double click opens the person page.
    const panel = document.querySelector("[data-tree-panel]");
    if (panel && panel.offsetParent !== null) {
      if (event.detail >= 2) { window.location.href = node.dataset.nodeDetail; return; }
      treeSelect(node, panel);
      return;
    }
    const sheet = document.getElementById("sheet-node");
    if (!sheet) { window.location.href = node.getAttribute("href"); return; }
    sheet.querySelector('[data-node-field="name"]').textContent = node.dataset.nodeName;
    const role = sheet.querySelector('[data-node-field="role"]');
    role.textContent = node.dataset.nodeRole || "";
    role.hidden = !node.dataset.nodeRole;
    sheet.querySelector('[data-node-link="center"]').setAttribute("href", node.getAttribute("href"));
    sheet.querySelector('[data-node-link="detail"]').setAttribute("href", node.dataset.nodeDetail);
    sheet.querySelector('[data-node-link="add"]').setAttribute("href", node.dataset.nodeAdd);
    sheet.showModal();
  }, true);


  function treeSelect(node, panel) {
    document.querySelectorAll("[data-node].selected").forEach((n) => n.classList.remove("selected"));
    node.classList.add("selected");
    const id = node.dataset.nodeId;
    const params = new URLSearchParams({ role: node.dataset.nodeRole || "" });
    if (new URLSearchParams(location.search).get("mode") === "social") params.set("mode", "social");
    const url = panel.dataset.treePanel.replace(/\/0\/$/, `/${id}/`) + "?" + params;
    fetch(url, { credentials: "same-origin" })
      .then((response) => (response.ok ? response.text() : Promise.reject(response.status)))
      .then((html) => {
        panel.innerHTML = html;
        if (window.htmx) window.htmx.process(panel);
      })
      .catch(() => { window.location.href = node.dataset.nodeDetail; });
  }

  // ------------------------------------------------ Quiz: photo that sharpens (5.14)
  // The server only serves a pixelation level once its time has come, so this just
  // asks for the next level on schedule (and retries a moment later if it is early).
  const reveal = { timer: null };

  function stopReveal() {
    clearTimeout(reveal.timer);
    reveal.timer = null;
  }

  function startReveal() {
    stopReveal();
    const box = document.querySelector("[data-quiz-reveal]");
    if (!box) return;
    const img = box.querySelector("img");
    const bar = document.querySelector("[data-quiz-reveal-bar]");
    const step = Number(box.dataset.step) * 1000;
    const levels = Number(box.dataset.levels);
    const started = performance.now() - Number(box.dataset.elapsed) * 1000;
    let level = Number(box.dataset.level);
    let loading = false;

    function showTier() {
      if (!bar) return;
      const seconds = (performance.now() - started) / 1000;
      const tiers = Array.from(bar.querySelectorAll(".quiz-reveal-points"));
      const current = tiers.find((tier) => !tier.dataset.until || seconds < Number(tier.dataset.until));
      tiers.forEach((tier) => { tier.hidden = tier !== current; });
    }

    function next() {
      if (!document.body.contains(box)) { stopReveal(); return; }
      showTier();
      const due = Math.min(levels, Math.floor((performance.now() - started) / step));
      if (due > level && !loading) {
        loading = true;
        const url = box.dataset.template.replace("{level}", String(due));
        const loader = new Image();
        loader.onload = () => {
          loading = false;
          if (!document.body.contains(box)) return;
          img.src = url;
          level = due;
          const progress = bar && bar.querySelector("progress");
          if (progress) progress.value = level;
          if (level >= levels && bar) bar.classList.add("done");
        };
        loader.onerror = () => { loading = false; };  // too early: the next tick retries
        loader.src = url;
      }
      if (level < levels || (bar && bar.querySelector(".quiz-reveal-points[data-until]:not([hidden])"))) {
        reveal.timer = setTimeout(next, 500);
      }
    }
    next();
  }

  ready(startReveal);
  document.addEventListener("htmx:afterSettle", startReveal);

  // Emojis quiz: tapping a numbered emoji on the photo opens its name picker.
  document.addEventListener("click", (event) => {
    const cover = event.target.closest("[data-quiz-match]");
    if (!cover) return;
    const select = document.getElementById(`match-${cover.dataset.quizMatch}`);
    if (!select) return;
    select.focus();
    if (typeof select.showPicker === "function") {
      try { select.showPicker(); } catch (error) { /* needs a user gesture: focus is enough */ }
    }
  });

  // --- Voice stories (docs/spec/voice-stories.md) ------------------------------------------
  // The sheet records with MediaRecorder (Opus/WebM on Chrome and Android, AAC/MP4 on Safari
  // and iOS), lets the user listen before saving, and sends the audio with fetch. Without a
  // microphone (or permission) the story can be written or an audio file uploaded.
  const story = { recorder: null, blob: null, saving: false };

  function storyState(sheet, state) {
    sheet.querySelectorAll("[data-story-state]").forEach((el) => { el.hidden = el.dataset.storyState !== state; });
    sheet.dataset.state = state;
    syncStorySave(sheet);
  }

  function storyMode(sheet) {
    const checked = sheet.querySelector("[data-story-mode]:checked");
    return checked ? checked.value : "record";
  }

  function syncStorySave(sheet) {
    const save = sheet.querySelector("[data-story-save]");
    const text = sheet.querySelector("[data-story-text]");
    const file = sheet.querySelector("[data-story-file]");
    const ready = storyMode(sheet) === "write"
      ? text.value.trim().length > 0
      : !!story.blob || (file && file.files.length > 0);
    save.disabled = !ready || story.saving || sheet.dataset.state === "recording";
  }

  function syncStoryMode(sheet) {
    const mode = storyMode(sheet);
    sheet.querySelectorAll("[data-story-for]").forEach((el) => { el.hidden = el.dataset.storyFor !== mode; });
    const text = sheet.querySelector("[data-story-text]");
    const label = sheet.querySelector("[data-story-text-label]");
    text.maxLength = Number(mode === "write" ? text.dataset.maxWrite : text.dataset.maxRecord);
    text.rows = mode === "write" ? 8 : 2;
    label.textContent = mode === "write" ? label.dataset.labelWrite : label.dataset.labelRecord;
    syncStorySave(sheet);
  }

  function formatClock(seconds) {
    const total = Math.max(0, Math.floor(seconds || 0));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
  }

  function recorderMime() {
    if (!window.MediaRecorder) return null;
    for (const type of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/aac"]) {
      if (typeof MediaRecorder.isTypeSupported !== "function" || MediaRecorder.isTypeSupported(type)) return type;
    }
    return "";
  }

  // A microphone recording, shared by the voice stories and dictating anecdotes:
  // MediaRecorder with the best format the browser has, the clock (onTick, in seconds), the
  // voice level (onLevel, 0..1), the screen kept on and a maximum length. Resolves to
  // { stop(), discard() }; onStop(blob) gets the audio unless it was discarded. Rejects
  // with Error("unsupported") or Error("denied") (no microphone permission).
  async function startRecording({ maxSeconds, onTick, onLevel, onStop }) {
    const mime = recorderMime();
    if (mime === null || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error("unsupported");
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      throw new Error("denied");
    }
    const state = { chunks: [], timer: null, audioContext: null, wakeLock: null, discarded: false, started: Date.now() };
    const recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    const release = () => {
      stream.getTracks().forEach((track) => track.stop());
      if (state.audioContext) state.audioContext.close().catch(() => {});
      state.audioContext = null;
      window.clearInterval(state.timer);
      if (state.wakeLock) state.wakeLock.release().catch(() => {});
      state.wakeLock = null;
    };
    const stop = () => {
      if (recorder.state !== "inactive") recorder.stop();
      else release();
    };
    recorder.addEventListener("dataavailable", (event) => { if (event.data.size) state.chunks.push(event.data); });
    recorder.addEventListener("stop", () => {
      release();
      if (!state.discarded && onStop) onStop(new Blob(state.chunks, { type: recorder.mimeType || mime || "audio/webm" }));
    });
    recorder.start(1000);
    // Keep the screen on while recording.
    if (navigator.wakeLock) navigator.wakeLock.request("screen").then((lock) => { state.wakeLock = lock; }).catch(() => {});
    // Voice level, from an analyser on the microphone.
    let analyser = null;
    if (onLevel) {
      try {
        state.audioContext = new (window.AudioContext || window.webkitAudioContext)();
        analyser = state.audioContext.createAnalyser();
        analyser.fftSize = 512;
        state.audioContext.createMediaStreamSource(stream).connect(analyser);
      } catch (error) { analyser = null; }
    }
    const samples = analyser ? new Uint8Array(analyser.fftSize) : null;
    const max = Number(maxSeconds) || 600;
    state.timer = window.setInterval(() => {
      const elapsed = (Date.now() - state.started) / 1000;
      if (onTick) onTick(elapsed, max);
      if (elapsed >= max) stop();
      if (analyser) {
        analyser.getByteTimeDomainData(samples);
        let peak = 0;
        for (const value of samples) peak = Math.max(peak, Math.abs(value - 128));
        onLevel(Math.min(1, peak / 64));
      }
    }, 100);
    return { stop, discard: () => { state.discarded = true; stop(); } };
  }

  async function startStory(sheet) {
    const unsupported = sheet.querySelector("[data-story-unsupported]");
    const level = sheet.querySelector("[data-story-level]");
    const clock = sheet.querySelector("[data-story-clock]");
    const lastMinute = sheet.querySelector("[data-story-last-minute]");
    story.blob = null;
    try {
      story.recorder = await startRecording({
        maxSeconds: sheet.dataset.maxSeconds,
        onTick: (elapsed, max) => {
          clock.textContent = formatClock(elapsed);
          if (max - elapsed <= 60) lastMinute.hidden = false;
        },
        onLevel: (value) => { level.style.transform = `scaleX(${value})`; },
        onStop: (blob) => {
          story.recorder = null;
          story.blob = blob;
          sheet.querySelector("[data-story-preview]").src = URL.createObjectURL(blob);
          storyState(sheet, "recorded");
        },
      });
    } catch (error) {
      unsupported.hidden = false;
      return;
    }
    unsupported.hidden = true;
    clock.textContent = "0:00";
    lastMinute.hidden = true;
    storyState(sheet, "recording");
  }

  function stopStory() {
    if (story.recorder) story.recorder.stop();
  }

  function resetStory(sheet) {
    const recorder = story.recorder;
    story.recorder = null; // a recording still running is discarded
    if (recorder) recorder.discard();
    story.blob = null;
    story.saving = false;
    sheet.querySelector("[data-story-form]").reset();
    sheet.querySelector("[data-story-preview]").removeAttribute("src");
    sheet.querySelector("[data-story-error]").hidden = true;
    sheet.querySelector("[data-story-unsupported]").hidden = true;
    sheet.querySelector("[data-story-teller-field]").hidden = true;
    storyState(sheet, "idle");
    syncStoryMode(sheet);
  }

  function storyUnsaved(sheet) {
    const file = sheet.querySelector("[data-story-file]");
    return sheet.dataset.state === "recording" || !!story.blob || (file && file.files.length > 0)
      || sheet.querySelector("[data-story-text]").value.trim().length > 0;
  }

  // Closing with something not saved asks first.
  function closeStory(sheet) {
    if (!storyUnsaved(sheet)) { resetStory(sheet); sheet.close(); return; }
    askConfirmation(sheet.dataset.discard, sheet).then((ok) => {
      if (ok) { resetStory(sheet); sheet.close(); }
    });
  }

  document.addEventListener("click", (event) => {
    const sheet = event.target.closest("[data-story-sheet]");
    if (!sheet) return;
    if (event.target.closest("[data-story-record]")) startStory(sheet);
    else if (event.target.closest("[data-story-stop]")) stopStory();
    else if (event.target.closest("[data-story-again]")) {
      story.blob = null;
      sheet.querySelector("[data-story-file]").value = "";
      storyState(sheet, "idle");
    } else if (event.target.closest("[data-story-close]")) closeStory(sheet);
  });

  // --- Telling anecdotes (docs/spec/anecdote-videos.md, 1.1) ------------------------------
  // The narration is recorded with the same recorder as the stories and uploaded with
  // «Siguiente»: the answer brings the text (step 3) and the people it names (step 2).
  const narrationRec = { recorder: null, box: null, blob: null, seconds: 0 };

  function narrationState(box, state) {
    box.dataset.state = state;
    box.querySelectorAll("[data-narration-when]").forEach((part) => {
      part.hidden = !part.dataset.narrationWhen.split(" ").includes(state);
    });
    const form = box.closest("form[data-tell]");
    const next = form && form.querySelector('[data-tell-step="1"] [data-tell-next]');
    if (next) next.disabled = !(state === "recorded" || state === "uploaded");
  }

  function narrationError(box, text) {
    const error = box.querySelector("[data-narration-error]");
    error.textContent = text || "";
    error.hidden = !text;
  }

  async function startNarration(box) {
    if (narrationRec.recorder) return;
    narrationError(box, "");
    const clock = box.querySelector("[data-narration-clock]");
    const level = box.querySelector("[data-narration-level]");
    const max = Number(box.dataset.maxSeconds) || 240;
    clock.textContent = `0:00 / ${formatClock(max)}`;
    narrationRec.seconds = 0;
    try {
      narrationRec.recorder = await startRecording({
        maxSeconds: max, // it stops on its own at the maximum
        onTick: (elapsed) => {
          narrationRec.seconds = elapsed;
          clock.textContent = `${formatClock(elapsed)} / ${formatClock(max)}`;
        },
        onLevel: (value) => { level.style.transform = `scaleX(${value})`; },
        onStop: (blob) => {
          narrationRec.recorder = null;
          if (!box.isConnected) return;
          if (!blob.size || narrationRec.seconds < Number(box.dataset.minSeconds || 0)) {
            narrationError(box, box.dataset.errorShort);
            narrationState(box, "idle");
            return;
          }
          narrationRec.blob = blob;
          narrationRec.box = box;
          box.querySelector("[data-narration-upload]").value = "";
          box.querySelector("[data-narration-preview]").src = URL.createObjectURL(blob);
          narrationState(box, "recorded");
          box.dispatchEvent(new CustomEvent("narration-recorded", { bubbles: true }));
        },
      });
    } catch (error) {
      narrationError(box, box.dataset.errorDenied);
      return;
    }
    narrationRec.box = box;
    narrationState(box, "recording");
  }

  function discardNarration() {
    const recorder = narrationRec.recorder;
    narrationRec.recorder = null;
    if (recorder) recorder.discard();
    narrationRec.blob = null;
    narrationRec.box = null;
  }

  // Resolves to the server's answer, or null once the error is shown.
  function uploadNarration(box) {
    const form = box.closest("form");
    const blob = narrationRec.blob;
    const type = blob.type || "";
    const data = new FormData();
    data.append("audio", blob, `narration.${type.includes("mp4") || type.includes("aac") ? "m4a" : "webm"}`);
    const teller = form.querySelector("[name=teller]:checked");
    if (teller) data.append("teller", teller.value);
    const toldBy = form.querySelector("[name=told_by_id]");
    if (toldBy) data.append("told_by_id", toldBy.value);
    narrationState(box, "uploading");
    const failed = (text) => { narrationState(box, "recorded"); narrationError(box, text || box.dataset.errorFailed); return null; };
    return fetch(box.dataset.url, { method: "POST", body: data, credentials: "same-origin", headers: { "X-Requested-With": "fetch", "X-CSRFToken": csrfToken() } })
      .then(async (response) => {
        let answer = {};
        try { answer = await response.json(); } catch (error) { answer = {}; }
        if (!response.ok) return failed(answer.error);
        box.querySelector("[data-narration-upload]").value = answer.upload;
        narrationRec.blob = null;
        narrationState(box, "uploaded");
        return answer;
      })
      .catch(() => failed());
  }

  function tellStep(form, step) {
    form.dataset.step = String(step);
    form.querySelectorAll("[data-tell-step]").forEach((section) => { section.hidden = section.dataset.tellStep !== String(step); });
    form.querySelectorAll("[data-tell-dot]").forEach((dot) => {
      const number = Number(dot.dataset.tellDot);
      if (number === step) dot.setAttribute("aria-current", "step");
      else dot.removeAttribute("aria-current");
      dot.classList.toggle("done", number < step);
    });
    const body = form.closest(".sheet-body");
    if (body) body.scrollTop = 0;
  }

  function syncMentioned(form) {
    const box = form.querySelector("[data-tell-mentioned-box]");
    if (box) box.hidden = !box.querySelector("li");
  }

  function applyNarration(form, answer) {
    const people = form.querySelector("[data-tell-people]");
    people.innerHTML = answer.html;
    const text = form.querySelector("textarea[name=text]");
    // The transcription fills the text unless the author already wrote their own.
    if (answer.text && (!text.value.trim() || text.value === form.dataset.tellFilled)) {
      text.value = answer.text;
      form.dataset.tellFilled = answer.text;
      text.dispatchEvent(new Event("input", { bubbles: true }));
    }
    form.querySelector("[data-tell-understood]").hidden = !answer.stt;
    form.querySelector("[data-tell-not-understood]").hidden = !!answer.stt;
    form.dataset.applying = "1"; // not a correction of the author
    form.dispatchEvent(new CustomEvent("persons-changed", { bubbles: true }));
    delete form.dataset.applying;
    if (window.htmx) window.htmx.process(people);
  }

  function tellNext(form) {
    const step = Number(form.dataset.step || 1);
    if (step === 1) {
      const box = form.querySelector("[data-narration]");
      if (box.dataset.state === "recorded" && narrationRec.blob) {
        uploadNarration(box).then((answer) => {
          if (!answer) return;
          track("anecdote.narrate");
          applyNarration(form, answer);
          tellStep(form, 2);
        });
      } else if (box.querySelector("[data-narration-upload]").value) {
        tellStep(form, 2);
      }
      return;
    }
    const error = form.querySelector("[data-tell-persons-error]");
    if (!form.querySelector("[data-person-chips] input[name=persons]:not([disabled])")) {
      error.textContent = form.dataset.errorPersons;
      error.hidden = false;
      return;
    }
    error.hidden = true;
    tellStep(form, 3);
  }

  // A protagonist goes down to «También salen» and the other way round.
  function moveTellPerson(form, item) {
    const chip = item.querySelector("[data-tell-move]");
    const input = chip.querySelector("input[name=persons]");
    const promote = input.disabled;
    input.disabled = !promote;
    chip.classList.toggle("selected", promote);
    chip.setAttribute("aria-pressed", String(promote));
    form.querySelector(promote ? "[data-person-chips]" : "[data-tell-mentioned]").appendChild(item);
    if (promote) form.querySelector("[data-tell-mentioned-box]").hidden = false;
    syncMentioned(form);
    form.dispatchEvent(new CustomEvent("persons-changed", { bubbles: true }));
    chip.focus();
  }

  // «¿Cuál?»: the chosen candidate becomes a protagonist.
  function chooseTellPerson(form, option) {
    const id = option.dataset.tellChoose;
    const existing = form.querySelector(`[data-tell-person="${id}"]`);
    if (existing) {
      if (existing.querySelector("input[name=persons]").disabled) moveTellPerson(form, existing);
    } else if (!form.querySelector(`[data-person-chips] input[name=persons][value="${id}"]`)) {
      const item = document.createElement("li");
      item.className = "tell-person";
      item.dataset.tellPerson = id;
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip selected protagonist-chip";
      chip.dataset.tellMove = "";
      chip.setAttribute("aria-pressed", "true");
      const hidden = document.createElement("input");
      hidden.type = "hidden"; hidden.name = "persons"; hidden.value = id;
      chip.appendChild(hidden);
      const avatar = option.querySelector("img, svg");
      if (avatar) {
        const copy = avatar.cloneNode(true);
        if (copy.tagName === "IMG") { copy.width = 28; copy.height = 28; }
        chip.appendChild(copy);
      }
      const name = document.createElement("span");
      name.textContent = option.dataset.name;
      chip.appendChild(name);
      item.appendChild(chip);
      form.querySelector("[data-person-chips]").appendChild(item);
      form.dispatchEvent(new CustomEvent("persons-changed", { bubbles: true }));
    }
    const doubt = option.closest(".tell-doubts > li");
    if (doubt) doubt.remove();
  }

  document.addEventListener("persons-changed", (event) => {
    const form = event.target.closest && event.target.closest("form[data-tell]");
    if (!form || form.dataset.applying) return;
    // Someone added by hand who was in «También salen» leaves it.
    form.querySelectorAll("[data-tell-mentioned] [data-tell-person]").forEach((item) => {
      const id = item.dataset.tellPerson;
      if (form.querySelector(`[data-person-chips] input[name=persons][value="${id}"]:not([disabled])`)) item.remove();
    });
    syncMentioned(form);
    if (!form.dataset.peopleFixed) {
      form.dataset.peopleFixed = "1";
      track("anecdote.people_fix"); // how often the recognition needs correcting
    }
  });

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!target || !target.closest) return;
    const box = target.closest("[data-narration]");
    if (box) {
      if (target.closest("[data-narration-record]")) startNarration(box);
      else if (target.closest("[data-narration-stop]") && narrationRec.recorder) narrationRec.recorder.stop();
      else if (target.closest("[data-narration-again]")) {
        discardNarration();
        box.querySelector("[data-narration-preview]").removeAttribute("src");
        box.querySelector("[data-narration-upload]").value = "";
        const save = box.closest("form").querySelector("[data-narrate-save]");
        if (save) save.disabled = true;
        narrationState(box, "idle");
      }
      return;
    }
    const form = target.closest("form[data-tell]");
    if (!form) return;
    if (target.closest("[data-tell-next]")) tellNext(form);
    else if (target.closest("[data-tell-back]")) tellStep(form, Math.max(1, Number(form.dataset.step) - 1));
    else if (target.closest("[data-tell-move]")) moveTellPerson(form, target.closest("[data-tell-person]"));
    else if (target.closest("[data-tell-choose]")) chooseTellPerson(form, target.closest("[data-tell-choose]"));
  });

  // «Volver a narrar»: uploaded as soon as it stops; then the text it understood.
  document.addEventListener("narration-recorded", (event) => {
    const form = event.target.closest("form[data-narrate]");
    if (!form) return;
    uploadNarration(event.target).then((answer) => {
      if (!answer) return;
      track("anecdote.renarrate");
      const said = form.querySelector("[data-narrate-text]");
      said.hidden = !answer.text;
      form.querySelector("[data-narrate-said]").textContent = answer.text || "";
      form.querySelector("[data-narrate-save]").disabled = false;
    });
  });
  document.addEventListener("change", (event) => {
    if (!event.target.matches || !event.target.matches("[data-narrate-replace]")) return;
    const form = event.target.form;
    if (event.target.checked) {
      form.dataset.confirm = form.dataset.confirmText;
      form.dataset.confirmOk = form.dataset.confirmOkText;
    } else {
      delete form.dataset.confirm;
      delete form.dataset.confirmOk;
    }
  });

  function setupTell(root) {
    const forms = root.matches && root.matches("form[data-tell]") ? [root] : Array.from(root.querySelectorAll ? root.querySelectorAll("form[data-tell]") : []);
    forms.forEach((form) => tellStep(form, Number(form.dataset.step || 1)));
    const boxes = root.querySelectorAll ? root.querySelectorAll("[data-narration]") : [];
    boxes.forEach((box) => narrationState(box, box.dataset.state || "idle"));
  }
  document.addEventListener("htmx:load", (event) => setupTell(event.detail.elt));
  document.addEventListener("close", (event) => {
    if (event.target && event.target.id === "anecdote-sheet") discardNarration();
  }, true);
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (narrationRec.box && event.detail.target && event.detail.target.contains(narrationRec.box)) discardNarration();
  });

  // --- The anecdote's video (docs/spec/anecdote-videos.md, 3.6) ----------------------------
  // On reaching the solution the anecdote counts as seen (sendBeacon); when the video ends,
  // its protagonists and whole text show under it.
  const anecdotePlayer = { opener: null };
  document.addEventListener("click", (event) => {
    const opener = event.target.closest && event.target.closest("[data-anecdote-player]");
    if (opener) anecdotePlayer.opener = opener;
  });
  function setupAnecdoteVideo(box) {
    const video = box.querySelector("video");
    const revealAt = Number(box.dataset.revealAt || 0);
    if (!video || box.dataset.ready) return;
    box.dataset.ready = "1";
    const showAfter = () => {
      if (!box.dataset.revealed || !window.htmx) return null;
      box.dataset.afterShown = "1";
      return window.htmx.ajax("GET", box.dataset.afterUrl, { target: box.querySelector("[data-anecdote-after]"), swap: "innerHTML" });
    };
    box.showAfter = showAfter;
    video.addEventListener("timeupdate", () => {
      if (box.dataset.revealed || !revealAt || video.currentTime < revealAt) return;
      box.dataset.revealed = "1";
      const data = new FormData();
      data.append("csrfmiddlewaretoken", csrfToken());
      if (!(navigator.sendBeacon && navigator.sendBeacon(box.dataset.seenUrl, data))) {
        fetch(box.dataset.seenUrl, { method: "POST", body: data, credentials: "same-origin", keepalive: true }).catch(() => {});
      }
      track("anecdote.video_watch");
    });
    video.addEventListener("ended", showAfter);
  }
  document.addEventListener("htmx:load", (event) => {
    const root = event.detail.elt;
    if (!root.querySelectorAll) return;
    if (root.matches("[data-anecdote-video]")) setupAnecdoteVideo(root);
    root.querySelectorAll("[data-anecdote-video]").forEach(setupAnecdoteVideo);
  });
  // Closed after the solution but before the end: the first «Cerrar» (or Esc) stops the
  // video and shows the protagonists and the whole text; the second one closes.
  function holdForAfter(dialog) {
    const box = dialog && dialog.querySelector("[data-anecdote-video]");
    if (!box || !box.showAfter || !box.dataset.revealed || box.dataset.afterShown) return false;
    const after = box.querySelector("[data-anecdote-after]");
    if (!after || after.children.length) return false;  // already there (story mode)
    const video = box.querySelector("video");
    if (video) { video.pause(); video.hidden = true; }
    const shown = box.showAfter();
    if (shown && shown.then) shown.then(() => { after.setAttribute("tabindex", "-1"); after.focus(); });
    return true;
  }
  document.addEventListener("cancel", (event) => {
    if (event.target && event.target.id === "anecdote-player" && holdForAfter(event.target)) event.preventDefault();
  }, true);
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.method !== "dialog" || !form.closest("#anecdote-player")) return;
    if (holdForAfter(form.closest("#anecdote-player"))) event.preventDefault();
  }, true);
  document.addEventListener("close", (event) => {
    if (!event.target || event.target.id !== "anecdote-player") return;
    const box = event.target.querySelector("[data-anecdote-video]");
    if (!box) return;
    const video = box.querySelector("video");
    if (video) { video.pause(); video.removeAttribute("src"); video.load(); }
    // Seen up to the solution: its card loses the «Nuevo» dot.
    const card = anecdotePlayer.opener && anecdotePlayer.opener.closest("li");
    const dot = box.dataset.revealed && card && card.querySelector(".anecdote-new-dot");
    if (dot) dot.remove();
  }, true);

  // --- Dictating anecdotes (docs/spec/anecdote-voice-and-question.md) ---------------------
  // The same recording as the stories; the audio goes to the local model and the text is
  // added where the cursor was (or at the end), never replacing what is written.
  const dictation = { recorder: null, box: null };

  function dictateState(box, state) {
    box.querySelector("[data-dictate-start]").hidden = state !== "idle";
    box.querySelector("[data-dictate-recording]").hidden = state !== "recording";
    box.querySelector("[data-dictate-working]").hidden = state !== "working";
    box.dataset.state = state;
  }

  function dictateError(box, text) {
    const error = box.querySelector("[data-dictate-error]");
    error.textContent = text || "";
    error.hidden = !text;
  }

  function insertDictated(textarea, text) {
    text = (text || "").trim();
    if (!text) return;
    const value = textarea.value;
    const known = textarea.dataset.cursor !== undefined;
    const position = known ? Math.min(Number(textarea.dataset.cursor), value.length) : value.length;
    let before = value.slice(0, position);
    let after = value.slice(position);
    if (before && !/\s$/.test(before)) before += " ";
    if (after && !/^\s/.test(after)) text += " ";
    textarea.value = before + text + after;
    textarea.dataset.cursor = String((before + text).length);
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function sendDictation(box, blob) {
    const textarea = box.closest("form").querySelector("textarea[name=text]");
    const data = new FormData();
    const type = blob.type || "";
    data.append("audio", blob, `dictation.${type.includes("mp4") || type.includes("aac") ? "m4a" : "webm"}`);
    dictateState(box, "working");
    fetch(box.dataset.dictateUrl, { method: "POST", body: data, credentials: "same-origin", headers: { "X-Requested-With": "fetch", "X-CSRFToken": csrfToken() } })
      .then(async (response) => {
        let answer = {};
        try { answer = await response.json(); } catch (error) { answer = {}; }
        dictateState(box, "idle");
        if (!response.ok) { dictateError(box, answer.error || box.dataset.errorFailed); return; }
        insertDictated(textarea, answer.text);
      })
      .catch(() => { dictateState(box, "idle"); dictateError(box, box.dataset.errorFailed); });
  }

  async function startDictation(box) {
    if (dictation.recorder) return;
    track("anecdote.dictate");
    dictateError(box, "");
    const clock = box.querySelector("[data-dictate-clock]");
    clock.textContent = "0:00";
    try {
      dictation.recorder = await startRecording({
        maxSeconds: box.dataset.maxSeconds,
        onTick: (elapsed) => { clock.textContent = formatClock(elapsed); },
        onStop: (blob) => {
          dictation.recorder = null;
          if (box.isConnected && blob.size) sendDictation(box, blob);
          else if (box.isConnected) dictateState(box, "idle");
        },
      });
    } catch (error) {
      dictateError(box, box.dataset.errorDenied);
      return;
    }
    dictation.box = box;
    dictateState(box, "recording");
  }

  function discardDictation() {
    const recorder = dictation.recorder;
    dictation.recorder = null;
    if (recorder) recorder.discard();
    if (dictation.box && dictation.box.isConnected) dictateState(dictation.box, "idle");
    dictation.box = null;
  }

  document.addEventListener("click", (event) => {
    const box = event.target.closest && event.target.closest("[data-dictate]");
    if (box && event.target.closest("[data-dictate-start]")) startDictation(box);
    else if (box && event.target.closest("[data-dictate-stop]") && dictation.recorder) dictation.recorder.stop();
    // The game question: «Cambiar» shows its field; «Proponer otra» is counted.
    const change = event.target.closest && event.target.closest("[data-question-change]");
    if (change) {
      track("anecdote.question_edit");
      const block = change.closest("[data-anecdote-question]");
      const field = block.querySelector("[data-question-field]");
      field.hidden = false;
      change.hidden = true;
      field.querySelector("input").focus();
    }
    if (event.target.closest && event.target.closest("[data-question-again]")) track("anecdote.question_edit");
  });
  // Where the cursor was in the anecdote, for the dictated text.
  ["keyup", "click", "select", "input", "focus"].forEach((name) => {
    document.addEventListener(name, (event) => {
      const target = event.target;
      if (target && target.matches && target.matches(".anecdote-form textarea[name=text]") && document.activeElement === target) {
        target.dataset.cursor = String(target.selectionStart);
      }
    }, true);
  });
  // Closing the sheet (or swapping its form) discards a dictation still recording.
  document.addEventListener("close", (event) => {
    if (event.target && event.target.id === "anecdote-sheet") discardDictation();
  }, true);
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (dictation.box && event.detail.target && event.detail.target.contains(dictation.box)) discardDictation();
  });

  // Escape: the same confirmation as «Cancelar».
  document.addEventListener("cancel", (event) => {
    if (!event.target.matches || !event.target.matches("[data-story-sheet]")) return;
    event.preventDefault();
    closeStory(event.target);
  }, true);

  document.addEventListener("change", (event) => {
    const sheet = event.target.closest && event.target.closest("[data-story-sheet]");
    if (!sheet) return;
    if (event.target.matches("[data-story-mode]")) syncStoryMode(sheet);
    if (event.target.matches("[data-story-teller]")) {
      const other = event.target.value === "person" && event.target.checked;
      const field = sheet.querySelector("[data-story-teller-field]");
      field.hidden = !other;
      if (other) field.querySelector("input").focus();
    }
    if (event.target.matches("[data-story-file]") && event.target.files.length) {
      story.blob = null;
      sheet.querySelector("[data-story-preview]").src = URL.createObjectURL(event.target.files[0]);
      storyState(sheet, "recorded");
    }
  });
  document.addEventListener("input", (event) => {
    const sheet = event.target.closest && event.target.closest("[data-story-sheet]");
    if (sheet && event.target.matches("[data-story-text]")) syncStorySave(sheet);
  });
  ready(() => { const sheet = document.getElementById("story-sheet"); if (sheet) resetStory(sheet); });

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.matches("[data-story-form]") || !window.fetch || !window.FormData) return;
    event.preventDefault();
    const sheet = form.closest("[data-story-sheet]");
    const data = new FormData(form);
    if (storyMode(sheet) === "write") data.delete("audio");
    else if (story.blob) {
      const type = story.blob.type || "";
      data.set("audio", story.blob, `story.${type.includes("mp4") || type.includes("aac") ? "m4a" : "webm"}`);
    }
    story.saving = true;
    syncStorySave(sheet);
    const error = sheet.querySelector("[data-story-error]");
    error.hidden = true;
    const fail = (text) => {
      error.textContent = text || sheet.dataset.error;
      error.hidden = false;
      story.saving = false;
      syncStorySave(sheet);
    };
    fetch(form.action, { method: "POST", body: data, credentials: "same-origin", headers: { "X-Requested-With": "fetch", "X-CSRFToken": csrfToken() } })
      .then(async (response) => {
        const fresh = new DOMParser().parseFromString(await response.text(), "text/html").getElementById("stories");
        if (!response.ok || !fresh) {
          const reason = fresh && fresh.querySelector("[data-story-error-text]");
          fail(reason && reason.textContent);
          return;
        }
        const current = document.getElementById("stories");
        if (current) {
          current.replaceWith(fresh);
          if (window.htmx) window.htmx.process(fresh);
        }
        resetStory(sheet);
        sheet.close();
        fresh.scrollIntoView({ behavior: "smooth", block: "start" });
      })
      .catch(() => fail());
  });

  // Player of a story: play/pause, seek, speed. One story plays at a time on the page.
  const STORY_SPEEDS = [1, 1.25, 1.5];
  function playerParts(player) {
    return {
      audio: player.querySelector("audio"),
      play: player.querySelector("[data-story-play]"),
      seek: player.querySelector("[data-story-seek]"),
      time: player.querySelector("[data-story-time]"),
      speed: player.querySelector("[data-story-speed]"),
    };
  }
  function syncPlayer(player) {
    const { audio, play, seek, time } = playerParts(player);
    const total = Number(player.dataset.duration) || audio.duration || 0;
    if (document.activeElement !== seek) seek.value = String(audio.currentTime);
    time.textContent = `${formatClock(audio.currentTime)} / ${formatClock(total)}`;
    const playing = !audio.paused;
    player.classList.toggle("playing", playing);
    play.setAttribute("aria-label", playing ? play.dataset.labelPause : play.dataset.labelPlay);
  }
  document.addEventListener("click", (event) => {
    const player = event.target.closest("[data-story-player]");
    if (!player) return;
    const { audio, speed } = playerParts(player);
    if (event.target.closest("[data-story-play]")) {
      if (audio.paused) {
        document.querySelectorAll("[data-story-player] audio").forEach((other) => { if (other !== audio) other.pause(); });
        audio.play().catch(() => {});
      } else {
        audio.pause();
      }
    } else if (event.target.closest("[data-story-speed]")) {
      const next = STORY_SPEEDS[(STORY_SPEEDS.indexOf(audio.playbackRate) + 1) % STORY_SPEEDS.length] || 1;
      audio.playbackRate = next;
      speed.textContent = `${next.toLocaleString(document.documentElement.lang || undefined)}×`;
    }
  });
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-story-seek]")) return;
    const player = event.target.closest("[data-story-player]");
    playerParts(player).audio.currentTime = Number(event.target.value);
    syncPlayer(player);
  });
  ["timeupdate", "play", "pause", "ended", "loadedmetadata"].forEach((type) => document.addEventListener(type, (event) => {
    const player = event.target.closest && event.target.closest("[data-story-player]");
    if (player) syncPlayer(player);
  }, true));

  // --- Life dates of a person (docs/spec/life-dates.md): day and month as the precision needs.
  function syncLifeForm(select) {
    const form = select.closest("form");
    const value = select.value;
    const month = form.querySelector('[data-life-field="month"]');
    const day = form.querySelector('[data-life-field="day"]');
    month.hidden = value !== "month" && value !== "day";
    day.hidden = value !== "day";
    month.querySelector("select").disabled = month.hidden;
    day.querySelector("input").disabled = day.hidden;
    day.querySelector("input").required = !day.hidden;
  }
  document.addEventListener("change", (event) => {
    if (event.target.matches && event.target.matches("[data-life-precision]")) syncLifeForm(event.target);
  });
  ready(() => document.querySelectorAll("[data-life-precision]").forEach(syncLifeForm));
  document.addEventListener("htmx:afterSwap", () => document.querySelectorAll("[data-life-precision]").forEach(syncLifeForm));

  // --- Comparator (then-and-now.md «Ver», restore): slider, fade or side by side -----------
  function syncComparator(root) {
    const range = root.querySelector("[data-comparator-range]");
    const value = Number(range.value);
    root.style.setProperty("--pos", `${value}%`);
    root.style.setProperty("--fade", String(value / 100));
  }
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-comparator-range]")) return;
    syncComparator(event.target.closest("[data-comparator]"));
  });
  document.addEventListener("change", (event) => {
    if (event.target.matches && event.target.matches("[data-comparator-range]") && event.target.closest(".now-main")) track("then_now.compare"); // only «Antes y ahora»
  });
  document.addEventListener("change", (event) => {
    if (!event.target.matches || !event.target.matches("[data-comparator-mode]")) return;
    const root = event.target.closest("[data-comparator]");
    root.dataset.mode = event.target.value;
    syncComparator(root);
  });
  ready(() => document.querySelectorAll("[data-comparator]").forEach(syncComparator));

  // Share a file (an image or a video) with the device's share sheet, or download it.
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-share-file]");
    if (!button) return;
    const { shareFile, shareName, shareType, downloadUrl } = button.dataset;
    if (!navigator.canShare || !window.File) { window.location.href = downloadUrl; return; }
    button.disabled = true;
    try {
      const blob = await (await fetch(shareFile, { credentials: "same-origin" })).blob();
      const file = new File([blob], shareName, { type: shareType || blob.type });
      if (navigator.canShare({ files: [file] })) await navigator.share({ files: [file] });
      else window.location.href = downloadUrl;
    } catch (error) {
      if (error.name !== "AbortError") window.location.href = downloadUrl;
    } finally {
      button.disabled = false;
    }
  });

  // --- The photo of today (then-and-now.md): camera with the old photo as a «ghost» -------
  async function startCamera(root) {
    const stage = root.querySelector("[data-camera-stage]");
    const controls = root.querySelector("[data-camera-controls]");
    const unsupported = root.querySelector("[data-camera-unsupported]");
    const video = root.querySelector("[data-camera-video]");
    const ghost = root.querySelector("[data-camera-ghost]");
    ghost.src = root.dataset.ghostSrc;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { unsupported.hidden = false; return; }
    stage.hidden = false;
    const stream = await openBackCamera(video);
    if (!stream) { stage.hidden = true; unsupported.hidden = false; return; }
    controls.hidden = false;
    root.cameraStream = stream;
    const rotate = root.querySelector("[data-camera-rotate]");
    const sync = () => { rotate.hidden = !(root.dataset.landscape === "1" && window.innerHeight > window.innerWidth); };
    sync();
    window.addEventListener("resize", sync);
    ghost.style.opacity = "0.5";
  }

  // The back camera in `video`, with a preview the phone can draw. On Android (ImageCapture)
  // the preview asks for a normal size: at the sensor's 4096×3072 many phones keep the
  // camera on but show a black preview, and the photo is taken at full resolution anyway
  // with takePhoto(). Elsewhere (iPhone) the photo is a video frame, so the video asks for
  // the most. If no image arrives, simpler settings are tried. Returns the stream or null.
  async function openBackCamera(video) {
    const back = { facingMode: { ideal: "environment" } };
    const attempts = window.ImageCapture
      ? [{ ...back, width: { ideal: 1920 }, height: { ideal: 1440 } }, back]
      : [{ ...back, width: { ideal: 4096 }, height: { ideal: 3072 } }, back];
    for (const constraints of attempts) {
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: constraints, audio: false });
      } catch (error) {
        if (error && (error.name === "NotAllowedError" || error.name === "SecurityError")) return null;
        continue;
      }
      video.srcObject = stream;
      try { await video.play(); } catch (error) { /* the autoplay attribute */ }
      if (await cameraShowsImage(video)) return stream;
      stream.getTracks().forEach((track) => track.stop());
      video.srcObject = null;
    }
    return null;
  }

  // Does the video show something within a few seconds (size known and not all black)?
  async function cameraShowsImage(video) {
    const canvas = document.createElement("canvas");
    canvas.width = 32;
    canvas.height = 24;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    const started = performance.now();
    while (performance.now() - started < 4000) {
      if (video.videoWidth && video.readyState >= 2) {
        context.drawImage(video, 0, 0, 32, 24);
        const pixels = context.getImageData(0, 0, 32, 24).data;
        let brightest = 0;
        for (let i = 0; i < pixels.length; i += 4) brightest = Math.max(brightest, pixels[i], pixels[i + 1], pixels[i + 2]);
        if (brightest > 8) return true;
      }
      await new Promise((resolve) => window.setTimeout(resolve, 150));
    }
    return false;
  }

  // A full-resolution photo from the camera track (ImageCapture on Android), or the video
  // frame at the track's resolution as a JPEG of quality 92 (iPhone).
  async function captureFrame(video, stream, options) {
    const track = stream && stream.getVideoTracks()[0];
    let blob = null;
    if (track && window.ImageCapture) {
      const capture = new ImageCapture(track);
      let largest = {};
      try {
        const capabilities = await capture.getPhotoCapabilities();
        if (capabilities.imageWidth && capabilities.imageHeight) {
          largest = { imageWidth: capabilities.imageWidth.max, imageHeight: capabilities.imageHeight.max };
        }
      } catch (error) { largest = {}; }
      for (const settings of [{ ...largest, ...(options || {}) }, largest]) {
        if (blob || !Object.keys(settings).length) continue;
        try { blob = await capture.takePhoto(settings); } catch (error) { blob = null; }
      }
      if (!blob) {
        try { blob = await capture.takePhoto(); } catch (error) { blob = null; }
      }
    }
    if (!blob) {
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
    }
    return blob;
  }

  async function takeShot(root) {
    const blob = await captureFrame(root.querySelector("[data-camera-video]"), root.cameraStream);
    root.cameraShot = blob;
    const shot = root.querySelector("[data-camera-shot]");
    shot.src = URL.createObjectURL(blob);
    shot.hidden = false;
    root.querySelector("[data-camera-controls]").hidden = true;
    root.querySelector("[data-camera-review]").hidden = false;
  }

  document.addEventListener("click", (event) => {
    const root = event.target.closest("[data-now-camera]");
    if (!root) return;
    if (event.target.closest("[data-camera-shutter]")) takeShot(root);
    else if (event.target.closest("[data-camera-again]")) {
      root.cameraShot = null;
      root.querySelector("[data-camera-shot]").hidden = true;
      root.querySelector("[data-camera-controls]").hidden = false;
      root.querySelector("[data-camera-review]").hidden = true;
    } else if (event.target.closest("[data-camera-save]") && root.cameraShot) {
      // The shot travels in the same form as a chosen file (no JavaScript needed there).
      const form = root.querySelector("[data-camera-form]");
      const input = form.querySelector("[data-camera-file]");
      const transfer = new DataTransfer();
      transfer.items.add(new File([root.cameraShot], "hoy.jpg", { type: root.cameraShot.type || "image/jpeg" }));
      input.files = transfer.files;
      if (root.cameraStream) root.cameraStream.getTracks().forEach((t) => t.stop());
      form.submit();
    }
  });
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-camera-opacity]")) return;
    const root = event.target.closest("[data-now-camera]");
    root.querySelector("[data-camera-ghost]").style.opacity = String(Number(event.target.value) / 100);
  });
  document.addEventListener("change", (event) => {
    if (!event.target.matches || !event.target.matches("[data-camera-ghost-mode]")) return;
    const root = event.target.closest("[data-now-camera]");
    const ghost = root.querySelector("[data-camera-ghost]");
    const edges = event.target.value === "edges";
    ghost.src = edges ? root.dataset.edgesSrc : root.dataset.ghostSrc;
    ghost.classList.toggle("edges", edges);
  });
  ready(() => { const root = document.querySelector("[data-now-camera]"); if (root) startCamera(root); });

  // --- Align by hand (then-and-now.md): 4 points in each photo, with a loupe ------------------
  function initAlign(form) {
    const data = JSON.parse(document.getElementById("align-data").textContent);
    const loupe = form.querySelector("[data-align-loupe]");
    const sides = { then: [], now: [] };
    const defaults = [[0.25, 0.25], [0.75, 0.25], [0.75, 0.75], [0.25, 0.75]];
    function project(matrix, x, y) {
      const w = matrix[2][0] * x + matrix[2][1] * y + matrix[2][2];
      return [(matrix[0][0] * x + matrix[0][1] * y + matrix[0][2]) / w, (matrix[1][0] * x + matrix[1][1] * y + matrix[1][2]) / w];
    }
    function invert(m) {
      const [a, b, c] = m[0], [d, e, f] = m[1], [g, h, i] = m[2];
      const A = e * i - f * h, B = -(d * i - f * g), C = d * h - e * g;
      const det = a * A + b * B + c * C;
      if (Math.abs(det) < 1e-12) return null;
      return [
        [A / det, -(b * i - c * h) / det, (b * f - c * e) / det],
        [B / det, (a * i - c * g) / det, -(a * f - c * d) / det],
        [C / det, -(a * h - b * g) / det, (a * e - b * d) / det],
      ];
    }
    const thenPoints = defaults.map(([u, v]) => [u * data.then.width, v * data.then.height]);
    const inverse = data.homography ? invert(data.homography) : null;
    const nowPoints = thenPoints.map(([x, y], index) => {
      if (inverse) {
        const [px, py] = project(inverse, x, y);
        if (px >= 0 && py >= 0 && px <= data.now.width && py <= data.now.height) return [px, py];
      }
      return [defaults[index][0] * data.now.width, defaults[index][1] * data.now.height];
    });
    const points = { then: thenPoints, now: nowPoints };
    form.querySelectorAll("[data-align-side]").forEach((side) => {
      const name = side.dataset.alignSide;
      const frame = side.querySelector(".now-align-frame");
      const img = frame.querySelector("img");
      const size = data[name];
      points[name].forEach((point, index) => {
        const handle = document.createElement("button");
        handle.type = "button";
        handle.className = `now-align-point p${index}`;
        handle.textContent = String(index + 1);
        handle.setAttribute("aria-label", `${index + 1}`);
        frame.appendChild(handle);
        const place = () => {
          handle.style.left = `${(point[0] / size.width) * 100}%`;
          handle.style.top = `${(point[1] / size.height) * 100}%`;
        };
        place();
        sides[name].push(handle);
        handle.addEventListener("pointerdown", (event) => {
          event.preventDefault();
          handle.setPointerCapture(event.pointerId);
          const move = (e) => {
            const box = img.getBoundingClientRect();
            const x = Math.min(Math.max(e.clientX - box.left, 0), box.width);
            const y = Math.min(Math.max(e.clientY - box.top, 0), box.height);
            point[0] = (x / box.width) * size.width;
            point[1] = (y / box.height) * size.height;
            place();
            // Loupe: the area around the point, three times bigger.
            const zoom = 3;
            loupe.hidden = false;
            loupe.style.backgroundImage = `url("${img.currentSrc || img.src}")`;
            loupe.style.backgroundSize = `${box.width * zoom}px ${box.height * zoom}px`;
            loupe.style.backgroundPosition = `${-(x * zoom - 60)}px ${-(y * zoom - 60)}px`;
            loupe.style.left = `${e.clientX + (e.clientX < window.innerWidth / 2 ? 30 : -150)}px`;
            loupe.style.top = `${e.clientY - 150 < 0 ? e.clientY + 30 : e.clientY - 150}px`;
          };
          const end = () => {
            handle.removeEventListener("pointermove", move);
            handle.removeEventListener("pointerup", end);
            handle.removeEventListener("pointercancel", end);
            loupe.hidden = true;
          };
          handle.addEventListener("pointermove", move);
          handle.addEventListener("pointerup", end);
          handle.addEventListener("pointercancel", end);
        });
      });
    });
    form.addEventListener("submit", () => {
      ["then", "now"].forEach((name) => {
        const prefix = name === "then" ? "t" : "n";
        points[name].forEach(([x, y], index) => {
          form.elements[`${prefix}${index}x`].value = x.toFixed(1);
          form.elements[`${prefix}${index}y`].value = y.toFixed(1);
        });
      });
    });
  }
  ready(() => { const form = document.querySelector("[data-now-align]"); if (form) initAlign(form); });

  // --- Restore sheet (docs/spec/restore.md): opening it or changing an option asks the
  // worker for a preview (a few seconds), shown in the before/after comparator. «Automático»
  // keeps the options folded; «Ajustar» opens them.
  function restoreMode(form) {
    const mode = form.querySelector("[data-restore-mode]:checked");
    return mode ? mode.value : "classic";
  }
  function requestRestorePreview(form) {
    const box = form.querySelector("[data-restore-preview]");
    if (!box || !window.htmx || restoreMode(form) !== "classic") return;
    clearTimeout(form.previewTimer);
    form.previewTimer = setTimeout(() => {
      box.querySelectorAll("[data-comparator]").forEach((c) => c.classList.add("stale"));
      window.htmx.ajax("POST", form.dataset.previewUrl, { source: form, target: box, swap: "innerHTML" });
    }, 300);
  }
  document.addEventListener("click", (event) => {
    const opener = event.target.closest && event.target.closest('[data-open-sheet="restore-sheet"]');
    if (!opener) return;
    const form = document.querySelector("#restore-sheet [data-restore-form]");
    if (form && !form.querySelector("[data-comparator]")) requestRestorePreview(form);
  });
  document.addEventListener("change", (event) => {
    if (event.target.matches && event.target.matches("[data-restore-preset]")) {
      const scope = event.target.closest("[data-preset-scope]") || event.target.closest("form");
      const custom = scope.querySelector('[data-restore-preset][value="custom"]').checked;
      scope.querySelector("[data-restore-options]").disabled = !custom;
    }
    // «Clásica · rápida» / «Con IA · de noche» (docs/spec/restore-ai.md): one panel at a time,
    // the other one disabled so its fields are not sent.
    if (event.target.matches && event.target.matches("[data-restore-mode]")) {
      const scope = event.target.closest("form");
      scope.querySelectorAll("[data-restore-panel]").forEach((panel) => {
        const shown = panel.dataset.restorePanel === event.target.value;
        panel.hidden = !shown;
        panel.disabled = !shown;
      });
    }
    const form = event.target.closest && event.target.closest("[data-restore-form]");
    if (!form || event.target.matches("[data-comparator-mode], [data-comparator-range]")) return;
    if (event.target.closest("[data-restore-panel]:not([data-restore-panel='classic'])")) return; // asked with its button
    if (form.querySelector("[data-restore-preview] [data-comparator]") && event.target.matches("[data-restore-mode]")) return;
    requestRestorePreview(form);
  });

  // --- Google's AI (docs/spec/ai-editing-gemini.md): the prices of the buttons follow the
  // quality and «Restaurar y colorear a la vez»; «ahora» says its cost before sending and is
  // disabled when it does not fit in what is left of the month.
  function syncAiEdit(form) {
    const box = form.querySelector("[data-ai-edit]");
    if (!box) return;
    const quality = box.querySelector("[data-ai-quality]:checked") || box.querySelector('input[type="hidden"][data-ai-quality]');
    const also = box.querySelector("[data-ai-also]");
    const operation = box.dataset.kind === "colorize" ? "colorize" : (also && also.checked ? "restore_colorize" : "restore");
    const colour = box.querySelector("[data-ai-colour]");
    if (colour) colour.hidden = operation === "restore";
    if (!quality) return;
    const night = quality.getAttribute(`data-night-${operation}`) || "";
    const now = quality.getAttribute(`data-now-${operation}`) || "";
    const nowValue = parseFloat(quality.getAttribute(`data-now-value-${operation}`) || "0");
    const scope = box.closest("[data-restore-panel], [data-style-panel]") || form;
    scope.querySelectorAll('[data-ai-price="night"]').forEach((el) => { el.textContent = night; });
    scope.querySelectorAll('[data-ai-price="now"]').forEach((el) => { el.textContent = now; });
    const button = scope.querySelector("[data-ai-now]");
    const reason = scope.querySelector("[data-ai-now-reason]");
    if (!button) return;
    const paused = box.hasAttribute("data-paused");
    const fits = nowValue <= parseFloat(box.dataset.left || "0") + 1e-9;
    if (!paused) {
      button.disabled = !fits;
      if (reason) { reason.hidden = fits; if (!fits) reason.textContent = reason.dataset.budgetText; }
    }
    if (button.dataset.confirmTemplate) button.dataset.confirm = button.dataset.confirmTemplate.replace("{price}", now);
  }
  ready(() => document.querySelectorAll("form").forEach((form) => { if (form.querySelector("[data-ai-edit]")) syncAiEdit(form); }));
  document.addEventListener("htmx:afterSettle", () => document.querySelectorAll("form").forEach((form) => { if (form.querySelector("[data-ai-edit]")) syncAiEdit(form); }));
  document.addEventListener("change", (event) => {
    if (event.target.matches && event.target.matches("[data-ai-quality], [data-ai-also]")) syncAiEdit(event.target.closest("form"));
    // A batch with Google's AI: the total with or without «Restaurar y colorear a la vez».
    if (event.target.matches && event.target.matches("[data-ai-batch-also]")) {
      const scope = event.target.closest("form") || document;
      const both = event.target.checked;
      scope.querySelectorAll("[data-ai-batch-total]").forEach((node) => { node.hidden = (node.dataset.aiBatchTotal === "both") !== both; });
    }
  });

  // --- «¿Qué versión quieres compartir/descargar?» (photo-view-edit-redesign.md 3.1) -----
  // «Compartir» and «Descargar» open the chooser when the photo has several versions; a row
  // shares or downloads that version. From 840 px the chooser and «Mejorar ▾» are popovers
  // beside their button; on a phone, bottom sheets.
  function placePopover(sheet, opener) {
    sheet.classList.remove("popover");
    ["top", "left", "bottom", "max-height"].forEach((name) => sheet.style.removeProperty(name));
    if (!window.matchMedia("(min-width: 840px)").matches || !opener) return;
    sheet.classList.add("popover");
    const box = opener.getBoundingClientRect();
    const width = sheet.offsetWidth || 320;
    const left = Math.max(8, Math.min(box.left, window.innerWidth - width - 8));
    sheet.style.left = `${left}px`;
    // Below the button, or above it when it is in the lower half; as tall as there is room.
    if (box.top > window.innerHeight / 2) {
      sheet.style.bottom = `${window.innerHeight - box.top + 8}px`;
      sheet.style.maxHeight = `${box.top - 24}px`;
    } else {
      sheet.style.top = `${box.bottom + 8}px`;
      sheet.style.maxHeight = `${window.innerHeight - box.bottom - 24}px`;
    }
  }
  document.addEventListener("click", (event) => {
    const opener = event.target.closest && event.target.closest("[data-version-open]");
    if (!opener) return;
    const sheet = document.getElementById("photo-version-sheet");
    if (!sheet) return;
    const mode = opener.dataset.versionOpen;
    sheet.dataset.mode = mode;
    const title = sheet.querySelector("h2");
    if (title) title.textContent = mode === "share" ? sheet.dataset.shareTitle : sheet.dataset.downloadTitle;
    // The version on screen now (the switch fades between them without reloading).
    const frame = document.querySelector("#photo-immersive [data-color-frame], #photo-workspace [data-color-frame]");
    const shown = frame ? (frame.dataset.wanted || shownVersion(frame)) : "";
    if (shown && sheet.querySelector(`[data-version-choice="${shown}"]`)) {
      sheet.querySelectorAll("[data-version-choice]").forEach((row) => {
        const on = row.dataset.versionChoice === shown;
        row.classList.toggle("selected", on);
        if (on) row.setAttribute("aria-current", "true"); else row.removeAttribute("aria-current");
      });
    }
    if (!sheet.open) sheet.showModal();
    placePopover(sheet, opener);
    const selected = sheet.querySelector(".version-choice.selected") || sheet.querySelector(".version-choice");
    if (selected) selected.focus();
  });
  document.addEventListener("click", (event) => {
    const opener = event.target.closest && event.target.closest('[data-open-sheet="photo-improve-menu"]');
    if (opener) placePopover(document.getElementById("photo-improve-menu"), opener);
  });
  // The notices of the photo as toolbar icons (change-photo-notices-chips.md): their panel
  // is placed like «Mejorar ▾», and the icon says whether it is open.
  document.addEventListener("click", (event) => {
    const chip = event.target.closest && event.target.closest("[data-photo-chip]");
    if (!chip) return;
    const panel = document.getElementById(chip.dataset.openSheet);
    if (!panel) return;
    placePopover(panel, chip);
    chip.setAttribute("aria-expanded", panel.open ? "true" : "false");
  });
  document.addEventListener("close", (event) => {
    const panel = event.target;
    if (!panel.classList || !panel.classList.contains("photo-chip-panel")) return;
    const chip = document.querySelector(`[data-photo-chip][aria-controls="${panel.id}"]`);
    if (chip) chip.setAttribute("aria-expanded", "false");
  }, true);
  document.addEventListener("click", (event) => {
    const row = event.target.closest && event.target.closest("[data-version-choice]");
    if (!row) return;
    const sheet = row.closest("[data-version-sheet]");
    if (sheet.dataset.mode === "share") {
      const version = row.dataset.versionChoice;
      sharePhotos(row, [sheet.dataset.photo], row.dataset.share, sheet.dataset.logUrl, version === "original" ? "" : row.dataset.download)
        .then(() => { if (!row.classList.contains("ready")) sheet.close(); });
      return;
    }
    const link = document.createElement("a");
    link.href = row.dataset.download;
    link.download = "";
    document.body.append(link);
    link.click();
    link.remove();
    sheet.close();
  });
  // A sheet opened from another (the ⋮ menu): the first one closes behind it.
  document.addEventListener("click", (event) => {
    const opener = event.target.closest && event.target.closest("[data-open-sheet]");
    const parent = opener && opener.closest("dialog");
    // data-keep-sheet: the new sheet goes on top and this one is there when it closes.
    if (opener && opener.hasAttribute("data-keep-sheet")) return;
    if (parent && parent.id !== opener.dataset.openSheet && parent.open) parent.close();
  });

  // «Editar con IA»: the photo (as PNG) and the instructions go to the clipboard for the AI
  // chat chosen (Gemini, ChatGPT or another one: then it only copies); each copy says so and
  // marks its step. Copying images is offered only where it works. The chat is remembered
  // and is also «Hecha con» when uploading.
  function canCopyImages() {
    try {
      return !!(navigator.clipboard && navigator.clipboard.write && window.ClipboardItem
        && (typeof ClipboardItem.supports !== "function" || ClipboardItem.supports("image/png")));
    } catch (error) { return false; }
  }
  function aiChatSay(panel, text) {
    const status = panel.querySelector("[data-ai-chat-status]");
    if (!status) return;
    status.textContent = text;
    status.hidden = false;
  }
  function aiChatDone(panel, step) {
    const section = panel.querySelector(`[data-ai-chat-step="${step}"]`);
    if (section) { section.classList.add("done"); const mark = section.querySelector(".ai-chat-done"); if (mark) mark.hidden = false; }
  }
  async function pngOf(url) {
    const blob = await (await fetch(url, { credentials: "same-origin" })).blob();
    const bitmap = await createImageBitmap(blob);
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width; canvas.height = bitmap.height;
    canvas.getContext("2d").drawImage(bitmap, 0, 0);
    return new Promise((resolve, reject) => canvas.toBlob((png) => (png ? resolve(png) : reject(new Error("png"))), "image/png"));
  }
  async function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) return navigator.clipboard.writeText(text);
    const area = document.createElement("textarea");
    area.value = text; document.body.appendChild(area); area.select();
    document.execCommand("copy"); area.remove();
    return undefined;
  }
  function chosenChat(panel) {
    const select = panel.querySelector("[data-ai-chat-tool]");
    const option = select && select.selectedOptions[0];
    return { tool: select ? select.value : "", url: option ? option.dataset.url : "" };
  }
  function syncChatButton(panel) {
    const button = panel.querySelector("[data-ai-chat-copy-photo]");
    if (!button) return;
    const opens = !!chosenChat(panel).url;
    button.querySelector("[data-ai-chat-open-label]").hidden = !opens;
    button.querySelector("[data-ai-chat-copy-label]").hidden = opens;
  }
  function setupAiChat(root) {
    (root || document).querySelectorAll("[data-ai-chat]").forEach((panel) => {
      const button = panel.querySelector("[data-ai-chat-copy-photo]");
      if (button) button.hidden = !canCopyImages();
      const select = panel.querySelector("[data-ai-chat-tool]");
      try { const saved = localStorage.getItem("phototag-external-tool"); if (select && saved) select.value = saved; } catch (error) { /* private mode */ }
      syncChatButton(panel);
    });
  }
  document.addEventListener("change", (event) => {
    if (!event.target.matches || !event.target.matches("[data-ai-chat-tool]")) return;
    try { localStorage.setItem("phototag-external-tool", event.target.value); } catch (error) { /* private mode */ }
    syncChatButton(event.target.closest("[data-ai-chat]"));
  });
  ready(() => setupAiChat(document));
  document.addEventListener("htmx:afterSettle", (event) => setupAiChat(event.target));
  document.addEventListener("click", (event) => {
    const panel = event.target.closest && event.target.closest("[data-ai-chat]");
    if (!panel) return;
    const photoButton = event.target.closest("[data-ai-chat-copy-photo]");
    if (photoButton) {
      const url = chosenChat(panel).url;
      const chat = url ? window.open(url, "_blank", "noopener") : null;
      const item = new ClipboardItem({ "image/png": pngOf(photoButton.dataset.src) });
      navigator.clipboard.write([item]).then(() => {
        aiChatSay(panel, panel.dataset.copiedPhoto);
        if (chat && chat.focus) chat.focus();
      }).catch(() => aiChatSay(panel, panel.dataset.copyFailed));
      return;
    }
    const copy = event.target.closest("[data-ai-chat-copy]");
    if (copy) {
      const step = copy.dataset.aiChatCopy;
      const text = panel.querySelector(`[data-ai-chat-prompt="${step}"]`).value;
      copyText(text).then(() => {
        aiChatSay(panel, panel.dataset[`copiedStep${step}`]);
        aiChatDone(panel, step);
      }).catch(() => aiChatSay(panel, panel.dataset.copyFailed));
      return;
    }
    if (event.target.closest("[data-ai-chat-upload]")) {
      const hint = panel.querySelector("[data-ai-chat-hint]");
      window.phototagAiChatPanel = { hint: hint ? hint.value : "" };
    }
  });
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-ai-chat-hint]")) return;
    const panel = event.target.closest("[data-ai-chat]");
    const prompt = panel.querySelector('[data-ai-chat-prompt="2"]');
    const hint = event.target.value.replace(/\s+/g, " ").trim().slice(0, 200);
    prompt.value = prompt.dataset.base + (hint ? ` Datos de color: ${hint}` : "");
  });

  // «Subir versiones hechas fuera»: two slots; dropping two images puts the one with colour
  // in «Coloreada»; ⇅ swaps them; the tool chosen last time is remembered.
  function slotInput(form, slot) { return form.querySelector(`[data-slot="${slot}"] [data-external-file]`); }
  function showName(input) {
    const name = input.closest("[data-slot]").querySelector("[data-external-name]");
    if (name) name.textContent = input.files && input.files[0] ? input.files[0].name : "";
  }
  function putFile(input, file) {
    if (!input) return;
    const transfer = new DataTransfer();
    if (file) transfer.items.add(file);
    input.files = transfer.files;
    showName(input);
  }
  async function colourfulness(file) {
    try {
      const bitmap = await createImageBitmap(file);
      const canvas = document.createElement("canvas");
      canvas.width = 64; canvas.height = 64;
      const context = canvas.getContext("2d");
      context.drawImage(bitmap, 0, 0, 64, 64);
      const data = context.getImageData(0, 0, 64, 64).data;
      let total = 0;
      for (let i = 0; i < data.length; i += 4) {
        const max = Math.max(data[i], data[i + 1], data[i + 2]), min = Math.min(data[i], data[i + 1], data[i + 2]);
        total += max - min;
      }
      return total / (data.length / 4);
    } catch (error) { return 0; }
  }
  function setupExternal(root) {
    (root || document).querySelectorAll("[data-external-form]").forEach((form) => {
      const tool = form.querySelector("[data-external-tool]");
      try { const saved = localStorage.getItem("phototag-external-tool"); if (tool && saved) tool.value = saved; } catch (error) { /* private mode */ }
      const panel = window.phototagAiChatPanel;
      if (panel) {
        form.querySelector("[data-external-panel]").value = "1";
        form.querySelector("[data-external-hint]").value = panel.hint || "";
      }
    });
  }
  ready(() => setupExternal(document));
  document.addEventListener("htmx:afterSettle", (event) => setupExternal(event.target));
  document.addEventListener("change", (event) => {
    if (event.target.matches && event.target.matches("[data-external-file]")) showName(event.target);
    if (event.target.matches && event.target.matches("[data-external-tool]")) {
      try { localStorage.setItem("phototag-external-tool", event.target.value); } catch (error) { /* private mode */ }
    }
  });
  document.addEventListener("click", (event) => {
    const swap = event.target.closest && event.target.closest("[data-external-swap]");
    if (!swap) return;
    const form = swap.closest("[data-external-form]");
    const restored = slotInput(form, "restored"), colorized = slotInput(form, "colorized");
    const a = restored.files[0], b = colorized && colorized.files[0];
    putFile(restored, b); putFile(colorized, a);
  });
  document.addEventListener("dragover", (event) => {
    const zone = event.target.closest && event.target.closest("[data-external-drop]");
    if (!zone) return;
    event.preventDefault();
    zone.classList.add("dragging");
  });
  document.addEventListener("dragleave", (event) => {
    const zone = event.target.closest && event.target.closest("[data-external-drop]");
    if (zone) zone.classList.remove("dragging");
  });
  document.addEventListener("drop", async (event) => {
    const zone = event.target.closest && event.target.closest("[data-external-drop]");
    if (!zone) return;
    event.preventDefault();
    zone.classList.remove("dragging");
    const form = zone.closest("[data-external-form]");
    const files = Array.from(event.dataTransfer.files || []).filter((file) => file.type.startsWith("image/")).slice(0, 2);
    if (!files.length) return;
    const colorized = slotInput(form, "colorized");
    if (files.length === 1 || !colorized) {
      const slot = event.target.closest("[data-slot]");
      putFile(slot && slot.dataset.slot === "colorized" && colorized ? colorized : slotInput(form, "restored"), files[0]);
      return;
    }
    const [first, second] = await Promise.all(files.map(colourfulness));
    const colourIndex = first >= second ? 0 : 1;
    putFile(colorized, files[colourIndex]);
    putFile(slotInput(form, "restored"), files[1 - colourIndex]);
  });

  // --- Colour styles and the hints of «Guiado» (docs/spec/colorize-engines.md) ----------
  // The hints box shows with a style that takes hints; on a phone the sheet then goes full
  // screen. A tap on the photo adds a point of the chosen colour; a tap on a point selects
  // it to change its colour or remove it. Stored in the hidden field as [{x, y, color}].
  function hintsBox(form) { return form.querySelector("[data-hints]"); }
  function hintPoints(box) {
    try { return JSON.parse(box.querySelector("[data-hints-value]").value || "[]"); } catch (error) { return []; }
  }
  function currentHintColor(box) {
    const swatch = box.querySelector("[data-hint-color]:checked");
    return swatch ? swatch.value : box.querySelector("[data-hint-custom]").value;
  }
  function renderHints(box) {
    const points = hintPoints(box);
    const stage = box.querySelector("[data-hints-stage]");
    stage.querySelectorAll(".colorize-hint").forEach((dot) => dot.remove());
    points.forEach((point, index) => {
      const dot = document.createElement("button");
      dot.type = "button";
      dot.className = "colorize-hint";
      dot.dataset.hintIndex = String(index);
      dot.style.left = `${point.x * 100}%`;
      dot.style.top = `${point.y * 100}%`;
      dot.style.setProperty("--hint", point.color);
      dot.setAttribute("aria-label", `${box.dataset.pointText} ${index + 1}`);
      dot.setAttribute("aria-pressed", String(index) === box.dataset.selected ? "true" : "false");
      stage.appendChild(dot);
    });
    const max = Number(box.dataset.max || 30);
    box.querySelector("[data-hints-count]").textContent = points.length ? `${points.length} / ${max}` : "";
    box.querySelector("[data-hint-remove]").hidden = box.dataset.selected === undefined || box.dataset.selected === "";
    box.querySelector("[data-hints-clear]").hidden = points.length < 2;
  }
  function saveHints(box, points) {
    box.querySelector("[data-hints-value]").value = JSON.stringify(points);
    renderHints(box);
  }
  function syncColorizeStyle(form) {
    const checked = form.querySelector('[name="engine"]:checked') || form.querySelector('input[type="hidden"][name="engine"]');
    // «IA de Google» (docs/spec/ai-editing-gemini.md) has its own settings and buttons.
    const paid = !!(checked && checked.hasAttribute("data-paid-style"));
    form.querySelectorAll("[data-style-panel]").forEach((panel) => {
      const shown = (panel.dataset.stylePanel === "paid") === paid;
      panel.hidden = !shown;
      panel.disabled = !shown;
    });
    syncAiEdit(form);
    const box = hintsBox(form);
    if (!box) return;
    const guided = !!(checked && checked.hasAttribute("data-hints-style"));
    box.hidden = !guided;
    const sheet = form.closest("dialog");
    if (sheet) sheet.classList.toggle("guided", guided);
    if (guided) renderHints(box);
  }
  const syncAllColorizeForms = () => document.querySelectorAll("[data-colorize-form]").forEach(syncColorizeStyle);
  ready(syncAllColorizeForms);
  document.addEventListener("htmx:afterSettle", syncAllColorizeForms);
  document.addEventListener("change", (event) => {
    const form = event.target.closest && event.target.closest("[data-colorize-form]");
    if (!form) return;
    if (event.target.name === "engine") syncColorizeStyle(form);
    const box = hintsBox(form);
    if (!box || !event.target.matches("[data-hint-color], [data-hint-custom]")) return;
    if (event.target.matches("[data-hint-custom]")) box.querySelectorAll("[data-hint-color]").forEach((s) => { s.checked = false; });
    const index = box.dataset.selected;
    if (index !== undefined && index !== "") {
      const points = hintPoints(box);
      if (points[index]) { points[index].color = currentHintColor(box); saveHints(box, points); }
    }
  });
  document.addEventListener("click", (event) => {
    const box = event.target.closest && event.target.closest("[data-hints]");
    if (!box) return;
    const dot = event.target.closest(".colorize-hint");
    const points = hintPoints(box);
    if (dot) {
      box.dataset.selected = box.dataset.selected === dot.dataset.hintIndex ? "" : dot.dataset.hintIndex;
      renderHints(box);
      return;
    }
    if (event.target.closest("[data-hint-remove]")) {
      points.splice(Number(box.dataset.selected), 1);
      box.dataset.selected = "";
      saveHints(box, points);
      return;
    }
    if (event.target.closest("[data-hints-clear]")) {
      box.dataset.selected = "";
      saveHints(box, []);
      return;
    }
    const stage = event.target.closest("[data-hints-stage]");
    if (!stage) return;
    if (points.length >= Number(box.dataset.max || 30)) return;
    const rect = stage.getBoundingClientRect();
    const x = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    const y = Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height));
    points.push({ x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000, color: currentHintColor(box) });
    box.dataset.selected = String(points.length - 1);
    saveHints(box, points);
  });
  // --- Scanning with the phone (docs/spec/mobile-scan.md) -----------------------------------
  // Guided capture: a centred shot, then one tilting the phone towards each corner, fired
  // when the phone is still (and, with a gyroscope, tilted enough). Each batch goes to a
  // queue kept in IndexedDB and uploads in the background, with retries, so the next print
  // can be framed at once and nothing is lost if the page is reloaded.
  const MS_CORNERS = ["tl", "tr", "br", "bl"];
  const MS_DIRECTIONS = { tl: [-1, 1], tr: [1, 1], br: [1, -1], bl: [-1, -1] };
  const MS_TILT_AXIS = 8; // degrees each way that put the ring on a corner's dot
  const MS_TILT_RADIUS = 6; // how far from the dot (degrees) still counts
  const MS_TILT_MAX = 25;
  const MS_STILL_DIFF = 3.5; // mean grey difference of the 64 px frames
  const MS_STILL_CENTRE_MS = 1200;
  const MS_STILL_CORNER_MS = 400;
  const MS_USE_AFTER_MS = 2000;
  const MS_MIN_SHOTS = 3;
  const MS_MAX_SHOTS = 5;
  const MS_RETRY_MS = [2000, 5000, 15000, 30000, 60000];

  const msQueue = {
    db: null,
    busy: false,
    attempts: 0,
    open() {
      if (this.db) return Promise.resolve(this.db);
      if (!window.indexedDB) return Promise.resolve(null);
      return new Promise((resolve) => {
        const request = window.indexedDB.open("phototag-mobile-scan", 1);
        request.onupgradeneeded = () => request.result.createObjectStore("batches", { keyPath: "id", autoIncrement: true });
        request.onsuccess = () => { this.db = request.result; resolve(this.db); };
        request.onerror = () => resolve(null);
      });
    },
    memory: [],
    async add(batch) {
      const db = await this.open();
      if (!db) { batch.id = Date.now(); this.memory.push(batch); return; }
      await new Promise((resolve) => {
        const tx = db.transaction("batches", "readwrite");
        tx.objectStore("batches").add(batch);
        tx.oncomplete = resolve;
        tx.onerror = () => { this.memory.push(batch); resolve(); };
      });
    },
    async all() {
      const db = await this.open();
      if (!db) return this.memory.slice();
      const stored = await new Promise((resolve) => {
        const request = db.transaction("batches").objectStore("batches").getAll();
        request.onsuccess = () => resolve(request.result || []);
        request.onerror = () => resolve([]);
      });
      return stored.concat(this.memory);
    },
    async remove(batch) {
      this.memory = this.memory.filter((item) => item !== batch);
      const db = await this.open();
      if (!db) return;
      await new Promise((resolve) => {
        const tx = db.transaction("batches", "readwrite");
        tx.objectStore("batches").delete(batch.id);
        tx.oncomplete = resolve;
        tx.onerror = resolve;
      });
    },
  };

  function msText(root, key, values) {
    const texts = root.msTexts || {};
    let text = key.split(".").reduce((node, part) => (node ? node[part] : undefined), texts) || "";
    Object.entries(values || {}).forEach(([name, value]) => { text = text.replace(`%(${name})s`, value); });
    return text;
  }

  async function msUpdateCounter(root) {
    const counter = root.querySelector("[data-ms-counter]");
    const pending = (await msQueue.all()).length;
    const parts = [msText(root, "counter_scanned", { count: root.msScanned })];
    if (pending) parts.push(msText(root, "counter_uploading", { count: pending }));
    if (root.msFailed) parts.push(msText(root, "counter_failed", { count: root.msFailed }));
    counter.textContent = parts.join(" · ");
    counter.hidden = !root.msScanned && !pending && !root.msFailed;
    root.msPending = pending;
    // Without the guided camera (the phone's own one), «Terminar» sits at the bottom.
    root.querySelector(".ms-finish-start").hidden = Boolean(root.msStream) || !root.msScanned;
  }

  async function msPump(root) {
    if (msQueue.busy) return;
    msQueue.busy = true;
    try {
      for (;;) {
        const [batch] = await msQueue.all();
        if (!batch) break;
        const body = new FormData();
        body.append("kind", batch.kind);
        batch.shots.forEach((blob, index) => body.append("shots", blob, `shot-${index + 1}.jpg`));
        let response = null;
        try {
          response = await fetch(root.dataset.postUrl, {
            method: "POST", body, credentials: "same-origin",
            headers: { "X-CSRFToken": csrfToken(), Accept: "application/json" },
          });
        } catch (error) { response = null; }
        if (response && (response.ok || response.status === 400)) {
          if (msQueue.attempts >= 2) msNote(root, "");
          msQueue.attempts = 0;
          if (!response.ok) {
            root.msFailed += 1;
            let reason = "";
            try { reason = (await response.json()).message; } catch (error) { reason = ""; }
            msNote(root, msText(root, "rejected", { reason }));
          }
          await msQueue.remove(batch);
          await msUpdateCounter(root);
          continue;
        }
        // Offline, a lost session or a server error: try again a bit later, and say so
        // from the second failure on (otherwise «subiendo» would just stay there).
        const wait = MS_RETRY_MS[Math.min(msQueue.attempts, MS_RETRY_MS.length - 1)];
        msQueue.attempts += 1;
        if (msQueue.attempts >= 2) {
          const status = response ? `HTTP ${response.status}` : msText(root, "offline");
          msNote(root, msText(root, "retrying", { reason: status }));
        }
        window.setTimeout(() => msPump(root), wait);
        break;
      }
    } finally {
      msQueue.busy = false;
      await msUpdateCounter(root);
    }
  }

  function msNote(root, text) {
    const note = root.querySelector("[data-ms-note]");
    note.textContent = text;
    note.hidden = !text;
  }

  function msHelp(root, text) {
    const help = root.querySelector("[data-ms-help]");
    if (help.textContent !== text) help.textContent = text;
    help.hidden = !text;
  }

  function msKind(root) {
    const checked = root.querySelector("[data-ms-kind]:checked");
    return checked ? checked.value : "mobile_single";
  }

  function msSyncFrame(root) {
    const frame = root.querySelector("[data-ms-frame]");
    frame.dataset.kind = msKind(root) === "mobile_page" ? "page" : "single";
    frame.dataset.step = root.msStep < 0 ? "" : (root.msStep === 0 ? "c" : MS_CORNERS[root.msStep - 1]);
    root.querySelector("[data-ms-cursor]").hidden = true; // shown again by the tilt
    root.querySelectorAll("[data-ms-dot]").forEach((dot) => {
      const name = dot.dataset.msDot;
      dot.classList.toggle("done", root.msDone.has(name));
      dot.classList.toggle("active", frame.dataset.step === name);
    });
  }

  function msStepText(root) {
    if (root.msStep === 0) return msText(root, msKind(root) === "mobile_page" ? "frame_page" : "frame");
    const corner = MS_CORNERS[root.msStep - 1];
    return root.msGyro ? msText(root, "tilt_ring") : `${msText(root, `tilt.${corner}`)}. ${msText(root, "tilt_button")}`;
  }

  // Tilt (degrees) from the centre shot towards a corner, in screen coordinates (y up).
  function msTilt(root) {
    const now = root.msOrientation;
    const base = root.msBase;
    if (!now || !base) return null;
    let x = now.gamma - base.gamma;
    let y = -(now.beta - base.beta);
    const angle = (screen.orientation && screen.orientation.angle) || window.orientation || 0;
    if (angle === 90) [x, y] = [-y, x];
    else if (angle === -90 || angle === 270) [x, y] = [y, -x];
    return { x, y, size: Math.hypot(x, y) };
  }

  // The ring that follows the tilt: at the centre for the centre shot's orientation, on a
  // corner's dot when the phone leans MS_TILT_AXIS degrees each way towards it. Seeing it
  // move tells which way to lean; it is ready near the dot.
  function msTiltReady(root) {
    const cursor = root.querySelector("[data-ms-cursor]");
    const tilt = root.msGyro && root.msStep > 0 ? msTilt(root) : null;
    cursor.hidden = !tilt;
    if (!tilt) return false;
    const [dx, dy] = MS_DIRECTIONS[MS_CORNERS[root.msStep - 1]];
    const clamp = (value) => Math.max(-1.3, Math.min(1.3, value));
    // 50 % is the centre of the frame; the dots are at 12 % and 88 %.
    cursor.style.left = `${50 + 38 * clamp(tilt.x / MS_TILT_AXIS)}%`;
    cursor.style.top = `${50 - 38 * clamp(tilt.y / MS_TILT_AXIS)}%`;
    const ready = tilt.size <= MS_TILT_MAX
      && Math.hypot(tilt.x - dx * MS_TILT_AXIS, tilt.y - dy * MS_TILT_AXIS) <= MS_TILT_RADIUS;
    cursor.classList.toggle("ready", ready);
    return ready;
  }

  // Stillness: consecutive frames of the video reduced to 64 px hardly change.
  function msWatch(root) {
    const video = root.querySelector("[data-ms-video]");
    const canvas = document.createElement("canvas");
    canvas.width = 64;
    canvas.height = 48;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    let previous = null;
    let stillSince = 0;
    const tick = () => {
      if (!root.msStream) return;
      if (video.videoWidth && root.msStep >= 0 && !root.msShooting) {
        context.drawImage(video, 0, 0, 64, 48);
        const pixels = context.getImageData(0, 0, 64, 48).data;
        const grey = new Float32Array(64 * 48);
        for (let i = 0; i < grey.length; i += 1) grey[i] = (pixels[i * 4] + pixels[i * 4 + 1] + pixels[i * 4 + 2]) / 3;
        let diff = Infinity;
        if (previous) {
          diff = 0;
          for (let i = 0; i < grey.length; i += 1) diff += Math.abs(grey[i] - previous[i]);
          diff /= grey.length;
        }
        previous = grey;
        const moving = root.msMotion > 1.2;
        const now = performance.now();
        if (diff < MS_STILL_DIFF && !moving) stillSince = stillSince || now;
        else stillSince = 0;
        const held = stillSince ? now - stillSince : 0;
        if (root.msStep === 0) {
          if (held >= MS_STILL_CENTRE_MS && now - root.msStepAt > 1500) msShoot(root);
        } else if (msTiltReady(root)) {
          msHelp(root, msText(root, "hold"));
          if (held >= MS_STILL_CORNER_MS) msShoot(root);
        } else {
          msHelp(root, msStepText(root));
        }
      }
      root.msTimer = window.setTimeout(tick, 100);
    };
    tick();
  }

  async function msShoot(root) {
    if (root.msShooting || root.msStep < 0) return;
    root.msShooting = true;
    const video = root.querySelector("[data-ms-video]");
    const flash = root.querySelector("[data-ms-flash]");
    flash.classList.remove("on");
    void flash.offsetWidth;
    flash.classList.add("on");
    if (navigator.vibrate) navigator.vibrate(30);
    try {
      const blob = await captureFrame(video, root.msStream, { fillLightMode: "off" });
      if (blob) {
        const name = root.msStep === 0 ? "c" : MS_CORNERS[root.msStep - 1];
        if (root.msStep === 0) {
          root.msShots = [blob];
          root.msBase = root.msOrientation ? { ...root.msOrientation } : null;
        } else {
          root.msShots.push(blob);
        }
        root.msDone.add(name);
        msNext(root);
      }
    } finally {
      root.msShooting = false;
    }
  }

  function msNext(root) {
    root.msStep += 1;
    root.msStepAt = performance.now();
    if (root.msStep > MS_CORNERS.length) { msReview(root); return; }
    msSyncFrame(root);
    msHelp(root, msStepText(root));
    msSyncSkip(root);
  }

  function msSyncSkip(root) {
    // A corner can be skipped while at least 3 shots are still possible.
    const left = MS_CORNERS.length - root.msStep + 1;
    root.querySelector("[data-ms-skip]").disabled = root.msStep === 0 || root.msShots.length + left - 1 < MS_MIN_SHOTS;
  }

  function msReview(root) {
    root.msStep = -1;
    msSyncFrame(root);
    msHelp(root, msText(root, "done"));
    const shot = root.querySelector("[data-ms-review-shot]");
    shot.src = URL.createObjectURL(root.msShots[0]);
    shot.hidden = false;
    root.querySelector("[data-ms-controls]").hidden = true;
    root.querySelector("[data-ms-review]").hidden = false;
    const use = root.querySelector("[data-ms-use]");
    use.classList.add("counting");
    root.msUseTimer = window.setTimeout(() => msUse(root), MS_USE_AFTER_MS);
  }

  function msRestart(root) {
    window.clearTimeout(root.msUseTimer);
    root.querySelector("[data-ms-use]").classList.remove("counting");
    const shot = root.querySelector("[data-ms-review-shot]");
    if (shot.src) URL.revokeObjectURL(shot.src);
    shot.hidden = true;
    root.querySelector("[data-ms-review]").hidden = true;
    root.querySelector("[data-ms-controls]").hidden = false;
    root.msShots = [];
    root.msDone = new Set();
    root.msBase = null;
    root.msStep = 0;
    root.msStepAt = performance.now();
    msSyncFrame(root);
    msHelp(root, msStepText(root));
    msSyncSkip(root);
  }

  async function msEnqueue(root, shots) {
    await msQueue.add({ kind: msKind(root), shots, at: Date.now() });
    root.msScanned += 1;
    try { sessionStorage.setItem("ms-scanned", String(root.msScanned)); } catch (error) { /* private mode */ }
    await msUpdateCounter(root);
    msPump(root);
  }

  async function msUse(root) {
    window.clearTimeout(root.msUseTimer);
    const shots = root.msShots;
    if (shots.length < MS_MIN_SHOTS) { msRestart(root); return; }
    msRestart(root);
    await msEnqueue(root, shots);
  }

  function msWarnCellular(root) {
    const connection = navigator.connection;
    if (!connection || connection.type !== "cellular" || storageGet("ms-cellular-warned")) return;
    storageSet("ms-cellular-warned", "1");
    msNote(root, msText(root, "cellular"));
  }

  async function msBegin(root) {
    // On the iPhone the tilt needs permission, asked from this tap.
    if (window.DeviceOrientationEvent && typeof DeviceOrientationEvent.requestPermission === "function") {
      try { root.msGyroAllowed = (await DeviceOrientationEvent.requestPermission()) === "granted"; } catch (error) { root.msGyroAllowed = false; }
    } else {
      root.msGyroAllowed = "DeviceOrientationEvent" in window;
    }
    if (root.msGyroAllowed) {
      window.addEventListener("deviceorientation", (event) => {
        if (event.beta === null || event.gamma === null) return;
        root.msOrientation = { beta: event.beta, gamma: event.gamma };
        root.msGyro = true;
      });
      window.addEventListener("devicemotion", (event) => {
        const a = event.acceleration;
        if (a && a.x !== null) root.msMotion = Math.hypot(a.x || 0, a.y || 0, a.z || 0);
      });
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { msNote(root, msText(root, "no_camera")); return; }
    const video = root.querySelector("[data-ms-video]");
    root.querySelector("[data-ms-start]").hidden = true;
    root.querySelector("[data-ms-stage]").hidden = false;
    const stream = await openBackCamera(video);
    if (!stream) {
      root.querySelector("[data-ms-stage]").hidden = true;
      root.querySelector("[data-ms-start]").hidden = false;
      msNote(root, msText(root, "no_camera"));
      return;
    }
    root.msStream = stream;
    msRestart(root);
    msUpdateCounter(root);
    msWarnCellular(root);
    msWatch(root);
  }

  function msStop(root) {
    window.clearTimeout(root.msTimer);
    if (root.msStream) root.msStream.getTracks().forEach((track) => track.stop());
    root.msStream = null;
  }

  async function msFinish(root) {
    const dialog = root.querySelector("[data-ms-summary]");
    root.querySelector("[data-ms-summary-text]").textContent = msText(root, "summary", { count: root.msScanned });
    await msUpdateCounter(root);
    root.querySelector("[data-ms-summary-pending]").hidden = !root.msPending;
    if (typeof dialog.showModal === "function") dialog.showModal();
  }

  // The phone's own camera: HEIC (iPhone) is drawn on a canvas and sent as JPEG.
  async function msToJpeg(file) {
    const heic = /hei[cf]/i.test(file.type) || /\.hei[cf]$/i.test(file.name);
    if (!heic && /^image\/(jpeg|png)$/.test(file.type)) return file;
    const url = URL.createObjectURL(file);
    try {
      const image = await new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = reject;
        img.src = url;
      });
      const canvas = document.createElement("canvas");
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      canvas.getContext("2d").drawImage(image, 0, 0);
      return await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
    } catch (error) {
      return null;
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  function msSyncPicks(root) {
    const list = root.querySelector("[data-ms-picks]");
    list.replaceChildren(...root.msPicks.map((blob) => {
      const img = document.createElement("img");
      img.alt = "";
      img.src = URL.createObjectURL(blob);
      img.onload = () => URL.revokeObjectURL(img.src);
      return img;
    }));
    root.querySelector("[data-ms-picked]").textContent = root.msPicks.length ? msText(root, "picked", { count: root.msPicks.length }) : "";
    root.querySelector("[data-ms-picks-send]").disabled = root.msPicks.length < MS_MIN_SHOTS || root.msPicks.length > MS_MAX_SHOTS;
  }

  function setupMobileScan(root) {
    if (root.msReady) return;
    root.msReady = true;
    try { root.msTexts = JSON.parse(document.getElementById("mobile-scan-texts").textContent); } catch (error) { root.msTexts = {}; }
    root.msScanned = Number((() => { try { return sessionStorage.getItem("ms-scanned"); } catch (error) { return 0; } })()) || 0;
    root.msFailed = 0;
    root.msStep = -1;
    root.msShots = [];
    root.msPicks = [];
    root.msDone = new Set();
    const remembered = storageGet("ms-kind");
    const radio = remembered && root.querySelector(`[data-ms-kind][value="${remembered}"]`);
    if (radio) radio.checked = true;
    msSyncFrame(root);
    if (!storageGet("ms-tips-seen")) {
      storageSet("ms-tips-seen", "1");
      const tips = root.querySelector("[data-ms-tips]");
      if (typeof tips.showModal === "function") tips.showModal();
    }
    msUpdateCounter(root);
    msPump(root); // batches left from a previous visit
    window.addEventListener("online", () => msPump(root));
    window.addEventListener("pagehide", () => msStop(root));
  }

  document.addEventListener("click", (event) => {
    const root = event.target.closest("[data-mobile-scan]");
    if (!root) return;
    if (event.target.closest("[data-ms-begin]")) msBegin(root);
    else if (event.target.closest("[data-ms-shutter]")) msShoot(root);
    else if (event.target.closest("[data-ms-skip]")) msNext(root);
    else if (event.target.closest("[data-ms-again]")) msRestart(root);
    else if (event.target.closest("[data-ms-use]")) msUse(root);
    else if (event.target.closest("[data-ms-finish]")) msFinish(root);
    else if (event.target.closest("[data-ms-tips-open]")) root.querySelector("[data-ms-tips]").showModal();
    else if (event.target.closest("[data-ms-system-open]")) root.querySelector("[data-ms-system]").showModal();
    else if (event.target.closest("[data-ms-picks-clear]")) { root.msPicks = []; msSyncPicks(root); }
    else if (event.target.closest("[data-ms-picks-send]")) {
      const shots = root.msPicks.slice(0, MS_MAX_SHOTS);
      root.msPicks = [];
      msSyncPicks(root);
      root.querySelector("[data-ms-system]").close();
      msEnqueue(root, shots);
    }
  });
  document.addEventListener("change", async (event) => {
    const root = event.target.closest && event.target.closest("[data-mobile-scan]");
    if (!root) return;
    if (event.target.matches("[data-ms-kind]")) {
      storageSet("ms-kind", event.target.value);
      msSyncFrame(root);
      if (root.msStep === 0) msHelp(root, msStepText(root));
    } else if (event.target.matches("[data-ms-pick]")) {
      for (const file of event.target.files) {
        if (root.msPicks.length >= MS_MAX_SHOTS) break;
        const jpeg = await msToJpeg(file);
        if (jpeg) root.msPicks.push(jpeg);
        else msNote(root, msText(root, "heic"));
      }
      event.target.value = "";
      msSyncPicks(root);
    }
  });
  ready(() => document.querySelectorAll("[data-mobile-scan]").forEach(setupMobileScan));

  // «Subir»: the capture is offered only with a touch screen and a camera; on a computer,
  // the card says to open PhotoTag on the phone.
  async function syncMobileScanCard(card) {
    let camera = false;
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      camera = devices.some((device) => device.kind === "videoinput");
    } catch (error) { camera = false; }
    const phone = camera && navigator.maxTouchPoints > 0;
    card.querySelector("[data-ms-card-phone]").hidden = !phone;
    card.querySelector("[data-ms-card-desktop]").hidden = phone;
  }
  ready(() => document.querySelectorAll("[data-ms-card]").forEach(syncMobileScanCard));
  // --- Eye colour (docs/spec/eye-color.md) --------------------------------------------
  // «Ojos» of a coloured version: what to put in each face, marks by hand, the preview
  // and «Aplicar» (only while nothing changed since the preview).
  function eyeRows(root) { return [...root.querySelectorAll("[data-eye-row]")]; }

  function eyeChoice(row) {
    const checked = row.querySelector('input[type="radio"]:checked');
    const choice = {
      face_id: Number(row.dataset.face),
      mode: checked ? checked.value : "skip",
      intensity: Number(row.querySelector("[data-eye-intensity]").value) / 100,
    };
    if (choice.mode === "color") choice.hex = row.querySelector("[data-eye-color]").value;
    const circles = row.eyeCircles || [];
    if (circles.length) choice.circles = circles.map((c) => ({ x: c.x, y: c.y, r: c.r }));
    return choice;
  }

  function eyeSnapshot(root) {
    const saved = [...root.querySelectorAll('input[name="save_reference"]:checked')].map((i) => i.value);
    return JSON.stringify([eyeRows(root).map(eyeChoice), saved]);
  }

  function eyeDrawMarks(row) {
    const svg = row.querySelector("[data-eye-marks]");
    const [x, y, w, h] = row.dataset.box.split(",").map(Number);
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.setAttribute("preserveAspectRatio", "none");
    svg.innerHTML = (row.eyeCircles || []).map((c) =>
      `<circle cx="${c.x - x}" cy="${c.y - y}" r="${c.r}"></circle>`).join("");
  }

  function eyeSync(root) {
    const status = root.querySelector("#eye-tool-status");
    const apply = root.querySelector("[data-eye-apply]");
    if (apply) apply.disabled = !!root.eyePreviewed && eyeSnapshot(root) !== root.eyePreviewed;
    eyeRows(root).forEach((row) => {
      const checked = row.querySelector('input[type="radio"]:checked');
      row.querySelector("[data-eye-picker]").hidden = !checked || checked.value !== "color";
      row.querySelector("[data-eye-picked-swatch]").style.setProperty("--swatch", row.querySelector("[data-eye-color]").value);
      const value = row.querySelector("[data-eye-intensity]").value;
      row.querySelector("[data-eye-intensity-value]").textContent = `${value} %`;
    });
    if (status) status.classList.toggle("stale", !!apply && apply.disabled);
  }

  function setupEyeTool(root) {
    if (!root || root.eyeReady) return;
    root.eyeReady = true;
    const dropper = "EyeDropper" in window;
    eyeRows(root).forEach((row) => {
      try { row.eyeCircles = JSON.parse(row.dataset.circles || "[]"); } catch (error) { row.eyeCircles = []; }
      eyeDrawMarks(row);
      row.querySelectorAll("[data-eye-dropper]").forEach((button) => { button.hidden = !dropper; });
    });
    root.addEventListener("input", () => eyeSync(root));
    root.addEventListener("change", () => eyeSync(root));
    root.addEventListener("click", async (event) => {
      const row = event.target.closest("[data-eye-row]");
      const preset = event.target.closest("[data-eye-preset]");
      if (preset && row) {
        row.querySelector("[data-eye-color]").value = preset.dataset.eyePreset;
        row.querySelector('input[value="color"]').checked = true;
        eyeSync(root);
        return;
      }
      if (event.target.closest("[data-eye-dropper]") && row && dropper) {
        try {
          const result = await new window.EyeDropper().open();
          row.querySelector("[data-eye-color]").value = result.sRGBHex.slice(0, 7);
          row.querySelector('input[value="color"]').checked = true;
          eyeSync(root);
        } catch (error) { /* cancelled */ }
        return;
      }
      const manual = event.target.closest("[data-eye-manual]");
      if (manual && row) {
        const panel = row.querySelector("[data-eye-manual-panel]");
        panel.hidden = !panel.hidden;
        manual.setAttribute("aria-expanded", String(!panel.hidden));
        row.classList.toggle("marking", !panel.hidden);
        return;
      }
      if (event.target.closest("[data-eye-clear]") && row) {
        row.eyeCircles = [];
        eyeDrawMarks(row);
        eyeSync(root);
        return;
      }
      const area = event.target.closest("[data-eye-mark-area]");
      if (area && row && row.classList.contains("marking")) {
        const [x, y, w, h] = row.dataset.box.split(",").map(Number);
        const rect = area.getBoundingClientRect();
        const point = {
          x: Math.round((x + (event.clientX - rect.left) / rect.width * w) * 10) / 10,
          y: Math.round((y + (event.clientY - rect.top) / rect.height * h) * 10) / 10,
          r: Number(row.querySelector("[data-eye-radius]").value),
        };
        const circles = row.eyeCircles || [];
        if (circles.length >= 2) {
          // A third tap moves the nearest mark.
          const nearest = circles.reduce((best, c, i) =>
            (Math.hypot(c.x - point.x, c.y - point.y) < Math.hypot(circles[best].x - point.x, circles[best].y - point.y) ? i : best), 0);
          circles[nearest] = point;
        } else circles.push(point);
        row.eyeCircles = circles;
        eyeDrawMarks(row);
        eyeSync(root);
      }
    });
    root.addEventListener("input", (event) => {
      if (!event.target.matches("[data-eye-radius]")) return;
      const row = event.target.closest("[data-eye-row]");
      (row.eyeCircles || []).forEach((c) => { c.r = Number(event.target.value); });
      eyeDrawMarks(row);
    });
    const status = root.querySelector("#eye-tool-status");
    if (status && status.dataset.eyeStatus === "preview") eyeShowPreview(root, status);
    eyeSync(root);
  }

  function eyeShowPreview(root, status) {
    const job = status.dataset.job;
    const template = root.dataset.cropUrl;
    let reasons = {};
    try { reasons = JSON.parse(status.dataset.reasons || "{}"); } catch (error) { reasons = {}; }
    eyeRows(root).forEach((row) => {
      row.querySelector("[data-eye-after]").src = `${template.replace("/0/", `/${row.dataset.face}/`)}?job=${job}`;
      const note = row.querySelector("[data-eye-note]");
      const reason = reasons[row.dataset.face];
      if (reason !== undefined) {
        note.hidden = !reason;
        note.textContent = reason ? reason.charAt(0).toUpperCase() + reason.slice(1) : "";
      }
    });
    if (!root.eyePreviewed) root.eyePreviewed = root.eyeAsked || eyeSnapshot(root);
  }

  document.addEventListener("htmx:configRequest", (event) => {
    const elt = event.detail.elt;
    // «Ojos» from the immersive view: the colour style shown now.
    if (elt.matches && elt.matches("[data-eye-open]") && !/engine=/.test(event.detail.path)) {
      const current = document.querySelector(".photo-color[data-current]");
      if (current && current.dataset.engine) event.detail.parameters.engine = current.dataset.engine;
    }
    if (elt.id === "eye-tool-form") {
      const root = elt.closest("[data-eye-tool]");
      event.detail.parameters.faces = JSON.stringify(eyeRows(root).map(eyeChoice));
      root.eyeAsked = eyeSnapshot(root);
      root.eyePreviewed = null;
    }
  });

  document.addEventListener("htmx:afterSwap", (event) => {
    if (event.target.id === "eye-sheet-body") setupEyeTool(event.target.querySelector("[data-eye-tool]"));
  });
  document.addEventListener("htmx:afterSettle", (event) => {
    const status = event.target.id === "eye-tool-status" ? event.target : null;
    if (!status) return;
    const root = status.closest("[data-eye-tool]");
    if (!root) return;
    if (status.dataset.eyeStatus === "preview") eyeShowPreview(root, status);
    if (status.dataset.eyeStatus === "applied") {
      const rows = eyeRows(root).map(eyeChoice);
      if (rows.some((r) => r.mode === "color")) track("eye_fix.picker");
      if (rows.some((r) => r.circles)) track("eye_fix.circle");
      window.setTimeout(() => window.location.reload(), 600);
    }
    eyeSync(root);
  });

  // «Cerrar» (or Esc) with a preview not applied asks first; the preview is discarded.
  async function eyeClose(sheet) {
    const root = sheet.querySelector("[data-eye-tool]");
    const status = root && root.querySelector("#eye-tool-status");
    if (status && status.dataset.eyeStatus === "preview") {
      if (!(await askConfirmation(root.dataset.askClose, root))) return;
      fetch(root.dataset.discardUrl.replace("/0/", `/${status.dataset.job}/`), {
        method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrfToken() },
      }).catch(() => {});
    }
    sheet.close();
  }
  document.addEventListener("click", (event) => {
    const close = event.target.closest("[data-eye-close]");
    if (close) eyeClose(close.closest("dialog"));
  });
  document.addEventListener("cancel", (event) => {
    if (!event.target.matches || !event.target.matches("[data-eye-sheet]")) return;
    event.preventDefault();
    eyeClose(event.target);
  }, true);

  // «Ver sin ajustar»: the engine's image in place of the corrected one, and back.
  document.addEventListener("click", (event) => {
    const toggle = event.target.closest("[data-eye-raw-toggle]");
    if (!toggle) return;
    const pressed = toggle.getAttribute("aria-pressed") !== "true";
    document.querySelectorAll(`img.photo-color[data-engine="${toggle.dataset.engine}"]`).forEach((img) => {
      if (pressed) {
        img.dataset.eyeSrc = img.getAttribute("src");
        img.dataset.eyeSrcset = img.getAttribute("srcset") || "";
        img.removeAttribute("srcset");
        img.src = toggle.dataset.rawSrc;
      } else if (img.dataset.eyeSrc) {
        if (img.dataset.eyeSrcset) img.setAttribute("srcset", img.dataset.eyeSrcset);
        img.src = img.dataset.eyeSrc;
      }
    });
    toggle.setAttribute("aria-pressed", String(pressed));
    toggle.textContent = pressed ? toggle.dataset.hideText : toggle.dataset.showText;
  });

  // From the review of a batch («Abrir»): the photo with «Ojos» open.
  ready(() => {
    if (!new URLSearchParams(window.location.search).get("eyes")) return;
    // After htmx has processed the page; the visible button (the immersive view or the
    // colour panel, whichever is shown).
    const open = () => {
      const openers = [...document.querySelectorAll("[data-eye-open]")];
      const opener = openers.find((button) => button.offsetParent !== null) || openers[0];
      if (opener) opener.click();
    };
    if (document.readyState === "complete") setTimeout(open, 0);
    else window.addEventListener("load", () => setTimeout(open, 0), { once: true });
  });

  // Small forms that save on change (a checkbox, a filter).
  document.addEventListener("change", (event) => {
    const form = event.target.closest && event.target.closest("form[data-eye-autosubmit]");
    if (!form) return;
    // Empty choices («Todos») stay out of the address.
    const empty = [...form.querySelectorAll("select")].filter((select) => !select.value);
    empty.forEach((select) => { select.disabled = true; });
    form.requestSubmit();
    setTimeout(() => empty.forEach((select) => { select.disabled = false; }), 0);
  });

  // The module's launch form: «Rehacer también las ajustadas a mano» only with the first.
  document.addEventListener("change", (event) => {
    const form = event.target.closest && event.target.closest("#eye-launch-form");
    if (!form) return;
    const redo = form.querySelector("[data-eye-redo]");
    const manual = form.querySelector("[data-eye-redo-manual]");
    manual.disabled = !redo.checked;
    if (!redo.checked) manual.checked = false;
    form.querySelector("[data-eye-redo-warning]").hidden = !manual.checked;
    if (event.target.matches('input[name="persons"]') && event.target.checked) {
      form.querySelector('input[name="scope"][value="persons"]').checked = true;
    }
    if (event.target.matches('select[name="event"]')) {
      form.querySelector('input[name="scope"][value="event"]').checked = true;
    }
  });
  // «Sugerir con IA» in the event type form (docs/spec/events.md): only with a name; «Usar»
  // fills that field in the browser (nothing is saved until «Guardar»).
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches('input[name="name"]')) return;
    const button = event.target.form && event.target.form.querySelector("[data-ai-suggest]");
    if (button) button.disabled = !event.target.value.trim();
  });

  function useSuggestion(button) {
    const form = button.closest("form");
    const field = form && form.elements[button.dataset.aiUse];
    if (!field) return;
    field.value = button.dataset.aiValue;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
    const row = button.closest("[data-ai-row]");
    if (row) row.querySelector(".ai-suggest-same").hidden = false;
    button.remove();
  }

  document.addEventListener("click", (event) => {
    const use = event.target.closest("[data-ai-use]");
    if (use) { useSuggestion(use); return; }
    const all = event.target.closest("[data-ai-use-all]");
    if (all) {
      const strip = all.closest(".ai-suggest-strip");
      strip.querySelectorAll("[data-ai-use]").forEach(useSuggestion);
      return;
    }
    const dismiss = event.target.closest("[data-ai-dismiss]");
    if (dismiss) {
      const box = dismiss.closest(".ai-suggest");
      if (box) box.replaceChildren();
    }
  });
  // «Mantén pulsado para ver sin rellenar» (docs/spec/rounded-corners.md, 4): while the
  // button is held (pointer, or Space/Enter) the photo shows as it was before filling its
  // corners, and the panel lets it through; let go and the filled one is back.
  function showUnfilled(button, on) {
    const image = document.querySelector("#photo-frame .photo-original");
    if (!image || (button.getAttribute("aria-pressed") === "true") === on) return;
    if (on) {
      image.dataset.filledSrc = image.getAttribute("src");
      image.dataset.filledSrcset = image.getAttribute("srcset") || "";
      image.removeAttribute("srcset");
      image.src = button.dataset.unfilledSrc;
    } else {
      image.src = image.dataset.filledSrc;
      if (image.dataset.filledSrcset) image.setAttribute("srcset", image.dataset.filledSrcset);
    }
    button.setAttribute("aria-pressed", on ? "true" : "false");
    const panel = button.closest("dialog");
    if (panel) panel.classList.toggle("holding", on);
  }
  const unfilledHold = (event) => event.target.closest && event.target.closest("[data-unfilled-hold]");
  document.addEventListener("pointerdown", (event) => {
    const button = unfilledHold(event);
    if (!button || event.button > 0) return;
    event.preventDefault();
    if (button.setPointerCapture) button.setPointerCapture(event.pointerId);
    showUnfilled(button, true);
  });
  ["pointerup", "pointercancel", "lostpointercapture"].forEach((name) => {
    document.addEventListener(name, (event) => {
      const button = unfilledHold(event);
      if (button) showUnfilled(button, false);
    });
  });
  document.addEventListener("pointerleave", (event) => {
    const button = unfilledHold(event);
    if (button && event.target === button) showUnfilled(button, false);
  }, true);
  document.addEventListener("contextmenu", (event) => { if (unfilledHold(event)) event.preventDefault(); });
  document.addEventListener("keydown", (event) => {
    if (event.key !== " " && event.key !== "Enter") return;
    const button = unfilledHold(event);
    if (!button) return;
    event.preventDefault();
    if (!event.repeat) showUnfilled(button, true);
  });
  document.addEventListener("keyup", (event) => {
    if (event.key !== " " && event.key !== "Enter") return;
    const button = unfilledHold(event);
    if (button) showUnfilled(button, false);
  });
  document.addEventListener("close", (event) => {
    const button = event.target.querySelector && event.target.querySelector('[data-unfilled-hold][aria-pressed="true"]');
    if (button) showUnfilled(button, false);
  }, true);
  // «Recuperar bordes»: «Seleccionar todas» leaves out the photos with versions (they would
  // be lost; docs/spec/rounded-corners.md, 5).
  document.addEventListener("change", (event) => {
    if (!event.target.matches || !event.target.matches("[data-corners-all]")) return;
    document.querySelectorAll('input[name="selected"][form="corners-selected"]').forEach((box) => {
      box.checked = event.target.checked && !box.hasAttribute("data-has-versions");
    });
  });
  // «Personas» «Por familia» (persons-by-kinship.md): each group folds and unfolds, and
  // stays so during the session; the server folds «5.º grado o más» by default.
  const KIN_GROUPS = "phototag:persons-groups";
  function kinState() {
    try { return JSON.parse(sessionStorage.getItem(KIN_GROUPS) || "{}"); } catch { return {}; }
  }
  function setKinGroup(button, open) {
    const list = document.getElementById(button.getAttribute("aria-controls"));
    button.setAttribute("aria-expanded", open ? "true" : "false");
    if (list) list.hidden = !open;
  }
  ready(() => {
    const state = kinState();
    document.querySelectorAll("[data-kin-group]").forEach((button) => {
      if (button.dataset.kinGroup in state) setKinGroup(button, state[button.dataset.kinGroup]);
    });
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest && event.target.closest("[data-kin-group]");
    if (button) {
      const open = button.getAttribute("aria-expanded") !== "true";
      setKinGroup(button, open);
      const state = kinState();
      state[button.dataset.kinGroup] = open;
      try { sessionStorage.setItem(KIN_GROUPS, JSON.stringify(state)); } catch { /* private mode */ }
      return;
    }
    if (event.target.closest && event.target.closest('[data-persons-view="family"]')) track("persons.family");
  });

  // «Le falta» in the gallery (what is left to catalogue): its use, desktop panel or phone sheet.
  document.addEventListener("change", (event) => {
    if (event.target.matches && event.target.matches('input[name="missing"]') && event.target.checked) track("gallery.missing");
  });
  document.addEventListener("click", (event) => {
    if (event.target.closest && event.target.closest("#sheet-missing a.option")) track("gallery.missing");
  });
  // ---- Desktop frame (docs/spec/desktop-layout.md, 1.2 and 1.3) ----------------------
  // The drawer folded into a rail and back (nav-drawer-collapse.md): both classes on the
  // body, the choice in a cookie (per device) the server reads to paint it right at once.
  // Widths depending on the layout (the gallery's rows, the map) follow the resize event.
  function toggleNav() {
    const body = document.body;
    const collapsed = !body.classList.contains("nav-collapsed");
    body.classList.add("nav-animate");
    body.classList.toggle("nav-compact", collapsed);
    body.classList.toggle("nav-collapsed", collapsed);
    const secure = window.location.protocol === "https:" ? "; Secure" : "";
    document.cookie = collapsed
      ? `nav_collapsed=1; path=/; max-age=31536000; SameSite=Lax${secure}`
      : `nav_collapsed=; path=/; max-age=0; SameSite=Lax${secure}`;
    document.querySelectorAll("[data-nav-toggle]").forEach((button) => {
      const label = collapsed ? button.dataset.expandLabel : button.dataset.collapseLabel;
      button.setAttribute("aria-expanded", collapsed ? "false" : "true");
      button.setAttribute("aria-label", label);
      button.title = label;
    });
    window.dispatchEvent(new Event("resize"));
    // Once more when the width has finished moving.
    window.setTimeout(() => window.dispatchEvent(new Event("resize")), 220);
    if (collapsed) track("nav.collapse");
    else track("nav.expand");
  }
  document.addEventListener("click", (event) => {
    if (event.target.closest && event.target.closest("[data-nav-toggle]")) toggleNav();
  });
  // Ctrl B / ⌘B does the same where the toggle is shown, unless typing.
  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.key.toLowerCase() !== "b") return;
    const toggle = document.querySelector("[data-nav-toggle]");
    if (!toggle || toggle.offsetParent === null) return;
    if (event.target.closest && event.target.closest("input, textarea, select, [contenteditable='true']")) return;
    event.preventDefault();
    toggleNav();
  });

  // Global search: a combobox over the HTMX results; arrows move, Enter opens, Escape closes.
  const searchInput = document.getElementById("global-search");
  const searchBox = document.getElementById("global-search-results");
  function searchHits() { return searchBox ? Array.from(searchBox.querySelectorAll('[role="option"]')) : []; }
  function searchShow(show) {
    if (!searchInput || !searchBox) return;
    const visible = show && searchBox.children.length > 0 && searchInput.value.trim().length >= 2;
    searchBox.hidden = !visible;
    searchInput.setAttribute("aria-expanded", visible ? "true" : "false");
    if (!visible) searchInput.removeAttribute("aria-activedescendant");
  }
  function searchSelect(index) {
    const hits = searchHits();
    hits.forEach((hit, i) => hit.setAttribute("aria-selected", i === index ? "true" : "false"));
    const hit = hits[index];
    if (hit) {
      searchInput.setAttribute("aria-activedescendant", hit.id);
      hit.scrollIntoView({ block: "nearest" });
    } else searchInput.removeAttribute("aria-activedescendant");
  }
  if (searchInput && searchBox) {
    if (/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)) {
      const kbd = document.querySelector("[data-search-kbd]");
      if (kbd) kbd.textContent = "⌘K";
    }
    document.body.addEventListener("htmx:afterSwap", (event) => {
      if (event.target === searchBox) { searchShow(document.activeElement === searchInput); searchSelect(-1); }
    });
    searchInput.addEventListener("input", () => { if (searchInput.value.trim().length < 2) searchShow(false); });
    searchInput.addEventListener("focus", () => searchShow(true));
    searchInput.addEventListener("keydown", (event) => {
      const hits = searchHits();
      const current = hits.findIndex((hit) => hit.getAttribute("aria-selected") === "true");
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (!hits.length) return;
        event.preventDefault();
        searchShow(true);
        const step = event.key === "ArrowDown" ? 1 : -1;
        searchSelect(current < 0 ? (step > 0 ? 0 : hits.length - 1) : (current + step + hits.length) % hits.length);
      } else if (event.key === "Enter") {
        const hit = hits[current] || (searchBox.hidden ? null : hits[0]);
        if (hit) { event.preventDefault(); track("search.pick"); window.location.href = hit.href; }
      } else if (event.key === "Escape") {
        if (!searchBox.hidden) { event.preventDefault(); searchShow(false); } else searchInput.blur();
      }
    });
    searchBox.addEventListener("click", (event) => { if (event.target.closest('[role="option"]')) track("search.pick"); });
    searchBox.addEventListener("mousedown", (event) => event.preventDefault()); // keep the focus in the field
    document.addEventListener("click", (event) => {
      if (!event.target.closest(".top-search")) searchShow(false);
    });
    // Ctrl K / ⌘K focuses the search, unless typing somewhere else.
    document.addEventListener("keydown", (event) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== "k") return;
      if (searchInput.offsetParent === null) return; // not on desktop
      const typing = event.target.closest && event.target.closest("input, textarea, select, [contenteditable='true']");
      if (typing && typing !== searchInput) return;
      event.preventDefault();
      searchInput.focus();
      searchInput.select();
    });
  }

  // Side panels (sheet-side): focus goes back to what opened them; Escape also closes
  // the ones opened with show() (not modal), which the browser does not close itself.
  let sheetOpener = null;
  document.addEventListener("click", (event) => {
    const control = event.target.closest && event.target.closest("button, a, summary, [tabindex]");
    if (control && !control.closest("dialog")) sheetOpener = control;
  }, true);
  document.addEventListener("close", (event) => {
    const dialog = event.target;
    if (!dialog.matches || !dialog.matches(".sheet-side")) return;
    const focus = document.activeElement;
    if (sheetOpener && sheetOpener.isConnected && (!focus || focus === document.body || dialog.contains(focus))) {
      sheetOpener.focus({ preventScroll: true });
    }
  }, true);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    const open = Array.from(document.querySelectorAll("dialog.sheet-side[open]")).filter((d) => !d.matches(":modal"));
    if (open.length) open[open.length - 1].close();
  });
  // Sections folded on phones and open on wider screens (e.g. «Requiere atención» in
  // Administration): <details data-open-from="600">.
  ready(() => {
    document.querySelectorAll("details[data-open-from]").forEach((details) => {
      if (window.matchMedia(`(min-width: ${details.dataset.openFrom}px)`).matches) details.open = true;
    });
  });
  // ---- Gallery on desktop (docs/spec/desktop-layout.md, 2.1) ---------------------------
  // Filters apply at once: the panel's form is sent on every change (boosted by HTMX).
  // A block with every option ticked is the same as none (gallery-filters-desktop-redesign.md,
  // 2): they are all unticked and a note says so for 4 s once the panel is back.
  const FILTER_CLEARED = "phototag:gallery-filter-cleared";
  const FILTER_FOLDS = "phototag:gallery-filters-open";
  let lastFilterToggle = null;
  document.addEventListener("change", (event) => {
    const form = event.target.closest && event.target.closest("form[data-autosubmit]");
    if (!form || !event.target.name) return; // the search boxes only filter their lists
    const row = event.target.closest("[data-exhaustive]");
    const boxes = row ? [...row.querySelectorAll("input[type=checkbox]")] : [];
    if (boxes.length > 1 && boxes.every((box) => box.checked)) {
      boxes.forEach((box) => { box.checked = false; });
      try { sessionStorage.setItem(FILTER_CLEARED, event.target.name); } catch (error) { /* private mode */ }
    }
    if (event.target.type === "checkbox") lastFilterToggle = { name: event.target.name, value: event.target.value };
    // Empty choices («Todos») stay out of the address.
    const empty = [...form.querySelectorAll("select")].filter((select) => !select.value);
    empty.forEach((select) => { select.disabled = true; });
    form.requestSubmit();
    setTimeout(() => empty.forEach((select) => { select.disabled = false; }), 0);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !event.target.closest || !event.target.closest("form[data-autosubmit]")) return;
    if (event.target.matches("input[type=checkbox]")) { event.preventDefault(); event.target.click(); }
    // Enter in a search box picks its first match (people, places), never sends the form.
    else if (event.target.matches("input[type=search]")) event.preventDefault();
  });
  function initFilterPanel() {
    const panel = document.querySelector(".gallery-filters");
    if (!panel) return;
    let cleared = null;
    try { cleared = sessionStorage.getItem(FILTER_CLEARED); sessionStorage.removeItem(FILTER_CLEARED); } catch (error) { /* private mode */ }
    const input = cleared && panel.querySelector(`[data-exhaustive] input[name="${CSS.escape(cleared)}"]`);
    const row = input && input.closest("[data-exhaustive]");
    const note = row && row.parentElement.querySelector("[data-exhaustive-note]");
    if (note) {
      note.textContent = row.dataset.note;
      setTimeout(() => { note.textContent = ""; }, 4000);
    }
    let open = {};
    try { open = JSON.parse(sessionStorage.getItem(FILTER_FOLDS) || "{}"); } catch (error) { open = {}; }
    panel.querySelectorAll("details[data-filter-fold]").forEach((details) => {
      // A block with a chosen value opens on its own; otherwise as it was left.
      if (!details.hasAttribute("data-has-chosen") && details.dataset.filterFold in open) details.open = !!open[details.dataset.filterFold];
    });
    if (lastFilterToggle) {
      const { name, value } = lastFilterToggle;
      lastFilterToggle = null;
      const again = panel.querySelector(`input[name="${CSS.escape(name)}"][value="${CSS.escape(value)}"]`);
      if (again) again.focus({ preventScroll: true });
    }
  }
  ready(initFilterPanel);
  // Only when the gallery itself comes back, not when a block of photos is loaded.
  document.body.addEventListener("htmx:afterSwap", (event) => {
    const target = event.detail && event.detail.target;
    if (target && (target.id === "gallery-body" || target === document.body)) initFilterPanel();
  });
  document.addEventListener("toggle", (event) => {
    if (!event.target.matches || !event.target.matches("details[data-filter-fold]")) return;
    let open = {};
    try { open = JSON.parse(sessionStorage.getItem(FILTER_FOLDS) || "{}"); } catch (error) { open = {}; }
    open[event.target.dataset.filterFold] = event.target.open;
    try { sessionStorage.setItem(FILTER_FOLDS, JSON.stringify(open)); } catch (error) { /* private mode */ }
  }, true);
  // ⓘ next to «Origen»: shows and hides what each origin means.
  document.addEventListener("click", (event) => {
    const button = event.target.closest && event.target.closest("[data-filter-info]");
    if (!button) return;
    const help = document.getElementById(button.getAttribute("aria-controls"));
    const expanded = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded", String(expanded));
    if (help) help.hidden = !expanded;
  });
  // «Ubicación»: the 3 places with most photos, or up to 6 that match what is typed.
  const PLACES_TOP = 3;
  const PLACES_FOUND = 6;
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-place-search]")) return;
    const list = document.getElementById(event.target.getAttribute("aria-controls"));
    const hint = event.target.parentElement.querySelector("[data-place-hint]");
    if (!list) return;
    const query = event.target.value.trim();
    let found = 0;
    list.querySelectorAll("li").forEach((item) => {
      const match = query ? looseMatch(query, item.dataset.optionLabel || "") : item.hasAttribute("data-top");
      item.hidden = !match || found >= (query ? PLACES_FOUND : PLACES_TOP);
      if (match) found += 1;
    });
    if (!hint) return;
    if (!query) hint.textContent = hint.dataset.empty;
    else if (!found) hint.textContent = hint.dataset.none.replace("%s", query);
    else hint.textContent = found === 1 ? hint.dataset.one : hint.dataset.many.replace("%s", found.toLocaleString(document.documentElement.lang || undefined));
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !event.target.matches || !event.target.matches("[data-place-search]")) return;
    const list = document.getElementById(event.target.getAttribute("aria-controls"));
    const first = list && list.querySelector("li:not([hidden]) a");
    if (first) { event.preventDefault(); first.click(); }
  });
  // «Añadir persona»: the matching people (up to 8) as links that add them to the filter.
  const PEOPLE_SHOWN = 8;
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-filter-people]")) return;
    const list = document.getElementById(event.target.getAttribute("aria-controls"));
    if (!list) return;
    const query = event.target.value.trim();
    let shown = 0;
    list.querySelectorAll("li").forEach((item) => {
      const match = query.length > 0 && shown < PEOPLE_SHOWN && looseMatch(query, item.dataset.optionLabel || "");
      item.hidden = !match;
      if (match) shown += 1;
    });
    list.hidden = shown === 0;
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !event.target.matches || !event.target.matches("[data-filter-people]")) return;
    const list = document.getElementById(event.target.getAttribute("aria-controls"));
    const first = list && list.querySelector("li:not([hidden]) a");
    if (first) { event.preventDefault(); first.click(); }
  });
  // Thumbnail size: 5 steps of row height, saved like the pinch zoom.
  const ROW_STEPS = [120, 150, 180, 210, 240];
  function initRowSize() {
    document.querySelectorAll("[data-row-size]").forEach((input) => {
      const current = currentRowHeight();
      let best = 0;
      ROW_STEPS.forEach((height, i) => { if (Math.abs(height - current) < Math.abs(ROW_STEPS[best] - current)) best = i; });
      input.value = String(best);
    });
  }
  ready(initRowSize);
  document.body.addEventListener("htmx:afterSwap", initRowSize);
  document.addEventListener("input", (event) => {
    if (!event.target.matches || !event.target.matches("[data-row-size]")) return;
    setRowHeight(ROW_STEPS[Number(event.target.value)] || 180);
  });
  // ---- Photo on desktop: the panel in tabs (docs/spec/desktop-layout.md, 2.2) ----------
  // The panels are all in the HTML; CSS shows only the active group from 1200 px. The tab is
  // remembered for the browser session, so the next photo opens on the same one.
  const PHOTO_TAB_KEY = "phototag:photo-tab";
  function photoTab(panels, name, focus) {
    const buttons = [...panels.querySelectorAll("[data-photo-tab-button]")];
    if (!buttons.some((b) => b.dataset.photoTabButton === name)) name = "info";
    panels.dataset.tab = name;
    buttons.forEach((button) => {
      const on = button.dataset.photoTabButton === name;
      button.setAttribute("aria-selected", on ? "true" : "false");
      button.tabIndex = on ? 0 : -1;
      if (on && focus) button.focus();
    });
    panels.querySelectorAll("[data-photo-tab]").forEach((tab) => tab.classList.toggle("active", tab.dataset.photoTab === name));
  }
  function initPhotoTabs() {
    document.querySelectorAll(".photo-panels").forEach((panels) => {
      if (!panels.querySelector("[data-photo-tabs]")) return;
      let saved = "info";
      try { saved = sessionStorage.getItem(PHOTO_TAB_KEY) || "info"; } catch (error) { /* private mode */ }
      // A restored or colour version shows only «Versiones»; its other tabs open the original.
      photoTab(panels, panels.dataset.photoTabOnly || saved, false);
    });
  }
  // A link to a panel inside a tab (#questions-panel from «Preguntar sobre esta cara») opens
  // that tab, remembered so later swaps (asking, with HTMX) stay on it: on load, and on a
  // click when the link only changes the hash (the browser does not reload then).
  function linkedPanel(hash) {
    try {
      const target = hash && document.querySelector(`.photo-panels ${hash}`);
      return target && target.closest("[data-photo-tab]") ? target : null;
    } catch (error) { return null; /* not a selector */ }
  }
  function showLinkedPanel(hash) {
    const linked = linkedPanel(hash);
    if (!linked) return;
    try { sessionStorage.setItem(PHOTO_TAB_KEY, linked.closest("[data-photo-tab]").dataset.photoTab); } catch (error) { /* private mode */ }
    initPhotoTabs();
    if (linked.tagName === "DETAILS") linked.open = true;
    linked.scrollIntoView({ block: "start" });
  }
  ready(() => {
    if (!linkedPanel(window.location.hash)) return initPhotoTabs();
    showLinkedPanel(window.location.hash);
  });
  document.addEventListener("click", (event) => {
    const link = event.target.closest && event.target.closest("a[href*='#']");
    if (!link) return;
    const url = new URL(link.href, window.location.href);
    const here = window.location;
    if (url.origin + url.pathname + url.search !== here.origin + here.pathname + here.search) return;
    showLinkedPanel(url.hash);
  });
  // After the settle, not the swap: HTMX gives the new elements with an id the classes of the
  // new HTML once settled, which would take «active» away from every tab panel and leave the
  // side empty (after proposing a person, voting…).
  document.body.addEventListener("htmx:afterSettle", initPhotoTabs);
  document.addEventListener("click", (event) => {
    const button = event.target.closest && event.target.closest("[data-photo-tab-button]");
    if (!button) return;
    const name = button.dataset.photoTabButton;
    try { sessionStorage.setItem(PHOTO_TAB_KEY, name); } catch (error) { /* private mode */ }
    if (button.tagName === "A") return; // a version's tab: the original opens on that tab
    photoTab(button.closest(".photo-panels"), name, false);
  });
  document.addEventListener("keydown", (event) => {
    const button = event.target.closest && event.target.closest("[data-photo-tab-button]");
    if (!button || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
    event.preventDefault();
    const buttons = [...button.parentElement.querySelectorAll("[data-photo-tab-button]")];
    const next = buttons[(buttons.indexOf(button) + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length];
    try { sessionStorage.setItem(PHOTO_TAB_KEY, next.dataset.photoTabButton); } catch (error) { /* private mode */ }
    photoTab(button.closest(".photo-panels"), next.dataset.photoTabButton, true);
  });
  // ---- A crop or rotation being applied (fix-crop-wait-and-return.md) ----
  // The page polls only the status; when the work is done, the workspace is reloaded once,
  // in the same mode, filters and version (the poller's data-photo-work), with the new image.
  document.body.addEventListener("photo-work-done", (event) => {
    const poller = event.target && event.target.closest && event.target.closest("[data-photo-work]");
    if (!poller || !window.htmx || !document.getElementById("photo-workspace")) return;
    const url = poller.dataset.photoWork;
    poller.remove(); // only once, even if another answer is on its way
    window.htmx.ajax("GET", url, { target: "#photo-workspace", swap: "outerHTML" });
  });
  // An action refused because the photo is busy (409) brings the workspace with the
  // message: show it, as any other answer.
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.xhr && event.detail.xhr.status === 409 && event.detail.serverResponse) {
      event.detail.shouldSwap = true;
      event.detail.isError = false;
    }
  });

  // ---- Person page: its sections in tabs (person-page-redesign.md, 3) ----------------
  // Every section is in the HTML; CSS shows only the active tab's. It opens on «Fotos», and
  // the tab is remembered per person in sessionStorage, so a form that reloads the page
  // stays on it. A tab that is not there (any more, «Apodos», or «Familia» on desktop, where
  // it is hidden) falls back to «Fotos».
  const PERSON_TAB_KEY = "phototag:person-tab:";
  function personTab(body, name, focus) {
    const buttons = [...body.querySelectorAll("[data-person-tab-button]")];
    if (!buttons.some((b) => b.dataset.personTabButton === name && b.getClientRects().length)) name = "photos";
    body.dataset.tab = name;
    try { sessionStorage.setItem(PERSON_TAB_KEY + location.pathname, name); } catch (error) { /* private mode */ }
    buttons.forEach((button) => {
      const on = button.dataset.personTabButton === name;
      button.setAttribute("aria-selected", on ? "true" : "false");
      button.tabIndex = on ? 0 : -1;
      if (on && focus) button.focus();
    });
    body.querySelectorAll(":scope > [data-person-tab]").forEach((part) => part.classList.toggle("active", part.dataset.personTab === name));
  }
  function savedPersonTab() {
    try { return sessionStorage.getItem(PERSON_TAB_KEY + location.pathname) || "photos"; } catch (error) { return "photos"; }
  }
  function initPersonTabs() {
    // Applied again after every swap: a section replaced by HTMX arrives without «active».
    document.querySelectorAll("[data-person-tabs]").forEach((body) => personTab(body, body.dataset.tab || savedPersonTab(), false));
  }
  ready(initPersonTabs);
  document.body.addEventListener("htmx:afterSettle", initPersonTabs);
  // Crossing 1200 px hides or shows «Familia»: on desktop its tab falls back to «Fotos».
  window.matchMedia("(min-width: 1200px)").addEventListener("change", initPersonTabs);
  document.addEventListener("click", (event) => {
    const button = event.target.closest && event.target.closest("[data-person-tab-button]");
    if (button) personTab(button.closest("[data-person-tabs]"), button.dataset.personTabButton, false);
  });
  document.addEventListener("keydown", (event) => {
    const button = event.target.closest && event.target.closest("[data-person-tab-button]");
    if (!button || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
    event.preventDefault();
    const buttons = [...button.parentElement.querySelectorAll("[data-person-tab-button]")];
    const next = buttons[(buttons.indexOf(button) + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length];
    personTab(button.closest("[data-person-tabs]"), next.dataset.personTabButton, true);
  });
  // ---- Quiz on desktop: keys 1–9 pick an option, Enter goes on (desktop-layout.md 4.1) ----
  // Read by the quiz container only (focused when the question appears), never in a field.
  const DESKTOP = window.matchMedia("(min-width: 1200px)");
  function quizKeys(event) {
    if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
    if (event.target.closest("input:not([type=checkbox]), select, textarea, [contenteditable]")) return;
    const card = event.currentTarget.querySelector("#quiz-card");
    if (!card || card.querySelector("dialog[open]")) return;
    if (/^[1-9]$/.test(event.key)) {
      const options = card.querySelectorAll("form .quiz-option");
      const option = options[Number(event.key) - 1];
      if (!option) return;
      event.preventDefault();
      option.click();  // a button answers; a checkbox label toggles it
    } else if (event.key === "Enter" && !event.target.closest("a, button, label")) {
      const next = card.querySelector(".quiz-next, [data-quiz-choose-submit]:not([disabled])");
      if (next) { event.preventDefault(); next.click(); }
    }
  }
  function initQuizKeys() {
    const box = document.querySelector("[data-quiz-keys]");
    if (!box) return;
    if (!box.dataset.keysReady) {
      box.dataset.keysReady = "1";
      box.addEventListener("keydown", quizKeys);
    }
    const active = document.activeElement;
    // Only when nothing has the focus (the swapped card dropped it): never steal it from a field.
    if (DESKTOP.matches && (!active || active === document.body)) box.focus({ preventScroll: true });
  }
  ready(initQuizKeys);
  document.body.addEventListener("htmx:afterSettle", initQuizKeys);
  // ---- Review queue on desktop: A accepts, → next scan, 1–9 pick a crop (desktop-layout.md 4.2) ----
  function reviewPick(scan, number) {
    const card = scan.querySelector(`[data-review-card="${number}"]`);
    if (!card) return;
    scan.querySelectorAll("[data-review-card].selected, [data-review-crop].selected").forEach((el) => el.classList.remove("selected"));
    card.classList.add("selected");
    const mark = scan.querySelector(`[data-review-crop="${number}"]`);
    if (mark) mark.classList.add("selected");
    card.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  function reviewKeys(event) {
    if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
    if (event.target.closest("input, select, textarea, [contenteditable]")) return;
    if (document.querySelector("dialog[open]")) return;
    const scan = event.currentTarget.querySelector(".review-scan.current");
    if (!scan) return;
    if (event.key === "a" || event.key === "A") {
      const accept = scan.querySelector("[data-review-accept]");
      if (accept) { event.preventDefault(); accept.requestSubmit(); }
    } else if (event.key === "ArrowRight") {
      const next = scan.querySelector("[data-review-next]");
      if (next) { event.preventDefault(); next.click(); }
    } else if (/^[1-9]$/.test(event.key)) {
      event.preventDefault();
      reviewPick(scan, event.key);
    }
  }
  function initReviewKeys() {
    const box = document.querySelector("[data-review-keys]");
    if (!box || box.dataset.keysReady) return;
    box.dataset.keysReady = "1";
    box.addEventListener("keydown", reviewKeys);
    box.addEventListener("click", (event) => {
      const mark = event.target.closest("[data-review-crop]");
      if (!mark) return;
      event.preventDefault();
      reviewPick(mark.closest(".review-scan"), mark.dataset.reviewCrop);
    });
    const active = document.activeElement;
    if (DESKTOP.matches && (!active || active === document.body)) box.focus({ preventScroll: true });
  }
  ready(initReviewKeys);
  document.body.addEventListener("htmx:afterSettle", initReviewKeys);

  // «Puede que también sean de este evento» (event-matching.md, 3.2): «Añadir N al
  // evento» counts the ticked photos; both buttons wait for one.
  document.addEventListener("change", (event) => {
    const form = event.target.closest("[data-event-candidates]");
    if (!form) return;
    const count = form.querySelectorAll('input[name="photo"]:checked').length;
    const add = form.querySelector("[data-event-candidates-add]");
    add.textContent = count ? form.dataset.labelMany.replace("%s", count) : form.dataset.labelNone;
    add.disabled = !count;
    form.querySelector("[data-event-candidates-skip]").disabled = !count;
  });
})();
