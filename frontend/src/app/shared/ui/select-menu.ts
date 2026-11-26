import {
  ChangeDetectionStrategy,
  Component,
  computed,
  ElementRef,
  effect,
  inject,
  input,
  model,
  signal,
} from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import { lucideChevronDown } from '@ng-icons/lucide';

export interface SelectOption<T extends string | number> {
  value: T;
  label: string;
}

let nextId = 0;

/**
 * A small single-select dropdown (combobox + listbox) for places that can be moved to the second screen.
 * A native `<select>` created in one window and moved into another does not open in Firefox
 * (https://bugzilla.mozilla.org/show_bug.cgi?id=2041720); this one is plain DOM and works in both windows.
 *
 * Keyboard: ↑/↓ open and move, Home/End, Enter/Space pick, Esc/Tab close.
 */
@Component({
  selector: 'app-select-menu',
  imports: [NgIcon],
  providers: [provideIcons({ lucideChevronDown })],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'relative inline-block min-w-0', '[attr.data-value]': 'value()' },
  template: `
    <button type="button" role="combobox" class="input flex w-auto max-w-full items-center gap-2 py-1 text-left"
            [class]="buttonClass()"
            aria-haspopup="listbox" [attr.aria-label]="label()" [attr.title]="label()"
            [attr.aria-expanded]="open()" [attr.aria-controls]="id + '-list'"
            [attr.aria-activedescendant]="open() ? id + '-' + active() : null"
            (click)="toggle()" (keydown)="key($event)">
      <span class="min-w-0 flex-1 truncate">{{ current()?.label }}</span>
      <ng-icon name="lucideChevronDown" size="0.9rem" class="shrink-0 text-muted-foreground" />
    </button>
    @if (open()) {
      <ul [id]="id + '-list'" role="listbox"
          class="absolute top-full z-50 mt-1 max-h-72 min-w-full overflow-auto rounded-md border border-border bg-popover p-1 text-sm text-popover-foreground shadow-lg"
          [class]="align() === 'end' ? 'right-0' : 'left-0'">
        @for (o of options(); track o.value; let i = $index) {
          <li [id]="id + '-' + i" role="option" [attr.aria-selected]="o.value === value()" [attr.data-value]="o.value"
              class="cursor-pointer whitespace-nowrap rounded px-2 py-1"
              [class]="(i === active() ? 'bg-muted' : '') + (o.value === value() ? ' font-medium' : '')"
              (mousedown)="$event.preventDefault()" (mouseenter)="active.set(i)" (click)="pick(o.value)">{{ o.label }}</li>
        }
      </ul>
    }
  `,
})
export class SelectMenu<T extends string | number> {
  readonly options = input.required<SelectOption<T>[]>();
  readonly value = model.required<T | null>();
  /** Accessible name (aria-label + tooltip). */
  readonly label = input<string>('');
  /** Which edge the list aligns to; use `end` near the right edge of the page. */
  readonly align = input<'start' | 'end'>('start');
  readonly buttonClass = input('');

  protected readonly id = `select-menu-${nextId++}`;
  protected readonly open = signal(false);
  protected readonly active = signal(0);
  protected readonly current = computed(() => this.options().find((o) => o.value === this.value()));
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef).nativeElement;

  constructor() {
    // Close on a click outside. Listen on the document the menu currently lives in (it may be the popup's).
    effect((onCleanup) => {
      if (!this.open()) return;
      const doc = this.host.ownerDocument;
      const outside = (e: Event) => {
        if (!this.host.contains(e.target as Node)) this.open.set(false);
      };
      doc.addEventListener('pointerdown', outside, true);
      onCleanup(() => doc.removeEventListener('pointerdown', outside, true));
    });
  }

  protected toggle(): void {
    if (this.open()) this.open.set(false);
    else this.show();
  }

  private show(): void {
    this.active.set(
      Math.max(
        0,
        this.options().findIndex((o) => o.value === this.value()),
      ),
    );
    this.open.set(true);
  }

  protected pick(v: T): void {
    this.open.set(false);
    if (v !== this.value()) this.value.set(v);
  }

  protected key(e: KeyboardEvent): void {
    const n = this.options().length;
    if (!n) return;
    const move = (i: number) => {
      this.active.set(Math.min(n - 1, Math.max(0, i)));
      this.host
        .querySelector(`#${this.id}-${this.active()}`)
        ?.scrollIntoView?.({ block: 'nearest' });
    };
    switch (e.key) {
      case 'ArrowDown':
      case 'ArrowUp':
        e.preventDefault();
        if (!this.open()) this.show();
        else move(this.active() + (e.key === 'ArrowDown' ? 1 : -1));
        break;
      case 'Home':
      case 'End':
        if (!this.open()) return;
        e.preventDefault();
        move(e.key === 'Home' ? 0 : n - 1);
        break;
      case 'Enter':
      case ' ':
        if (!this.open()) return; // the button's click opens it
        e.preventDefault();
        this.pick(this.options()[this.active()].value);
        break;
      case 'Escape':
        if (this.open()) {
          e.preventDefault();
          this.open.set(false);
        }
        break;
      case 'Tab':
        this.open.set(false);
        break;
    }
  }
}
