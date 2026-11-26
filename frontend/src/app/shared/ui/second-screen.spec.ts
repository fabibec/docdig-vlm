import { ChangeDetectionStrategy, Component, signal } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SecondScreen, SecondScreenSlot } from './second-screen';

/**
 * A stand-in for the popup: its own document, plus the few Window members the service uses.
 * `window.open(url)` "navigates" it to `url`; `loaded` says whether that document has finished loading.
 */
function fakePopup() {
  const doc = document.implementation.createHTMLDocument('');
  Object.defineProperty(doc, 'defaultView', { value: window }); // a real popup document has its window
  const listeners: Record<string, () => void> = {};
  let loaded = true;
  Object.defineProperty(doc, 'readyState', { get: () => (loaded ? 'complete' : 'loading') });
  const w = {
    document: doc,
    location: { href: 'about:blank' },
    closed: false,
    addEventListener: (type: string, l: () => void) => {
      listeners[type] = l;
    },
    close: vi.fn(() => {
      w.closed = true;
      listeners['pagehide']?.();
    }),
    moveTo: vi.fn(),
    resizeTo: vi.fn(),
  };
  return {
    w,
    doc,
    hide: () => listeners['pagehide']?.(),
    setLoaded: (v: boolean) => {
      loaded = v;
    },
  };
}

