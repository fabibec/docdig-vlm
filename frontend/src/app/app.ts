import { DOCUMENT } from '@angular/common';
import { ChangeDetectionStrategy, Component, DestroyRef, inject } from '@angular/core';
import { RouterOutlet } from '@angular/router';

import { installOverlayScrollbars, needsOverlayScrollbars } from './core/scrollbars';
import { ConnectionBanner } from './layout/connection-banner';
import { TopBar } from './layout/top-bar';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, TopBar, ConnectionBanner],
  changeDetection: ChangeDetectionStrategy.OnPush,
  // Fixed-height shell: <main> is the scroll container, so pages can also fill exactly the viewport (review on xl).
  host: { class: 'flex h-dvh flex-col' },
  template: `
    <app-top-bar class="shrink-0" />
    <app-connection-banner class="shrink-0" />
    <main class="min-h-0 flex-1 overflow-y-auto">
      <div class="mx-auto flex min-h-full max-w-[1800px] flex-col p-4 lg:p-5">
        <router-outlet />
      </div>
    </main>
  `,
})
export class App {
  constructor() {
    if (needsOverlayScrollbars())
      inject(DestroyRef).onDestroy(installOverlayScrollbars(inject(DOCUMENT)));
  }
}
