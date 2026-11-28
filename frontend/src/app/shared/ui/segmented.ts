import { ChangeDetectionStrategy, Component, input, model } from '@angular/core';

import { TPipe } from '../../core/i18n/i18n';

export interface Segment<T extends string> {
  value: T;
  /** i18n key */
  label: string;
}

/** A row of mutually exclusive buttons (view switches). Same height as `.btn-outline` / `.input`. */
@Component({
  selector: 'app-segmented',
  imports: [TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'inline-flex' },
  template: `
    <div role="group" class="inline-flex h-8 items-center gap-0.5 rounded-md border border-border bg-muted p-0.5"
         [attr.aria-label]="label() ? (label() | t) : null">
      @for (o of options(); track o.value) {
        <button type="button" class="h-full rounded-sm px-3 text-sm transition-colors"
                [class]="o.value === value() ? 'bg-primary font-medium text-primary-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground'"
                [attr.aria-pressed]="o.value === value()" [attr.data-value]="o.value"
                (click)="value.set(o.value)">{{ o.label | t }}</button>
      }
    </div>
  `,
})
export class Segmented<T extends string> {
  readonly options = input.required<readonly Segment<T>[]>();
  readonly value = model.required<T>();
  /** i18n key of the group's accessible name. */
  readonly label = input('');
}
