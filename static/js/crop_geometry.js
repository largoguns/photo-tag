// Crop editor geometry (box mode), shared by app.js and the node tests (tests/js/).
// Same mapping as scanner/services/recrop.py: view = the photo as shown (already turned);
// U(v) = local coordinates of a view point, relative to the crop centre (unturn + inset);
// standard mapping: scan(v) = C + R(angle)·U(v).
// With a pivot {view: Pv, scan: Ps}: scan(v) = Ps + R(angle)·(U(v) − U(Pv)), so the scan
// point under the pivot stays still on screen while the angle changes.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PhotoTagCropGeometry = api;
})(typeof self !== "undefined" ? self : this, () => {
  const rad = (deg) => (deg * Math.PI) / 180;
  const rotate = ([u, v], deg) => {
    const a = rad(deg);
    return [u * Math.cos(a) - v * Math.sin(a), u * Math.sin(a) + v * Math.cos(a)];
  };

  // d: {W, H (view size), rotation, inset, w, h, cx, cy (crop rectangle on the scan)}
  function create(d) {
    const W = d.W, H = d.H, r = (((d.rotation || 0) % 360) + 360) % 360;
    const inset = d.inset || 0;

    function unturn(x, y) {
      if (r === 90) return [y, W - x];
      if (r === 180) return [W - x, H - y];
      if (r === 270) return [H - y, x];
      return [x, y];
    }

    function turn(ux, uy) {
      if (r === 90) return [W - uy, ux];
      if (r === 180) return [W - ux, H - uy];
      if (r === 270) return [uy, H - ux];
      return [ux, uy];
    }

    function local(x, y) {
      const [ux, uy] = unturn(x, y);
      return [ux + inset - d.w / 2, uy + inset - d.h / 2];
    }

    const viewOf = ([u, v]) => turn(u - inset + d.w / 2, v - inset + d.h / 2);

    // scan(v) = origin + R(angle)·(U(v) − offset)
    function mapping(pivot) {
      if (!pivot) return { origin: [d.cx, d.cy], offset: [0, 0] };
      return { origin: pivot.scan, offset: local(...pivot.view) };
    }

    function toScan(x, y, deg, pivot) {
      const { origin, offset } = mapping(pivot);
      const [u, v] = local(x, y);
      const [du, dv] = rotate([u - offset[0], v - offset[1]], deg);
      return [origin[0] + du, origin[1] + dv];
    }

    function fromScan(X, Y, deg, pivot) {
      const { origin, offset } = mapping(pivot);
      const [u, v] = rotate([X - origin[0], Y - origin[1]], -deg);
      return viewOf([u + offset[0], v + offset[1]]);
    }

    // Pivot at view point (x, y), keeping the mapping in use (placing or moving it never jumps).
    function anchor(x, y, deg, pivot) {
      return { view: [x, y], scan: toScan(x, y, deg, pivot) };
    }

    // The same box under the standard mapping, which the server expects: same scan corners.
    function standardBox(box, deg, pivot) {
      if (!pivot) return { ...box };
      const { origin, offset } = mapping(pivot);
      const [su, sv] = rotate([origin[0] - d.cx, origin[1] - d.cy], -deg);
      const shift = [su - offset[0], sv - offset[1]];
      const corners = [[box.x0, box.y0], [box.x1, box.y1]].map(([x, y]) => {
        const [u, v] = local(x, y);
        return viewOf([u + shift[0], v + shift[1]]);
      });
      const xs = corners.map((p) => p[0]), ys = corners.map((p) => p[1]);
      return { x0: Math.min(...xs), y0: Math.min(...ys), x1: Math.max(...xs), y1: Math.max(...ys) };
    }

    return { unturn, turn, local, mapping, toScan, fromScan, anchor, standardBox };
  }

  // Tilt, in degrees, of a line drawn on screen (y down) against the nearest of horizontal
  // or vertical: within ±45°. Adding it to the angle leaves the line straight.
  function lineTilt(dx, dy) {
    let theta = (Math.atan2(dy, dx) * 180) / Math.PI;
    if (theta > 90) theta -= 180;
    else if (theta <= -90) theta += 180;
    if (theta > 45) theta -= 90;
    else if (theta < -45) theta += 90;
    return theta;
  }

  return { create, lineTilt };
});
