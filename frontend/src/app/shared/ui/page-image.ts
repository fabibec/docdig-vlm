import {
  afterNextRender,
  ChangeDetectionStrategy,
  Component,
  computed,
  DestroyRef,
  type ElementRef,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
  viewChild,
} from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import { lucideMinus, lucidePlus, lucideRotateCcw } from '@ng-icons/lucide';

import { COLUMNS, type ColumnKey, type PageRows } from '../../core/api/api.types';
import { TPipe } from '../../core/i18n/i18n';
import { type CellRect, RECT_CLASS } from './cell-state';
import { SecondScreen } from './second-screen';
import {
  apply,
  clampView,
  invert,
  type Matrix,
  minScale,
  type Size,
  type View,
  zoomAt,
} from './zoom';

export type ImageFrame = 'raw' | 'cropped';
export interface CellRef {
  row: number;
  column: ColumnKey | null;
}

/** A pointer that moves less than this (px) between down and up is a click, not a drag. */
const CLICK_SLOP = 4;
const ZOOM_STEP = 1.25;

interface Overlay {
  w: number;
  h: number;
  /** cropped -> image pixels (SVG `transform`), null on the cropped image itself */
  matrix: Matrix | null;
}

/**
 * A page image (original scan or cropped table) with pan + zoom and the cell highlights on top.
 * Image and SVG overlay share one transformed layer, so highlights stay on their cells at every zoom.
 *
 * - Drag pans; a click without moving picks the cell under the pointer (`cellClick`, when `interactive`).
 * - Ctrl/⌘ + wheel or pinch zooms at the pointer; the wheel scrolls (Shift: sideways).
 * - Keyboard (focused image): + / − zoom, 0 resets, arrow keys pan.
 * - Scale 1 fits the image to the frame width. Changing `activeRow` pans it to a third of the frame height.
 *
 * Geometry is in cropped-image pixels. On the original scan it is mapped through `rows.raw.transform`;
 * without one (table not located on the scan) the original shows no highlights and is not clickable.
 */
@Component({
  selector: 'app-page-image',
  imports: [NgIcon, TPipe],
  providers: [provideIcons({ lucidePlus, lucideMinus, lucideRotateCcw })],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'contents' },
  template: `
    <div #viewport tabindex="0" role="img"
         class="viewer-frame relative touch-none select-none overflow-hidden outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
         [class]="frameClass() + (dragging() ? ' cursor-grabbing' : clickable() ? ' cursor-crosshair' : ' cursor-grab')"
         [style.height.px]="naturalHeight() || null" [attr.aria-label]="'viewer.imageHint' | t"
         (pointerdown)="down($event)" (pointermove)="move($event)" (pointerup)="up($event)"
         (pointercancel)="cancel($event)" (wheel)="wheel($event)" (keydown)="key($event)">
      <div class="absolute left-0 top-0 origin-top-left will-change-transform" [class.transition-transform]="animate()"
           [class.duration-300]="animate()" [style.width.px]="size().w" [style.transform]="transform()">
        <img class="pointer-events-none block w-full" [src]="src()" alt="" draggable="false" (load)="loaded($event)" />
        @if (overlay(); as o) {
          <svg data-overlay class="pointer-events-none absolute inset-0 h-full w-full" [attr.viewBox]="'0 0 ' + o.w + ' ' + o.h"
               preserveAspectRatio="none">
            <g [attr.transform]="o.matrix ? 'matrix(' + o.matrix.join(' ') + ')' : null">
              @for (c of rects(); track c.row + ':' + c.column) {
                <rect [attr.x]="c.x" [attr.y]="c.y" [attr.width]="c.w" [attr.height]="c.h"
                      [attr.class]="rectClass[c.state]" [attr.data-state]="c.state" stroke-width="3" />
              }
              @if (activeRect(); as s) {
                <rect [attr.x]="s.x" [attr.y]="s.y" [attr.width]="s.w" [attr.height]="s.h"
                      class="fill-sky-400/10 stroke-sky-600" data-state="active" stroke-width="4" />
              }
            </g>
          </svg>
        }
      </div>

      <!-- zoom controls: not part of the pan surface -->
      <div class="absolute bottom-3 right-3 z-10 flex flex-col divide-y divide-border overflow-hidden rounded-md border border-border bg-card/95 text-foreground shadow-md backdrop-blur"
           (pointerdown)="$event.stopPropagation()">
        @for (b of buttons; track b.id) {
          <button type="button" class="inline-flex size-8 items-center justify-center transition-colors hover:bg-muted disabled:pointer-events-none disabled:opacity-40"
                  [attr.aria-label]="b.label | t" [attr.title]="b.label | t" (click)="control(b.id)">
            <ng-icon [name]="b.icon" size="1rem" />
          </button>
        }
      </div>
    </div>
  `,
})
export class PageImage {
  private readonly screen = inject(SecondScreen);

