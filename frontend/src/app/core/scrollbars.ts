/** How long a thumb stays visible after the last scroll, hover or drag. */
export const SCROLLBAR_HIDE_MS = 900;
/** Distance from a scroll area's right/bottom edge in which the pointer reveals the thumb (px). */
const EDGE_PX = 14;
const MIN_THUMB_PX = 24;

type Axis = 'y' | 'x';

/**
 * Whether this browser needs the drawn overlay scrollbars. Firefox draws thin overlay scrollbars itself
 * (`scrollbar-width`/`scrollbar-color` in `styles.css`). Chromium and WebKit have no way to get overlay
 * scrollbars from CSS (`overflow: overlay` is an alias of `auto` since Chrome 114, and sizing
 * `::-webkit-scrollbar` forces classic, space-taking scrollbars), so there the native ones are hidden and
 * `installOverlayScrollbars` draws its own.
 */
export function needsOverlayScrollbars(): boolean {
  return globalThis.CSS?.supports?.('selector(::-webkit-scrollbar)') ?? false;
}

/**
 * Firefox-like overlay scrollbars for one document (the main window and the second-screen popup each get
 * their own): one floating thumb per axis, shown over whatever element scrolls, while it scrolls, while the
 * pointer is near its scrollable edge, or while the thumb is hovered or dragged. Content keeps its full
 * width because the native scrollbars are hidden (`html.overlay-scrollbars` in `styles.css`).
 *
 * Returns a function that removes everything again.
 */
export function installOverlayScrollbars(doc: Document): () => void {
  const view = doc.defaultView;
  if (!view) return () => undefined;
  doc.documentElement.classList.add('overlay-scrollbars');

  const thumbs = { y: makeThumb(doc, 'y'), x: makeThumb(doc, 'x') };
  const state: Record<Axis, ThumbState> = {
    y: { el: null, drag: false, hover: false },
    x: { el: null, drag: false, hover: false },
  };

  const scrollable = (el: Element, axis: Axis): boolean => {
    const s = view.getComputedStyle(el);
    const overflow = axis === 'y' ? s.overflowY : s.overflowX;
    if (overflow !== 'auto' && overflow !== 'scroll' && el !== doc.scrollingElement) return false;
    return axis === 'y'
      ? el.scrollHeight > el.clientHeight + 1
      : el.scrollWidth > el.clientWidth + 1;
  };

  /** Position and size the thumb of `axis` for `el`; false if `el` does not scroll on that axis. */
  const place = (axis: Axis, el: Element): boolean => {
    if (!scrollable(el, axis)) return false;
    const root = el === doc.scrollingElement;
    const r = root
      ? { top: 0, left: 0, width: view.innerWidth, height: view.innerHeight }
      : el.getBoundingClientRect();
    const top = r.top + (root ? 0 : el.clientTop),
      left = r.left + (root ? 0 : el.clientLeft);
    const t = thumbs[axis];
    if (axis === 'y') {
      const track = el.clientHeight,
        len = Math.max(MIN_THUMB_PX, (track * track) / el.scrollHeight);
      const pos = ((track - len) * el.scrollTop) / (el.scrollHeight - track);
      t.style.top = `${top + pos}px`;
      t.style.left = `${left + el.clientWidth - t.offsetWidth - 2}px`;
      t.style.height = `${len}px`;
    } else {
      const track = el.clientWidth,
        len = Math.max(MIN_THUMB_PX, (track * track) / el.scrollWidth);
      const pos = ((track - len) * el.scrollLeft) / (el.scrollWidth - track);
      t.style.left = `${left + pos}px`;
      t.style.top = `${top + el.clientHeight - t.offsetHeight - 2}px`;
      t.style.width = `${len}px`;
    }
    return true;
  };

  const show = (axis: Axis, el: Element) => {
    const st = state[axis];
    if (st.el !== el && (st.drag || st.hover)) return; // keep the one being dragged or hovered
    if (!place(axis, el)) return;
    st.el = el;
    thumbs[axis].classList.add('visible');
    clearTimeout(st.timer);
    st.timer = setTimeout(() => hide(axis), SCROLLBAR_HIDE_MS);
  };
  const hide = (axis: Axis) => {
    if (state[axis].drag || state[axis].hover) return;
    thumbs[axis].classList.remove('visible');
  };

  const onScroll = (e: Event) => {
    const el = e.target === doc ? doc.scrollingElement : (e.target as Element | null);
    if (!el?.getBoundingClientRect) return;
    show('y', el);
    show('x', el);
  };

  // Reveal near the scrollable edge, like Firefox. Only one check per animation frame.
  let pending = false,
    lastMove: PointerEvent | null = null;
  const onMove = (e: PointerEvent) => {
    lastMove = e;
    if (pending || e.pointerType === 'touch') return;
    pending = true;
    view.requestAnimationFrame(() => {
      pending = false;
      const ev = lastMove;
      if (!ev) return;
      for (let el = ev.target as Element | null; el && el.nodeType === 1; el = el.parentElement) {
        if (el === thumbs.x || el === thumbs.y) return;
        const r = el.getBoundingClientRect();
        if (scrollable(el, 'y') && ev.clientX >= r.right - EDGE_PX && ev.clientX <= r.right) {
          show('y', el);
          return;
        }
        if (scrollable(el, 'x') && ev.clientY >= r.bottom - EDGE_PX && ev.clientY <= r.bottom) {
          show('x', el);
          return;
        }
      }
    });
  };

  const stopDrag = (['y', 'x'] as const).map((axis) =>
    enableDrag(thumbs[axis], axis, state[axis], show),
  );

  doc.addEventListener('scroll', onScroll, { capture: true, passive: true });
  doc.addEventListener('pointermove', onMove, { passive: true });
  return () => {
    doc.removeEventListener('scroll', onScroll, { capture: true });
    doc.removeEventListener('pointermove', onMove);
    for (const stop of stopDrag) stop();
    for (const axis of ['y', 'x'] as const) clearTimeout(state[axis].timer);
    thumbs.x.remove();
    thumbs.y.remove();
    doc.documentElement.classList.remove('overlay-scrollbars');
  };
}

