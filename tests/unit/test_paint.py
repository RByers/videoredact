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


def test_small_box_takes_its_grid_cell_mean_and_odd_coords_widen():
    p = planes()
    src = p[0].copy()
    paint_planes(p, [(11, 5, 29, 21, "pixelate")])        # widened to (10, 4, 30, 22), inside grid cell (0..32)^2
    reg = p[0][4:22, 10:30]
    assert (reg == np.round(src[0:32, 0:32].mean())).all()
    assert (p[0][:4] == src[:4]).all() and (p[0][:, :10] == src[:, :10]).all()


def test_grid_is_frame_anchored_so_wobbling_box_keeps_cell_values():
    p0 = planes(h=128, w=128)
    a = [x.copy() for x in p0]
    b = [x.copy() for x in p0]
    paint_planes(a, [(20, 22, 100, 98, "pixelate")])
    paint_planes(b, [(22, 20, 102, 100, "pixelate")])    # same object, box jittered by 2 px
    inter = (slice(22, 98), slice(22, 100))
    for k, (pa, pb) in enumerate(zip(a, b)):
        sl = inter if k == 0 else (slice(11, 49), slice(11, 50))
        assert (pa[sl] == pb[sl]).all()
    assert cell_grid(20, 22, 100, 98, 32) == ([20, 32, 64, 96, 100], [22, 32, 64, 96, 98])
    # a cell straddled by the box edge still holds the mean of the full grid cell
    assert a[0][22, 20] == np.round(p0[0][0:32, 0:32].mean())
    # cells clipped by the frame edge average only what is inside the frame
    c = planes(h=40, w=40)
    src = c[0].copy()
    paint_planes(c, [(34, 34, 40, 40, "pixelate")])
    assert (c[0][34:40, 34:40] == np.round(src[32:40, 32:40].mean())).all()


def test_odd_block_chroma_grid():
    p = planes(h=64, w=64)
    src = [x.copy() for x in p]
    paint_planes(p, [(0, 0, 64, 64, "pixelate")], block_px=5)   # chroma lines at (5k)//2: 0, 2, 5, 7, 10, ...
    assert p[1][0, 0] == np.round(src[1][0:2, 0:2].mean()) and p[1][3, 3] == np.round(src[1][2:5, 2:5].mean())
    assert p[0][7, 7] == np.round(src[0][5:10, 5:10].mean())


def test_solid_wins_overlap_and_pixelate_uses_source():
    p = planes()
    src = p[0].copy()
    paint_planes(p, [(0, 0, 40, 40, "solid"), (20, 20, 60, 60, "pixelate")], block_px=64)
    assert (p[0][0:40, 0:40] == 16).all()
    assert p[0][50, 50] == np.round(src[0:64, 0:64].mean())   # mean of SOURCE (whole grid cell), not of the paint


def test_empty_and_clipped():
    p = planes()
    before = [x.copy() for x in p]
    paint_planes(p, [])
    paint_planes(p, [(200, 200, 300, 300, "solid")])
    assert all((a == b).all() for a, b in zip(p, before))