  readonly src = input.required<string>();
  readonly frame = input<ImageFrame>('cropped');
  readonly rows = input<PageRows | null>(null);
  /** Highlighted cells in cropped-image pixels. */
  readonly rects = input<CellRect[]>([]);
  readonly activeRow = input<number | null>(null);
  readonly interactive = input(false);
  /** Classes of the frame (height limits, flex fill). */
  readonly frameClass = input('');
  readonly cellClick = output<CellRef>();

  protected readonly rectClass = RECT_CLASS;
  protected readonly buttons = [
    { id: 'reset', icon: 'lucideRotateCcw', label: 'viewer.zoomReset' },
    { id: 'in', icon: 'lucidePlus', label: 'viewer.zoomIn' },
    { id: 'out', icon: 'lucideMinus', label: 'viewer.zoomOut' },
  ] as const;

  private readonly viewport = viewChild.required<ElementRef<HTMLElement>>('viewport');
  protected readonly size = signal<Size>({ w: 0, h: 0 });
  /**
   * Pan + zoom with the offset in frame widths, so a resize (or the move to the second screen) keeps the same
   * part of the image in view. Clamped only for display (`view`), never written back on resize.
   */
  private readonly rel = signal<View>({ scale: 1, x: 0, y: 0 });
  /** height / width of the loaded image (null until it loads). */
  private readonly loadedAspect = signal<number | null>(null);
  protected readonly dragging = signal(false);
  protected readonly animate = signal(false);

  protected readonly overlay = computed<Overlay | null>(() => {
    const r = this.rows();
    if (!r) return null;
    if (this.frame() === 'cropped') return { w: r.width, h: r.height, matrix: null };
    return r.raw ? { w: r.raw.width, h: r.raw.height, matrix: r.raw.transform } : null;
  });
  protected readonly clickable = computed(() => this.interactive() && this.overlay() !== null);
  private readonly aspect = computed(() => {
    const o = this.overlay();
    return this.loadedAspect() ?? (o ? o.h / o.w : 0);
  });
  /** Zooming out stops once the whole image is in view. */
  private readonly minScale = computed(() => minScale(this.size(), this.aspect()));
  /** Frame height that shows the whole image width at scale 1 (CSS caps it). */
  protected readonly naturalHeight = computed(() => Math.round(this.size().w * this.aspect()));
  /** The shown pan + zoom in px. */
  private readonly view = computed(() => {
    const s = this.size(),
      r = this.rel();
    return clampView({ scale: r.scale, x: r.x * s.w, y: r.y * s.w }, s, this.aspect() || 1);
  });
  protected readonly transform = computed(() => {
    const v = this.view();
    return `translate(${v.x}px, ${v.y}px) scale(${v.scale})`;
  });

  protected readonly activeRect = computed(() => {
    const r = this.rows(),
      sel = this.activeRow();
    const row = sel === null ? undefined : r?.rows.find((x) => x.idx === sel);
    if (!r || !row) return null;
    const x0 = r.column_x.ring_no[0],
      x1 = r.column_x.additional_remark[1];
    return { x: x0, y: row.y0, w: x1 - x0, h: row.y1 - row.y0 };
  });

  private pointers = new Map<number, { x: number; y: number }>();
  private gesture: {
    x: number;
    y: number;
    view: View;
    dist?: number;
    moved: boolean;
  } | null = null;
  private resize?: ResizeObserver;
  /** Row the view was last panned to, and whether it still follows it (false once the user pans or zooms). */
  private followKey = '';
  private follow = true;
  private animTimer?: ReturnType<typeof setTimeout>;

