import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { I18n } from '../../core/i18n/i18n';
import { PageMetaButton } from './page-meta-button';

describe('PageMetaButton', () => {
  let fixture: ComponentFixture<PageMetaButton>;
  let http: HttpTestingController;
  let t: I18n['t'];

  const button = () =>
    (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>(
      'button[data-meta-state]',
    )!;
  const modal = () =>
    document.querySelector<HTMLElement>('.cdk-overlay-container app-page-meta-form');

  async function openAndFill() {
    button().click();
    fixture.detectChanges();
    await fixture.whenStable();
    for (const [name, value] of [
      ['ringer', 'A'],
      ['year', '1977'],
    ]) {
      const input = modal()!.querySelector<HTMLInputElement>(`input[name="${name}"]`)!;
      input.value = value;
      input.dispatchEvent(new Event('input'));
    }
    fixture.detectChanges();
    modal()!.querySelector<HTMLButtonElement>('button[type="submit"]')!.click();
  }

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [PageMetaButton],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    const i18n = TestBed.inject(I18n);
    i18n.lang.set('en');
    t = i18n.t.bind(i18n);
    http = TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(PageMetaButton);
    fixture.componentRef.setInput('slug', 'd1');
    fixture.componentRef.setInput('page', 2);
    fixture.componentRef.setInput('meta', { ringer: null, year: null, first_ring_no: null });
    fixture.detectChanges();
  });

  afterEach(() => http.verify());

  it('shows the missing state, or the ringer and year once complete', () => {
    expect(button().getAttribute('data-meta-state')).toBe('missing');
    expect(button().textContent).toContain(t('meta.missing'));
    fixture.componentRef.setInput('meta', { ringer: 'L. Jenni', year: 1977, first_ring_no: null });
    fixture.detectChanges();
    expect(button().getAttribute('data-meta-state')).toBe('complete');
    expect(button().textContent).toContain('L. Jenni · 1977');
  });

  it('compact: icon only, the state in the label', () => {
    fixture.componentRef.setInput('compact', true);
    fixture.detectChanges();
    expect(button().textContent?.trim()).toBe('');
    expect(button().getAttribute('aria-label')).toBe(`${t('meta.edit')}: ${t('meta.missing')}`);
  });

  it('saves in the modal, closes it and emits saved', async () => {
    const saved = vi.fn();
    fixture.componentInstance.saved.subscribe(saved);
    await openAndFill();
    const req = http.expectOne('/api/docs/d1/page/2/meta');
    expect(req.request.method).toBe('PUT');
    expect(req.request.body).toEqual({ ringer: 'A', year: 1977, first_ring_no: null });
    req.flush({ doc: {}, resolved_flag_ids: [7] });
    fixture.detectChanges();
    await fixture.whenStable();
    expect(saved).toHaveBeenCalledOnce();
    expect(modal()).toBeNull();
  });

  it('keeps the modal open with an error when saving fails', async () => {
    const saved = vi.fn();
    fixture.componentInstance.saved.subscribe(saved);
    await openAndFill();
    http
      .expectOne('/api/docs/d1/page/2/meta')
      .flush({ detail: 'nope' }, { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(modal()!.textContent).toContain(t('meta.saveFailed'));
    expect(saved).not.toHaveBeenCalled();
  });
});
