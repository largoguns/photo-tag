// A website for the family (docs/spec/family-sites.md): the version switch with a fade,
// «Mostrar caras», «anterior / siguiente» within the page the photo was opened from (a
// swipe on the phone, ← → on the keyboard), and the tree's own pan and zoom. Nothing
// external; it works from a folder (file://) too.
(function () {
  "use strict";
  var viewer = document.querySelector("[data-viewer]");
  if (viewer) {
    var buttons = viewer.querySelectorAll("[data-version]");
    var show = function (key) {
      viewer.querySelectorAll("[data-layer]").forEach(function (img) { img.classList.toggle("shown", img.dataset.layer === key); });
      buttons.forEach(function (b) { b.setAttribute("aria-checked", String(b.dataset.version === key)); });
      viewer.querySelectorAll("[data-note]").forEach(function (n) { n.hidden = n.dataset.note !== key; });
    };
    buttons.forEach(function (b) { b.addEventListener("click", function () { show(b.dataset.version); }); });
    var faces = viewer.querySelector("[data-faces]");
    if (faces) faces.addEventListener("click", function () {
      var boxes = viewer.querySelector(".boxes");
      boxes.hidden = !boxes.hidden;
      faces.setAttribute("aria-pressed", String(!boxes.hidden));
    });
    // The list the photo was opened from (?l=…) decides «anterior / siguiente».
    var key = new URLSearchParams(window.location.search).get("l");
    var list = key && window.SITE_LISTS && window.SITE_LISTS[key];
    var previous = viewer.dataset.previous, following = viewer.dataset.following;
    if (list) {
      var at = list.indexOf(viewer.dataset.id);
      previous = at > 0 ? list[at - 1] : "";
      following = at >= 0 && at + 1 < list.length ? list[at + 1] : "";
    }
    var suffix = list ? "?l=" + encodeURIComponent(key) : "";
    var link = function (name, id) {
      var a = viewer.querySelector('[data-nav="' + name + '"]');
      if (!a) return;
      a.hidden = !id;
      if (id) a.href = id + ".html" + suffix;
    };
    link("previous", previous);
    link("following", following);
    var go = function (id) { if (id) window.location.href = id + ".html" + suffix; };
    document.addEventListener("keydown", function (event) {
      if (event.target.closest && event.target.closest("input, textarea")) return;
      if (event.key === "ArrowLeft") go(previous);
      if (event.key === "ArrowRight") go(following);
    });
    var stage = viewer.querySelector(".stage"), startX = null, startY = null;
    stage.addEventListener("touchstart", function (e) { startX = e.touches[0].clientX; startY = e.touches[0].clientY; }, { passive: true });
    stage.addEventListener("touchend", function (e) {
      if (startX === null) return;
      var dx = e.changedTouches[0].clientX - startX, dy = e.changedTouches[0].clientY - startY;
      if (Math.abs(dx) > 60 && Math.abs(dx) > 2 * Math.abs(dy)) go(dx > 0 ? previous : following);
      startX = null;
    }, { passive: true });
  }

  var tree = document.querySelector("[data-tree]");
  if (tree) {
    var svg = tree.querySelector("svg");
    var focus = svg.querySelector(".focus");
    var scale = Math.min(1, tree.clientWidth / svg.width.baseVal.value * 1.6);
    var x = 0, y = 0;
    var apply = function () { svg.style.transform = "translate(" + x + "px," + y + "px) scale(" + scale + ")"; };
    if (focus) {
      var m = /translate\(([-\d.]+)[ ,]+([-\d.]+)\)/.exec(focus.getAttribute("transform"));
      if (m) { x = tree.clientWidth / 2 - parseFloat(m[1]) * scale; y = tree.clientHeight / 2 - parseFloat(m[2]) * scale; }
    }
    // When the whole tree fits one way, it is centred that way (nothing cut at the top).
    var width = svg.width.baseVal.value * scale, height = svg.height.baseVal.value * scale;
    if (width <= tree.clientWidth) x = (tree.clientWidth - width) / 2;
    if (height <= tree.clientHeight) y = (tree.clientHeight - height) / 2;
    apply();
    var zoom = function (factor, cx, cy) {
      var next = Math.max(0.2, Math.min(3, scale * factor));
      cx = cx === undefined ? tree.clientWidth / 2 : cx;
      cy = cy === undefined ? tree.clientHeight / 2 : cy;
      x = cx - (cx - x) * next / scale; y = cy - (cy - y) * next / scale; scale = next; apply();
    };
    document.querySelectorAll("[data-zoom]").forEach(function (b) {
      b.addEventListener("click", function () { zoom(b.dataset.zoom === "1" ? 1.25 : 0.8); });
    });
    tree.addEventListener("wheel", function (e) {
      e.preventDefault();
      var r = tree.getBoundingClientRect();
      zoom(e.deltaY < 0 ? 1.1 : 0.9, e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    var pointers = new Map(), last = null, distance = 0, moved = false;
    tree.addEventListener("pointerdown", function (e) { pointers.set(e.pointerId, e); last = e; moved = false; });
    tree.addEventListener("pointermove", function (e) {
      if (!pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, e);
      if (pointers.size === 2) {
        var p = Array.from(pointers.values());
        var d = Math.hypot(p[0].clientX - p[1].clientX, p[0].clientY - p[1].clientY);
        if (distance) zoom(d / distance);
        distance = d; moved = true; return;
      }
      if (last) { x += e.clientX - last.clientX; y += e.clientY - last.clientY; if (Math.abs(e.clientX - last.clientX) + Math.abs(e.clientY - last.clientY) > 2) moved = true; apply(); }
      last = e;
    });
    var end = function (e) { pointers.delete(e.pointerId); if (pointers.size < 2) distance = 0; last = null; };
    tree.addEventListener("pointerup", end);
    tree.addEventListener("pointercancel", end);
    tree.addEventListener("click", function (e) { if (moved) { e.preventDefault(); moved = false; } }, true);
  }
})();
