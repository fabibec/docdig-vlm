import { type HttpErrorResponse, HttpEventType } from '@angular/common/http';
import {
  ChangeDetectionStrategy,
  Component,
  computed,
  DestroyRef,
  inject,
  output,
  signal,
} from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import {
  lucideCheck,
  lucideChevronRight,
  lucideExternalLink,
  lucideFolderOpen,
  lucidePencil,
  lucideUpload,
  lucideX,
} from '@ng-icons/lucide';

import { ZardButtonComponent } from '@/shared/components/button';
import { ZardDialogImports } from '@/shared/components/dialog';
import { Api } from '../../core/api/api.service';
import type { DuplicateFiles } from '../../core/api/api.types';
import { httpErrorMessage } from '../../core/api/http-error';
import { MIN_YEAR, yearValid } from '../../core/api/page-meta';
import { I18n, TPipe } from '../../core/i18n/i18n';
import { FileSizePipe } from '../../shared/ui/file-size.pipe';
import { Paginator } from '../../shared/ui/paginator';

const PREVIEW_PAGE = 10;

@Component({
  selector: 'app-upload-dialog',
  imports: [TPipe, NgIcon, FileSizePipe, Paginator, ...ZardDialogImports, ZardButtonComponent],
  providers: [
    provideIcons({
      lucideCheck,
      lucideChevronRight,
      lucideExternalLink,
      lucideFolderOpen,
      lucidePencil,
      lucideUpload,
      lucideX,
    }),
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <z-dialog [zVisible]="true" (zVisibleChange)="!$event && cancel()" zWidth="32rem"
              [zClosable]="progress() === null" [zMaskClosable]="progress() === null">
      <z-dialog-header>
        <z-dialog-title>{{ 'upload.title' | t }}</z-dialog-title>
      </z-dialog-header>

      <!-- one scroll container: the panel is a grid with gap-4 between its children, and many files must not
           push the footer off screen -->
      <div class="-mx-4 flex max-h-[calc(100dvh-10rem)] flex-col gap-4 overflow-y-auto px-4">
        <div class="flex flex-col gap-1">
          <label class="text-xs text-muted-foreground" for="batch-name">{{ 'upload.name' | t }}</label>
          <input id="batch-name" class="input" [value]="name()" (input)="name.set($any($event.target).value)" />
        </div>

        <details class="group rounded-md border border-border" [open]="yearError()">
          <summary class="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-sm [&::-webkit-details-marker]:hidden">
            <ng-icon name="lucideChevronRight" size="0.9rem" class="transition-transform group-open:rotate-90" />
            <span class="font-medium">{{ 'upload.defaults' | t }}</span>
            @if (defaultsSummary(); as sum) {
              <span class="ml-auto truncate text-xs text-muted-foreground">{{ sum }}</span>
            }
          </summary>
          <div class="flex flex-col gap-3 border-t border-border px-3 py-3">
            <div class="flex flex-col gap-1">
              <label class="text-xs text-muted-foreground" for="batch-ringer">{{ 'meta.ringer' | t }}</label>
              <input id="batch-ringer" class="input" maxlength="120" autocomplete="off"
                     [value]="ringer()" (input)="ringer.set($any($event.target).value)" />
            </div>
            <div class="grid grid-cols-[6rem_minmax(0,1fr)] gap-3">
              <div class="flex flex-col gap-1">
                <label class="text-xs text-muted-foreground" for="batch-year">{{ 'meta.year' | t }}</label>
                <input id="batch-year" class="input" inputmode="numeric" maxlength="4" autocomplete="off"
                       [value]="year()" (input)="year.set($any($event.target).value)"
                       [attr.aria-invalid]="yearError() ? true : null" />
              </div>
              <div class="flex min-w-0 flex-col gap-1">
                <label class="truncate text-xs text-muted-foreground" for="batch-ring-no">{{ 'meta.firstRingNo' | t }}</label>
                <input id="batch-ring-no" class="input" maxlength="40" autocomplete="off"
                       [value]="firstRingNo()" (input)="firstRingNo.set($any($event.target).value)" />
              </div>
            </div>
            @if (yearError()) {
              <p role="alert" class="text-xs text-red-600">{{ 'meta.yearInvalid' | t: { min: minYear, max: maxYear } }}</p>
            } @else {
              <p class="text-xs text-muted-foreground">{{ 'upload.defaultsHint' | t }}</p>
            }
          </div>
        </details>

        <div class="flex flex-col gap-2">
          <div class="rounded-lg border-2 border-dashed p-6 text-center text-sm transition-colors"
               [class]="over() ? 'border-primary bg-muted' : 'border-border'"
               (dragover)="$event.preventDefault(); over.set(true)" (dragleave)="over.set(false)"
               (drop)="$event.preventDefault(); over.set(false); add($event.dataTransfer?.files)">
            <ng-icon name="lucideUpload" size="1.5rem" class="mb-1 text-muted-foreground" />
            <p>{{ 'upload.drop' | t }}
              <button class="underline" (click)="fileInput.click()">{{ 'upload.select' | t }}</button></p>
            <input #fileInput type="file" multiple accept=".pdf,application/pdf" hidden
                   (change)="add(fileInput.files); fileInput.value = ''" />
          </div>
          <button class="btn-outline" (click)="dirInput.click()">
            <ng-icon name="lucideFolderOpen" /> {{ 'upload.folder' | t }}
          </button>
          <input #dirInput type="file" webkitdirectory hidden (change)="add(dirInput.files); dirInput.value = ''" />
        </div>

        @if (skippedDupes().length) {
          <p class="rounded-md bg-amber-100 p-2 text-xs text-amber-900 dark:bg-amber-900/40 dark:text-amber-100">
            {{ 'upload.duplicates' | t: { names: skippedDupes().join(', ') } }}</p>
        }

        <div>
          <ul>
            @for (f of visible(); track f.name) {
              <li class="flex items-center gap-2 border-b border-border py-1 text-sm">
                @if (editingFile() === f) {
                  <form class="inline-flex items-center gap-1 min-w-0 flex-1" (submit)="saveRename(f, $event)">
                    <input class="input h-7 px-2 py-0 text-sm min-w-0 flex-1"
                           [value]="editName()"
                           (input)="editName.set($any($event.target).value)"
                           (keydown.escape)="$event.stopPropagation(); cancelRename()"
                           [attr.aria-invalid]="renameError() ? true : null" />
                    <button type="submit" class="btn-icon size-6 text-green-600 hover:text-green-700"
                            [attr.aria-label]="'upload.save' | t" [attr.title]="'upload.save' | t">
                      <ng-icon name="lucideCheck" size="0.85rem" />
                    </button>
                    <button type="button" class="btn-icon size-6 text-muted-foreground hover:text-foreground"
                            (click)="cancelRename()"
                            [attr.aria-label]="'upload.cancel' | t" [attr.title]="'upload.cancel' | t">
                      <ng-icon name="lucideX" size="0.85rem" />
                    </button>
                    @if (renameError(); as msg) {
                      <span role="alert" class="text-xs text-destructive">{{ msg }}</span>
                    }
                  </form>
                } @else {
                  <span class="min-w-0 flex-1 truncate">{{ f.name }}</span>
                  <span class="text-xs text-muted-foreground">{{ f.size | fileSize }}</span>
                  <button type="button" class="btn-icon size-6 text-muted-foreground hover:text-foreground"
                          (click)="previewFile(f)"
                          [attr.aria-label]="'upload.preview' | t" [attr.title]="'upload.preview' | t">
                    <ng-icon name="lucideExternalLink" size="0.9rem" />
                  </button>
                  <button type="button" class="btn-icon size-6 text-muted-foreground hover:text-foreground"
                          (click)="startRename(f)"
                          [attr.aria-label]="'upload.rename' | t" [attr.title]="'upload.rename' | t">
                    <ng-icon name="lucidePencil" size="0.9rem" />
                  </button>
                  <button type="button" class="btn-icon size-6 text-muted-foreground hover:text-destructive"
                          (click)="remove(f)"
                          [attr.aria-label]="'upload.remove' | t" [attr.title]="'upload.remove' | t">
                    <ng-icon name="lucideX" size="0.9rem" />
                  </button>
                }
              </li>
            } @empty {
              <li class="text-xs text-muted-foreground">{{ 'upload.noFiles' | t }}</li>
            }
          </ul>
          <app-paginator class="mt-2 block" [page]="page()" [size]="pageSize" [total]="files().length" (pageChange)="page.set($event)" />
        </div>

        @if (error()) {
          <p class="rounded-md bg-destructive/15 p-2 text-xs text-destructive">{{ error() }}</p>
        }
      </div>

      <z-dialog-footer class="items-center">
        @if (progress() !== null) {
          <span class="mr-auto text-xs text-muted-foreground">{{ 'upload.uploading' | t: { pct: progress()! } }}</span>
        }
        <button type="button" z-button zType="outline" (click)="cancel()">{{ 'upload.cancel' | t }}</button>
        <button type="button" z-button [disabled]="!files().length || progress() !== null || yearError()" (click)="send()">
          {{ 'upload.send' | t: { n: files().length } }}</button>
      </z-dialog-footer>
    </z-dialog>
  `,
})
export class UploadDialog {
  private api = inject(Api);
  private i18n = inject(I18n);

  closed = output<void>();
  created = output<void>();

  protected pageSize = PREVIEW_PAGE;
  protected readonly name = signal(
    this.i18n.t('upload.defaultName', { date: new Date().toLocaleDateString(this.i18n.locale()) }),
  );
  /** Page metadata defaults for every page of the batch (optional). */
  readonly ringer = signal('');
  readonly year = signal('');
  readonly firstRingNo = signal('');
  /** Shown on the collapsed accordion: "Ringer · Year · Ring no." of what is filled in. */
  protected readonly defaultsSummary = computed(() =>
    [this.ringer(), this.year(), this.firstRingNo()]
      .map((v) => v.trim())
      .filter(Boolean)
      .join(' · '),
  );
  protected readonly minYear = MIN_YEAR;
  protected readonly maxYear = new Date().getFullYear();
  protected readonly yearError = computed(
    () => this.year().trim() !== '' && !yearValid(this.year(), this.maxYear),
  );
  readonly files = signal<File[]>([]);
  protected readonly page = signal(1);
  protected readonly over = signal(false);
  protected readonly skippedDupes = signal<string[]>([]);
  protected readonly progress = signal<number | null>(null);
  protected readonly error = signal('');
  protected readonly visible = computed(() =>
    this.files().slice((this.page() - 1) * PREVIEW_PAGE, this.page() * PREVIEW_PAGE),
  );

  readonly editingFile = signal<File | null>(null);
  readonly editName = signal('');
  protected readonly renameError = signal('');

  /** One blob URL per previewed file; revoked when the file leaves the list or the dialog closes. */
  private readonly previewUrls = new Map<File, string>();

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      for (const url of this.previewUrls.values()) URL.revokeObjectURL(url);
      this.previewUrls.clear();
    });
  }

  previewFile(file: File): void {
    let url = this.previewUrls.get(file);
    if (!url) {
      url = URL.createObjectURL(file);
      this.previewUrls.set(file, url);
    }
    window.open(url, '_blank');
  }

  private releasePreview(file: File): void {
    const url = this.previewUrls.get(file);
    if (url === undefined) return;
    URL.revokeObjectURL(url);
    this.previewUrls.delete(file);
  }

  startRename(file: File): void {
    this.editingFile.set(file);
    this.editName.set(file.name);
    this.renameError.set('');
  }

  cancelRename(): void {
    this.editingFile.set(null);
    this.editName.set('');
    this.renameError.set('');
  }

  saveRename(oldFile: File, event?: Event): void {
    event?.preventDefault();
    let newName = this.editName().trim();
    if (!newName) {
      this.cancelRename();
      return;
    }
    if (!/\.pdf$/i.test(newName)) {
      newName += '.pdf';
    }
    if (newName === oldFile.name) {
      this.cancelRename();
      return;
    }
    // Same rule as add(): names must be unique in the list (the server rejects duplicates too).
    if (this.files().some((f) => f !== oldFile && f.name === newName)) {
      this.renameError.set(this.i18n.t('upload.renameDuplicate', { name: newName }));
      return;
    }
    this.releasePreview(oldFile);
    const renamed = new File([oldFile], newName, {
      type: oldFile.type,
      lastModified: oldFile.lastModified,
    });
    this.files.update((cur) => cur.map((f) => (f === oldFile ? renamed : f)));
    this.cancelRename();
  }

  protected add(list: FileList | null | undefined): void {
    if (!list) return;
    const known = new Set(this.files().map((f) => f.name));
    const dupes: string[] = [],
      ok: File[] = [];
    for (const f of Array.from(list)) {
      if (!/\.pdf$/i.test(f.name)) continue;
      if (known.has(f.name)) dupes.push(f.name);
      else {
        known.add(f.name);
        ok.push(f);
      }
    }
    this.skippedDupes.set(dupes);
    this.files.update((cur) =>
      [...cur, ...ok].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })),
    );
  }

  protected remove(file: File): void {
    if (this.editingFile() === file) {
      this.cancelRename();
    }
    this.releasePreview(file);
    this.files.update((cur) => cur.filter((f) => f !== file));
    const last = Math.max(1, Math.ceil(this.files().length / PREVIEW_PAGE));
    if (this.page() > last) this.page.set(last);
  }

  protected cancel(): void {
    if (this.progress() === null) this.closed.emit();
  }

  protected send(): void {
    if (this.yearError()) return;
    const ringer = this.ringer().trim(),
      year = this.year().trim(),
      ringNo = this.firstRingNo().trim();
    const defaults = {
      ringer: ringer || undefined,
      year: year ? Number(year) : undefined,
      first_ring_no: ringNo || undefined,
    };
    this.error.set('');
    this.progress.set(0);
    this.api.createBatch(this.name().trim() || 'Batch', this.files(), defaults).subscribe({
      next: (ev) => {
        if (ev.type === HttpEventType.UploadProgress && ev.total)
          this.progress.set(Math.round((100 * ev.loaded) / ev.total));
        if (ev.type === HttpEventType.Response) this.created.emit();
      },
      error: (err: HttpErrorResponse) => {
        this.progress.set(null);
        const body = err.error as DuplicateFiles | null;
        if (err.status === 409 && body && 'filenames' in body) {
          this.error.set(
            this.i18n.t('upload.serverDuplicates', { names: body.filenames.join(', ') }),
          );
        } else {
          this.error.set(this.i18n.t('upload.failed', { msg: httpErrorMessage(err) }));
        }
      },
    });
  }
}
