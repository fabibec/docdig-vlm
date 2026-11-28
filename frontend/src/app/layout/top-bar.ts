import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { RouterLink, RouterLinkActive } from '@angular/router';

import { I18n, LANGS, type Lang, TPipe } from '../core/i18n/i18n';
import { Realtime } from '../core/realtime/realtime.service';
import { THEME_MODES, Theme, type ThemeMode } from '../core/theme/theme.service';
import { SelectMenu, type SelectOption } from '../shared/ui/select-menu';
import { Logo } from './logo';

@Component({
  selector: 'app-top-bar',
  imports: [RouterLink, RouterLinkActive, TPipe, Logo, SelectMenu],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="sticky top-0 z-20 border-b border-border bg-card/95 backdrop-blur">
      <div class="mx-auto flex max-w-[1800px] items-center gap-3 px-4 py-2.5">
        <a routerLink="/" class="flex items-center gap-3" aria-label="DocDig">
          <app-logo />
          <span class="border-l border-border pl-3 text-lg font-semibold tracking-tight">DocDig</span>
        </a>
        <span class="flex-1"></span>

        <a routerLink="/review" routerLinkActive="bg-muted font-semibold"
           class="flex items-center gap-2 rounded-md px-3 py-1.5 text-sm hover:bg-muted">
          {{ 'app.reviewQueue' | t }}
          @if (rt.pending().flags_left) {
            <span class="rounded-full bg-amber-600 px-1.5 text-xs font-medium text-white">{{ rt.pending().flags_left }}</span>
          }
        </a>

        <app-select-menu [options]="langOptions" [value]="i18n.lang()" (valueChange)="i18n.lang.set($event!)"
                         [label]="'app.language' | t" align="end" />
        <app-select-menu [options]="themeOptions()" [value]="theme.mode()" (valueChange)="theme.mode.set($event!)"
                         [label]="'app.theme' | t" align="end" />
      </div>
    </header>
  `,
})
export class TopBar {
  protected i18n = inject(I18n);
  protected theme = inject(Theme);
  protected rt = inject(Realtime);
  protected readonly langOptions: SelectOption<Lang>[] = LANGS.map((l) => ({
    value: l,
    label: l.toUpperCase(),
  }));
  protected readonly themeOptions = computed<SelectOption<ThemeMode>[]>(() =>
    THEME_MODES.map((m) => ({ value: m, label: this.i18n.t(`theme.${m}`) })),
  );
}
