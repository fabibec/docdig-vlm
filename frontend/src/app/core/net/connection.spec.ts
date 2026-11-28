import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ConnectionBanner } from '../../layout/connection-banner';
import { I18n } from '../i18n/i18n';
import { Realtime } from '../realtime/realtime.service';
import {
  Connection,
  connectionInterceptor,
  errorKey,
  isUnreachable,
  WS_GRACE_MS,
} from './connection';

class MockRealtime {
  readonly connected = signal(true);
  readonly reconnectNow = vi.fn();
}

describe('Connection', () => {
  let rt: MockRealtime;
  let conn: Connection;
  let http: HttpClient;
  let ctl: HttpTestingController;

  const flush = () => TestBed.tick();

  beforeEach(() => {
    vi.useFakeTimers();
    rt = new MockRealtime();
    TestBed.configureTestingModule({
      providers: [
        { provide: Realtime, useValue: rt },
        provideHttpClient(withInterceptors([connectionInterceptor])),
        provideHttpClientTesting(),
      ],
    });
    conn = TestBed.inject(Connection);
    http = TestBed.inject(HttpClient);
    ctl = TestBed.inject(HttpTestingController);
    flush();
  });

  afterEach(() => {
    TestBed.resetTestingModule();
    vi.useRealTimers();
  });

  it('classifies unreachable statuses', () => {
    expect([0, 502, 503, 504].every(isUnreachable)).toBe(true);
    expect([200, 404, 409, 500].some(isUnreachable)).toBe(false);
  });

  it('is fine while the socket is connected', () => {
    expect(conn.unreachable()).toBe(false);
  });

  it('marks the server down only after the socket stayed down for the grace period', () => {
    rt.connected.set(false);
    flush();
    vi.advanceTimersByTime(WS_GRACE_MS - 1);
    expect(conn.serverDown()).toBe(false);
    vi.advanceTimersByTime(1);
    expect(conn.serverDown()).toBe(true);
    rt.connected.set(true);
    flush();
    expect(conn.serverDown()).toBe(false);
  });

  it('a short socket blip is not reported', () => {
    rt.connected.set(false);
    flush();
    vi.advanceTimersByTime(1000);
    rt.connected.set(true);
    flush();
    vi.advanceTimersByTime(WS_GRACE_MS);
    expect(conn.serverDown()).toBe(false);
  });

  it('a request without response marks the server down, the next answer clears it', () => {
    http.get('/api/x').subscribe({ error: () => {} });
    ctl.expectOne('/api/x').error(new ProgressEvent('error'), { status: 0 });
    expect(conn.serverDown()).toBe(true);

    http.get('/api/y').subscribe({ error: () => {} });
    ctl.expectOne('/api/y').flush('nope', { status: 404, statusText: 'Not Found' });
    expect(conn.serverDown()).toBe(false);
  });

  it('a gateway error marks the server down, a success clears it', () => {
    http.get('/api/x').subscribe({ error: () => {} });
    ctl.expectOne('/api/x').flush('', { status: 503, statusText: 'Unavailable' });
    expect(conn.serverDown()).toBe(true);
    http.get('/api/y').subscribe();
    ctl.expectOne('/api/y').flush({});
    expect(conn.serverDown()).toBe(false);
  });

  it('follows the browser online/offline events and reconnects when back online', () => {
    window.dispatchEvent(new Event('offline'));
    expect(conn.offline()).toBe(true);
    expect(conn.unreachable()).toBe(true);
    window.dispatchEvent(new Event('online'));
    expect(conn.offline()).toBe(false);
    expect(rt.reconnectNow).toHaveBeenCalled();
  });

  it('offline wins over server down', () => {
    rt.connected.set(false);
    flush();
    vi.advanceTimersByTime(WS_GRACE_MS);
    window.dispatchEvent(new Event('offline'));
    expect(conn.serverDown()).toBe(false);
    window.dispatchEvent(new Event('online'));
  });

  it('errorKey tells unreachable from server errors', async () => {
    const { HttpErrorResponse } = await import('@angular/common/http');
    expect(errorKey(new HttpErrorResponse({ status: 0 }))).toBe('net.unreachableText');
    expect(errorKey(new HttpErrorResponse({ status: 500 }))).toBe('net.serverErrorText');
    expect(errorKey(new Error('x'))).toBe('net.serverErrorText');
  });

  describe('banner', () => {
    it('is hidden while connected, explains the outage and retries on click', () => {
      const t = TestBed.inject(I18n).t.bind(TestBed.inject(I18n));
      const fixture = TestBed.createComponent(ConnectionBanner);
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;
      expect(el.textContent?.trim()).toBe('');

      rt.connected.set(false);
      flush();
      vi.advanceTimersByTime(WS_GRACE_MS);
      fixture.detectChanges();
      expect(el.textContent).toContain(t('net.serverDown'));
      el.querySelector('button')!.click();
      expect(rt.reconnectNow).toHaveBeenCalled();

      window.dispatchEvent(new Event('offline'));
      fixture.detectChanges();
      expect(el.textContent).toContain(t('net.offline'));
      expect(el.querySelector('button')).toBeNull();
      window.dispatchEvent(new Event('online'));
    });
  });
});
