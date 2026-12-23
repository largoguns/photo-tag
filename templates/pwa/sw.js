/* PhotoTag service worker. Served from /sw.js so it controls the whole site.
 *
 * Privacy rule: public static files and the offline page are cached; pages and HTMX
 * fragments always go to the network. Images with a version in their URL (?v=) never
 * change, so they are kept while there is a session, in the browser's HTTP cache and in
 * the IMAGE_CACHE below; signing out empties both (Clear-Site-Data and the
 * "clear-images" message), so nothing private stays on the device. The visits prepared
 * for the phone are kept too, to work without connection, until they are uploaded or the
 * session ends.
 */
const CACHE = "phototag-{{ cache_version }}";
const OFFLINE_URL = "{{ offline_url }}";
const SHELL = [
  OFFLINE_URL,
{% for url in shell_urls %}  "{{ url|escapejs }}",
{% endfor %}];
const STATIC_PREFIX = "{{ static_prefix|escapejs }}";
const IMAGE_CACHE = "phototag-images";
const IMAGE_CACHE_ENTRIES = {{ image_cache_entries }};
// A visit prepared for the phone (docs/spec/visits.md, 3): its page, images, CSS and JS, in
// a cache of its own that visit.js deletes once the recording is uploaded.
const VISIT_CACHE = /^visit-\d+$/;
const VISIT_PAGE = new RegExp("{{ visit_pattern|escapejs }}");
const VISIT_TIMEOUT = 4000;
const IMAGE_PATHS = [
{% for pattern in image_patterns %}  new RegExp("{{ pattern|escapejs }}"),
{% endfor %}];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys
        .filter((key) => key !== CACHE && key !== IMAGE_CACHE && !VISIT_CACHE.test(key))
        .map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith(STATIC_PREFIX)) {
    // Hashed names (production, e.g. app.3f2a9c1b7d4e.css) never change: cache first.
    // Unhashed names (development) may change under the same URL: network first.
    const hashed = /\.[0-9a-f]{12}\.[a-z0-9]+$/i.test(url.pathname);
    const store = (response) => {
      if (response.ok) {
        const copy = response.clone();
        caches.open(CACHE).then((cache) => cache.put(request, copy));
      }
      return response;
    };
    event.respondWith(
      hashed
        ? caches.match(request).then((cached) => cached || fetch(request).then(store))
        : fetch(request).then(store).catch(() => caches.match(request))
    );
    return;
  }

  // Versioned images: cache first. Unversioned ones are left to the browser.
  if (url.searchParams.has("v") && IMAGE_PATHS.some((path) => path.test(url.pathname))) {
    event.respondWith(cachedImage(request));
    return;
  }

  // The page of a visit works without connection, or with a bad one, once it is kept.
  if (request.mode === "navigate" && VISIT_PAGE.test(url.pathname)) {
    event.respondWith(visitPage(request));
    return;
  }

  // Page navigations: always the network; the offline page only when it fails.
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match(OFFLINE_URL)));
  }
  // Anything else (HTMX fragments, unversioned images…) is left to the browser.
});

