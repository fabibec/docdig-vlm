import { HttpErrorResponse, type HttpInterceptorFn, HttpResponse } from '@angular/common/http';
import { computed, DestroyRef, effect, Injectable, inject, signal } from '@angular/core';
import { tap } from 'rxjs';

import { Realtime } from '../realtime/realtime.service';

/** The live socket may blip (deploy, laptop sleep); only a longer outage counts as "server down". */
export const WS_GRACE_MS = 3000;

/** No response at all (status 0) or a proxy saying the backend is gone. */
export function isUnreachable(status: number): boolean {
  return status === 0 || status === 502 || status === 503 || status === 504;
}

/** i18n key explaining a failed read: the server could not be reached, or it answered with an error. */
export function errorKey(err: unknown): 'net.unreachableText' | 'net.serverErrorText' {
  return err instanceof HttpErrorResponse && isUnreachable(err.status)
    ? 'net.unreachableText'
    : 'net.serverErrorText';
}

/**
 * Whether the browser is offline or the backend can't be reached.
 * Fed by the browser's online/offline events, the live socket (`Realtime.connected`) and every HTTP response
 * (`connectionInterceptor`): an unreachable status marks the server down, any other response clears it.
 */
@Injectable({ providedIn: 'root' })
export class Connection {
  private readonly rt = inject(Realtime);
  readonly offline = signal(typeof navigator !== 'undefined' && navigator.onLine === false);
  private readonly httpDown = signal(false);
  private readonly wsDown = signal(false);
  /** Online, but the backend does not answer. */
  readonly serverDown = computed(() => !this.offline() && (this.httpDown() || this.wsDown()));
  readonly unreachable = computed(() => this.offline() || this.serverDown());

  private timer?: ReturnType<typeof setTimeout>;

  constructor() {
    const online = () => {
      this.offline.set(false);
      this.rt.reconnectNow();
    };
    const offline = () => this.offline.set(true);
    window.addEventListener('online', online);
    window.addEventListener('offline', offline);

    effect(() => {
      clearTimeout(this.timer);
      if (this.rt.connected()) {
        this.wsDown.set(false);
        this.httpDown.set(false);
      } else {
        this.timer = setTimeout(() => this.wsDown.set(true), WS_GRACE_MS);
      }
    });

    inject(DestroyRef).onDestroy(() => {
      clearTimeout(this.timer);
      window.removeEventListener('online', online);
      window.removeEventListener('offline', offline);
    });
  }

  report(status: number): void {
    this.httpDown.set(isUnreachable(status));
  }

  retry(): void {
    this.rt.reconnectNow();
  }
}

/** Reports every HTTP outcome to `Connection`. */
export const connectionInterceptor: HttpInterceptorFn = (req, next) => {
  const conn = inject(Connection);
  return next(req).pipe(
    tap({
      next: (ev) => {
        if (ev instanceof HttpResponse) conn.report(ev.status);
      },
      error: (err: unknown) => {
        if (err instanceof HttpErrorResponse) conn.report(err.status);
      },
    }),
  );
};