  constructor() {
    afterNextRender(() => this.observe());
    // The viewer can be moved into the second-screen window: observe from the element's current window.
    effect(() => {
      this.screen.isOpen();
      untracked(() => setTimeout(() => this.observe()));
    });
    effect(() => {
      this.src();
      untracked(() => this.loadedAspect.set(null));
    });
    // Pan the active row to a third of the frame height (keeps the zoom level). Until the user moves the
    // image, it also follows size changes, e.g. while the second-screen window is still laying out.
    effect(() => {
      const rect = this.activeRect(),
        o = this.overlay(),
        aspect = this.aspect(),
        size = this.size(),
        key = `${this.src()}|${this.activeRow()}`;
      if (!rect || !o || !aspect || !size.w) return;
      untracked(() => {
        const moved = key !== this.followKey;
        if (moved) this.followKey = key;
        else if (!this.follow) return;
        this.follow = true;
        const [, cy] = o.matrix
          ? apply(o.matrix, rect.x + rect.w / 2, rect.y + rect.h / 2)
          : [0, rect.y + rect.h / 2];
        const v = this.view();
        this.setView({ ...v, y: size.h / 3 - (cy / o.w) * size.w * v.scale }, moved);
      });
    });
    inject(DestroyRef).onDestroy(() => {
      this.resize?.disconnect();
      clearTimeout(this.animTimer);
    });
  }

  private observe(): void {
    const el = this.viewport().nativeElement;
    const Observer = el.ownerDocument.defaultView?.ResizeObserver;
    this.resize?.disconnect();
    this.measure();
    if (!Observer) return;
    this.resize = new Observer(() => this.measure());
    this.resize.observe(el);
  }

  private measure(): Size {
    const el = this.viewport().nativeElement;
    const s = { w: el.clientWidth, h: el.clientHeight };
    const cur = this.size();
    if (s.w !== cur.w || s.h !== cur.h) this.size.set(s);
    return s;
  }

  /** Sets the view (px); returns whether it changed. */
  private setView(v: View, animate = false): boolean {
    const size = this.size(),
      next = clampView(v, size, this.aspect() || 1),
      cur = this.view();
    if (next.scale === cur.scale && next.x === cur.x && next.y === cur.y) return false;
    if (animate) {
      clearTimeout(this.animTimer);
      this.animate.set(true);
      this.animTimer = setTimeout(() => this.animate.set(false), 300);
    }
    const w = size.w || 1;
    this.rel.set({ scale: next.scale, x: next.x / w, y: next.y / w });
    return true;
  }

  protected loaded(ev: Event): void {
    const img = ev.target as HTMLImageElement;
    if (img.naturalWidth) this.loadedAspect.set(img.naturalHeight / img.naturalWidth);
    this.measure();
  }

  protected control(id: 'reset' | 'in' | 'out'): void {
    this.follow = false;
    const s = this.measure();
    if (id === 'reset') this.setView({ scale: 1, x: 0, y: 0 }, true);
    else
      this.setView(
        zoomAt(
          this.view(),
          id === 'in' ? ZOOM_STEP : 1 / ZOOM_STEP,
          s.w / 2,
          s.h / 2,
          this.minScale(),
        ),
        true,
      );
  }

  // ---------- pointer: drag pans, two pointers pinch, a click picks a cell ----------

  private local(e: { clientX: number; clientY: number }): { x: number; y: number } {
    const r = this.viewport().nativeElement.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  private startGesture(moved: boolean): void {
    const pts = [...this.pointers.values()];
    if (!pts.length) {
      this.gesture = null;
      return;
    }
    const mid = {
      x: pts.reduce((s, p) => s + p.x, 0) / pts.length,
      y: pts.reduce((s, p) => s + p.y, 0) / pts.length,
    };
    const dist = pts.length > 1 ? Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) : undefined;
    this.gesture = { ...mid, view: this.view(), dist, moved };
  }