async function cachedImage(request) {
  const cache = await caches.open(IMAGE_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const kept = await caches.match(request, { ignoreVary: true }); // of a visit
  if (kept) return kept;
  const response = await fetch(request);
  // Only complete images (not 206 ranges) that the server marked as immutable.
  if (response.status === 200 && (response.headers.get("Cache-Control") || "").includes("immutable")) {
    await cache.put(request, response.clone());
    trimImages(cache);
  }
  return response;
}

async function trimImages(cache) {
  const keys = await cache.keys();  // in insertion order: the oldest first
  const extra = keys.length - IMAGE_CACHE_ENTRIES;
  for (let index = 0; index < extra; index += 1) await cache.delete(keys[index]);
}

async function visitPage(request) {
  const url = new URL(request.url);
  const kept = await caches.match(url.origin + url.pathname, { ignoreVary: true });
  const network = fetch(request);
  if (!kept) return network.catch(() => caches.match(OFFLINE_URL));
  network.catch(() => {});
  const late = new Promise((resolve) => { setTimeout(() => resolve(kept), VISIT_TIMEOUT); });
  return Promise.race([network.catch(() => kept), late]);
}

// Downloads what a visit needs, telling the page how it goes. What is already kept is
// asked again only if its URL has no version (the page itself).
async function keepVisit(name, urls, port) {
  if (!VISIT_CACHE.test(name)) return;
  const cache = await caches.open(name);
  let done = 0;
  let failed = 0;
  const queue = [...urls];
  const work = async () => {
    for (let url = queue.shift(); url; url = queue.shift()) {
      try {
        const page = VISIT_PAGE.test(new URL(url).pathname);
        if (new URL(url).origin === self.location.origin && (page || !(await cache.match(url, { ignoreVary: true })))) {
          const response = await fetch(url, { credentials: "same-origin" });
          if (!response.ok || response.redirected) throw new Error("not available");
          await cache.put(url, response);
        }
      } catch (error) {
        if (!(await cache.match(url, { ignoreVary: true }))) failed += 1;
      }
      done += 1;
      port.postMessage({ done, total: urls.length });
    }
  };
  await Promise.all([work(), work(), work()]);
  port.postMessage({ finished: true, failed });
}

// Signing out (app.js): forget every image kept while there was a session.
self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "clear-images") {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys
      .filter((key) => key === IMAGE_CACHE || VISIT_CACHE.test(key))
      .map((key) => caches.delete(key)))));
  } else if (event.data && event.data.type === "visit-cache" && event.ports[0]) {
    event.waitUntil(keepVisit(event.data.name, event.data.urls, event.ports[0]));
  }
});

// --- Push notifications ----------------------------------------------------
// Payload (docs/spec/rich-notifications.md): {kind, title, body, url, tag, image?,
// actions?: [{action, title, url}]}. `kind` picks the icon, badge, vibration and whether
// it sounds again; unknown kinds (an older payload) get the app's icon. Names only where
// the spec allows them (birthdays, who told a story).
const KINDS = {{ notification_kinds|safe }};
// The scan screen already shows the result: skip the scan notification while it is on view.
async function scanScreenVisible() {
  const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  return windows.some((client) => client.visibilityState === "visible"
    && new URL(client.url).pathname.startsWith("/admin/scan/"));
}

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (error) {
    data = { body: event.data ? event.data.text() : "" };
  }
  event.waitUntil((async () => {
    if (data.tag === "phototag-scan" && await scanScreenVisible()) return;
    const kind = KINDS[data.kind] || {};
    const actions = (data.actions || []).slice(0, 2);
    const options = {
      body: data.body || "",
      icon: kind.icon || "{{ icon_url|escapejs }}",
      badge: kind.badge || "{{ badge_url|escapejs }}",
      tag: data.tag || "phototag",
      renotify: data.kind ? Boolean(kind.renotify) : true,
      actions: actions.map(({ action, title }) => ({ action, title })),
      data: {
        url: data.url || "/",
        actions: Object.fromEntries(actions.map(({ action, url }) => [action, url])),
      },
    };
    if (data.image) options.image = data.image;
    if (kind.vibrate && kind.vibrate.length) options.vibrate = kind.vibrate;
    await self.registration.showNotification(data.title || "PhotoTag", options);
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  // A button opens its own page; the notification itself, the main one.
  const data = event.notification.data || {};
  const chosen = event.action && data.actions ? data.actions[event.action] : null;
  const target = new URL(chosen || data.url || "/", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      const open = windows.find((client) => client.url.startsWith(self.location.origin));
      if (open) return open.navigate(target).then((client) => (client || open).focus());
      return self.clients.openWindow(target);
    })
  );
});