@Component({
  imports: [SecondScreenSlot],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <p id="stays">here</p>
    <div *appSecondScreen="'main'" id="moves">
      {{ n() }}
      @if (n() > 1) { <span id="late">late</span> }
    </div>
  `,
})
class Host {
  readonly n = signal(1);
}

describe('SecondScreen', () => {
  let screen: SecondScreen;
  let popup: ReturnType<typeof fakePopup>;
  let open: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    TestBed.configureTestingModule({});
    screen = TestBed.inject(SecondScreen);
    popup = fakePopup();
    open = vi.spyOn(window, 'open').mockImplementation((url) => {
      popup.w.location.href = String(url);
      return popup.w as unknown as Window;
    });
    // jsdom has no blob URLs.
    Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:popup'), revokeObjectURL: vi.fn() });
  });

  afterEach(() => {
    screen.close();
    vi.restoreAllMocks();
    document.documentElement.className = '';
    document.head.querySelectorAll('[data-test]').forEach((n) => {
      n.remove();
    });
  });

  it('opens a popup with a header and a main slot', () => {
    screen.open();
    expect(open).toHaveBeenCalledOnce();
    expect(screen.isOpen()).toBe(true);
    expect(popup.doc.body.contains(screen.slot('header'))).toBe(true);
    expect(popup.doc.body.contains(screen.slot('main'))).toBe(true);
  });

  it('loads a real document into the popup instead of using the initial about:blank', () => {
    screen.open();
    expect(open.mock.calls[0][0]).toBe('blob:popup');
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:popup');
    expect(popup.doc.title).toBe(document.title);
  });

  it('waits until the popup document has loaded', () => {
    vi.useFakeTimers();
    popup.setLoaded(false);
    screen.open();
    expect(screen.isOpen()).toBe(false);
    screen.open(); // a second click while loading does not open another window
    expect(open).toHaveBeenCalledOnce();
    popup.setLoaded(true);
    vi.advanceTimersByTime(50);
    expect(screen.isOpen()).toBe(true);
    vi.useRealTimers();
  });

  it('close() while the popup is still loading closes it', () => {
    vi.useFakeTimers();
    popup.setLoaded(false);
    screen.open();
    screen.close();
    vi.advanceTimersByTime(50);
    expect(popup.w.close).toHaveBeenCalled();
    expect(screen.isOpen()).toBe(false);
    vi.useRealTimers();
  });

  it('gives up when the popup never finishes loading', () => {
    vi.useFakeTimers();
    popup.setLoaded(false);
    screen.open();
    vi.advanceTimersByTime(11_000);
    expect(popup.w.close).toHaveBeenCalled();
    expect(screen.isOpen()).toBe(false);
    vi.useRealTimers();
  });

  it('copies stylesheets, also ones added later, and mirrors the <html> class and lang', async () => {
    const style = document.createElement('style');
    style.setAttribute('data-test', '');
    style.textContent = '.a{}';
    document.head.append(style);
    document.documentElement.className = 'dark';
    screen.open();
    expect(popup.doc.head.textContent).toMatch(/\.a\s*\{\s*\}/);
    expect(popup.doc.documentElement.className).toBe('dark');

    const later = document.createElement('style');
    later.setAttribute('data-test', '');
    later.textContent = '.b{}';
    document.head.append(later);
    document.documentElement.className = '';
    document.documentElement.lang = 'fr';
    await new Promise((r) => setTimeout(r)); // MutationObserver callbacks
    expect([...popup.doc.head.querySelectorAll('style')].map((s) => s.textContent)).toContain(
      '.b{}',
    );
    expect(popup.doc.documentElement.className).toBe('');
    expect(popup.doc.documentElement.lang).toBe('fr');
  });

  it('draws overlay scrollbars in the popup where the browser needs them', () => {
    vi.stubGlobal('CSS', { supports: () => true });
    screen.open();
    expect(popup.doc.querySelectorAll('.overlay-scrollbar-thumb')).toHaveLength(2);
    vi.unstubAllGlobals();
  });

  it('reports a blocked popup and stays closed', () => {
    open.mockReturnValue(null);
    screen.open();
    expect(screen.isOpen()).toBe(false);
    expect(screen.blocked()).toBe(true);
  });

  it('notices when the user closes the popup', () => {
    screen.open();
    popup.hide();
    expect(screen.isOpen()).toBe(false);
    expect(screen.slot('main')).toBeNull();
  });

  it('toggle() opens and closes the popup', () => {
    screen.toggle();
    expect(screen.isOpen()).toBe(true);
    screen.toggle();
    expect(popup.w.close).toHaveBeenCalledOnce();
    expect(screen.isOpen()).toBe(false);
  });

  it('moves the popup to another monitor when the browser allows it', async () => {
    const other = { availLeft: 1920, availTop: 0, availWidth: 2560, availHeight: 1400 };
    const current = { availLeft: 0, availTop: 0, availWidth: 1920, availHeight: 1040 };
    vi.stubGlobal(
      'getScreenDetails',
      vi.fn(async () => ({ screens: [current, other], currentScreen: current })),
    );
    screen.open();
    await new Promise((r) => setTimeout(r));
    expect(popup.w.moveTo).toHaveBeenCalledWith(1920, 0);
    expect(popup.w.resizeTo).toHaveBeenCalledWith(2560, 1400);
    vi.unstubAllGlobals();
  });

  it('keeps the popup where it is when the monitor permission is denied', async () => {
    vi.stubGlobal(
      'getScreenDetails',
      vi.fn(async () => {
        throw new DOMException('denied', 'NotAllowedError');
      }),
    );
    screen.open();
    await new Promise((r) => setTimeout(r));
    expect(popup.w.moveTo).not.toHaveBeenCalled();
    expect(screen.isOpen()).toBe(true);
    vi.unstubAllGlobals();
  });

  describe('SecondScreenSlot', () => {
    let fixture: ComponentFixture<Host>;
    const own = () => fixture.nativeElement as HTMLElement;

    beforeEach(() => {
      fixture = TestBed.createComponent(Host);
      fixture.detectChanges();
    });

    it('renders in place while the second screen is closed', () => {
      expect(own().querySelector('#moves')?.textContent?.trim()).toBe('1');
    });

    it('moves into the popup and keeps its bindings live, then comes back', () => {
      screen.open();
      fixture.detectChanges();
      expect(own().querySelector('#moves')).toBeNull();
      expect(own().querySelector('#stays')).not.toBeNull();
      const moved = screen.slot('main')!.querySelector('#moves')!;
      expect(moved.textContent?.trim()).toBe('1');

      fixture.componentInstance.n.set(2);
      fixture.detectChanges();
      expect(moved.textContent).toContain('2');
      expect(moved.querySelector('#late')).not.toBeNull();

      popup.hide();
      fixture.detectChanges();
      expect(popup.doc.querySelector('#moves')).toBeNull();
      expect(own().querySelector('#moves')?.textContent).toContain('2');
    });

    it('removes its content from the popup when the host is destroyed', () => {
      screen.open();
      fixture.detectChanges();
      fixture.destroy();
      expect(popup.doc.querySelector('#moves')).toBeNull();
    });
  });
});
