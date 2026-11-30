import { httpResource } from '@angular/common/http';
import {
  ChangeDetectionStrategy,
  Component,
  computed,
  DestroyRef,
  effect,
  inject,
  input,
  linkedSignal,
  signal,
  untracked,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { NgIcon, provideIcons } from '@ng-icons/core';
import { lucideCircleCheck, lucideIdCard, lucideScreenShareOff } from '@ng-icons/lucide';
import { concatMap, debounceTime, filter, type Observable, of } from 'rxjs';

import { Api } from '../../core/api/api.service';
import {
  type ColumnKey,
  type DocDetail,
  type FlagOut,
  META_ROW,
  type PageMeta,
  type PageMetaUpdate,
  type PageRows,
  type ReviewQueue,
} from '../../core/api/api.types';
import { I18n, TPipe } from '../../core/i18n/i18n';
import { errorKey } from '../../core/net/connection';
import { Realtime } from '../../core/realtime/realtime.service';
import type { PageDraft } from '../../shared/ui/cell-state';
import { EmptyState } from '../../shared/ui/empty-state';
import { type CellRef, PipelineViewer, type ViewerStep } from '../../shared/ui/pipeline-viewer';
import { SecondScreen, SecondScreenSlot } from '../../shared/ui/second-screen';
import { SelectMenu, type SelectOption } from '../../shared/ui/select-menu';
import { PageMetaButton } from './page-meta-button';
import { PageMetaForm } from './page-meta-form';
import { flagText, type NoteDraft, RecordEditor, type ReviewRecord } from './record-editor';
import { SplitReview } from './split-review';

type Draft = Partial<Record<ColumnKey, string>>;

/** What the last "Save & next" changed, so it can be undone. */
interface LastSave {
  slug: string;
  page: number;
  row?: number;
  before?: Draft;
  beforePage?: PageDraft;
  flagIds: number[];
}

const UNDO_MS = 10_000;

const ONE_SCREEN = {
  host: 'flex flex-col xl:min-h-0 xl:flex-1 xl:basis-0',
  grid: 'md:grid-cols-[minmax(0,340px)_minmax(0,1fr)] xl:min-h-0 xl:flex-1 xl:grid-cols-[260px_340px_minmax(0,1fr)] xl:grid-rows-[minmax(0,1fr)]',
  wrap: 'flex flex-col gap-4 xl:contents',
  records: 'xl:min-h-0',
  list: 'max-h-[40vh] xl:max-h-none xl:min-h-0 xl:flex-1',
  editor: 'xl:min-h-0 xl:overflow-y-auto',
};
const TWO_SCREENS = {
  host: 'flex flex-col md:min-h-0 md:flex-1 md:basis-0',
  grid: 'md:min-h-0 md:flex-1 md:grid-cols-[minmax(0,280px)_minmax(0,1fr)] md:grid-rows-[minmax(0,1fr)] xl:grid-cols-[320px_minmax(0,1fr)]',
  wrap: 'contents',
  records: 'md:min-h-0',
  list: 'max-h-[40vh] md:max-h-none md:min-h-0 md:flex-1',
  editor: 'md:min-h-0 md:overflow-y-auto',
};

/**
 * Review queue for `/review` (all), `/review/batch/:batchSlug` and `/review/file/:docSlug`.
 * Files come oldest first from the backend; within a file the flagged records are worked through in order.
 * Any other row can be picked in the viewer to correct it or attach a reviewer note (a flag with source=user).
 */
@Component({
  selector: 'app-review-page',
  imports: [
    TPipe,
    RouterLink,
    NgIcon,
    EmptyState,
    PipelineViewer,
    RecordEditor,
    SplitReview,
    SecondScreenSlot,
    SelectMenu,
    PageMetaForm,
    PageMetaButton,
  ],
  providers: [provideIcons({ lucideCircleCheck, lucideIdCard, lucideScreenShareOff })],
  changeDetection: ChangeDetectionStrategy.OnPush,
  // xl: fill exactly the space below the top bar (no page scroll); every column scrolls on its own.
  host: { '[class]': 'layout().host' },
  template: `
    @if (queue.hasValue()) {
      @let q = queue.value();
      @if (!slug()) {
        <app-empty-state icon="lucideCircleCheck" tone="text-green-600" size="4rem"
                         [title]="'review.doneTitle' | t" [text]="'review.doneText' | t">
          <a routerLink="/" class="btn-outline">{{ 'review.backHome' | t }}</a>
        </app-empty-state>
      } @else {
        <!-- page header: moves to the second screen together with the viewer / recognised table -->
        <div *appSecondScreen="'header'" class="mb-4 flex shrink-0 flex-wrap items-center gap-x-6 gap-y-2">
          @if (q.scope === 'all') {
            <div class="flex min-w-0 items-center gap-2 text-sm">
              <span class="text-muted-foreground">{{ 'review.batch' | t }}</span>
              <app-select-menu class="max-w-[20rem]" [options]="batchOptions()" [value]="currentBatch()" (valueChange)="pickBatch($event)"
                               [label]="'review.batch' | t" />
            </div>
          }
          @if (q.scope !== 'doc') {
            <div class="flex min-w-0 items-center gap-2 text-sm">
              <span class="text-muted-foreground">{{ 'review.file' | t }}</span>
              <app-select-menu class="max-w-[24rem]" [options]="fileOptions()" [value]="slug()" (valueChange)="chosen.set($event)"
                               [label]="'review.file' | t" />
            </div>
          } @else if (detail.hasValue()) {
            <h1 class="truncate text-lg font-semibold">{{ detail.value().filename }}</h1>
          }
          <span class="flex-1"></span>
          <div class="flex gap-4 text-sm">
            <span><b class="text-base">{{ q.files_left }}</b> <span class="text-muted-foreground"> {{ (q.files_left === 1 ? 'review.fileLeftOne' : 'review.filesLeft') | t }}</span></span>
            <span><b class="text-base">{{ q.flags_left }}</b> <span class="text-muted-foreground"> {{ (q.flags_left === 1 ? 'review.flagLeftOne' : 'review.flagsLeft') | t }}</span></span>
          </div>
        </div>

        @if (splitMode()) {
          @if (detail.hasValue()) {
            <app-split-review [slug]="slug()!" [pages]="detail.value().pages" [rows]="rows.hasValue() ? rows.value() : null"
                              [flags]="flags.hasValue() ? flags.value() : []" [busy]="busy()" [error]="saveError()"
                              [(page)]="page" (closeSplit)="splitMode.set(false)"
                              (savePage)="savePage($event)" (metaSaved)="metaSaved()" (skip)="skipPage()" />
          }
        } @else {
          @let two = screen.isOpen();
          @let l = layout();
          <div class="grid gap-4" [class]="l.grid">
            <div class="min-w-0" [class]="l.wrap">
              <!-- flagged records -->
              <section class="card flex flex-col p-3" [class]="l.records">
                <div class="mb-2 flex items-center gap-2">
                  <h2 class="font-semibold">{{ 'review.records' | t }}</h2>
                  <span class="ml-auto"></span>
                  <app-page-meta-button [slug]="slug()!" [page]="page()" [meta]="pageMeta(page())" [compact]="true"
                                        (saved)="metaSaved()" />
                  @if (two) {
                    <button type="button" class="btn-outline w-8 px-0" (click)="screen.close()"
                            [attr.aria-label]="'review.oneScreen' | t" [attr.title]="'review.oneScreen' | t">
                      <ng-icon name="lucideScreenShareOff" size="1rem" />
                    </button>
                  }
                </div>
                <div class="overflow-y-auto overflow-x-hidden pr-2" [class]="l.list">
                  @for (g of byPage(); track g.page) {
                    <h3 class="sticky top-0 bg-card py-1 text-xs font-medium uppercase text-muted-foreground">
                      {{ 'review.page' | t: { n: g.page } }}
                    </h3>
                    @for (r of g.records; track r.key) {
                      <button class="mb-1 w-full rounded-md border px-2 py-1.5 text-left text-sm transition-colors"
                              [class]="r.key === selected()?.key ? 'border-primary bg-primary/10' : 'border-transparent hover:bg-muted'"
                              (click)="select(r)">
                        @if (r.row === metaRow) {
                          <div class="flex items-center gap-2" data-meta-record>
                            <ng-icon name="lucideIdCard" size="0.9rem" class="text-muted-foreground" />
                            <span class="truncate font-medium">{{ 'meta.title' | t }}</span>
                          </div>
                          <p class="truncate text-xs text-muted-foreground">{{ 'meta.missing' | t }}</p>
                        } @else {
                          <div class="flex items-center gap-2">
                            <span class="text-muted-foreground">#{{ r.row }}</span>
                            <span class="truncate font-medium">{{ species(r) }}</span>
                            <span class="ml-auto flex shrink-0 items-center gap-1">
                              @if (hasNote(r)) { <span class="size-2 rounded-full bg-sky-500" [attr.title]="'source.user' | t"></span> }
                              @if (r.flags.length > 1) {
                                <span class="rounded-full bg-amber-100 px-1.5 text-xs text-amber-800 dark:bg-amber-900/50 dark:text-amber-300">
                                  {{ r.flags.length }}
                                </span>
                              }
                            </span>
                          </div>
                          <p class="truncate text-xs text-muted-foreground">{{ summary(r) }}</p>
                        }
                      </button>
                    }
                  } @empty {
                    <div class="flex flex-col items-center gap-2 py-6 text-center">
                      <ng-icon name="lucideCircleCheck" size="2rem" class="text-green-600" />
                      <p class="text-sm font-medium">{{ 'review.doneTitle' | t }}</p>
                    </div>
                  }
                  <p class="mt-2 text-xs text-muted-foreground">{{ 'review.clickHint' | t }}</p>
                </div>
              </section>

              <!-- editor -->
              <section class="card p-4" [class]="l.editor">
                @if (selected(); as rec) {
                  @if (rec.row === metaRow) {
                    <p class="mb-2 text-sm text-muted-foreground">{{ 'review.page' | t: { n: rec.page } }}</p>
                    <app-page-meta-form [meta]="pageMeta(rec.page)" [busy]="busy()" [error]="metaError()"
                                        (save)="saveMeta(rec.page, $event, rec)" />
                  } @else {
                    <app-record-editor [record]="rec" [values]="editorValues()" [busy]="busy()" [error]="saveError()"
                                       [(noteColumn)]="noteColumn" [(noteOpen)]="noteOpen"
                                       (changed)="edit($event.column, $event.value)" (save)="save()" (skip)="skip()"
                                       (addNote)="addNote(rec, $event)" (deleteNote)="deleteNote($event)" />
                  }
                } @else {
                  <p class="text-sm text-muted-foreground">{{ 'review.clickHint' | t }}</p>
                }
              </section>
            </div>

            <!-- viewer -->
            <section *appSecondScreen="'main'" class="card flex min-h-0 min-w-0 flex-1 flex-col p-4">
              @if (detail.hasValue()) {
                <app-pipeline-viewer [slug]="slug()!" [pages]="detail.value().pages" [rows]="rows.hasValue() ? rows.value() : null"
                                     [interactive]="true" [flags]="flags.hasValue() ? flags.value() : []" [draft]="viewDraft()"
                                     [fill]="two ? 'always' : 'xl'"
                                     [selectedRow]="selected()?.page === page() ? selected()!.row : null"
                                     [(page)]="page" [(step)]="step"
                                     [secondScreen]="screen.isOpen()" (toggleSecondScreen)="screen.toggle()"
                                     (cellClick)="pick($event)" (openSplit)="splitMode.set(true)" />
              }
            </section>
          </div>
        }
      }
    } @else if (queue.error()) {
      <app-empty-state icon="lucideTriangleAlert" [title]="'common.error' | t" [text]="errorKey(queue.error()) | t">
        <button class="btn-outline" (click)="queue.reload()">{{ 'common.retry' | t }}</button>
      </app-empty-state>
    } @else {
      <p class="text-sm text-muted-foreground">{{ 'common.loading' | t }}</p>
    }

    <!-- undo bar -->
    @if (lastSave(); as ls) {
      <div class="fixed bottom-4 left-1/2 z-40 flex -translate-x-1/2 items-center gap-4 rounded-lg bg-foreground px-4 py-2 text-sm text-background shadow-lg">
        {{ (ls.row !== undefined ? 'review.saved' : 'review.pageSaved') | t: { n: ls.row ?? ls.page } }}
        <button class="font-semibold underline underline-offset-2" [disabled]="busy()" (click)="undo()">{{ 'review.undo' | t }}</button>
      </div>
    }
    @if (screen.blocked()) {
      <button type="button" class="fixed bottom-4 right-4 z-40 rounded-lg bg-destructive px-4 py-2 text-left text-sm text-white shadow-lg"
              (click)="screen.blocked.set(false)">{{ 'review.popupBlocked' | t }}</button>
    }
    @if (actionError()) {
      <div class="fixed bottom-4 right-4 z-40 rounded-lg bg-destructive px-4 py-2 text-sm text-white shadow-lg">{{ 'review.actionFailed' | t }}</div>
    }
  `,
})
export class ReviewPage {
  private api = inject(Api);
  private i18n = inject(I18n);
  /** Two-screen mode: page header + viewer (or the split view's table) live in a popup window. */
  protected readonly screen = inject(SecondScreen);
  protected readonly errorKey = errorKey;
  protected readonly metaRow = META_ROW;

  // route params (withComponentInputBinding)
  readonly batchSlug = input<string>();
  readonly docSlug = input<string>();

  protected queue = httpResource<ReviewQueue>(() =>
    this.api.reviewUrl({ batch: this.batchSlug(), doc: this.docSlug() }),
  );

  /** File picked in the selector; falls back to the oldest file in the queue. A single-file route always shows its file. */
  protected readonly chosen = signal<string | null>(null);
  protected readonly slug = computed(() => {
    if (this.docSlug()) return this.docSlug()!;
    if (!this.queue.hasValue()) return null;
    const docs = this.queue.value().docs;
    return docs.find((d) => d.slug === this.chosen())?.slug ?? docs[0]?.slug ?? null;
  });

  /**
   * Layout classes. One screen: fills the viewport from xl. Two screens: each window has less on it,
   * so it fills the viewport from md (e.g. two windows side by side on one monitor).
   */
  protected readonly layout = computed(() => (this.screen.isOpen() ? TWO_SCREENS : ONE_SCREEN));

  /** Batch of the current file (the "all" scope picks the batch first, then a file of it). */
  protected readonly currentBatch = computed(() => {
    if (!this.queue.hasValue()) return null;
    return this.queue.value().docs.find((d) => d.slug === this.slug())?.batch_slug ?? null;
  });
  /** Batches in queue order: "name (open flags)". */
  protected readonly batchOptions = computed<SelectOption<string>[]>(() => {
    const out = new Map<string, { name: string; flags: number }>();
    for (const d of this.queue.hasValue() ? this.queue.value().docs : []) {
      const b = out.get(d.batch_slug) ?? { name: d.batch_name, flags: 0 };
      b.flags += d.open_flags;
      out.set(d.batch_slug, b);
    }
    return [...out].map(([value, b]) => ({ value, label: `${b.name} (${b.flags})` }));
  });
  /** Files of the current batch ("all" scope) or of the whole queue. */
  protected readonly fileOptions = computed<SelectOption<string>[]>(() => {
    if (!this.queue.hasValue()) return [];
    const q = this.queue.value(),
      batch = this.currentBatch();
    return q.docs
      .filter((d) => q.scope !== 'all' || d.batch_slug === batch)
      .map((d) => ({ value: d.slug, label: `${d.filename} (${d.open_flags})` }));
  });

  protected detail = httpResource<DocDetail>(() =>
    this.slug() ? this.api.docUrl(this.slug()!) : undefined,
  );
  protected flags = httpResource<FlagOut[]>(() =>
    this.slug() ? this.api.allFlagsUrl(this.slug()!) : undefined,
  );
  protected readonly splitMode = signal(false);

  protected readonly records = computed<ReviewRecord[]>(() => {
    const map = new Map<string, ReviewRecord>();
    for (const f of this.flags.hasValue() ? this.flags.value() : []) {
      if (f.resolved) continue;
      const key = `${f.page}:${f.row}`;
      if (!map.has(key)) map.set(key, { key, page: f.page, row: f.row, flags: [] });
      map.get(key)!.flags.push(f);
    }
    return [...map.values()];
  });
  protected readonly byPage = computed(() => {
    const groups: { page: number; records: ReviewRecord[] }[] = [];
    for (const r of this.records()) {
      if (groups.at(-1)?.page !== r.page) groups.push({ page: r.page, records: [] });
      groups.at(-1)!.records.push(r);
    }
    return groups;
  });

  private readonly selectedKey = signal<string | null>(null);
  /** Row picked in the viewer that has no open flags. */
  private readonly picked = signal<ReviewRecord | null>(null);
  protected readonly selected = computed(() => {
    const key = this.selectedKey();
    return (
      this.records().find((r) => r.key === key) ??
      (this.picked()?.key === key ? this.picked() : null)
    );
  });

  protected readonly page = linkedSignal<number>(() => (this.slug() ? 1 : 1));
  protected readonly step = signal<ViewerStep>('cropped');
  protected rows = httpResource<PageRows>(() =>
    this.slug() ? this.api.rowsUrl(this.slug()!, this.page()) : undefined,
  );

  /** Unsaved edits of the selected record; merged into the viewer rows for a live step-3 preview. */
  protected readonly draft = signal<Draft>({});
  protected readonly busy = signal(false);
  protected readonly saveError = signal(false);
  protected readonly metaError = signal(false);
  protected readonly actionError = signal(false);
  protected readonly noteColumn = signal<ColumnKey | null>(null);
  protected readonly noteOpen = signal(false);
  protected readonly lastSave = signal<LastSave | null>(null);
  private undoTimer?: ReturnType<typeof setTimeout>;

  private readonly selectedRowValues = computed(() => {
    const sel = this.selected();
    if (!sel || !this.rows.hasValue() || this.rows.value().num !== sel.page) return null;
    return this.rows.value().rows.find((r) => r.idx === sel.row)?.values ?? null;
  });
  protected readonly editorValues = computed<Draft>(() => ({
    ...(this.selectedRowValues() ?? {}),
    ...this.draft(),
  }));

  /** Unsaved edits of the selected record as a page draft: coloured and shown live in the viewer. */
  protected readonly viewDraft = computed<PageDraft>(() => {
    const sel = this.selected(),
      draft = this.draft();
    return sel && sel.page === this.page() && Object.keys(draft).length ? { [sel.row]: draft } : {};
  });

  constructor() {
    // Keep a valid selection: when records (re)load and nothing valid is selected, take the first one.
    effect(() => {
      const recs = this.records();
      untracked(() => {
        if (recs.length && !this.selected()) this.select(recs[0]);
      });
    });

    // Live updates (other tabs, finished processing): refresh queue + current file.
    // Filter before debouncing, one stream per action: a burst must not drop the event we care about.
    const rt = inject(Realtime),
      events$ = rt.events$,
      destroyRef = inject(DestroyRef);
    // Missed events while the socket was down: refetch everything shown.
    rt.reconnected$.pipe(takeUntilDestroyed(destroyRef)).subscribe(() => {
      this.queue.reload();
      if (!this.busy()) this.reloadDoc();
    });
    events$
      .pipe(
        filter((e) => e.type === 'review.pending'),
        debounceTime(500),
        takeUntilDestroyed(destroyRef),
      )
      .subscribe(() => this.queue.reload());
    events$
      .pipe(
        filter((e) => e.type === 'doc.status' && e.doc.slug === this.slug()),
        debounceTime(500),
        takeUntilDestroyed(destroyRef),
      )
      .subscribe(() => {
        if (!this.busy()) this.reloadDoc();
      });
    inject(DestroyRef).onDestroy(() => {
      clearTimeout(this.undoTimer);
      this.screen.close();
    });
  }

  /** Switch to the first file of another batch. */
  protected pickBatch(batch: string | null): void {
    const first = this.queue.hasValue()
      ? this.queue.value().docs.find((d) => d.batch_slug === batch)
      : undefined;
    if (first) this.chosen.set(first.slug);
  }

  protected select(r: ReviewRecord, column: ColumnKey | null = null): void {
    this.selectedKey.set(r.key);
    this.draft.set({});
    this.saveError.set(false);
    this.metaError.set(false);
    this.noteColumn.set(column);
    this.noteOpen.set(false);
    this.page.set(r.page);
    // Show the record on an image: the original stays if it is open, the result table switches to step 2.
    if (this.step() === 'processed') this.step.set('cropped');
  }

  /** Click on any row/cell in the viewer: open its record, or an empty one for unflagged rows. */
  protected pick(cell: CellRef): void {
    const page = this.page(),
      key = `${page}:${cell.row}`;
    const existing = this.records().find((r) => r.key === key);
    if (existing) {
      if (existing.key !== this.selectedKey()) this.select(existing, cell.column);
      else this.noteColumn.set(cell.column);
      return;
    }
    this.picked.set({ key, page, row: cell.row, flags: [] });
    this.select(this.picked()!, cell.column);
  }

  protected edit(column: ColumnKey, value: string): void {
    this.draft.update((d) => ({ ...d, [column]: value }));
  }

  private nextAfter(current: ReviewRecord): ReviewRecord | null {
    const recs = this.records(),
      i = recs.findIndex((r) => r.key === current.key);
    return recs[i + 1] ?? recs.find((r) => r.key !== current.key) ?? null;
  }

  protected skip(): void {
    const cur = this.selected();
    const next = cur && this.nextAfter(cur);
    if (next) this.select(next);
  }

  private nextPageAfter(currentPage: number): number | null {
    const pages = this.detail.hasValue() ? this.detail.value().pages : [];
    const flaggedPages = pages.filter((p) => p.num !== currentPage && p.open_flags > 0);
    const nextFlagged = flaggedPages.find((p) => p.num > currentPage) ?? flaggedPages[0];
    if (nextFlagged) return nextFlagged.num;
    const nextAny = pages.find((p) => p.num > currentPage);
    return nextAny?.num ?? null;
  }

  protected skipPage(): void {
    const next = this.nextPageAfter(this.page());
    if (next !== null) {
      this.page.set(next);
    } else if (this.queue.hasValue()) {
      const docs = this.queue.value().docs;
      const idx = docs.findIndex((d) => d.slug === this.slug());
      const nextDoc = docs[idx + 1] ?? docs.find((d) => d.slug !== this.slug());
      if (nextDoc) {
        this.chosen.set(nextDoc.slug);
        this.page.set(1);
      }
    }
  }

  protected savePage(pageDraft: PageDraft): void {
    const slug = this.slug(),
      curPage = this.page();
    if (!slug || this.busy()) return;
    const currentRows =
      this.rows.hasValue() && this.rows.value().num === curPage ? this.rows.value().rows : [];
    const beforePage: PageDraft = {};
    for (const idxStr of Object.keys(pageDraft)) {
      const idx = Number(idxStr);
      const orig = currentRows.find((r) => r.idx === idx)?.values;
      if (orig) beforePage[idx] = { ...orig };
    }
    const nextFlaggedPage =
      (this.detail.hasValue() ? this.detail.value().pages : [])
        .filter((p) => p.num !== curPage && p.open_flags > 0)
        .sort((a, b) => (a.num > curPage ? -1 : 1) - (b.num > curPage ? -1 : 1) || a.num - b.num)[0]
        ?.num ?? null;

    this.saveError.set(false);
    this.busy.set(true);
    this.api.resolvePage(slug, curPage, { rows: pageDraft }).subscribe({
      next: (res) => {
        this.busy.set(false);
        // Undo restores the rows and reopens the row flags; the metadata stays.
        this.offerUndo({ slug, page: curPage, beforePage, flagIds: res.resolved_flag_ids });
        this.picked.set(null);
        if (nextFlaggedPage !== null) {
          this.page.set(nextFlaggedPage);
        } else {
          this.selectedKey.set(null);
          this.draft.set({});
          this.chosen.set(null);
        }
        this.reloadDoc();
        this.queue.reload();
      },
      error: () => {
        this.busy.set(false);
        this.saveError.set(true);
      },
    });
  }

  /** Stored metadata of a page (null until its rows are loaded). */
  protected pageMeta(page: number): PageMeta | null {
    return this.rows.hasValue() && this.rows.value().num === page ? this.rows.value().meta : null;
  }

  /** Metadata saved in the modal (`PageMetaButton`): refresh flags, rows and queue. */
  protected metaSaved(): void {
    // A meta record selected in the list is gone now: move on like "Save & next".
    const sel = this.selected();
    if (sel?.row === META_ROW && sel.page === this.page()) this.skip();
    this.reloadDoc();
    this.queue.reload();
  }

  /** Save the metadata from the record list (inline form) and move on to the next record like "Save & next". */
  protected saveMeta(page: number, body: PageMetaUpdate, rec: ReviewRecord): void {
    const slug = this.slug();
    if (!slug || this.busy()) return;
    const next = this.nextAfter(rec);
    this.metaError.set(false);
    this.busy.set(true);
    this.api.setPageMeta(slug, page, body).subscribe({
      next: () => {
        this.busy.set(false);
        this.picked.set(null);
        if (next) {
          this.select(next);
        } else {
          this.selectedKey.set(null);
          this.draft.set({});
          this.chosen.set(null);
        }
        this.reloadDoc();
        this.queue.reload();
      },
      error: () => {
        this.busy.set(false);
        this.metaError.set(true);
      },
    });
  }

  private reloadDoc(): void {
    this.flags.reload();
    this.detail.reload();
    this.rows.reload();
  }

  /** Run a write call with the busy flag, then refresh the doc + queue. */
  private run<T>(call: Observable<T>, done?: (res: T) => void): void {
    this.busy.set(true);
    this.actionError.set(false);
    call.subscribe({
      next: (res) => {
        this.busy.set(false);
        done?.(res);
        this.reloadDoc();
        this.queue.reload();
      },
      error: () => {
        this.busy.set(false);
        this.actionError.set(true);
        setTimeout(() => this.actionError.set(false), 4000);
      },
    });
  }

  protected save(): void {
    const cur = this.selected(),
      slug = this.slug();
    if (!cur || !slug || this.busy()) return;
    const next = this.nextAfter(cur);
    const before = { ...(this.selectedRowValues() ?? {}) };
    this.saveError.set(false);
    this.busy.set(true);
    this.api.resolveRow(slug, cur.page, cur.row, { values: this.draft() }).subscribe({
      next: (res) => {
        this.busy.set(false);
        this.offerUndo({
          slug,
          page: cur.page,
          row: cur.row,
          before,
          flagIds: res.resolved_flag_ids,
        });
        this.picked.set(null);
        if (next) {
          this.select(next);
        } else {
          // File finished: in batch/all scope the queue drops it and slug() moves on to the next file.
          this.selectedKey.set(null);
          this.draft.set({});
          this.chosen.set(null);
        }
        this.reloadDoc();
        this.queue.reload();
      },
      error: () => {
        this.busy.set(false);
        this.saveError.set(true);
      },
    });
  }

  private offerUndo(ls: LastSave): void {
    clearTimeout(this.undoTimer);
    this.lastSave.set(ls);
    this.undoTimer = setTimeout(() => this.lastSave.set(null), UNDO_MS);
  }

  /** Undo the last save: restore the previous cell values, then reopen the flags it resolved. */
  protected undo(): void {
    const ls = this.lastSave();
    if (!ls) return;
    clearTimeout(this.undoTimer);
    this.lastSave.set(null);
    const restore$ =
      ls.row !== undefined
        ? this.api.resolveRow(ls.slug, ls.page, ls.row, { values: ls.before ?? {} })
        : this.api.resolvePage(ls.slug, ls.page, { rows: ls.beforePage ?? {} });
    const call = restore$.pipe(
      concatMap((res) => (ls.flagIds.length ? this.api.reopenFlags(ls.slug, ls.flagIds) : of(res))),
    );
    this.run(call, () => {
      if (ls.slug !== this.slug()) this.chosen.set(ls.slug);
      this.page.set(ls.page);
      if (ls.row !== undefined) {
        this.selectedKey.set(`${ls.page}:${ls.row}`);
        this.picked.set({ key: `${ls.page}:${ls.row}`, page: ls.page, row: ls.row, flags: [] });
      }
      this.draft.set({});
    });
  }

  protected addNote(rec: ReviewRecord, note: NoteDraft): void {
    const slug = this.slug();
    if (!slug) return;
    this.run(
      this.api.createFlag(slug, {
        page: rec.page,
        row: rec.row,
        column: note.column,
        message: note.message,
      }),
      () => {
        this.selectedKey.set(rec.key); // the picked row now becomes a real record (same key)
      },
    );
  }

  protected deleteNote(id: number): void {
    const slug = this.slug(),
      sel = this.selected();
    if (!slug) return;
    // Keep the row selected even if this was its last open flag.
    if (sel) this.picked.set({ ...sel, flags: [] });
    this.run(this.api.deleteFlag(slug, id));
  }

  protected hasNote(r: ReviewRecord): boolean {
    return r.flags.some((f) => f.source === 'user');
  }

  protected species(r: ReviewRecord): string {
    const rows =
      this.rows.hasValue() && this.rows.value().num === r.page ? this.rows.value().rows : [];
    return rows.find((x) => x.idx === r.row)?.values.species ?? '';
  }

  protected summary(r: ReviewRecord): string {
    return r.flags.map((f) => flagText(this.i18n, f)).join(' · ');
  }
}