  protected down(e: PointerEvent): void {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    this.measure();
    this.viewport().nativeElement.setPointerCapture?.(e.pointerId);
    this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    this.dragging.set(true); // grabbing cursor as soon as the button is down
    this.startGesture(this.pointers.size > 1 || (this.gesture?.moved ?? false));
  }

  protected move(e: PointerEvent): void {
    const g = this.gesture;
    if (!g || !this.pointers.has(e.pointerId)) return;
    this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const pts = [...this.pointers.values()];
    if (pts.length > 1 && g.dist) {
      const dist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y);
      const p = this.local({ clientX: g.x, clientY: g.y });
      g.moved = true;
      this.follow = false;
      this.setView(zoomAt(g.view, dist / g.dist, p.x, p.y, this.minScale()));
      return;
    }
    const dx = e.clientX - g.x,
      dy = e.clientY - g.y;
    if (!g.moved && Math.hypot(dx, dy) < CLICK_SLOP) return;
    g.moved = true;
    this.follow = false;
    this.dragging.set(true);
    this.setView({ ...g.view, x: g.view.x + dx, y: g.view.y + dy });
  }

  protected up(e: PointerEvent): void {
    const click = this.gesture && !this.gesture.moved && this.pointers.size === 1;
    this.pointers.delete(e.pointerId);
    this.startGesture(true);
    if (!this.pointers.size) this.dragging.set(false);
    if (click) this.pick(e);
  }

  protected cancel(e: PointerEvent): void {
    this.pointers.delete(e.pointerId);
    this.startGesture(true);
    if (!this.pointers.size) this.dragging.set(false);
  }

  protected wheel(e: WheelEvent): void {
    const s = this.measure();
    const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? s.h : 1;
    const v = this.view();
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      this.follow = false;
      const p = this.local(e);
      this.setView(zoomAt(v, Math.exp(-e.deltaY * unit * 0.002), p.x, p.y, this.minScale()));
      return;
    }
    let dx = e.deltaX * unit,
      dy = e.deltaY * unit;
    if (e.shiftKey && !dx) [dx, dy] = [dy, 0];
    // At the edge, let the page scroll instead.
    if (this.setView({ ...v, x: v.x - dx, y: v.y - dy })) {
      e.preventDefault();
      this.follow = false;
    }
  }

  protected key(e: KeyboardEvent): void {
    const s = this.measure(),
      v = this.view(),
      step = 60;
    const pan: Record<string, [number, number]> = {
      ArrowUp: [0, step],
      ArrowDown: [0, -step],
      ArrowLeft: [step, 0],
      ArrowRight: [-step, 0],
    };
    this.follow = false;
    if (e.key in pan) {
      const [dx, dy] = pan[e.key];
      this.setView({ ...v, x: v.x + dx, y: v.y + dy });
    } else if (e.key === '+' || e.key === '=') {
      this.setView(zoomAt(v, ZOOM_STEP, s.w / 2, s.h / 2, this.minScale()), true);
    } else if (e.key === '-') {
      this.setView(zoomAt(v, 1 / ZOOM_STEP, s.w / 2, s.h / 2, this.minScale()), true);
    } else if (e.key === '0') {
      this.setView({ scale: 1, x: 0, y: 0 }, true);
    } else return;
    e.preventDefault();
  }

  /** Maps a click to (row, column) through the shown image, the inverse raw transform and the geometry. */
  private pick(e: PointerEvent): void {
    const r = this.rows(),
      o = this.overlay();
    if (!this.interactive() || !r || !o) return;
    const layer = this.viewport().nativeElement.firstElementChild as HTMLElement;
    const box = layer.getBoundingClientRect();
    if (!box.width || !box.height) return;
    const px = ((e.clientX - box.left) / box.width) * o.w,
      py = ((e.clientY - box.top) / box.height) * o.h;
    const [x, y] = o.matrix ? apply(invert(o.matrix), px, py) : [px, py];
    const row = r.rows.find((x0) => y >= x0.y0 && y < x0.y1);
    if (!row) return;
    const column = COLUMNS.find((c) => x >= r.column_x[c][0] && x < r.column_x[c][1]) ?? null;
    this.cellClick.emit({ row: row.idx, column });
  }
}
