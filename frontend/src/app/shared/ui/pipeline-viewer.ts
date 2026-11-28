import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
  model,
  output,
  signal,
} from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import {
  lucideCheck,
  lucideCopy,
  lucideScreenShare,
  lucideScreenShareOff,
  lucideSquareSplitHorizontal,
} from '@ng-icons/lucide';

import { Api } from '../../core/api/api.service';
import {
  COLUMNS,
  type ColumnKey,
  type FlagOut,
  type PageInfo,
  type PageRows,
} from '../../core/api/api.types';
import { I18n, TPipe } from '../../core/i18n/i18n';
import {
  CELL_CLASS,
  type CellStateInput,
  cellRects,
  cellState,
  type PageDraft,
} from './cell-state';
import { toMarkdown } from './markdown';
import { type CellRef, PageImage } from './page-image';
import { type Segment, Segmented } from './segmented';
import { SelectMenu, type SelectOption } from './select-menu';

export type { CellRef } from './page-image';
export type ViewerStep = 'raw' | 'cropped' | 'processed';

/**
 * The 3-step view (original page / detected table / extracted result) for one document.
 * The parent owns the data and the selection; `draft` holds unsaved edits, shown on top of `rows`.
 * Cells are coloured like in the split view: amber = open flag, green = resolved, blue = edited.
 */
@Component({
  selector: 'app-pipeline-viewer',
  imports: [TPipe, NgIcon, SelectMenu, PageImage, Segmented],
  providers: [
    provideIcons({
      lucideCopy,
      lucideCheck,
      lucideSquareSplitHorizontal,
      lucideScreenShare,
      lucideScreenShareOff,
    }),
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '[class]': 'hostCls()' },
  template: `
    <div class="mb-3 flex shrink-0 flex-wrap items-center gap-2">
      <app-segmented [options]="steps" [(value)]="step" label="viewer.steps" />
      @if (interactive() || pages().length > 1) {
        <div class="ml-auto flex items-center gap-2">
          @if (interactive()) {
            @let ssLabel = (secondScreen() ? 'review.oneScreen' : 'review.secondScreen') | t;
            <button type="button" class="btn-outline w-8 px-0" (click)="toggleSecondScreen.emit()"
                    [attr.aria-label]="ssLabel" [attr.title]="ssLabel" [attr.aria-pressed]="secondScreen()">
              <ng-icon [name]="secondScreen() ? 'lucideScreenShareOff' : 'lucideScreenShare'" size="1.1rem" />
            </button>
            <button type="button" class="btn-outline w-8 px-0" (click)="openSplit.emit()"
                    [attr.aria-label]="'review.splitView' | t" [attr.title]="'review.splitView' | t">
              <ng-icon name="lucideSquareSplitHorizontal" size="1.1rem" />
            </button>
          }
          <div class="flex items-center gap-2 text-sm text-muted-foreground">
            {{ 'viewer.page' | t }}
            <app-select-menu [options]="pageOptions()" [value]="page()" (valueChange)="page.set($event!)"
                             [label]="'viewer.page' | t" align="end" />
          </div>
        </div>
      }
    </div>

    @switch (step()) {
      @case ('processed') {
        <div class="mb-2 flex shrink-0 items-center gap-2">
          <app-segmented [options]="modes" [(value)]="mode" />
          @if (mode() === 'markdown') {
            <button class="btn-outline ml-auto" (click)="copy()">
              <ng-icon [name]="copied() ? 'lucideCheck' : 'lucideCopy'" />
              {{ (copied() ? 'viewer.copied' : 'viewer.copy') | t }}
            </button>
          }
        </div>
        @if (shown(); as r) {
          @if (mode() === 'rendered') {
            <div class="max-h-[70vh] overflow-auto rounded-md border border-border" [class]="fillCls()">
              <table class="w-full min-w-[640px] text-sm">
                <thead class="sticky top-0 bg-muted">
                  <tr>
                    <th class="p-2 text-right text-xs text-muted-foreground">#</th>
                    @for (c of columns; track c) { <th class="p-2 text-left font-medium">{{ 'col.' + c | t }}</th> }
                  </tr>
                </thead>
                <tbody>
                  @for (row of r.rows; track row.idx) {
                    <tr class="border-t border-border" [class.bg-sky-50]="row.idx === selectedRow()"
                        [class.dark:bg-sky-950]="row.idx === selectedRow()" [class.cursor-pointer]="interactive()">
                      <td class="p-2 text-right text-xs text-muted-foreground" (click)="emitCell(row.idx, null)">{{ row.idx }}</td>
                      @for (c of columns; track c) {
                        @let state = stateOf(row.idx, c);
                        <td class="p-2" [class]="cellClass[state]" [attr.data-state]="state"
                            (click)="emitCell(row.idx, c)">{{ row.values[c] }}</td>
                      }
                    </tr>
                  }
                </tbody>
              </table>
            </div>
          } @else {
            <pre class="max-h-[70vh] overflow-auto rounded-md border border-border bg-muted p-3 text-xs" [class]="fillCls()">{{ markdown() }}</pre>
          }
        } @else {
          <p class="text-sm text-muted-foreground">{{ 'viewer.notReady' | t }}</p>
        }
      }
      @default {
        @let frame = step() === 'raw' ? 'raw' : 'cropped';
        <app-page-image [src]="api.artifactUrl(slug(), frame, page())" [frame]="frame" [rows]="rows()"
                        [rects]="rects()" [activeRow]="selectedRow()" [interactive]="interactive()"
                        [frameClass]="fillCls()" (cellClick)="emitCell($event.row, $event.column)" />
      }
    }
  `,
})
export class PipelineViewer {
  protected api = inject(Api);
  private i18n = inject(I18n);

