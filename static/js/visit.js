/* A visit on the phone (docs/spec/visits.md, 3-5): what has to be ready before leaving, the
 * photos with the recording, and the upload at home.
 *
 * Everything said goes to IndexedDB every ten seconds, with the photo on screen and the
 * marks: closing the app, a call or an empty battery lose at most the last seconds. Nothing
 * is deleted from the phone until the server says it has it all.
 */
(function () {
  "use strict";

  // After the upload the page is another one (visits/_leftover.html): it only looks at
  // whether something stayed on this phone.
  const leftover = document.querySelector("[data-visit-leftover]");
  const root = document.querySelector("[data-visit]") || leftover;
  if (!root) return;
  const data = leftover ? { id: leftover.dataset.visitLeftover, urls: { state: leftover.dataset.state } }
    : JSON.parse(document.getElementById("visit-data").textContent);
  const texts = data.texts;
  const find = (name) => root.querySelector(`[data-visit-${name}]`);
  const say = (text, values) => Object.entries(values || {})
    .reduce((result, [key, value]) => result.replace(`%(${key})s`, value), text);
  const track = (event) => { if (window.PhotoTag && window.PhotoTag.track) window.PhotoTag.track(event); };
  const clock = (seconds) => {
    const total = Math.max(0, Math.floor(seconds));
    const pad = (value) => String(value).padStart(2, "0");
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total / 60) % 60;
    return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
  };
  const wait = (ms) => new Promise((done) => { window.setTimeout(done, ms); });

  const TIMESLICE = 10000;
  const CACHE = `visit-${data.id}`;
  const DATABASE = `visit-${data.id}-audio`;

  // --- What the phone keeps ---------------------------------------------------------

  let database = null;
  function openDatabase() {
    if (!database) {
      database = new Promise((resolve, reject) => {
        const request = indexedDB.open(DATABASE, 1);
        request.onupgradeneeded = () => {
          request.result.createObjectStore("chunks", { keyPath: "index" });
          request.result.createObjectStore("state");
        };
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
    }
    return database;
  }

  async function store(name, mode, action) {
    const db = await openDatabase();
    return new Promise((resolve, reject) => {
      const transaction = db.transaction(name, mode);
      const request = action(transaction.objectStore(name));
      transaction.oncomplete = () => resolve(request ? request.result : undefined);
      transaction.onerror = () => reject(transaction.error);
      transaction.onabort = () => reject(transaction.error);
    });
  }

  const loadState = () => store("state", "readonly", (items) => items.get("visit"));
  const chunkKeys = () => store("chunks", "readonly", (items) => items.getAllKeys());
  const loadChunk = (index) => store("chunks", "readonly", (items) => items.get(index));

  // One write after another: a state never overtakes the piece it talks about.
  let writing = Promise.resolve();
  function write(action) {
    writing = writing.then(action).catch(storageFailed);
    return writing;
  }
  function saveState() {
    const copy = JSON.parse(JSON.stringify(state));
    return write(() => store("state", "readwrite", (items) => items.put(copy, "visit")));
  }
  function storageFailed() {
    if (!root.classList.contains("recording")) return;
    banner(texts.storage, true);
  }

  async function forget() {
    const db = await openDatabase();
    db.close();
    database = null;
    await new Promise((done) => {
      const request = indexedDB.deleteDatabase(DATABASE);
      request.onsuccess = request.onerror = request.onblocked = () => done();
    });
    if (window.caches) await caches.delete(CACHE);
  }

  // The server does not want it: at least the audio is not lost.
  async function saveAudio() {
    const chunks = await store("chunks", "readonly", (items) => items.getAll());
    const takes = new Map();
    chunks.forEach((chunk) => takes.set(chunk.take, [...(takes.get(chunk.take) || []), chunk]));
    takes.forEach((parts, take) => {
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob(parts.map((part) => part.bytes), { type: parts[0].type }));
      link.download = `visita-${data.id}-${take + 1}.${parts[0].type.split("/")[1]}`;
      link.click();
    });
  }

  if (find("save")) find("save").addEventListener("click", saveAudio);
  if (find("discard")) {
    find("discard").addEventListener("click", async () => {
      if (!window.confirm(find("discard").dataset.question)) return;
      await forget();
      window.location.reload();
    });
  }

  if (leftover) {
    (async () => {
      const kept = await loadState();
      if (!kept) { await forget(); return; }
      const response = await fetch(data.urls.state, { cache: "no-store", credentials: "same-origin" });
      if (!response.ok || response.redirected) return;
      // The confirmation got lost on the way: it is all there.
      if ((await response.json()).session === kept.session) await forget();
      else if (kept.chunks) leftover.hidden = false;
    })().catch(() => {});
    return;
  }

  // session: this recording. takes: stretches without interruption. segments: which photo
  // was on screen. Times are seconds of what was recorded, not of the clock on the wall.
  let state = null;
  const newState = () => ({
    session: window.crypto && crypto.randomUUID ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`,
    started_at: new Date().toISOString(),
    ended_at: null,
    ended: false,
    elapsed: 0,
    chunks: 0,
    takes: [],
    segments: [],
    open: null,
    marks: [],
    versions: {},
    photo: 0,
  });

  // --- Before leaving ---------------------------------------------------------------

  function check(name, status, text) {
    const row = root.querySelector(`[data-visit-check="${name}"]`);
    row.dataset.state = status;
    if (text) row.querySelector("span").textContent = text;
  }

  function resources() {
    const urls = new Set([data.urls.page]);
    document.querySelectorAll('link[rel="stylesheet"], link[rel="icon"]').forEach((el) => urls.add(el.href));
    document.querySelectorAll("script[src]").forEach((el) => urls.add(el.src));
    document.querySelectorAll("svg use").forEach((el) => urls.add((el.getAttribute("href") || "").split("#")[0]));
    data.photos.forEach((photo) => {
      photo.versions.forEach((version) => urls.add(version.src));
      urls.add(photo.thumb);
      photo.faces.forEach((face) => urls.add(face.src));
    });
    urls.delete("");
    return [...new Set([...urls].map((url) => new URL(url, window.location.href).href))];
  }

  // The service worker downloads the visit and says how it goes (sw.js, «visit-cache»).
  async function download() {
    if (!("serviceWorker" in navigator) || !window.isSecureContext) {
      check("photos", "bad", texts.photosFailed);
      check("offline", "bad", texts.offlineFailed);
      return;
    }
    // Just updated: the one that knows about visits takes over in a moment.
    navigator.serviceWorker.addEventListener("controllerchange", download, { once: true });
    const registration = await navigator.serviceWorker.ready;
    const urls = resources();
    const channel = new MessageChannel();
    channel.port1.onmessage = ({ data: news }) => {
      if (news.finished) {
        const all = news.failed === 0;
        check("photos", all ? "ok" : "bad", all ? texts.photosReady : texts.photosFailed);
        check("offline", all ? "ok" : "bad", all ? texts.offlineReady : texts.offlineFailed);
      } else {
        check("photos", "busy", say(texts.photosDoing, { done: news.done, total: news.total }));
      }
    };
    registration.active.postMessage({ type: "visit-cache", name: CACHE, urls }, [channel.port2]);
    if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
  }

  const canRecord = () => Boolean(window.MediaRecorder && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  const microphone = () => navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, autoGainControl: true } });

  async function testMicrophone() {
    const button = find("mic");
    if (!canRecord()) {
      button.hidden = true;
      check("mic", "bad", texts.micMissing);
      return false;
    }
    try {
      (await microphone()).getTracks().forEach((item) => item.stop());
    } catch (error) {
      check("mic", "bad", texts.micDenied);
      return false;
    }
    button.hidden = true;
    check("mic", "ok", texts.micReady);
    return true;
  }

  async function microphoneAtStart() {
    let permission = "prompt";
    try {
      permission = (await navigator.permissions.query({ name: "microphone" })).state;
    } catch (error) { /* not every browser says it: it is asked with the button */ }
    if (permission !== "prompt" || !canRecord()) await testMicrophone();
    else check("mic", "busy", texts.micAsk);
  }

  // --- Recording --------------------------------------------------------------------

  const MIMES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
  let recorder = null;
  let stream = null;
  let running = 0; // performance.now() when the current take started, 0 when stopped
  let base = 0; // seconds of the takes already finished
  let paused = false;
  let starting = false;
  let wakeLock = null;

  const elapsed = () => (running ? base + (performance.now() - running) / 1000 : base);

  async function keepAwake() {
    try {
      if (navigator.wakeLock && document.visibilityState === "visible") wakeLock = await navigator.wakeLock.request("screen");
    } catch (error) { wakeLock = null; }
  }

  async function startTake() {
    if (recorder || starting) return true;
    starting = true;
    try {
      stream = await microphone();
      const mimeType = MIMES.find((type) => MediaRecorder.isTypeSupported(type));
      recorder = new MediaRecorder(stream, { ...(mimeType ? { mimeType } : {}), audioBitsPerSecond: data.bitrate });
    } catch (error) {
      releaseMicrophone(stream);
      recorder = null;
      starting = false;
      return false;
    }
    const mine = recorder;
    const take = { index: state.takes.length, start: base, end: base };
    state.takes.push(take);
    mine.ondataavailable = ({ data: blob }) => {
      if (!blob.size) return;
      const index = state.chunks;
      state.chunks += 1;
      if (recorder === mine) state.elapsed = take.end = elapsed();
      const type = (blob.type || mine.mimeType || "audio/webm").split(";")[0];
      write(async () => {
        const bytes = await blob.arrayBuffer();
        await store("chunks", "readwrite", (items) => items.put({ index, take: take.index, type, bytes }));
      });
      saveState();
    };
    // A call or another app takes the microphone: the same as leaving the app.
    stream.getAudioTracks()[0].onended = () => { if (recorder === mine) interrupted(); };
    mine.onerror = () => { if (recorder === mine) interrupted(); };
    mine.start(TIMESLICE);
    running = performance.now();
    starting = false;
    root.classList.add("live");
    return true;
  }

  function releaseMicrophone(old) {
    if (old) old.getTracks().forEach((item) => { item.onended = null; item.stop(); });
  }

  // The last piece arrives before «stop»: nothing is lost by waiting for it.
  function stopTake() {
    root.classList.remove("live");
    if (!recorder) return Promise.resolve();
    const mine = recorder;
    const old = stream;
    recorder = null;
    base = elapsed();
    running = 0;
    state.elapsed = base;
    const take = state.takes[state.takes.length - 1];
    if (take) take.end = base;
    return new Promise((done) => {
      const finished = () => { releaseMicrophone(old); saveState().then(done); };
      if (mine.state === "inactive") finished();
      else { mine.onstop = finished; mine.stop(); }
    });
  }

  async function interrupted() {
    if (paused) return;
    await stopTake();
    gap = true;
    if (document.visibilityState === "visible") comeBack();
  }

  let gap = false;
  async function comeBack() {
    if (!gap || paused || !root.classList.contains("recording")) return;
    const ok = await startTake();
    if (ok) gap = false;
    banner(ok ? texts.stopped : texts.stoppedMic, !ok);
  }

  document.addEventListener("visibilitychange", async () => {
    if (!root.classList.contains("recording")) return;
    if (document.visibilityState === "hidden") {
      if (!recorder) return;
      gap = true;
      await stopTake();
    } else {
      keepAwake();
      comeBack();
    }
  });
  window.addEventListener("pagehide", () => { if (state && !state.ended) saveState(); });

  // --- The photo on screen ----------------------------------------------------------

  const stage = find("stage");
  const image = find("image");
  const view = { scale: 1, x: 0, y: 0, width: 0, height: 0, left: 0, top: 0 };
  const MAX_SCALE = 8;
  const FACE_SCALE = 3;
  const photo = () => data.photos[state.photo];

  function closeSegment() {
    const now = elapsed();
    if (state.open && now > state.open.start) state.segments.push({ ...state.open, end: now });
    state.open = null;
  }

  function openSegment() {
    state.open = { photo: photo().id, start: elapsed() };
  }

  function mark(face, version) {
    state.marks.push({ at: elapsed(), photo: photo().id, face: face ? face.id : null, version: version || null });
    saveState();
  }

  // Its versions (docs/spec/display.md): the best one first, then the last one shown.
  const pill = root.querySelector("[data-version-next]");
  const kindOf = (item) => state.versions[item.id] || item.kind;
  const sourceOf = (item) => (item.versions.find((version) => version.kind === kindOf(item)) || item.versions[0]).src;

  function paintPill() {
    window.PhotoTag.paintVersionPill(pill, kindOf(photo()), photo().versions.map((version) => version.kind));
  }

  // The next version, where the photo is: the zoom and the place do not move. What was on
  // screen when something was said is a mark.
  function nextVersion() {
    const current = photo();
    const kinds = current.versions.map((version) => version.kind);
    const kind = kinds[(kinds.indexOf(kindOf(current)) + 1) % kinds.length];
    state.versions[current.id] = kind;
    paintPill();
    mark(null, kind);
    track("photo.version");
    window.PhotoTag.fadeTo(image, sourceOf(current));
  }
  pill.addEventListener("click", nextVersion);

  function layout() {
    const box = stage.getBoundingClientRect();
    const fit = Math.min(box.width / photo().w, box.height / photo().h);
    view.width = photo().w * fit;
    view.height = photo().h * fit;
    view.left = (box.width - view.width) / 2;
    view.top = (box.height - view.height) / 2;
    Object.assign(image.style, {
      width: `${view.width}px`, height: `${view.height}px`, left: `${view.left}px`, top: `${view.top}px`,
    });
    place(false);
  }

  // Never beyond the photo: bigger than the screen it covers it, smaller it is centred.
  function bound(offset, size, margin, room) {
    const scaled = size * view.scale;
    if (scaled <= room) return (room - scaled) / 2 - margin;
    return Math.min(-margin, Math.max(room - scaled - margin, offset));
  }

  function place(smooth) {
    const box = stage.getBoundingClientRect();
    view.x = bound(view.x, view.width, view.left, box.width);
    view.y = bound(view.y, view.height, view.top, box.height);
    image.classList.toggle("smooth", Boolean(smooth));
    image.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
    root.classList.toggle("zoomed", view.scale > 1.01);
  }

  // Zoom keeping under the finger (stage coordinates) what was there.
  function zoomAt(scale, x, y, smooth) {
    const next = Math.min(MAX_SCALE, Math.max(1, scale));
    const inside = { x: (x - view.left - view.x) / view.scale, y: (y - view.top - view.y) / view.scale };
    view.scale = next;
    view.x = x - view.left - inside.x * next;
    view.y = y - view.top - inside.y * next;
    place(smooth);
  }

  function whole(smooth) {
    view.scale = 1;
    view.x = view.y = 0;
    place(smooth);
    selectFace(null);
  }

  function zoomToFace(face) {
    const box = stage.getBoundingClientRect();
    const width = face.w * view.width;
    const height = face.h * view.height;
    // As big as the whole face, hair and chin allow.
    view.scale = Math.max(1, Math.min(FACE_SCALE, box.width / (width * 1.5), box.height / (height * 1.5)));
    view.x = box.width / 2 - view.left - (face.x + face.w / 2) * view.width * view.scale;
    view.y = box.height / 2 - view.top - (face.y + face.h / 2) * view.height * view.scale;
    place(true);
    selectFace(face.id);
    mark(face);
    track("visit.face_zoom");
  }

  function selectFace(id) {
    find("faces").querySelectorAll("button").forEach((button) => {
      button.setAttribute("aria-pressed", String((button.dataset.face || "") === String(id || "")));
    });
  }

  function faceButton(src, label, className, action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.setAttribute("aria-label", label);
    const picture = document.createElement("img");
    picture.src = src;
    picture.alt = "";
    button.append(picture);
    button.addEventListener("click", action);
    return button;
  }

  function show(index) {
    state.photo = Math.max(0, Math.min(data.photos.length - 1, index));
    const current = photo();
    state.versions[current.id] = kindOf(current);
    image.versionToken = (image.versionToken || 0) + 1; // a version still loading is not for this photo
    image.src = sourceOf(current);
    paintPill();
    image.style.backgroundImage = `url("${current.thumb}")`;
    const strip = find("faces");
    strip.replaceChildren(faceButton(current.thumb, texts.whole, "visit-whole", () => whole(true)));
    current.faces.forEach((face) => {
      const label = face.name ? say(texts.zoomTo, { name: face.name }) : texts.zoomUnknown;
      const button = faceButton(face.src, label, face.name ? "known" : "unknown", () => zoomToFace(face));
      button.dataset.face = face.id;
      strip.append(button);
    });
    strip.scrollLeft = 0;
    find("counter").textContent = say(texts.counter, { number: state.photo + 1, total: data.photos.length });
    find("questions").replaceChildren(...current.questions.map((question) => {
      const item = document.createElement("li");
      item.textContent = question;
      return item;
    }));
    find("prev").disabled = state.photo === 0;
    find("next").disabled = state.photo === data.photos.length - 1;
    panel(false);
    layout();
    whole(false);
    [state.photo - 1, state.photo + 1].forEach((near) => {
      if (data.photos[near]) new Image().src = sourceOf(data.photos[near]);
    });
  }

  function go(step) {
    const next = state.photo + step;
    if (next < 0 || next >= data.photos.length) return;
    closeSegment();
    show(next);
    openSegment();
    saveState();
  }

  function panel(open) {
    find("panel").hidden = !open;
    find("hint").setAttribute("aria-expanded", String(open));
  }

  let toastTimer = 0;
  function toast(text) {
    const element = find("toast");
    element.textContent = text;
    element.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { element.hidden = true; }, 1400);
  }

  let bannerTimer = 0;
  function banner(text, stays) {
    const element = find("banner");
    element.textContent = text;
    element.hidden = false;
    window.clearTimeout(bannerTimer);
    if (!stays) bannerTimer = window.setTimeout(() => { element.hidden = true; }, 6000);
  }

  // --- Fingers ----------------------------------------------------------------------

  const LONG_PRESS = 600;
  const fingers = new Map();
  let gesture = null;
  let lastTap = null;
  let ignoreClick = false;

  const at = (event) => {
    const box = stage.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };
  const pinch = () => {
    const [one, two] = [...fingers.values()];
    return { distance: Math.hypot(one.x - two.x, one.y - two.y) || 1, x: (one.x + two.x) / 2, y: (one.y + two.y) / 2 };
  };

  stage.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    fingers.set(event.pointerId, at(event));
    if (fingers.size === 1) {
      const start = at(event);
      ignoreClick = false;
      gesture = { start, last: start, moved: false, pinched: false, long: false, time: performance.now() };
      gesture.timer = window.setTimeout(() => {
        if (!gesture || gesture.moved || gesture.pinched) return;
        gesture.long = ignoreClick = true;
        mark(null);
        toast(texts.marked);
        if (navigator.vibrate) navigator.vibrate(40);
        track("visit.mark");
      }, LONG_PRESS);
    } else if (gesture) {
      gesture.pinched = ignoreClick = true;
      gesture.pinch = pinch();
      window.clearTimeout(gesture.timer);
    }
  });

  window.addEventListener("pointermove", (event) => {
    if (!fingers.has(event.pointerId) || !gesture) return;
    const point = at(event);
    fingers.set(event.pointerId, point);
    if (fingers.size >= 2) {
      const now = pinch();
      const before = gesture.pinch || now;
      view.x += now.x - before.x;
      view.y += now.y - before.y;
      zoomAt(view.scale * (now.distance / before.distance), now.x, now.y, false);
      gesture.pinch = now;
      return;
    }
    if (Math.hypot(point.x - gesture.start.x, point.y - gesture.start.y) > 10) {
      gesture.moved = ignoreClick = true;
      window.clearTimeout(gesture.timer);
    }
    if (gesture.moved && view.scale > 1.01) {
      view.x += point.x - gesture.last.x;
      view.y += point.y - gesture.last.y;
      place(false);
    }
    gesture.last = point;
  });

  function lift(event) {
    if (!fingers.has(event.pointerId)) return;
    const point = at(event);
    fingers.delete(event.pointerId);
    if (!gesture) return;
    if (fingers.size) {
      gesture.last = [...fingers.values()][0];
      gesture.pinch = null;
      return;
    }
    const done = gesture;
    gesture = null;
    window.clearTimeout(done.timer);
    if (event.type === "pointercancel" || done.long || done.pinched) {
      if (view.scale <= 1.01) whole(true);
      return;
    }
    const dx = point.x - done.start.x;
    const dy = point.y - done.start.y;
    if (done.moved) {
      if (view.scale <= 1.01 && Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.3) go(dx < 0 ? 1 : -1);
      return;
    }
    if (event.target.closest && event.target.closest(".visit-zone")) return; // its own click
    const now = performance.now();
    if (lastTap && now - lastTap.time < 320 && Math.hypot(point.x - lastTap.x, point.y - lastTap.y) < 40) {
      lastTap = null;
      if (view.scale > 1.01) whole(true);
      else zoomAt(2.5, point.x, point.y, true);
    } else {
      lastTap = { time: now, ...point };
      panel(false);
    }
  }
  window.addEventListener("pointerup", lift);
  window.addEventListener("pointercancel", lift);
  stage.addEventListener("contextmenu", (event) => event.preventDefault());
  stage.addEventListener("wheel", (event) => {
    event.preventDefault();
    const point = at(event);
    zoomAt(view.scale * (event.deltaY < 0 ? 1.2 : 1 / 1.2), point.x, point.y, false);
  }, { passive: false });

  find("prev").addEventListener("click", () => { if (!ignoreClick) go(-1); });
  find("next").addEventListener("click", () => { if (!ignoreClick) go(1); });
  find("hint").addEventListener("click", () => {
    const open = find("panel").hidden;
    panel(open);
    if (open) track("visit.questions");
  });
  find("panel-close").addEventListener("click", () => panel(false));
  find("panel").addEventListener("click", () => panel(false));
  document.addEventListener("keydown", (event) => {
    if (!root.classList.contains("recording") || root.querySelector("dialog[open]")) return;
    if (event.key === "ArrowLeft") go(-1);
    if (event.key === "ArrowRight") go(1);
    if (event.key === "Escape") whole(true);
  });
  new ResizeObserver(() => { if (state && root.classList.contains("recording")) layout(); }).observe(stage);

  // --- The visit --------------------------------------------------------------------

  let ticking = 0;

  function pauseLabel() {
    const button = find("pause");
    button.querySelector("span").textContent = paused ? texts.resume : texts.pause;
    root.classList.toggle("paused", paused);
  }

  async function begin() {
    const button = find("start");
    button.disabled = true;
    try {
      if (!await testMicrophone()) return;
      state = state || newState();
      base = state.elapsed;
      root.classList.add("recording");
      find("mode").hidden = false;
      find("before").hidden = true;
      document.documentElement.classList.add("visit-open");
      try { await document.documentElement.requestFullscreen(); } catch (error) { /* iPhone */ }
      show(state.photo);
      paused = false;
      pauseLabel();
      keepAwake();
      if (!await startTake()) { gap = true; banner(texts.stoppedMic, true); }
      openSegment();
      saveState();
      ticking = window.setInterval(() => {
        find("clock").textContent = paused ? texts.paused : clock(elapsed());
      }, 500);
      track("visit.start");
    } finally {
      button.disabled = false;
    }
  }

  async function togglePause() {
    find("menu").close();
    if (paused) {
      paused = false;
      if (!await startTake()) { gap = true; banner(texts.stoppedMic, true); }
    } else {
      paused = true;
      await stopTake();
    }
    pauseLabel();
  }

  async function end() {
    root.classList.remove("recording");
    closeSegment();
    paused = true;
    await stopTake();
    window.clearInterval(ticking);
    if (wakeLock) wakeLock.release().catch(() => {});
    state.ended = true;
    state.ended_at = new Date().toISOString();
    await saveState();
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    document.documentElement.classList.remove("visit-open");
    find("mode").hidden = true;
    track("visit.end");
    if (!state.chunks) { // it never got to record anything
      await forget();
      window.location.reload();
      return;
    }
    upload();
  }

  find("mic").addEventListener("click", testMicrophone);
  find("start").addEventListener("click", begin);
  find("menu-open").addEventListener("click", () => find("menu").showModal());
  find("pause").addEventListener("click", togglePause);
  find("end").addEventListener("click", () => { find("menu").close(); find("confirm").returnValue = ""; find("confirm").showModal(); });
  find("confirm").addEventListener("close", () => { if (find("confirm").returnValue === "ok") end(); });
  find("menu").addEventListener("click", (event) => { if (event.target === find("menu")) find("menu").close(); });
  // Leaving by mistake in the middle of the visit.
  window.addEventListener("beforeunload", (event) => {
    if (root.classList.contains("recording")) event.preventDefault();
  });

  // --- At home ----------------------------------------------------------------------

  class Stopped extends Error {
    constructor(text, action) { super(text); this.action = action; }
  }

  function uploadScreen(text, progress) {
    find("before").hidden = true;
    find("upload").hidden = false;
    if (text !== null) find("upload-text").textContent = text;
    if (progress !== undefined) find("progress").value = progress;
  }

  // An answer that is the login page (the session ended while away) is not an answer.
  async function ask(url, options) {
    const response = await fetch(url, { credentials: "same-origin", ...options });
    if (response.redirected || response.status === 401 || response.status === 403) throw new Stopped(texts.login, "login");
    if (response.status === 404) throw new Stopped(texts.gone, "save");
    if (response.status >= 500) throw new Error("server");
    const answer = await response.json();
    if (response.status === 423) throw new Stopped(answer.error, "save");
    if (response.status === 400) throw new Stopped(answer.error, "save");
    return { status: response.status, answer };
  }

  async function sendChunks(indexes, csrf, done, total) {
    let sent = done;
    for (const index of indexes) {
      const chunk = await loadChunk(index);
      if (chunk) {
        const url = `${data.urls.chunk.replace(/0\/$/, `${index}/`)}?take=${chunk.take}&session=${state.session}`;
        await ask(url, { method: "POST", body: chunk.bytes, headers: { "X-CSRFToken": csrf, "Content-Type": chunk.type } });
      }
      sent += 1;
      uploadScreen(say(texts.progress, { done: sent, total }), total ? sent / total : 1);
    }
  }

  async function uploadOnce() {
    const { answer } = await ask(data.urls.state, { cache: "no-store", headers: { Accept: "application/json" } });
    if (!answer.waiting && answer.session === state.session) return; // it has it all
    const keys = await chunkKeys();
    // A piece the phone could not write leaves no hole: the rest are numbered again.
    const total = keys.length;
    if (keys.some((key, position) => key !== position)) await renumber(keys);
    const received = new Set(answer.session === state.session ? answer.received : []);
    const pending = [...Array(total).keys()].filter((index) => !received.has(index));
    await sendChunks(pending, answer.csrf, total - pending.length, total);
    const finish = () => ask(data.urls.finish, {
      method: "POST",
      headers: { "X-CSRFToken": answer.csrf, "Content-Type": "application/json" },
      body: JSON.stringify({
        session: state.session,
        chunks: total,
        takes: state.takes,
        segments: state.segments,
        marks: state.marks,
        versions: state.versions,
        started_at: state.started_at,
        ended_at: state.ended_at,
      }),
    });
    const { status, answer: result } = await finish();
    if (status === 409) {
      await sendChunks(result.missing, answer.csrf, total - result.missing.length, total);
      if ((await finish()).status === 409) throw new Error("missing");
    }
  }

  async function renumber(keys) {
    for (let position = 0; position < keys.length; position += 1) {
      if (keys[position] !== position) {
        const chunk = await loadChunk(keys[position]);
        await store("chunks", "readwrite", (items) => { items.delete(keys[position]); return items.put({ ...chunk, index: position }); });
      }
    }
  }

  const online = () => new Promise((done) => {
    if (navigator.onLine) done();
    else window.addEventListener("online", done, { once: true });
  });

  let uploading = false;
  async function upload() {
    if (uploading) return;
    uploading = true;
    find("login").hidden = find("save").hidden = find("discard").hidden = true;
    uploadScreen("", 0);
    for (let attempt = 0; ; attempt += 1) {
      if (!navigator.onLine) {
        uploadScreen(texts.waiting);
        await online();
      }
      try {
        await writing;
        await uploadOnce();
        break;
      } catch (error) {
        if (error instanceof Stopped) {
          uploadScreen(error.message);
          const button = find(error.action);
          if (button) button.hidden = false;
          find("discard").hidden = error.action !== "save";
          uploading = false;
          return;
        }
        uploadScreen(navigator.onLine ? texts.failed : texts.waiting);
        await Promise.race([wait(Math.min(60000, 3000 * 2 ** attempt)), navigator.onLine ? wait(60000) : online()]);
      }
    }
    await forget();
    uploadScreen(texts.sent, 1);
    find("upload-title").hidden = true;
    find("done").hidden = false;
    root.classList.add("uploaded");
    uploading = false;
  }

  // --- Opening the page -------------------------------------------------------------

  // The app was closed in the middle: what was recorded is there, up to the last piece.
  function recover() {
    if (state.open && state.elapsed > state.open.start) state.segments.push({ ...state.open, end: state.elapsed });
    state.open = null;
    const half = find("halfway");
    half.hidden = false;
    half.textContent = say(texts.halfway, { time: clock(state.elapsed) });
    find("start-new").hidden = true;
    find("start-again").hidden = false;
    find("finish-half").hidden = false;
  }

  find("finish-half").addEventListener("click", async () => {
    state.ended = true;
    state.ended_at = new Date().toISOString();
    await saveState();
    upload();
  });

  (async () => {
    try { state = await loadState(); } catch (error) { state = null; }
    if (state) state.versions = state.versions || {}; // recorded before there were any
    if (state && state.ended) { upload(); return; }
    if (state && state.chunks) recover();
    else state = null;
    microphoneAtStart();
    download();
  })();
})();
