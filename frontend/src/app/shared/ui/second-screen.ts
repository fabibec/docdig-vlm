import {
  DestroyRef,
  Directive,
  effect,
  Injectable,
  inject,
  input,
  signal,
  TemplateRef,
  untracked,
  ViewContainerRef,
} from '@angular/core';

import { installOverlayScrollbars, needsOverlayScrollbars } from '../../core/scrollbars';

export type ScreenSlot = 'header' | 'main';

const WINDOW_NAME = 'docdig-second-screen';
const POPUP_HTML = '<!doctype html><html><head><meta charset="utf-8"></head><body></body></html>';
const LOAD_TIMEOUT_MS = 10_000;

/** The part of the Window Management API we use (Chromium only, behind a permission). */
interface ScreenDetails {
  screens: { availLeft: number; availTop: number; availWidth: number; availHeight: number }[];
  currentScreen: unknown;
}

/**
 * A popup window on the same origin that parts of a page can be moved into (see `SecondScreenSlot`).
 * The popup has no app of its own: the main window renders into its DOM, so state is shared for free.
 * Stylesheets and the `<html>` class/lang (dark mode, language) are mirrored from the main document.
 */
@Injectable({ providedIn: 'root' })
export class SecondScreen {
  private readonly win = signal<Window | null>(null);
  private readonly slots = signal<Partial<Record<ScreenSlot, HTMLElement>>>({});
  /** True after `open()` was refused by the browser (popup blocker). Cleared by the next attempt. */
  readonly blocked = signal(false);
  private observers: MutationObserver[] = [];
  /** Popup that is still loading its document (not usable yet). */
  private loading: Window | null = null;

  constructor() {
    // A reload or close of the main window must not leave an empty popup behind.
    window.addEventListener('pagehide', () => this.close());
  }

  isOpen(): boolean {
    return this.win() !== null;
  }

  /** Element that content for `slot` is moved into, or null while the second screen is closed. */
  slot(name: ScreenSlot): HTMLElement | null {
    return this.slots()[name] ?? null;
  }

  toggle(): void {
    if (this.isOpen()) this.close();
    else this.open();
  }

  /**
   * Must run inside a user gesture (click), otherwise the browser blocks the popup.
   * The popup loads a real (blob, same-origin) document instead of staying on the initial `about:blank`:
   * browsers treat that initial document specially, e.g. Firefox does not open `<select>` dropdowns in it.
   */
  open(): void {
    if (this.isOpen() || this.loading) return;
    const url = URL.createObjectURL(new Blob([POPUP_HTML], { type: 'text/html' }));
    const w = window.open(url, WINDOW_NAME, 'popup,width=1280,height=900');
    this.blocked.set(!w);
    if (!w) {
      URL.revokeObjectURL(url);
      return;
    }
    this.loading = w;
    void this.placeOnOtherScreen(w);
    const started = Date.now();
    const poll = () => {
      if (this.loading !== w) return URL.revokeObjectURL(url); // closed while loading
      let ready = false;
      try {
        ready = w.location.href === url && w.document.readyState === 'complete';
      } catch {
        // Briefly not accessible while the popup navigates.
      }
      if (ready || w.closed || Date.now() - started > LOAD_TIMEOUT_MS) {
        this.loading = null;
        URL.revokeObjectURL(url);
        if (ready && !w.closed) this.setUp(w);
        else w.close();
        return;
      }
      setTimeout(poll, 30);
    };
    poll();
  }

  private setUp(w: Window): void {
    const doc = w.document;
    doc.head.replaceChildren();
    const base = doc.createElement('base');
    base.href = document.baseURI;
    doc.head.append(base);
    doc.title = document.title;
    this.mirrorHead(doc);
    this.mirrorRootAttributes(doc);

    const shell = doc.createElement('div');
    shell.className = 'flex h-dvh flex-col gap-4 bg-background p-4 text-foreground lg:p-5';
    const header = doc.createElement('div');
    header.className = 'shrink-0';
    const main = doc.createElement('div');
    main.className = 'flex min-h-0 flex-1 flex-col';
    shell.append(header, main);
    doc.body.replaceChildren(shell);
    doc.body.className = document.body.className;

    if (needsOverlayScrollbars()) installOverlayScrollbars(doc); // goes away with the popup's document
    w.addEventListener('pagehide', () => this.detach(w));
    this.win.set(w);
    this.slots.set({ header, main });
    void this.placeOnOtherScreen(w);
  }

