// node --test tests/web/   (golden vectors for the JS mirror of the materialisation rule)
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { materialise, motionContext, cellGrid, shotBounds } from "../../videoredact/web/static/materialize.js";

const here = dirname(fileURLToPath(import.meta.url));
const vec = JSON.parse(readFileSync(join(here, "..", "golden", "materialize_vectors.json"), "utf8"));

for (const c of vec.cases) {
  test(`materialise ${c.name}`, () => {
    const ctx = motionContext(c.motion);
    let checked = 0;
    for (const f of c.frames) {
      assert.deepStrictEqual(materialise(c.plan, f.n, ctx), f.expect, `${c.name} n=${f.n}`);
      assert.deepStrictEqual(materialise(c.plan, f.n, ctx, true), f.expect_all, `${c.name} n=${f.n} all`);
      checked++;
    }
    assert.ok(checked > 10);
  });
}

test("cell grids", () => {
  for (const g of vec.cell_grids) assert.deepStrictEqual(cellGrid(...g.box, g.block_px), g.expect);
});

test("served copy of the vectors equals the golden file", () => {
  const copy = readFileSync(join(here, "..", "..", "videoredact", "web", "static", "materialize_vectors.json"), "utf8");
  assert.equal(copy, readFileSync(join(here, "..", "golden", "materialize_vectors.json"), "utf8"));
});

test("shotBounds", () => {
  assert.deepStrictEqual(shotBounds(10, 100, [60]), [0, 59]);
  assert.deepStrictEqual(shotBounds(60, 100, [60]), [60, 99]);
  assert.deepStrictEqual(shotBounds(5, 100, []), [0, 99]);
});
