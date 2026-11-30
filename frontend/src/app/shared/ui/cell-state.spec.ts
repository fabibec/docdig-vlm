import { describe, expect, it } from 'vitest';

import { COLUMNS, type ColumnKey, type FlagOut, type PageRows } from '../../core/api/api.types';
import { type CellStateInput, cellRects, cellState } from './cell-state';

function flag(over: Partial<FlagOut>): FlagOut {
  return {
    id: 1,
    page: 1,
    row: 1,
    column: 'species',
    source: 'llm',
    severity: 'warning',
    code: null,
    params: {},
    message: 'unclear',
    suggestion: null,
    confidence: null,
    resolved: false,
    ...over,
  };
}

function rows(corrected: ColumnKey[] = []): PageRows {
  const empty = Object.fromEntries(COLUMNS.map((c) => [c, ''])) as Record<ColumnKey, string>;
  const column_x = Object.fromEntries(COLUMNS.map((c, i) => [c, [i * 10, i * 10 + 10]])) as Record<
    ColumnKey,
    [number, number]
  >;
  return {
    num: 1,
    width: 90,
    height: 20,
    columns: COLUMNS,
    column_x,
    raw: null,
    meta: { ringer: 'Test Ringer', year: 1990, first_ring_no: null },
    rows: [
      { idx: 1, y0: 0, y1: 10, values: { ...empty, species: 'Amsl' }, corrected: [] },
      { idx: 2, y0: 10, y1: 20, values: { ...empty, sex: 'M' }, corrected },
    ],
  };
}

describe('cellState', () => {
  const base = (over: Partial<CellStateInput> = {}): CellStateInput => ({
    rows: rows(),
    flags: [],
    ...over,
  });

  it('is none for an untouched cell', () => {
    expect(cellState(base(), 1, 'species')).toBe('none');
  });

  it('is open for an open flag and resolved once the backend resolved it', () => {
    expect(cellState(base({ flags: [flag({})] }), 1, 'species')).toBe('open');
    expect(cellState(base({ flags: [flag({ resolved: true })] }), 1, 'species')).toBe('resolved');
  });

  it('a flagged cell turns resolved when edited or confirmed', () => {
    const flags = [flag({})];
    expect(cellState(base({ flags, draft: { 1: { species: 'Amsel' } } }), 1, 'species')).toBe(
      'resolved',
    );
    expect(cellState(base({ flags, confirmed: new Set(['1:species']) }), 1, 'species')).toBe(
      'resolved',
    );
  });

  it('a draft equal to the machine value (ignoring spaces) is no change', () => {
    expect(cellState(base({ draft: { 1: { species: ' Amsl ' } } }), 1, 'species')).toBe('none');
  });

  it('an unflagged edit or a saved correction is edited', () => {
    expect(cellState(base({ draft: { 1: { age: '3' } } }), 1, 'age')).toBe('edited');
    expect(cellState(base({ rows: rows(['sex']) }), 2, 'sex')).toBe('edited');
  });

  it('a whole-row flag covers every cell of its row', () => {
    const flags = [flag({ column: null })];
    expect(cellState(base({ flags }), 1, 'age')).toBe('open');
    expect(cellState(base({ flags }), 2, 'age')).toBe('none');
  });
});

describe('cellRects', () => {
  it('returns one rectangle per highlighted cell in cropped pixels', () => {
    const rects = cellRects({
      rows: rows(['sex']),
      flags: [flag({ column: 'ring_no' })],
    });
    expect(rects).toEqual([
      { row: 1, column: 'ring_no', state: 'open', x: 0, y: 0, w: 10, h: 10 },
      {
        row: 2,
        column: 'sex',
        state: 'edited',
        x: COLUMNS.indexOf('sex') * 10,
        y: 10,
        w: 10,
        h: 10,
      },
    ]);
  });
});
