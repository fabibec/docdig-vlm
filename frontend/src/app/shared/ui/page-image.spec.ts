import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { beforeEach, describe, expect, it } from 'vitest';

import { COLUMNS, type ColumnKey, type PageRows } from '../../core/api/api.types';
import { I18n } from '../../core/i18n/i18n';
import type { CellRect } from './cell-state';
import { type CellRef, PageImage } from './page-image';

function rows(raw: PageRows['raw'] = null): PageRows {
  const empty = Object.fromEntries(COLUMNS.map((c) => [c, ''])) as Record<ColumnKey, string>;
  const column_x = Object.fromEntries(COLUMNS.map((c, i) => [c, [i * 10, i * 10 + 10]])) as Record<
    ColumnKey,
    [number, number]
  >;
  return {
    num: 1,
    width: 90,
    height: 30,
    columns: COLUMNS,
    column_x,
    raw,
    meta: { ringer: 'Test Ringer', year: 1990, first_ring_no: null },
    rows: [1, 2, 3].map((idx) => ({
      idx,
      y0: (idx - 1) * 10,
      y1: idx * 10,
      values: empty,
      corrected: [],
    })),
  };
}

/** jsdom has no layout and no PointerEvent: a MouseEvent with a pointerId does the job. */
function pointer(type: string, x: number, y: number): MouseEvent {
  const ev = new MouseEvent(type, { clientX: x, clientY: y, bubbles: true, button: 0 });
  Object.defineProperty(ev, 'pointerId', { value: 1 });
  return ev;
}

