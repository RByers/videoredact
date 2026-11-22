import test from "node:test";
import assert from "node:assert/strict";
import { scoreOf, passesScore, scoreFilterOn } from "../../videoredact/web/static/state.js";

const K = (n, kind, sc) => [n, 0, 0, 10, 10, kind, sc];
const det = { origin: "detector", keys: [K(0, "det", 0.31), K(3, "pad", 0), K(5, "det", 0.72), K(8, "prop", 0)] };
const padOnly = { origin: "detector", keys: [K(0, "pad", 0)] };
const manual = { origin: "manual", keys: [K(0, "manual", 0)] };
const F = (smin, smax) => ({ smin, smax });

test("score is the best det-key score; manual regions have none", () => {
  assert.equal(scoreOf(det), 0.72);
  assert.equal(scoreOf(padOnly), null);
  assert.equal(scoreOf(manual), null);
});

test("default range shows everything; a narrowed range keeps only detections inside it", () => {
  assert.equal(scoreFilterOn(F(0, 1)), false);
  for (const o of [det, padOnly, manual]) assert.ok(passesScore(o, F(0, 1)));
  assert.ok(passesScore(det, F(0.5, 1)));
  assert.ok(!passesScore(det, F(0, 0.5)));
  assert.ok(passesScore(det, F(0.72, 0.72)));
  assert.ok(!passesScore(manual, F(0, 0.5)));
  assert.ok(!passesScore(padOnly, F(0.1, 1)));
});
