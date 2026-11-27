import test from "node:test";
import assert from "node:assert/strict";
import { staleTrackKeys, clickSelect } from "../../videoredact/web/static/edits.js";
import { S } from "../../videoredact/web/static/state.js";

const K = (n, kind) => [n, 0, 0, 10, 10, kind, 0];
const tracked = { follow: "object", keys: [K(0, "prop"), K(5, "manual"), K(8, "det"), K(10, "prop"), K(12, "prop"), K(20, "manual"), K(25, "prop")] };

test("manual key on a tracked region drops tracker keys after it, up to the next manual key", () => {
  assert.deepEqual(staleTrackKeys(tracked, 9), [10, 12]);
  assert.deepEqual(staleTrackKeys(tracked, 5), [8, 10, 12]);
  assert.deepEqual(staleTrackKeys(tracked, 21), [25]);
  assert.deepEqual(staleTrackKeys(tracked, 25), []);
});

test("keys before the new key and non-tracked objects are untouched", () => {
  assert.deepEqual(staleTrackKeys({ ...tracked, follow: "none" }, 9), []);
  assert.deepEqual(staleTrackKeys({ ...tracked, follow: "scene" }, 9), []);
  assert.deepEqual(staleTrackKeys(null, 9), []);
});

test("clicking the only selected object again deselects it; modifier clicks still toggle / extend", () => {
  S.sel = new Set(); S.primary = null;
  assert.equal(clickSelect("a"), true); assert.deepEqual([...S.sel], ["a"]); assert.equal(S.primary, "a");
  assert.equal(clickSelect("a"), false); assert.equal(S.sel.size, 0); assert.equal(S.primary, null);
  clickSelect("a"); clickSelect("b", { toggle: true }); assert.deepEqual([...S.sel], ["a", "b"]);
  assert.equal(clickSelect("b"), true); assert.deepEqual([...S.sel], ["b"]);   // in a multi-selection: narrows to it
  assert.equal(clickSelect("b", { range: ["b"] }), true);                        // a range click never deselects
});
