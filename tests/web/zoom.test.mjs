import test from "node:test";
import assert from "node:assert/strict";
import { ZMAX, clampZoom, stepZoom, wheelFactor, anchorScroll, revealScroll } from "../../videoredact/web/static/zoom.js";

test("zoom clamps to [1, ZMAX] and steps snap back to exactly 1", () => {
  assert.equal(clampZoom(0.3), 1); assert.equal(clampZoom(100), ZMAX); assert.equal(clampZoom(NaN), 1);
  let z = 1; for (let i = 0; i < 4; i++) z = stepZoom(z, 1);
  assert.ok(z > 2);
  for (let i = 0; i < 4; i++) z = stepZoom(z, -1);
  assert.equal(z, 1);
  assert.equal(stepZoom(1, -1), 1);
  assert.equal(stepZoom(ZMAX, 1), ZMAX);
});

test("wheel up zooms in, down zooms out, huge deltas are bounded", () => {
  assert.ok(wheelFactor(-10) > 1); assert.ok(wheelFactor(10) < 1); assert.equal(wheelFactor(0), 1);
  assert.equal(wheelFactor(-1e6), wheelFactor(-100));
});

test("anchorScroll keeps the anchored content point under the viewport point, within range", () => {
  assert.equal(anchorScroll(1500, 300, 4000, 1000), 1200);
  assert.equal(anchorScroll(100, 300, 4000, 1000), 0);      // can't scroll before the start
  assert.equal(anchorScroll(3950, 10, 4000, 1000), 3000);   // nor past the end
  assert.equal(anchorScroll(500, 200, 800, 1000), 0);       // content smaller than the viewport
});

test("revealScroll moves minimally, centres boxes too big to fit", () => {
  assert.equal(revealScroll(1000, 1200, 1300, 1000, 4000), 1000);          // already visible
  assert.equal(revealScroll(1000, 2500, 2600, 1000, 4000, 20), 1620);      // right of view: just enough
  assert.equal(revealScroll(1000, 500, 600, 1000, 4000, 20), 480);         // left of view
  assert.equal(revealScroll(0, 1000, 3000, 1000, 4000), 1500);             // too big: centred
});
