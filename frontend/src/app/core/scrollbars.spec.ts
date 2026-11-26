import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { installOverlayScrollbars, needsOverlayScrollbars, SCROLLBAR_HIDE_MS } from './scrollbars';

/** jsdom has no layout: give an element a scroll geometry (300px tall box with 1200px of content). */
function scroller(doc: Document, overflow = 'auto'): HTMLElement {
  const el = doc.createElement('div');
  el.style.overflowY = overflow;
  Object.defineProperties(el, {
    clientHeight: { value: 300 },
    scrollHeight: { value: 1200 },
    clientWidth: { value: 200 },
    scrollWidth: { value: 200 },
  });
  el.getBoundingClientRect = () =>
    ({ top: 100, left: 50, right: 250, bottom: 400, width: 200, height: 300 }) as DOMRect;
  doc.body.append(el);
  return el;
}

describe('installOverlayScrollbars', () => {
  let uninstall: () => void;
  const thumb = (axis: 'x' | 'y') =>
    document.querySelector<HTMLElement>(`.overlay-scrollbar-thumb.${axis}`)!;

  beforeEach(() => {
    vi.useFakeTimers();
    uninstall = installOverlayScrollbars(document);
  });

  afterEach(() => {
    uninstall();
    document.body.replaceChildren();
    vi.useRealTimers();
  });

  it('hides the native scrollbars and adds one thumb per axis', () => {
    expect(document.documentElement.classList).toContain('overlay-scrollbars');
    expect(thumb('y')).toBeTruthy();
    expect(thumb('x')).toBeTruthy();
    expect(thumb('y').classList).not.toContain('visible');
  });

  it('shows the thumb over a scrolling element, sized and placed by the scroll position', () => {
    const el = scroller(document);
    el.scrollTop = 450; // half way: (1200 - 300) / 2
    el.dispatchEvent(new Event('scroll'));
    const t = thumb('y');
    expect(t.classList).toContain('visible');
    expect(t.style.height).toBe('75px'); // 300 * 300 / 1200
    expect(t.style.top).toBe(`${100 + (300 - 75) / 2}px`);
    expect(thumb('x').classList).not.toContain('visible'); // nothing to scroll horizontally
  });

  it('fades out once the element has been still for a moment', () => {
    const el = scroller(document);
    el.dispatchEvent(new Event('scroll'));
    vi.advanceTimersByTime(SCROLLBAR_HIDE_MS - 100);
    el.dispatchEvent(new Event('scroll')); // keeps it visible
    vi.advanceTimersByTime(SCROLLBAR_HIDE_MS - 100);
    expect(thumb('y').classList).toContain('visible');
    vi.advanceTimersByTime(200);
    expect(thumb('y').classList).not.toContain('visible');
  });

  it('ignores elements that do not scroll by themselves', () => {
    const el = scroller(document, 'hidden');
    el.dispatchEvent(new Event('scroll'));
    expect(thumb('y').classList).not.toContain('visible');
  });

  it('dragging the thumb scrolls the element and keeps the thumb visible', () => {
    const el = scroller(document);
    el.dispatchEvent(new Event('scroll'));
    const t = thumb('y');
    Object.defineProperty(t, 'offsetHeight', { value: 75 });
    t.dispatchEvent(new MouseEvent('pointerdown', { clientY: 120, button: 0 }));
    t.dispatchEvent(new MouseEvent('pointermove', { clientY: 145 }));
    expect(el.scrollTop).toBe(100); // 25px of 225px track = 100px of 900px content
    vi.advanceTimersByTime(SCROLLBAR_HIDE_MS * 2);
    expect(t.classList).toContain('visible');
    t.dispatchEvent(new MouseEvent('pointerup'));
    vi.advanceTimersByTime(SCROLLBAR_HIDE_MS + 10);
    expect(t.classList).not.toContain('visible');
  });

  it('removes everything again', () => {
    uninstall();
    expect(document.querySelector('.overlay-scrollbar-thumb')).toBeNull();
    expect(document.documentElement.classList).not.toContain('overlay-scrollbars');
    const el = scroller(document);
    el.dispatchEvent(new Event('scroll'));
    uninstall = () => undefined;
  });
});

describe('needsOverlayScrollbars', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('is true where only ::-webkit-scrollbar styling exists (Chromium, WebKit)', () => {
    vi.stubGlobal('CSS', { supports: (q: string) => q === 'selector(::-webkit-scrollbar)' });
    expect(needsOverlayScrollbars()).toBe(true);
  });

  it('is false in Firefox, which has overlay scrollbars of its own', () => {
    vi.stubGlobal('CSS', { supports: () => false });
    expect(needsOverlayScrollbars()).toBe(false);
  });
});
