// Review-stage zoom maths (pure, unit-tested in tests/web/zoom.test.mjs). The view is the fitted video scaled by z and
// scrolled inside a viewport; these helpers keep a chosen image point under a chosen viewport point while zooming.
export const ZMIN = 1, ZMAX = 8, ZSTEP = 1.25;

export const clampZoom = z => Math.min(ZMAX, Math.max(ZMIN, z || ZMIN));

// One step in (dir > 0) or out (dir < 0), snapping to 1 so "zoom out" always gets back to fit exactly.
export function stepZoom(z, dir) {
  const n = dir > 0 ? z * ZSTEP : z / ZSTEP;
  return Math.abs(n - 1) < 0.02 ? 1 : clampZoom(n);
}

// Wheel / pinch delta (deltaY, pixels) to a multiplicative zoom factor; trackpad pinches send small fractional deltas.
export const wheelFactor = dy => Math.exp(-Math.max(-100, Math.min(100, dy)) * 0.01);

// Scroll offset that puts content coordinate c (CSS px from the content's left/top edge, after zoom) at viewport
// position v, clamped to the scrollable range of a content of size `size` in a viewport of size `view`.
export function anchorScroll(c, v, size, view) {
  return Math.max(0, Math.min(Math.max(0, size - view), c - v));
}

// Scroll offset that brings [a, b] (content px) into view with `pad` margin, moving as little as possible; centred
// when it does not fit.
export function revealScroll(cur, a, b, view, size, pad = 24) {
  let s = cur;
  if (b - a + 2 * pad > view) s = (a + b) / 2 - view / 2;
  else if (a - pad < cur) s = a - pad;
  else if (b + pad > cur + view) s = b + pad - view;
  return anchorScroll(s, 0, size, view);
}