  close(): void {
    if (this.loading) {
      this.loading.close();
      this.loading = null;
    }
    const w = this.win();
    if (!w) return;
    this.detach(w);
    w.close();
  }

  private detach(w: Window): void {
    if (this.win() !== w) return;
    for (const o of this.observers) o.disconnect();
    this.observers = [];
    this.slots.set({});
    this.win.set(null);
  }

  /**
   * Copy stylesheets now and whenever Angular or the dev server adds more.
   * Loaded sheets are copied as parsed rules: a cloned `<link>` would load again, and the production
   * build loads its CSS through a `media="print"` + onload swap that does not run in the popup.
   */
  private mirrorHead(doc: Document): void {
    for (const sheet of Array.from(document.styleSheets)) {
      let css: string | null = null;
      try {
        css = Array.from(sheet.cssRules, (r) => r.cssText).join('\n');
      } catch {
        // Cross-origin sheet: its rules can't be read, so let the popup load it itself.
      }
      if (css !== null) {
        const style = doc.createElement('style');
        style.textContent = css;
        doc.head.append(style);
      } else if (sheet.ownerNode) {
        doc.head.append(sheet.ownerNode.cloneNode(true));
      }
    }
    const copy = (n: Node) => {
      if (n instanceof HTMLStyleElement || (n instanceof HTMLLinkElement && n.rel === 'stylesheet'))
        doc.head.append(n.cloneNode(true));
    };
    const o = new MutationObserver((records) => {
      for (const r of records) r.addedNodes.forEach(copy);
    });
    o.observe(document.head, { childList: true });
    this.observers.push(o);
  }

  /** `.dark` and `lang` live on `<html>` (Theme, I18n). */
  private mirrorRootAttributes(doc: Document): void {
    const src = document.documentElement,
      dst = doc.documentElement;
    const sync = () => {
      dst.className = src.className;
      dst.lang = src.lang;
    };
    sync();
    const o = new MutationObserver(sync);
    o.observe(src, { attributes: true, attributeFilter: ['class', 'lang'] });
    this.observers.push(o);
  }

  /** Best effort: move the popup to a monitor other than the current one (needs the window-management permission). */
  private async placeOnOtherScreen(w: Window): Promise<void> {
    const get = (window as { getScreenDetails?: () => Promise<ScreenDetails> }).getScreenDetails;
    if (!get) return;
    try {
      const details = await get.call(window);
      const other = details.screens.find((s) => s !== details.currentScreen);
      if (!other || w.closed) return;
      w.moveTo(other.availLeft, other.availTop);
      w.resizeTo(other.availWidth, other.availHeight);
    } catch {
      // Permission denied or API unavailable: the user can drag the window over.
    }
  }
}

/**
 * Structural directive: renders its template in place, or inside the given second-screen slot while
 * the second screen is open. The view lives in this container either way (change detection, queries and
 * bindings keep working); only its DOM nodes move.
 *
 * Use it on a single element (`<section *appSecondScreen="'main'">`): Angular inserts nodes created later
 * by root-level control flow next to the original anchor, so the root must be one element.
 */
@Directive({ selector: '[appSecondScreen]' })
export class SecondScreenSlot {
  readonly slotName = input.required<ScreenSlot>({ alias: 'appSecondScreen' });
  private readonly tpl = inject(TemplateRef);
  private readonly vcr = inject(ViewContainerRef);
  private readonly screen = inject(SecondScreen);

  constructor() {
    effect(() => {
      const target = this.screen.slot(this.slotName());
      untracked(() => {
        this.vcr.clear();
        const view = this.vcr.createEmbeddedView(this.tpl);
        if (target) target.append(...view.rootNodes);
      });
    });
    inject(DestroyRef).onDestroy(() => this.vcr.clear());
  }
}
