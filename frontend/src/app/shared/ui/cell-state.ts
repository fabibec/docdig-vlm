import { COLUMNS, type ColumnKey, type FlagOut, type PageRows } from '../../core/api/api.types';

/** Unsaved edits of one page: row idx -> column -> value. */
export type PageDraft = Record<number, Partial<Record<ColumnKey, string>>>;

/**
 * Highlight of one cell, shared by the column view and the split view:
 * `open` = open flag (amber), `resolved` = flag resolved or answered by an edit (green),
 * `edited` = changed by a reviewer without a flag (blue).
 */
export type CellState = 'none' | 'open' | 'resolved' | 'edited';

export interface CellStateInput {
  rows: PageRows;
  /** Flags of this page (open and resolved). A flag without a column covers the whole row. */
  flags: readonly FlagOut[];
  draft?: PageDraft;
  /** Cells confirmed in this session without editing (`${row}:${column}`). */
  confirmed?: ReadonlySet<string>;
}

export interface CellRect {
  row: number;
  column: ColumnKey;
  state: Exclude<CellState, 'none'>;
  x: number;
  y: number;
  w: number;
  h: number;
}

export const cellKey = (row: number, column: ColumnKey) => `${row}:${column}`;

export function cellFlags(flags: readonly FlagOut[], row: number, column: ColumnKey): FlagOut[] {
  return flags.filter((f) => f.row === row && (f.column === column || f.column === null));
}

export function cellState(input: CellStateInput, row: number, column: ColumnKey): CellState {
  const flags = cellFlags(input.flags, row, column);
  const rowOut = input.rows.rows.find((r) => r.idx === row);
  const draftValue = input.draft?.[row]?.[column];
  const changed =
    draftValue !== undefined &&
    rowOut !== undefined &&
    draftValue.trim() !== (rowOut.values[column] ?? '');
  if (flags.length) {
    const confirmed = input.confirmed?.has(cellKey(row, column)) ?? false;
    return flags.every((f) => f.resolved) || confirmed || changed ? 'resolved' : 'open';
  }
  return changed || rowOut?.corrected.includes(column) ? 'edited' : 'none';
}

/** Rectangles (cropped-image pixels) of every highlighted cell on the page. */
export function cellRects(input: CellStateInput): CellRect[] {
  const r = input.rows,
    out: CellRect[] = [];
  for (const row of r.rows) {
    for (const column of COLUMNS) {
      const state = cellState(input, row.idx, column);
      if (state === 'none') continue;
      const [x0, x1] = r.column_x[column];
      out.push({ row: row.idx, column, state, x: x0, y: row.y0, w: x1 - x0, h: row.y1 - row.y0 });
    }
  }
  return out;
}

/** Background of a highlighted table cell. */
export const CELL_CLASS: Record<CellState, string> = {
  none: 'hover:bg-muted/50',
  open: 'bg-amber-100 shadow-[inset_0_-2px_#b9770e] dark:bg-amber-900/40',
  resolved: 'bg-emerald-100 shadow-[inset_0_-2px_#10b981] dark:bg-emerald-900/40',
  edited: 'bg-sky-100 shadow-[inset_0_-2px_#0284c7] dark:bg-sky-900/40',
};

/** Fill + stroke of a highlighted cell in the SVG overlay. */
export const RECT_CLASS: Record<CellRect['state'], string> = {
  open: 'fill-amber-400/25 stroke-amber-600',
  resolved: 'fill-emerald-400/25 stroke-emerald-600',
  edited: 'fill-sky-400/25 stroke-sky-600',
};
