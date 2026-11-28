/** Pan/zoom state of an image that is `scale` times as wide as its viewport, shifted by (x, y) px. */
export interface View {
  scale: number;
  x: number;
  y: number;
}

export interface Size {
  w: number;
  h: number;
}

export const MAX_SCALE = 8;

export type Matrix = readonly [number, number, number, number, number, number];

/**
 * Smallest scale: the whole image is in view (scale 1 fits the width; a page taller than the frame can zoom out
 * until its height fits too).
 */
export function minScale(viewport: Size, aspect: number): number {
  if (!viewport.w || !viewport.h || !aspect) return 1;
  return Math.min(1, viewport.h / (viewport.w * aspect));
}

/**
 * Keeps the content (fitted to the viewport width at scale 1, `aspect` = height / width) on screen:
 * an axis smaller than the viewport is centred (x) or top-aligned (y), a larger one can't leave a gap.
 */
export function clampView(v: View, viewport: Size, aspect: number): View {
  const scale = Math.min(MAX_SCALE, Math.max(minScale(viewport, aspect), v.scale));
  const cw = viewport.w * scale,
    ch = viewport.w * aspect * scale;
  const x = cw <= viewport.w ? (viewport.w - cw) / 2 : Math.min(0, Math.max(viewport.w - cw, v.x));
  const y = ch <= viewport.h ? 0 : Math.min(0, Math.max(viewport.h - ch, v.y));
  return { scale, x, y };
}

/** Zoom by `factor` keeping the viewport point (px, py) fixed; `min` = `minScale()` of the frame. */
export function zoomAt(v: View, factor: number, px: number, py: number, min = 1): View {
  const scale = Math.min(MAX_SCALE, Math.max(min, v.scale * factor));
  const k = scale / v.scale;
  return { scale, x: px - (px - v.x) * k, y: py - (py - v.y) * k };
}

/** SVG matrix (a, b, c, d, e, f) applied to a point. */
export function apply(m: Matrix, x: number, y: number): [number, number] {
  const [a, b, c, d, e, f] = m;
  return [a * x + c * y + e, b * x + d * y + f];
}

export function invert(m: Matrix): Matrix {
  const [a, b, c, d, e, f] = m;
  const det = a * d - b * c;
  return [d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det];
}
