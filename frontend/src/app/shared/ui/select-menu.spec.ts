import { ChangeDetectionStrategy, Component, signal } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { beforeEach, describe, expect, it } from 'vitest';

import { SelectMenu, type SelectOption } from './select-menu';

@Component({
  imports: [SelectMenu],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <p id="outside">outside</p>
    <app-select-menu [options]="options" [(value)]="value" label="Page" />
  `,
})
class Host {
  readonly options: SelectOption<number>[] = [
    { value: 1, label: '1' },
    { value: 2, label: '2 (3)' },
    { value: 3, label: '3' },
  ];
  readonly value = signal<number | null>(1);
}

describe('SelectMenu', () => {
  let fixture: ComponentFixture<Host>;
  const el = () => fixture.nativeElement as HTMLElement;
  const button = () => el().querySelector<HTMLButtonElement>('button[role="combobox"]')!;
  const list = () => el().querySelector('[role="listbox"]');
  const option = (v: number) =>
    el().querySelector<HTMLElement>(`[role="option"][data-value="${v}"]`)!;
  const key = (k: string) => {
    button().dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true }));
    fixture.detectChanges();
  };

  beforeEach(() => {
    fixture = TestBed.createComponent(Host);
    fixture.detectChanges();
  });

  it('shows the label of the current value and exposes the value', () => {
    expect(button().textContent?.trim()).toBe('1');
    expect(button().getAttribute('aria-label')).toBe('Page');
    expect(el().querySelector('app-select-menu')!.getAttribute('data-value')).toBe('1');
    expect(list()).toBeNull();
  });

  it('opens on click and picks an option', () => {
    button().click();
    fixture.detectChanges();
    expect(button().getAttribute('aria-expanded')).toBe('true');
    expect(option(1).getAttribute('aria-selected')).toBe('true');
    option(2).click();
    fixture.detectChanges();
    expect(fixture.componentInstance.value()).toBe(2);
    expect(button().textContent?.trim()).toBe('2 (3)');
    expect(list()).toBeNull();
  });

  it('closes on a click outside without changing the value', () => {
    button().click();
    fixture.detectChanges();
    el()
      .querySelector('#outside')!
      .dispatchEvent(new Event('pointerdown', { bubbles: true }));
    fixture.detectChanges();
    expect(list()).toBeNull();
    expect(fixture.componentInstance.value()).toBe(1);
  });

  it('works with the keyboard', () => {
    key('ArrowDown'); // opens on the current value
    expect(list()).not.toBeNull();
    key('ArrowDown');
    key('ArrowDown');
    key('ArrowDown'); // stops at the last option
    expect(button().getAttribute('aria-activedescendant')).toBe(option(3).id);
    key('Home');
    expect(button().getAttribute('aria-activedescendant')).toBe(option(1).id);
    key('End');
    key('Enter');
    expect(fixture.componentInstance.value()).toBe(3);
    expect(list()).toBeNull();

    key('ArrowUp');
    key('Escape');
    expect(list()).toBeNull();
    expect(fixture.componentInstance.value()).toBe(3);
  });

  it('closes on a click outside when it lives in another document (second screen)', () => {
    const other = document.implementation.createHTMLDocument('');
    const host = el().querySelector('app-select-menu')!;
    other.body.append(host);
    host.querySelector('button')!.click();
    fixture.detectChanges();
    expect(host.querySelector('[role="listbox"]')).not.toBeNull();
    other.body.dispatchEvent(new Event('pointerdown', { bubbles: true }));
    fixture.detectChanges();
    expect(host.querySelector('[role="listbox"]')).toBeNull();
  });
});
