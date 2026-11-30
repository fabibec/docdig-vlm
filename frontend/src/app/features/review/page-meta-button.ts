import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import { lucideCircleCheck, lucideIdCard, lucideTriangleAlert } from '@ng-icons/lucide';

import { ZardDialogImports } from '@/shared/components/dialog';
import { Api } from '../../core/api/api.service';
import type { PageMeta, PageMetaUpdate, ResolveOut } from '../../core/api/api.types';
import { metaComplete } from '../../core/api/page-meta';
import { TPipe } from '../../core/i18n/i18n';
import { PageMetaForm } from './page-meta-form';

/**
 * Status button for the page metadata (amber = ringer/year missing, green = complete) that opens a modal with the
 * form. Saves via `PUT …/meta` itself and emits `saved` so the parent can reload.
 * `compact`: icon with a status dot only (narrow columns); otherwise icon + status text.
 */
@Component({
  selector: 'app-page-meta-button',
  imports: [TPipe, NgIcon, PageMetaForm, ...ZardDialogImports],
  providers: [provideIcons({ lucideCircleCheck, lucideIdCard, lucideTriangleAlert })],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'contents' },
  template: `
    @let label = 'meta.edit' | t;
    @if (compact()) {
      <button type="button" class="btn-outline relative w-8 px-0" (click)="open.set(true)"
              [attr.aria-label]="label + ': ' + (statusKey() | t)" [attr.title]="label + ': ' + (statusKey() | t)"
              [attr.data-meta-state]="complete() ? 'complete' : 'missing'">
        <ng-icon name="lucideIdCard" size="1rem" />
        <span class="absolute -right-0.5 -top-0.5 size-2.5 rounded-full ring-2 ring-card"
              [class]="complete() ? 'bg-green-600' : 'bg-amber-500'"></span>
      </button>
    } @else {
      <button type="button" class="btn-outline gap-1.5" (click)="open.set(true)"
              [attr.aria-label]="label" [attr.title]="label"
              [attr.data-meta-state]="complete() ? 'complete' : 'missing'"
              [class]="complete() ? '' : 'border-amber-400 text-amber-800 dark:border-amber-700 dark:text-amber-300'">
        <ng-icon [name]="complete() ? 'lucideCircleCheck' : 'lucideTriangleAlert'" size="1rem"
                 [class]="complete() ? 'text-green-600' : 'text-amber-600'" />
        <span class="max-w-[14rem] truncate">{{ summary() || (statusKey() | t) }}</span>
      </button>
    }

    @if (open()) {
      <z-dialog [zVisible]="true" (zVisibleChange)="!$event && close()" zWidth="26rem">
        <z-dialog-header>
          <z-dialog-title>{{ 'meta.title' | t }} · {{ 'review.page' | t: { n: page() } }}</z-dialog-title>
        </z-dialog-header>
        <app-page-meta-form [meta]="meta()" [busy]="busy()" [error]="error()" [heading]="false" (save)="save($event)" />
      </z-dialog>
    }
  `,
})
export class PageMetaButton {
  private readonly api = inject(Api);

  readonly slug = input.required<string>();
  readonly page = input.required<number>();
  readonly meta = input<PageMeta | null>(null);
  readonly compact = input(false);

  readonly saved = output<ResolveOut>();

  protected readonly open = signal(false);
  protected readonly busy = signal(false);
  protected readonly error = signal(false);
  protected readonly complete = computed(() => metaComplete(this.meta()));
  protected readonly statusKey = computed(() =>
    this.complete() ? 'meta.complete' : 'meta.missing',
  );
  /** "Ringer · Year" once complete. */
  protected readonly summary = computed(() => {
    const m = this.meta();
    return this.complete() ? `${m!.ringer} · ${m!.year}` : '';
  });

  protected close(): void {
    if (this.busy()) return;
    this.open.set(false);
    this.error.set(false);
  }

  protected save(body: PageMetaUpdate): void {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set(false);
    this.api.setPageMeta(this.slug(), this.page(), body).subscribe({
      next: (res) => {
        this.busy.set(false);
        this.open.set(false);
        this.saved.emit(res);
      },
      error: () => {
        this.busy.set(false);
        this.error.set(true);
      },
    });
  }
}