interface ThumbState {
  el: Element | null;
  timer?: ReturnType<typeof setTimeout>;
  drag: boolean;
  hover: boolean;
}

function makeThumb(doc: Document, axis: Axis): HTMLElement {
  const t = doc.createElement('div');
  t.className = `overlay-scrollbar-thumb ${axis}`;
  t.setAttribute('aria-hidden', 'true');
  doc.body.append(t);
  return t;
}

/** Dragging a thumb scrolls its element. Dragging or hovering keeps the thumb visible. */
function enableDrag(
  thumb: HTMLElement,
  axis: Axis,
  st: ThumbState,
  show: (axis: Axis, el: Element) => void,
): () => void {
  let start = 0,
    startScroll = 0;
  const onDown = (e: PointerEvent) => {
    const el = st.el;
    if (!el || e.button !== 0) return;
    e.preventDefault();
    st.drag = true;
    start = axis === 'y' ? e.clientY : e.clientX;
    startScroll = axis === 'y' ? el.scrollTop : el.scrollLeft;
    thumb.setPointerCapture?.(e.pointerId);
    thumb.classList.add('active');
  };
  const onMove = (e: PointerEvent) => {
    const el = st.el;
    if (!st.drag || !el) return;
    const track = axis === 'y' ? el.clientHeight : el.clientWidth,
      total = axis === 'y' ? el.scrollHeight : el.scrollWidth,
      len = axis === 'y' ? thumb.offsetHeight : thumb.offsetWidth;
    const ratio = (total - track) / Math.max(1, track - len);
    const delta = ((axis === 'y' ? e.clientY : e.clientX) - start) * ratio;
    if (axis === 'y') el.scrollTop = startScroll + delta;
    else el.scrollLeft = startScroll + delta;
  };
  const restartTimer = () => {
    if (st.el) show(axis, st.el);
  };
  const onUp = () => {
    if (!st.drag) return;
    st.drag = false;
    thumb.classList.remove('active');
    restartTimer();
  };
  const onEnter = () => {
    if (!st.el || !thumb.classList.contains('visible')) return;
    st.hover = true;
  };
  const onLeave = () => {
    if (!st.hover) return;
    st.hover = false;
    restartTimer();
  };
  thumb.addEventListener('pointerdown', onDown);
  thumb.addEventListener('pointermove', onMove);
  thumb.addEventListener('pointerup', onUp);
  thumb.addEventListener('pointercancel', onUp);
  thumb.addEventListener('pointerenter', onEnter);
  thumb.addEventListener('pointerleave', onLeave);
  return () => {
    thumb.removeEventListener('pointerdown', onDown);
    thumb.removeEventListener('pointermove', onMove);
    thumb.removeEventListener('pointerup', onUp);
    thumb.removeEventListener('pointercancel', onUp);
    thumb.removeEventListener('pointerenter', onEnter);
    thumb.removeEventListener('pointerleave', onLeave);
  };
}
