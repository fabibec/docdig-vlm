import {
  ChangeDetectionStrategy,
  Component,
  computed,
  type ElementRef,
  effect,
  inject,
  input,
  model,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import {
  lucideCheck,
  lucideColumns,
  lucideScreenShare,
  lucideScreenShareOff,
  lucideTriangleAlert,
} from '@ng-icons/lucide';

import { Api } from '../../core/api/api.service';
import {
  COLUMNS,
  type ColumnKey,
  type FlagOut,
  META_ROW,
  type PageInfo,
  type PageRows,
} from '../../core/api/api.types';
import { metaComplete } from '../../core/api/page-meta';
import { I18n, TPipe } from '../../core/i18n/i18n';
import {
  CELL_CLASS,
  type CellState,
  type CellStateInput,
  cellFlags,
  cellKey,
  cellRects,
  cellState,
  type PageDraft,
} from '../../shared/ui/cell-state';
import { type CellRef, type ImageFrame, PageImage } from '../../shared/ui/page-image';
import { pageOptions } from '../../shared/ui/pipeline-viewer';
import { SecondScreen, SecondScreenSlot } from '../../shared/ui/second-screen';
import { type Segment, Segmented } from '../../shared/ui/segmented';
import { SelectMenu } from '../../shared/ui/select-menu';
import { PageMetaButton } from './page-meta-button';
import { flagText } from './record-editor';

export type { PageDraft } from '../../shared/ui/cell-state';

const SPLIT_ONE = {
  host: 'flex flex-col xl:min-h-0 xl:flex-1',
  grid: 'lg:grid-cols-2 xl:min-h-0 xl:flex-1 xl:grid-rows-[minmax(0,1fr)]',
  pane: 'xl:min-h-0',
  frame: 'xl:max-h-none xl:min-h-0',
  table: 'max-h-[75vh] xl:max-h-none xl:min-h-0',
};
const SPLIT_TWO = {
  host: 'flex flex-col md:min-h-0 md:flex-1',
  grid: 'md:min-h-0 md:flex-1 md:grid-rows-[minmax(0,1fr)]',
  pane: 'md:min-h-0',
  frame: 'md:max-h-none md:min-h-0',
  table: 'max-h-none min-h-0',
};

/**
 * Side-by-side split view for reviewing an entire page:
 * - Slim top bar: Save & next, Skip on the left; Original | Table switch, two-screen and back-to-columns buttons
 *   and the page selector on the right. A status button opens the page metadata (ringer, year, first ring number)
 *   in a modal; Save & next stays disabled until ringer and year are set.
 * - Left pane: original scan or cropped table (pan + zoom) with the cell highlights
 *   (amber = open flag, green = resolved flag, blue = user edited).
 * - Right pane: Editable rendered markdown table with hover tooltips on flagged cells and inline editing.
 *   In two-screen mode it moves to the second screen and the image takes the full width.
 */
@Component({
  selector: 'app-split-review',
  imports: [TPipe, NgIcon, SecondScreenSlot, SelectMenu, PageImage, Segmented, PageMetaButton],
  providers: [
    provideIcons({
      lucideColumns,
      lucideCheck,
      lucideTriangleAlert,
      lucideScreenShare,
      lucideScreenShareOff,
    }),
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '[class]': 'layout().host' },
  template: `
    <!-- Slim Top Bar -->
    <div class="card mb-3 flex shrink-0 flex-wrap items-center gap-2 px-3 py-1.5">
      <button type="button" class="btn-primary" [disabled]="busy() || !metaReady()" (click)="requestSave()"
              [attr.title]="metaReady() ? null : ('meta.required' | t)">
        {{ 'review.save' | t }}
      </button>
      <button type="button" class="btn-outline" [disabled]="busy()" (click)="skipPage()">
        {{ 'review.skip' | t }}
      </button>
      <!-- page metadata: Save & next stays disabled until ringer and year are set -->
      @if (rows(); as r) {
        <app-page-meta-button [slug]="slug()" [page]="r.num" [meta]="r.meta" (saved)="metaSaved.emit()" />
      }

      @if (confirmWarn()) {
        <div class="flex flex-wrap items-center gap-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-1 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-200">
          <ng-icon name="lucideTriangleAlert" size="0.95rem" class="shrink-0 text-amber-600" />
          <span>{{ 'review.unresolvedWarn' | t: { n: unresolvedCount() } }}</span>
          <button type="button" class="rounded bg-amber-600 px-2 py-0.5 font-medium text-white hover:bg-amber-700"
                  [disabled]="busy()" (click)="confirmSave()">
            {{ 'review.saveAnyway' | t }}
          </button>
          <button type="button" class="underline underline-offset-2" (click)="confirmWarn.set(false)">
            {{ 'upload.cancel' | t }}
          </button>
        </div>
      }

      @if (error()) {
        <span class="text-xs text-red-600">{{ 'review.saveFailed' | t }}</span>
      }

      <div class="ml-auto flex items-center gap-2">
        <app-segmented [options]="frames" [(value)]="frame" label="viewer.steps" />
        @let ssLabel = (screen.isOpen() ? 'review.oneScreen' : 'review.secondScreen') | t;
        <button type="button" class="btn-outline w-8 px-0" (click)="screen.toggle()"
                [attr.aria-label]="ssLabel" [attr.title]="ssLabel" [attr.aria-pressed]="screen.isOpen()">
          <ng-icon [name]="screen.isOpen() ? 'lucideScreenShareOff' : 'lucideScreenShare'" size="1.1rem" />
        </button>
        <button type="button" class="btn-outline w-8 px-0" (click)="closeSplit.emit()"
                [attr.aria-label]="'review.columnView' | t" [attr.title]="'review.columnView' | t">
          <ng-icon name="lucideColumns" size="1.1rem" />
        </button>
        <div class="flex items-center gap-2 text-sm text-muted-foreground">
          {{ 'viewer.page' | t }}
          <app-select-menu [options]="pageOptions()" [value]="page()" (valueChange)="changePage($event!)"
                           [label]="'viewer.page' | t" align="end" />
        </div>
      </div>
    </div>

    <!-- Split Panes -->
    @let l = layout();
    <div class="grid gap-4" [class]="l.grid">
      <!-- Left: Cropped table image -->
      <section class="card flex min-w-0 flex-col p-3" [class]="l.pane">
        <app-page-image [src]="api.artifactUrl(slug(), frame(), page())" [frame]="frame()" [rows]="rows()"
                        [rects]="rects()" [activeRow]="activeRow()" [interactive]="true" [frameClass]="l.frame"
                        (cellClick)="focusCell($event)" />
      </section>

      <!-- Right: Interactive Rendered Markdown Table -->
      <section *appSecondScreen="'main'" class="card flex min-h-0 min-w-0 flex-1 flex-col p-3">
        @if (rows(); as r) {
          <div #tableWrap class="overflow-auto overscroll-contain rounded-md border border-border" [class]="l.table">
            <table class="w-full border-collapse text-sm">
              <thead class="sticky top-0 z-20 bg-muted">
                <tr>
                  <th class="p-2 text-right text-xs text-muted-foreground">#</th>
                  @for (c of columns; track c) {
                    <th class="whitespace-nowrap p-2 text-left font-medium" [class]="colWidthClass(c)">{{ 'col.' + c | t }}</th>
                  }
                </tr>
              </thead>
              <tbody>
                @for (row of r.rows; track row.idx) {
                  <tr class="border-t border-border"
                      [class.bg-muted/40]="activeRow() === row.idx">
                    <td class="p-2 text-right text-xs text-muted-foreground">{{ row.idx }}</td>
                    @for (c of columns; track c) {
                      @let state = cellState(row.idx, c);
                      @let cFlags = cellFlags(row.idx, c);
                      @let val = cellValue(row.idx, c);
                      <td class="group relative p-0 align-middle transition-colors"
                          [class]="cellClass[state] + ' ' + colWidthClass(c)" [attr.data-state]="state">
                        <div class="inline-grid w-full items-center">
                          <span class="invisible col-start-1 row-start-1 whitespace-pre px-2 py-1.5 text-sm" aria-hidden="true">{{ val || ' ' }}&#8203;</span>
                          <input [id]="'split-cell-' + row.idx + '-' + c"
                                 class="col-start-1 row-start-1 w-full min-w-0 bg-transparent px-2 py-1.5 text-sm outline-none focus:bg-primary/5 focus:ring-2 focus:ring-inset focus:ring-ring"
                                 [value]="val"
                                 [attr.aria-label]="('col.' + c | t) + ' #' + row.idx"
                                 (focus)="onCellFocus(row.idx)"
                                 (input)="onCellInput(row.idx, c, $event)"
                                 (keydown.enter)="$event.preventDefault(); onCellEnter(row.idx, c)" />
                        </div>

                        @if (cFlags.length > 0) {
                          <div class="pointer-events-none hidden absolute z-30 w-64 rounded-md border border-border bg-popover p-2.5 text-xs text-popover-foreground shadow-lg group-hover:pointer-events-auto group-hover:block group-focus-within:pointer-events-auto group-focus-within:block"
                               [class]="popoverPosClass(row.idx, r.rows.length, c)">
                            @for (f of cFlags; track f.id) {
                              <div class="mb-1.5 last:mb-0">
                                <div class="flex items-start justify-between gap-2">
                                  <p class="font-medium">
                                    <span class="mr-1 rounded bg-muted px-1 py-0.5 text-[0.65rem] uppercase tracking-wide">{{ 'source.' + f.source | t }}</span>
                                    {{ text(f) }}
                                  </p>
                                  @if (state === 'open') {
                                    <button type="button"
                                            class="inline-flex size-5 shrink-0 items-center justify-center rounded bg-emerald-600 text-white hover:bg-emerald-700"
                                            [attr.title]="'review.resolveCell' | t"
                                            [attr.aria-label]="'review.resolveCell' | t"
                                            (click)="markResolved(row.idx, c)">
                                      <ng-icon name="lucideCheck" size="0.75rem" />
                                    </button>
                                  }
                                </div>
                                @if (f.source === 'llm' && (f.params['value'] !== undefined || f.confidence !== null)) {
                                  <p class="mt-0.5 text-[0.7rem] text-muted-foreground">
                                    @if (f.params['value'] !== undefined) { {{ 'review.read' | t: { value: f.params['value'] } }} }
                                    @if (f.confidence !== null) { · {{ 'review.confidence' | t: { pct: pct(f.confidence) } }} }
                                  </p>
                                }
                                @if (f.suggestion) {
                                  <button type="button"
                                          class="mt-1 font-medium text-primary underline underline-offset-2"
                                          (click)="applySuggestion(row.idx, c, f.suggestion)">
                                    {{ 'review.suggestion' | t }} „{{ f.suggestion }}“
                                  </button>
                                }
                              </div>
                            }
                          </div>
                        }
                      </td>
                    }
                  </tr>
                }
              </tbody>
            </table>
          </div>
        } @else {
          <p class="text-sm text-muted-foreground">{{ 'viewer.notReady' | t }}</p>
        }
      </section>
    </div>
  `,
})
export class SplitReview {
  protected api = inject(Api);
  private i18n = inject(I18n);
  protected readonly screen = inject(SecondScreen);

  readonly slug = input.required<string>();
  readonly pages = input.required<PageInfo[]>();
  readonly rows = input<PageRows | null>(null);
  readonly flags = input<FlagOut[]>([]);
  readonly busy = input(false);
  readonly error = input(false);
  readonly page = model.required<number>();

  closeSplit = output<void>();
  savePage = output<PageDraft>();
  /** The page metadata was saved in the modal: the parent reloads. */
  metaSaved = output<void>();
  skip = output<void>();

  protected columns = COLUMNS;
  protected readonly cellClass = CELL_CLASS;
  protected readonly frames: Segment<ImageFrame>[] = [
    { value: 'raw', label: 'viewer.frameOriginal' },
    { value: 'cropped', label: 'viewer.frameTable' },
  ];
  /** Which image the left pane shows. */
  protected readonly frame = signal<ImageFrame>('cropped');
  /** Like ReviewPage: two screens fill each window from md; the table on the second screen always fills it. */
  protected readonly layout = computed(() => (this.screen.isOpen() ? SPLIT_TWO : SPLIT_ONE));
  protected readonly pageOptions = computed(() => pageOptions(this.pages()));
  protected readonly draft = signal<PageDraft>({});
  /** Cells whose flags were explicitly confirmed/edited in the current session (`${row}:${col}`). */
  protected readonly resolvedKeys = signal<Set<string>>(new Set());
  protected readonly activeRow = signal<number | null>(null);
  protected readonly confirmWarn = signal(false);

  private readonly tableWrap = viewChild<ElementRef<HTMLElement>>('tableWrap');

  /** The page has a ringer and year (required before it can be saved). */
  protected readonly metaReady = computed(() => metaComplete(this.rows()?.meta));

  /** Flags on the current page. */
  protected readonly pageFlags = computed(() => this.flags().filter((f) => f.page === this.page()));

  /** Count of open row flags on the current page that have not been resolved locally yet. */
  protected readonly unresolvedCount = computed(() => {
    const resolved = this.resolvedKeys();
    return this.pageFlags().filter((f) => {
      if (f.resolved || f.row === META_ROW) return false;
      if (f.column) return !resolved.has(`${f.row}:${f.column}`);
      return !COLUMNS.some((c) => resolved.has(`${f.row}:${c}`));
    }).length;
  });

  private readonly stateInput = computed<CellStateInput | null>(() => {
    const r = this.rows();
    return r
      ? { rows: r, flags: this.pageFlags(), draft: this.draft(), confirmed: this.resolvedKeys() }
      : null;
  });
  protected readonly rects = computed(() => {
    const input = this.stateInput();
    return input ? cellRects(input) : [];
  });

  constructor() {
    // Reset local draft & warning when switching page or document.
    effect(() => {
      this.slug();
      this.page();
      this.draft.set({});
      this.resolvedKeys.set(new Set());
      this.confirmWarn.set(false);
    });
  }

  protected cellFlags(rowIdx: number, col: ColumnKey): FlagOut[] {
    return cellFlags(this.pageFlags(), rowIdx, col);
  }

  protected cellValue(rowIdx: number, col: ColumnKey): string {
    const d = this.draft()[rowIdx]?.[col];
    if (d !== undefined) return d;
    return this.rows()?.rows.find((r) => r.idx === rowIdx)?.values[col] ?? '';
  }

  protected cellState(rowIdx: number, col: ColumnKey): CellState {
    const input = this.stateInput();
    return input ? cellState(input, rowIdx, col) : 'none';
  }

  protected colWidthClass(col: ColumnKey): string {
    switch (col) {
      case 'species':
        return 'min-w-[11rem]';
      case 'ring_no':
        return 'min-w-[6.5rem]';
      case 'additional_remark':
        return 'min-w-[8rem]';
      case 'sex':
      case 'age':
        return 'min-w-[3.25rem]';
      default:
        return 'min-w-[4.5rem]';
    }
  }

  protected popoverPosClass(rowIdx: number, totalRows: number, col: ColumnKey): string {
    const vPos = rowIdx <= 2 && totalRows > 2 ? 'top-full mt-1' : 'bottom-full mb-1';
    const hPos =
      col === 'additional_remark' || col === 'weight_g' || col === 'wing_length_mm'
        ? 'right-0'
        : 'left-0';
    return `${vPos} ${hPos}`;
  }

  protected onCellFocus(rowIdx: number): void {
    this.activeRow.set(rowIdx);
  }

  protected onCellInput(rowIdx: number, col: ColumnKey, ev: Event): void {
    const value = (ev.target as HTMLInputElement).value;
    this.setCellDraft(rowIdx, col, value);
  }

  private setCellDraft(rowIdx: number, col: ColumnKey, value: string): void {
    this.draft.update((d) => ({
      ...d,
      [rowIdx]: { ...(d[rowIdx] ?? {}), [col]: value },
    }));
    if (this.cellFlags(rowIdx, col).length > 0) {
      this.markResolved(rowIdx, col);
    }
  }

  protected onCellEnter(rowIdx: number, col: ColumnKey): void {
    if (this.cellFlags(rowIdx, col).length > 0) {
      this.markResolved(rowIdx, col);
    }
  }

  protected markResolved(rowIdx: number, col: ColumnKey): void {
    this.resolvedKeys.update((set) => {
      const next = new Set(set);
      next.add(cellKey(rowIdx, col));
      return next;
    });
    if (this.unresolvedCount() === 0) {
      this.confirmWarn.set(false);
    }
  }

  protected applySuggestion(rowIdx: number, col: ColumnKey, suggestion: string): void {
    this.setCellDraft(rowIdx, col, suggestion);
    this.markResolved(rowIdx, col);
  }

  /** A click on the image focuses that cell in the table (first column for a click on the row number). */
  protected focusCell(cell: CellRef): void {
    const col = cell.column ?? COLUMNS[0];
    this.activeRow.set(cell.row);
    const inputEl = this.tableWrap()?.nativeElement.querySelector<HTMLInputElement>(
      `#split-cell-${cell.row}-${col}`,
    );
    inputEl?.focus();
    inputEl?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  protected changePage(num: number): void {
    this.page.set(num);
  }

  protected requestSave(): void {
    if (!this.metaReady()) return;
    if (this.unresolvedCount() > 0) {
      this.confirmWarn.set(true);
      return;
    }
    this.confirmSave();
  }

  protected confirmSave(): void {
    if (!this.metaReady()) return;
    this.confirmWarn.set(false);
    this.savePage.emit(this.draft());
  }

  protected skipPage(): void {
    this.draft.set({});
    this.resolvedKeys.set(new Set());
    this.confirmWarn.set(false);
    this.skip.emit();
  }

  protected text(f: FlagOut): string {
    return flagText(this.i18n, f);
  }

  protected pct(c: number): number {
    return Math.round(c * 100);
  }
}
