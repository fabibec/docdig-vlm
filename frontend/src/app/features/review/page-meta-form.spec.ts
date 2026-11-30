import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PageMeta, PageMetaUpdate } from '../../core/api/api.types';
import { I18n } from '../../core/i18n/i18n';
import { PageMetaForm } from './page-meta-form';

describe('PageMetaForm', () => {
  let fixture: ComponentFixture<PageMetaForm>;
  let t: I18n['t'];
  let saved: ReturnType<typeof vi.fn<(b: PageMetaUpdate) => void>>;

  const el = () => fixture.nativeElement as HTMLElement;
  const input = (name: string) => el().querySelector<HTMLInputElement>(`input[name="${name}"]`)!;
  const saveButton = () => el().querySelector<HTMLButtonElement>('button[type="submit"]')!;
  const state = () => el().querySelector('[data-meta-state]')!.getAttribute('data-meta-state');

  function type(name: string, value: string) {
    input(name).value = value;
    input(name).dispatchEvent(new Event('input'));
    fixture.detectChanges();
  }

  function setMeta(meta: PageMeta | null) {
    fixture.componentRef.setInput('meta', meta);
    fixture.detectChanges();
  }

  beforeEach(() => {
    TestBed.configureTestingModule({ imports: [PageMetaForm] });
    const i18n = TestBed.inject(I18n);
    i18n.lang.set('en');
    t = i18n.t.bind(i18n);
    fixture = TestBed.createComponent(PageMetaForm);
    saved = vi.fn<(b: PageMetaUpdate) => void>();
    fixture.componentInstance.save.subscribe(saved);
    setMeta({ ringer: null, year: null, first_ring_no: null });
  });

  it('marks missing metadata and keeps Save disabled until ringer and year are valid', () => {
    expect(state()).toBe('missing');
    expect(el().textContent).toContain(t('meta.missing'));
    expect(saveButton().disabled).toBe(true);
    type('ringer', 'L. Jenni');
    expect(saveButton().disabled).toBe(true);
    type('year', '1977');
    expect(saveButton().disabled).toBe(false);
    expect(fixture.componentInstance.pending()).toEqual({
      ringer: 'L. Jenni',
      year: 1977,
      first_ring_no: null,
    });
  });

  it('emits the trimmed metadata on submit (Enter)', () => {
    type('ringer', ' L. Jenni ');
    type('year', '1977');
    type('first_ring_no', ' A 535501 ');
    el().querySelector('form')!.dispatchEvent(new Event('submit'));
    expect(saved).toHaveBeenCalledWith({
      ringer: 'L. Jenni',
      year: 1977,
      first_ring_no: 'A 535501',
    });
  });

  it('shows an error for an out-of-range year', () => {
    type('ringer', 'A');
    type('year', '1850');
    expect(el().querySelector('[role="alert"]')!.textContent).toContain(
      t('meta.yearInvalid', { min: 1900, max: new Date().getFullYear() }),
    );
    expect(input('year').getAttribute('aria-invalid')).toBe('true');
    expect(saveButton().disabled).toBe(true);
  });

  it('prefills stored metadata, shows it as complete and has nothing to save until changed', () => {
    setMeta({ ringer: 'L. Jenni', year: 1977, first_ring_no: null });
    expect(state()).toBe('complete');
    expect(input('ringer').value).toBe('L. Jenni');
    expect(input('year').value).toBe('1977');
    expect(saveButton().disabled).toBe(true);
    type('first_ring_no', 'A 1');
    expect(saveButton().disabled).toBe(false);
  });

  it('drops the typed draft when another page is shown', () => {
    type('ringer', 'typed');
    setMeta({ ringer: 'Other', year: 2001, first_ring_no: null });
    expect(input('ringer').value).toBe('Other');
  });

  it('disables Save while busy', () => {
    type('ringer', 'A');
    type('year', '1977');
    fixture.componentRef.setInput('busy', true);
    fixture.detectChanges();
    expect(saveButton().disabled).toBe(true);
  });
});
