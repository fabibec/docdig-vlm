import { describe, expect, it } from 'vitest';

import { apply, clampView, invert, MAX_SCALE, type Matrix, minScale, zoomAt } from './zoom';

describe('clampView', () => {
  const vp = { w: 100, h: 200 };

  it('keeps a page taller than the viewport inside it vertically', () => {
    // aspect 3 -> 300 px tall at scale 1
    expect(clampView({ scale: 1, x: 0, y: 50 }, vp, 3)).toEqual({ scale: 1, x: 0, y: 0 });
    expect(clampView({ scale: 1, x: 0, y: -500 }, vp, 3)).toEqual({ scale: 1, x: 0, y: -100 });
  });

  it('centres a zoomed-out page horizontally and top-aligns it', () => {
    const wide = { w: 100, h: 50 };
    expect(clampView({ scale: 0.5, x: -30, y: -30 }, wide, 1)).toEqual({ scale: 0.5, x: 25, y: 0 });
  });

  it('limits horizontal panning when zoomed in', () => {
    expect(clampView({ scale: 2, x: 20, y: 0 }, vp, 1).x).toBe(0);
    expect(clampView({ scale: 2, x: -500, y: 0 }, vp, 1).x).toBe(-100);
  });

  it('bounds the scale', () => {
    expect(clampView({ scale: 100, x: 0, y: 0 }, vp, 1).scale).toBe(MAX_SCALE);
    // aspect 3 in a 100 x 200 frame: the whole page fits at 200 / 300
    expect(clampView({ scale: 0, x: 0, y: 0 }, vp, 3).scale).toBeCloseTo(2 / 3);
  });
});

describe('minScale', () => {
  it('stops zooming out once the whole image is in view', () => {
    expect(minScale({ w: 100, h: 200 }, 3)).toBeCloseTo(2 / 3); // tall page: until its height fits
    expect(minScale({ w: 100, h: 50 }, 1)).toBe(0.5);
  });

  it('never goes below fit-to-width when the image already fits at scale 1', () => {
    expect(minScale({ w: 100, h: 200 }, 1)).toBe(1);
  });

  it('is 1 before the frame or image size is known', () => {
    expect(minScale({ w: 0, h: 0 }, 1)).toBe(1);
    expect(minScale({ w: 100, h: 100 }, 0)).toBe(1);
  });
});

describe('zoomAt', () => {
  it('keeps the point under the cursor fixed', () => {
    const v = zoomAt({ scale: 1, x: 0, y: 0 }, 2, 40, 60);
    expect(v).toEqual({ scale: 2, x: -40, y: -60 });
    // content point (40, 60) at scale 1 is again under the cursor
    expect(v.x + 40 * v.scale).toBe(40);
    expect(v.y + 60 * v.scale).toBe(60);
  });

  it('stops at the given minimum', () => {
    expect(zoomAt({ scale: 1, x: 0, y: 0 }, 0.1, 0, 0, 0.5).scale).toBe(0.5);
  });

  it('does not move when the scale is already at its limit', () => {
    expect(zoomAt({ scale: MAX_SCALE, x: -10, y: -20 }, 2, 50, 50)).toEqual({
      scale: MAX_SCALE,
      x: -10,
      y: -20,
    });
  });
});

describe('matrix', () => {
  const m: Matrix = [0.99, 0.02, -0.02, 0.99, 90, 140];

  it('apply then invert returns the point', () => {
    const [x, y] = apply(m, 300, 400);
    const [bx, by] = apply(invert(m), x, y);
    expect(bx).toBeCloseTo(300, 6);
    expect(by).toBeCloseTo(400, 6);
  });

  it('a pure translation shifts the point', () => {
    expect(apply([1, 0, 0, 1, 5, 7], 1, 2)).toEqual([6, 9]);
  });
});
