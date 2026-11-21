import test from "node:test";
import assert from "node:assert/strict";
import { redactOps, scoreOf, sizeOf } from "../../videoredact/web/static/triage.js";

const plan = { objects: [{ id: "m3", enabled: true }, { id: "o1", enabled: false }, { id: "o2", enabled: true }] };

test("residual cluster -> one manual face region over its frames, ids after the highest mN", () => {
  const ops = redactOps([{ id: "r1", n0: 4, n1: 9, box: [10, 20, 50, 80] }, { id: "r2", n0: 7, n1: 7, box: [1, 2, 3, 4] }], plan);
  assert.equal(ops.length, 2);
  assert.deepEqual(ops.map(o => o.object.id), ["m4", "m5"]);
  assert.deepEqual(ops[0].object.span, [4, 9]);
  assert.deepEqual(ops[0].object.keys.map(k => k[0]), [4, 9]);
  assert.equal(ops[1].object.keys.length, 1);
  assert.equal(ops[0].object.enabled, true);
});

test("item pointing at an object enables it (bulk) instead of adding a region; no box + no object -> nothing", () => {
  const ops = redactOps([{ id: "a", obj: "o1", n0: 0, n1: 1, box: [1, 1, 5, 5] }, { id: "b", obj: "o2", n0: 0, n1: 1 }, { id: "c", n0: 0, n1: 0 }], plan);
  assert.deepEqual(ops, [{ op: "bulk_set", ids: ["o1"], enabled: true }]);
});

test("score and size parsing", () => {
  assert.equal(scoreOf({ note: "validator hit score 0.27 on 1 frame(s)" }), 0.27);
  assert.equal(scoreOf({}), null);
  assert.deepEqual(sizeOf({ box: [0, 0, 20.4, 10] }), [20, 10]);
});
