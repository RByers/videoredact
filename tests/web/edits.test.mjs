import test from "node:test";
import assert from "node:assert/strict";
import { staleTrackKeys } from "../../videoredact/web/static/edits.js";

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
