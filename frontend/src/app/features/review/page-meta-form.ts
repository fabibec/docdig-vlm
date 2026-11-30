import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
  linkedSignal,
  output,
} from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import { lucideCircleCheck, lucideTriangleAlert } from '@ng-icons/lucide';

import type { PageMeta, PageMetaUpdate } from '../../core/api/api.types';
import {
  MAX_RING_NO,
  MAX_RINGER,
  type MetaDraft,
  MIN_YEAR,
  metaComplete,
  parseMeta,
  sameMeta,
  toDraft,
  yearValid,
} from '../../core/api/page-meta';
import { TPipe } from '../../core/i18n/i18n';

/**
 * Ringer, year and first ring number of one page. Ringer + year are required to finish the page;
 * the first ring number only exists on newer forms (box at the bottom right).
 * Used inline in the record editor column and inside the modal of `PageMetaButton` (`heading` off).
 */
@Component({
  selector: 'app-page-meta-form',
  imports: [TPipe, NgIcon],
  providers: [provideIcons({ lucideCircleCheck, lucideTriangleAlert })],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <form class="flex flex-col gap-3 text-sm" (submit)="$event.preventDefault(); submit()">
      <div class="flex items-center gap-2">
        @if (heading()) { <h2 class="font-semibold">{{ 'meta.title' | t }}</h2> }
        @if (complete()) {
          <span class="inline-flex items-center gap-1 text-xs text-green-700 dark:text-green-400" data-meta-state="complete">
            <ng-icon name="lucideCircleCheck" size="0.9rem" /> {{ 'meta.complete' | t }}
          </span>
        } @else {
          <span class="inline-flex items-center gap-1 rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-900 dark:bg-amber-900/50 dark:text-amber-200"
                data-meta-state="missing">
            <ng-icon name="lucideTriangleAlert" size="0.9rem" /> {{ 'meta.missing' | t }}
          </span>
        }
      </div>

      <label class="flex flex-col gap-1">
        <span class="text-xs text-muted-foreground">{{ 'meta.ringer' | t }}</span>
        <input name="ringer" class="input" [attr.maxlength]="maxRinger" autocomplete="off"
               [value]="draft().ringer" (input)="set('ringer', $event)" />
      </label>
      <div class="grid grid-cols-[6rem_minmax(0,1fr)] gap-3">
        <label class="flex flex-col gap-1">
          <span class="text-xs text-muted-foreground">{{ 'meta.year' | t }}</span>
          <input name="year" class="input" inputmode="numeric" maxlength="4" autocomplete="off"
                 [value]="draft().year" (input)="set('year', $event)"
                 [attr.aria-invalid]="yearError() ? true : null" />
        </label>
        <label class="flex flex-col gap-1">
          <span class="truncate text-xs text-muted-foreground">{{ 'meta.firstRingNo' | t }} ({{ 'meta.optional' | t }})</span>
          <input name="first_ring_no" class="input" [attr.maxlength]="maxRingNo" autocomplete="off"
                 [value]="draft().first_ring_no" (input)="set('first_ring_no', $event)" />
        </label>
      </div>
      @if (yearError()) {
        <p role="alert" class="text-xs text-red-600">{{ 'meta.yearInvalid' | t: { min: minYear, max: maxYear } }}</p>
      }
      @if (error()) {
        <p role="alert" class="text-xs text-red-600">{{ 'meta.saveFailed' | t }}</p>
      }
      <button type="submit" class="btn-primary self-end" [disabled]="busy() || !pending()">{{ 'meta.save' | t }}</button>
    </form>
  `,
})
export class PageMetaForm {
  readonly meta = input<PageMeta | null>(null);
  readonly busy = input(false);
  readonly error = input(false);
  /** Show the "Page details" heading (off inside a dialog that has its own title). */
  readonly heading = input(true);

  readonly save = output<PageMetaUpdate>();

  protected readonly minYear = MIN_YEAR;
  protected readonly maxYear = new Date().getFullYear();
  protected readonly maxRinger = MAX_RINGER;
  protected readonly maxRingNo = MAX_RING_NO;

  /** What is typed; reset whenever the stored metadata changes (other page, after a save). */
  protected readonly draft = linkedSignal(() => toDraft(this.meta()));
  protected readonly complete = computed(() => metaComplete(this.meta()));
  protected readonly yearError = computed(() => {
    const y = this.draft().year.trim();
    return y !== '' && !yearValid(y, this.maxYear);
  });

  /** A valid draft that differs from the stored metadata (null otherwise). */
  readonly pending = computed<PageMetaUpdate | null>(() => {
    const parsed = parseMeta(this.draft(), this.maxYear);
    return parsed && !sameMeta(parsed, this.meta()) ? parsed : null;
  });

  protected set(field: keyof MetaDraft, ev: Event): void {
    const value = (ev.target as HTMLInputElement).value;
    this.draft.update((d) => ({ ...d, [field]: value }));
  }

  protected submit(): void {
    const body = this.pending();
    if (body && !this.busy()) this.save.emit(body);
  }
}
