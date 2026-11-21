import numpy as np

from videoredact.common.paint import cell_grid, fill_values, paint_planes


def planes(h=64, w=96, dtype=np.uint8, seed=0):
    rng = np.random.default_rng(seed)
    hi = 1023 if dtype == np.uint16 else 255
    return [rng.integers(0, hi, (h, w), dtype=dtype), rng.integers(0, hi, (h // 2, w // 2), dtype=dtype),
            rng.integers(0, hi, (h // 2, w // 2), dtype=dtype)]


def test_solid_limited_and_full_range_10bit():
    p = planes()
    paint_planes(p, [(10, 4, 30, 20, "solid")])
    assert (p[0][4:20, 10:30] == 16).all() and (p[1][2:10, 5:15] == 128).all() and (p[2][2:10, 5:15] == 128).all()
    p10 = planes(dtype=np.uint16)
    paint_planes(p10, [(0, 0, 8, 8, "solid")], bit_depth=10, full_range=True)
    assert (p10[0][:8, :8] == 0).all() and (p10[1][:4, :4] == 512).all()
    assert fill_values(10, False) == (64, 512)


def test_pixelate_cells_are_source_block_means():
    p = planes()
    src = [x.copy() for x in p]
    paint_planes(p, [(0, 0, 96, 64, "pixelate")], block_px=32)
    xs, ys = cell_grid(0, 0, 96, 64, 32)
    assert xs == [0, 32, 64, 96] and ys == [0, 32, 64]
    for j in range(2):
        for i in range(3):
            cell = p[0][ys[j]:ys[j + 1], xs[i]:xs[i + 1]]
            assert (cell == cell[0, 0]).all()
            assert cell[0, 0] == np.round(src[0][ys[j]:ys[j + 1], xs[i]:xs[i + 1]].mean())
    c = p[1][0:16, 0:16]
    assert (c == np.round(src[1][0:16, 0:16].mean())).all()
    assert (p[0][:, :] != src[0]).any()


def test_small_box_is_one_cell_and_odd_coords_widen():
    p = planes()
    src = p[0].copy()
    paint_planes(p, [(11, 5, 29, 21, "pixelate")])        # widened to (10, 4, 30, 22)
    reg = p[0][4:22, 10:30]
    assert (reg == np.round(src[4:22, 10:30].mean())).all()
    assert (p[0][:4] == src[:4]).all()


def test_solid_wins_overlap_and_pixelate_uses_source():
    p = planes()
    src = p[0].copy()
    paint_planes(p, [(0, 0, 40, 40, "solid"), (20, 20, 60, 60, "pixelate")], block_px=64)
    assert (p[0][0:40, 0:40] == 16).all()
    assert p[0][50, 50] == np.round(src[20:60, 20:60].mean())   # mean of SOURCE, not of the solid paint


def test_empty_and_clipped():
    p = planes()
    before = [x.copy() for x in p]
    paint_planes(p, [])
    paint_planes(p, [(200, 200, 300, 300, "solid")])
    assert all((a == b).all() for a, b in zip(p, before))
