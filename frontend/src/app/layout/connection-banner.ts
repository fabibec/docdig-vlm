import { ChangeDetectionStrategy, Component, inject } from '@angular/core';
import { NgIcon, provideIcons } from '@ng-icons/core';
import { lucideServerOff, lucideWifiOff } from '@ng-icons/lucide';

import { TPipe } from '../core/i18n/i18n';
import { Connection } from '../core/net/connection';

/** Shown below the top bar while the browser is offline or the backend does not answer. */
@Component({
  selector: 'app-connection-banner',
  imports: [TPipe, NgIcon],
  providers: [provideIcons({ lucideWifiOff, lucideServerOff })],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div role="status" aria-live="polite">
      @if (conn.unreachable()) {
        <div class="border-b border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-900 dark:bg-amber-950/60 dark:text-amber-200">
          <div class="mx-auto flex max-w-[1800px] items-center gap-2 px-4 py-1.5 text-sm">
            <ng-icon [name]="conn.offline() ? 'lucideWifiOff' : 'lucideServerOff'" size="1rem" class="shrink-0" />
            <span>{{ (conn.offline() ? 'net.offline' : 'net.serverDown') | t }}</span>
            @if (!conn.offline()) {
              <button type="button" class="ml-auto font-medium underline underline-offset-2" (click)="conn.retry()">
                {{ 'net.retryNow' | t }}
              </button>
            }
          </div>
        </div>
      }
    </div>
  `,
})
export class ConnectionBanner {
  protected readonly conn = inject(Connection);
}
