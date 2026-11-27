import test from "node:test";
import assert from "node:assert/strict";
import { S, on, resetState, setPlan, setFilter, visibleObjects, scoreOf, passesScore, scoreFilterOn, filterOn, passesFilter } from "../../videoredact/web/static/state.js";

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

test("every filter change notifies 'view' so the objects list and timeline re-list the same objects", () => {
  resetState("j");
  const o = (id, cls, enabled) => ({ id, cls, enabled, origin: "detector", follow: "none", keys: [K(0, "det", 0.5)] });
  setPlan({ rev: 1, objects: [o("a1", "face", true), o("b2", "plate", false)] });
  let seen = null;
  on("view", () => { seen = visibleObjects().map(x => x.id).sort(); });
  for (const [patch, want] of [[{ text: "a1" }, ["a1"]], [{ text: "" }, ["a1", "b2"]], [{ cls: "plate" }, ["b2"]],
    [{ cls: "all", state: "on" }, ["a1"]], [{ state: "all" }, ["a1", "b2"]]]) {
    seen = null; setFilter(patch);
    assert.deepEqual(seen, want, JSON.stringify(patch));
  }
  assert.deepEqual(S.filter, { cls: "all", text: "", state: "all", smin: 0, smax: 1 });
});

test("passesFilter is the per-object predicate behind visibleObjects (the video overlay uses it too)", () => {
  const o = (id, cls, enabled) => ({ id, cls, enabled, origin: "detector", keys: [K(0, "det", 0.5)] });
  const f = p => ({ cls: "all", text: "", state: "all", smin: 0, smax: 1, ...p });
  assert.equal(filterOn(f({})), false);
  for (const p of [{ cls: "face" }, { text: "x" }, { state: "on" }, { smin: 0.2 }]) assert.equal(filterOn(f(p)), true);
  assert.ok(passesFilter(o("a1", "face", true), f({ cls: "face", state: "on" })));
  assert.ok(!passesFilter(o("a1", "face", false), f({ state: "on" })));
  assert.ok(!passesFilter(o("b2", "plate", true), f({ text: "a1" })));
});