  readonly slug = input.required<string>();
  readonly pages = input.required<PageInfo[]>();
  readonly rows = input<PageRows | null>(null);
  readonly selectedRow = input<number | null>(null);
  /** Flags of the shown page (open and resolved). */
  readonly flags = input<FlagOut[]>([]);
  /** Unsaved edits, shown on top of `rows` and coloured. */
  readonly draft = input<PageDraft>({});
  readonly page = model.required<number>();
  protected readonly pageOptions = computed(() => pageOptions(this.pages()));
  readonly step = model<ViewerStep>('raw');
  /** Rows/cells can be clicked (review page). Emits for every row, flagged or not. */
  readonly interactive = input(false);
  /** Fill the parent's height: from xl on, always (e.g. on the second screen), or never. */
  readonly fill = input<'xl' | 'always' | false>(false);
  cellClick = output<CellRef>();
  /** Whether the viewer currently lives on the second screen (only changes the toggle's icon/label). */
  readonly secondScreen = input(false);
  openSplit = output<void>();
  toggleSecondScreen = output<void>();

  protected readonly steps: Segment<ViewerStep>[] = [
    { value: 'raw', label: 'viewer.original' },
    { value: 'cropped', label: 'viewer.table' },
    { value: 'processed', label: 'viewer.result' },
  ];
  protected readonly modes: Segment<'rendered' | 'markdown'>[] = [
    { value: 'rendered', label: 'viewer.rendered' },
    { value: 'markdown', label: 'viewer.markdown' },
  ];
  protected readonly cellClass = CELL_CLASS;
  protected columns = COLUMNS;
  protected readonly mode = signal<'rendered' | 'markdown'>('rendered');
  protected readonly copied = signal(false);
  protected readonly hostCls = computed(() =>
    this.fill() === 'always'
      ? 'flex min-h-0 flex-1 flex-col'
      : this.fill() === 'xl'
        ? 'flex flex-col xl:min-h-0 xl:flex-1'
        : 'block',
  );
  protected readonly fillCls = computed(() =>
    this.fill() === 'always'
      ? 'max-h-none min-h-0 flex-1'
      : this.fill() === 'xl'
        ? 'xl:max-h-none xl:min-h-0 xl:flex-1'
        : '',
  );

  private readonly stateInput = computed<CellStateInput | null>(() => {
    const r = this.rows();
    return r
      ? { rows: r, flags: this.flags().filter((f) => f.page === r.num), draft: this.draft() }
      : null;
  });
  protected readonly rects = computed(() => {
    const input = this.stateInput();
    return input ? cellRects(input) : [];
  });
  /** `rows` with the unsaved edits applied. */
  protected readonly shown = computed<PageRows | null>(() => {
    const r = this.rows(),
      draft = this.draft();
    if (!r || !Object.keys(draft).length) return r;
    return {
      ...r,
      rows: r.rows.map((row) =>
        draft[row.idx] ? { ...row, values: { ...row.values, ...draft[row.idx] } } : row,
      ),
    };
  });

  protected readonly markdown = computed(() => {
    const r = this.shown();
    if (!r) return '';
    const labels = Object.fromEntries(COLUMNS.map((c) => [c, this.i18n.t(`col.${c}`)])) as Record<
      ColumnKey,
      string
    >;
    return toMarkdown(r.rows, labels);
  });

  protected stateOf(row: number, column: ColumnKey) {
    const input = this.stateInput();
    return input ? cellState(input, row, column) : 'none';
  }

  protected emitCell(row: number, column: ColumnKey | null): void {
    if (this.interactive()) this.cellClick.emit({ row, column });
  }

  protected async copy(): Promise<void> {
    await navigator.clipboard?.writeText(this.markdown());
    this.copied.set(true);
    setTimeout(() => this.copied.set(false), 1500);
  }
}

/** Page picker entries: "3" or "3 (2)" when the page has open flags. */
export function pageOptions(pages: PageInfo[]): SelectOption<number>[] {
  return pages.map((p) => ({
    value: p.num,
    label: p.open_flags ? `${p.num} (${p.open_flags})` : `${p.num}`,
  }));
}