describe('PageImage', () => {
  let fixture: ComponentFixture<PageImage>;
  let clicks: CellRef[];
  let t: I18n['t'];

  const el = () => fixture.nativeElement as HTMLElement;
  const viewport = () => el().querySelector<HTMLElement>('[role="img"]')!;
  const layer = () => viewport().firstElementChild as HTMLElement;
  /** Vertical pan in px. */
  const ty = () => Number(/translate\([^,]+, (-?[\d.e-]+)px\)/.exec(layer().style.transform)![1]);
  const states = () =>
    [...el().querySelectorAll('svg[data-overlay] rect')]
      .map((r) => r.getAttribute('data-state'))
      .sort();

  function setup(inputs: Record<string, unknown>) {
    fixture = TestBed.createComponent(PageImage);
    for (const [k, v] of Object.entries(inputs)) fixture.componentRef.setInput(k, v);
    clicks = [];
    fixture.componentInstance.cellClick.subscribe((c) => clicks.push(c));
    fixture.detectChanges();
    // fake layout: a 90 x 30 px frame showing the 90 x 30 px image at scale 1
    Object.defineProperty(viewport(), 'clientWidth', { value: 90, configurable: true });
    Object.defineProperty(viewport(), 'clientHeight', { value: 30, configurable: true });
    viewport().getBoundingClientRect = () => new DOMRect(0, 0, 90, 30);
    layer().getBoundingClientRect = () => new DOMRect(0, 0, 90, 30);
    fixture.componentInstance['measure']();
    fixture.detectChanges();
  }

  function click(x: number, y: number) {
    viewport().dispatchEvent(pointer('pointerdown', x, y));
    viewport().dispatchEvent(pointer('pointerup', x, y));
    fixture.detectChanges();
  }

  beforeEach(() => {
    TestBed.configureTestingModule({});
    const i18n = TestBed.inject(I18n);
    t = i18n.t.bind(i18n);
  });

  const rects: CellRect[] = [
    { row: 1, column: 'ring_no', state: 'open', x: 0, y: 0, w: 10, h: 10 },
    { row: 2, column: 'species', state: 'edited', x: 10, y: 10, w: 10, h: 10 },
  ];

  it('draws the highlights and the active row on the cropped table', () => {
    setup({ src: '/img', rows: rows(), rects, activeRow: 3 });
    expect(states()).toEqual(['active', 'edited', 'open']);
    expect(el().querySelector('svg[data-overlay]')!.getAttribute('viewBox')).toBe('0 0 90 30');
    expect(el().querySelector('svg[data-overlay] g')!.getAttribute('transform')).toBeNull();
  });

  it('maps the highlights onto the original scan through the raw transform', () => {
    const raw = { width: 300, height: 400, transform: [1, 0, 0, 1, 50, 60] as const };
    setup({
      src: '/img',
      frame: 'raw',
      rows: rows({ ...raw, transform: [...raw.transform] }),
      rects,
    });
    expect(el().querySelector('svg[data-overlay]')!.getAttribute('viewBox')).toBe('0 0 300 400');
    expect(el().querySelector('svg[data-overlay] g')!.getAttribute('transform')).toBe(
      'matrix(1 0 0 1 50 60)',
    );
    expect(states()).toEqual(['edited', 'open']);
  });

  it('shows the original without highlights when the table was not located on it', () => {
    setup({ src: '/img', frame: 'raw', rows: rows(null), rects, interactive: true });
    expect(el().querySelector('svg[data-overlay]')).toBeNull();
    click(15, 15);
    expect(clicks).toEqual([]);
  });

  it('a click picks the cell under the pointer', () => {
    setup({ src: '/img', rows: rows(), interactive: true });
    click(15, 25);
    expect(clicks).toEqual([{ row: 3, column: 'species' }]);
  });

  it('a click on the original is mapped back to the table cell', () => {
    // the 90 x 30 crop sits at (30, 60) on a 300 x 400 scan; the frame shows the scan at 90 x 120 px
    const raw = {
      width: 300,
      height: 400,
      transform: [1, 0, 0, 1, 30, 60] as [1, 0, 0, 1, 30, 60],
    };
    setup({ src: '/img', frame: 'raw', rows: rows(raw), interactive: true });
    layer().getBoundingClientRect = () => new DOMRect(0, 0, 90, 120);
    // scan pixel (30 + 15, 60 + 15) = crop pixel (15, 15) = cell (row 2, species)
    click((45 / 300) * 90, (75 / 400) * 120);
    expect(clicks).toEqual([{ row: 2, column: 'species' }]);
  });

  it('shows the grabbing cursor as soon as the button is pressed', () => {
    setup({ src: '/img', rows: rows(), interactive: true });
    expect(viewport().className).toContain('cursor-crosshair');
    viewport().dispatchEvent(pointer('pointerdown', 10, 10));
    fixture.detectChanges();
    expect(viewport().className).toContain('cursor-grabbing');
    viewport().dispatchEvent(pointer('pointerup', 10, 10));
    fixture.detectChanges();
    expect(viewport().className).not.toContain('cursor-grabbing');
  });

  it('dragging pans the image and does not pick a cell', () => {
    setup({ src: '/img', rows: rows(), interactive: true });
    fixture.componentInstance['rel'].set({ scale: 2, x: 0, y: 0 });
    viewport().dispatchEvent(pointer('pointerdown', 50, 20));
    viewport().dispatchEvent(pointer('pointermove', 30, 10));
    viewport().dispatchEvent(pointer('pointerup', 30, 10));
    fixture.detectChanges();
    expect(clicks).toEqual([]);
    expect(layer().style.transform).toBe('translate(-20px, -10px) scale(2)');
  });

  it('is not clickable unless interactive', () => {
    setup({ src: '/img', rows: rows() });
    click(15, 25);
    expect(clicks).toEqual([]);
  });

  it('zooms with the buttons and resets to fit the width', () => {
    setup({ src: '/img', rows: rows() });
    const button = (label: string) =>
      el().querySelector<HTMLButtonElement>(`button[aria-label="${t(label)}"]`)!;
    button('viewer.zoomIn').click();
    fixture.detectChanges();
    expect(layer().style.transform).toContain('scale(1.25)');
    button('viewer.zoomReset').click();
    fixture.detectChanges();
    expect(layer().style.transform).toBe('translate(0px, 0px) scale(1)');
  });

  it('Ctrl + wheel zooms at the pointer, the plain wheel does not zoom', () => {
    setup({ src: '/img', rows: rows() });
    const wheel = (ctrlKey: boolean) => {
      const ev = new WheelEvent('wheel', {
        deltaY: -100,
        clientX: 0,
        clientY: 0,
        ctrlKey,
        cancelable: true,
      });
      viewport().dispatchEvent(ev);
      fixture.detectChanges();
      return ev;
    };
    const plain = wheel(false);
    expect(plain.defaultPrevented).toBe(false); // nothing to scroll: the page scrolls instead
    expect(layer().style.transform).toContain('scale(1)');
    const zoom = wheel(true);
    expect(zoom.defaultPrevented).toBe(true);
    expect(layer().style.transform).toMatch(/scale\(1\.2\d*\)/);
  });

  it('keyboard: + zooms, 0 resets', () => {
    setup({ src: '/img', rows: rows() });
    const key = (k: string) => {
      viewport().dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true }));
      fixture.detectChanges();
    };
    key('+');
    expect(layer().style.transform).toContain('scale(1.25)');
    key('0');
    expect(layer().style.transform).toContain('scale(1)');
  });

  it('keeps the same part of the image in view when the frame is resized', () => {
    setup({ src: '/img', rows: rows() });
    fixture.componentInstance['rel'].set({ scale: 2, x: -0.5, y: -0.25 });
    fixture.detectChanges();
    expect(layer().style.transform).toBe('translate(-45px, -22.5px) scale(2)');
    Object.defineProperty(viewport(), 'clientWidth', { value: 180, configurable: true });
    Object.defineProperty(viewport(), 'clientHeight', { value: 60, configurable: true });
    fixture.componentInstance['measure']();
    fixture.detectChanges();
    expect(layer().style.transform).toBe('translate(-90px, -45px) scale(2)');
  });

  it('pans the active row to a third of the frame and follows resizes until the user moves the image', () => {
    // a 90 x 300 px tall table (30 rows of 10 px) in a 90 x 30 px frame
    const tall = rows();
    tall.height = 300;
    tall.rows = Array.from({ length: 30 }, (_, i) => ({
      ...tall.rows[0],
      idx: i + 1,
      y0: i * 10,
      y1: i * 10 + 10,
    }));
    setup({ src: '/img', rows: tall, activeRow: 20 });
    // row 20 centre = 195 px; a third of the frame = 10 px
    expect(ty()).toBeCloseTo(-185);

    Object.defineProperty(viewport(), 'clientHeight', { value: 60, configurable: true });
    fixture.componentInstance['measure']();
    fixture.detectChanges();
    expect(ty()).toBeCloseTo(-175);

    viewport().dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
    fixture.detectChanges();
    expect(ty()).toBeCloseTo(-235);
    Object.defineProperty(viewport(), 'clientHeight', { value: 30, configurable: true });
    fixture.componentInstance['measure']();
    fixture.detectChanges();
    expect(ty()).toBeCloseTo(-235);
  });

  it('every control has an accessible name', () => {
    setup({ src: '/img', rows: rows() });
    const labels = [...el().querySelectorAll('button')].map((b) => b.getAttribute('aria-label'));
    expect(labels).toEqual([t('viewer.zoomReset'), t('viewer.zoomIn'), t('viewer.zoomOut')]);
    expect(viewport().getAttribute('aria-label')).toBe(t('viewer.imageHint'));
  });
});
