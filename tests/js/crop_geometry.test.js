// Crop editor geometry (static/js/crop_geometry.js): pivot mapping, save conversion and
// the «Trazar línea» tilt. Run with `node --test tests/js/` (tests/scanner/test_crop_pivot.py).
const test = require("node:test");
const assert = require("node:assert/strict");
const { create, lineTilt } = require("../../static/js/crop_geometry.js");

const near = (actual, expected, tolerance, message) =>
  assert.ok(Math.abs(actual - expected) <= tolerance, `${message}: ${actual} vs ${expected}`);
const nearPoint = (a, b, tolerance, message) => {
  near(a[0], b[0], tolerance, `${message} x`);
  near(a[1], b[1], tolerance, `${message} y`);
};

function editor(rotation, inset = 0) {
  const w = 600, h = 400;
  const W = rotation % 180 ? h - 2 * inset : w - 2 * inset;
  const H = rotation % 180 ? w - 2 * inset : h - 2 * inset;
  return create({ W, H, rotation, inset, w, h, cx: 1000, cy: 900 });
}

const corners = (b) => [[b.x0, b.y0], [b.x1, b.y0], [b.x1, b.y1], [b.x0, b.y1]];
const BOX = { x0: -30, y0: 12, x1: 260, y1: 300 };

for (const rotation of [0, 90, 180, 270]) {
  for (const inset of [0, 6]) {
    test(`saved box keeps the scan corners (rotation ${rotation}, inset ${inset})`, () => {
      const g = editor(rotation, inset);
      // Pivot placed at 4°, then turned to 7.3°.
      const pivot = g.anchor(80, 140, 4, null);
      const saved = g.standardBox(BOX, 7.3, pivot);
      assert.ok(Math.abs(saved.x1 - saved.x0 - (BOX.x1 - BOX.x0)) < 1e-6);
      corners(BOX).forEach((point, i) => {
        const shown = g.toScan(...point, 7.3, pivot);
        const standard = g.toScan(...corners(saved)[i], 7.3, null);
        nearPoint(standard, shown, 0.5, `corner ${i}`);
      });
    });

    test(`the pivot point stays still while turning (rotation ${rotation}, inset ${inset})`, () => {
      const g = editor(rotation, inset);
      const pivot = g.anchor(80, 140, 4, null);
      for (const deg of [-6, 0, 4, 9.9]) nearPoint(g.toScan(80, 140, deg, pivot), pivot.scan, 1e-9, `at ${deg}°`);
      nearPoint(g.fromScan(...pivot.scan, 9.9, pivot), [80, 140], 1e-9, "fromScan");
    });
  }
}

test("without a pivot the saved box is the box itself", () => {
  const g = editor(90, 6);
  assert.deepEqual(g.standardBox(BOX, 5, null), BOX);
  assert.deepEqual(g.mapping(null), { origin: [1000, 900], offset: [0, 0] });
});

test("placing the pivot does not change the view", () => {
  const g = editor(180, 6);
  const pivot = g.anchor(120, 60, 3.5, null);
  for (const point of [[0, 0], [300, 200], [-50, 410]]) {
    nearPoint(g.toScan(...point, 3.5, pivot), g.toScan(...point, 3.5, null), 1e-9, `${point}`);
  }
});

test("moving the pivot re-anchors it without a jump", () => {
  const g = editor(270);
  const first = g.anchor(120, 60, 3.5, null);
  const atFive = (pivot) => [[0, 0], [300, 200]].map((p) => g.toScan(...p, 5, pivot));
  const moved = g.anchor(200, 90, 5, first);
  atFive(first).forEach((point, i) => nearPoint(atFive(moved)[i], point, 1e-9, `point ${i}`));
});

// What a line drawn on screen looks like after the angle changes by `tilt` around its midpoint.
function angleAfter(rotation, from, to, start, tilt) {
  const g = editor(rotation, 4);
  const pivot = g.anchor((from[0] + to[0]) / 2, (from[1] + to[1]) / 2, start, null);
  const [a, b] = [from, to].map((p) => g.fromScan(...g.toScan(...p, start, pivot), start + tilt, pivot));
  return (Math.atan2(b[1] - a[1], b[0] - a[0]) * 180) / Math.PI;
}

function lineAt(deg, length = 200) {
  const a = (deg * Math.PI) / 180;
  return [[50, 60], [50 + length * Math.cos(a), 60 + length * Math.sin(a)]];
}

for (const rotation of [0, 90, 180, 270]) {
  test(`a line at 3.2° ends up horizontal (rotation ${rotation})`, () => {
    const [from, to] = lineAt(3.2);
    const tilt = lineTilt(to[0] - from[0], to[1] - from[1]);
    near(tilt, 3.2, 1e-9, "tilt");
    near(angleAfter(rotation, from, to, 2, tilt), 0, 0.1, "after");
  });
}

test("a line at 87° is taken as vertical", () => {
  const [from, to] = lineAt(87);
  const tilt = lineTilt(to[0] - from[0], to[1] - from[1]);
  near(tilt, -3, 1e-9, "tilt");
  near(Math.abs(angleAfter(0, from, to, 0, tilt)), 90, 0.1, "after");
});

test("lines drawn either way give the same tilt", () => {
  for (const deg of [-30, -3, 12, 50, 93, 170, -100]) {
    const [from, to] = lineAt(deg);
    near(lineTilt(from[0] - to[0], from[1] - to[1]), lineTilt(to[0] - from[0], to[1] - from[1]), 1e-9, `${deg}`);
    assert.ok(Math.abs(lineTilt(to[0] - from[0], to[1] - from[1])) <= 45);
  }
});
