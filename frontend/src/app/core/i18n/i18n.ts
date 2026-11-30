import {
  computed,
  effect,
  Injectable,
  inject,
  Pipe,
  type PipeTransform,
  signal,
} from '@angular/core';

import { type Dictionary, de, type TranslationKey } from './de';
import { en } from './en';
import { fr } from './fr';

export type Lang = 'en' | 'de' | 'fr';
/** Order of the language selector. */
export const LANGS: Lang[] = ['en', 'de', 'fr'];
const FALLBACK: Lang = 'en';
const DICTS: Record<Lang, Dictionary> = { de, fr, en };
const STORAGE_KEY = 'docdig.lang';

type Params = Record<string, string | number>;

/**
 * The first of the user's preferred system/browser languages that we support (`navigator.languages` is ordered by
 * preference, e.g. ["it-CH", "de-CH", "en"] -> de). English if none matches.
 */
export function systemLang(): Lang {
  const prefs = navigator.languages?.length ? navigator.languages : [navigator.language];
  for (const tag of prefs) {
    const lang = tag?.slice(0, 2).toLowerCase() as Lang;
    if (LANGS.includes(lang)) return lang;
  }
  return FALLBACK;
}

/** A language picked in the top bar wins; otherwise follow the system language. */
function initialLang(): Lang {
  const stored = localStorage.getItem(STORAGE_KEY) as Lang | null;
  return stored && LANGS.includes(stored) ? stored : systemLang();
}

@Injectable({ providedIn: 'root' })
export class I18n {
  readonly lang = signal<Lang>(initialLang());
  private readonly dict = computed(() => DICTS[this.lang()]);
  /** Locale for Intl/date formatting. */
  readonly locale = computed(() => ({ de: 'de-CH', fr: 'fr-CH', en: 'en-GB' })[this.lang()]);

  constructor() {
    effect(() => {
      const lang = this.lang();
      // Only a choice that differs from the system language is stored, so the app keeps following the system
      // language (e.g. after it changes) until the user overrides it.
      if (lang === systemLang()) localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, lang);
      document.documentElement.lang = lang;
    });
  }

  t(key: TranslationKey | string, params?: Params): string {
    let text: string = (this.dict() as Record<string, string>)[key] ?? key;
    if (params)
      for (const [k, v] of Object.entries(params)) text = text.replaceAll(`{${k}}`, String(v));
    return text;
  }

  has(key: string): key is TranslationKey {
    return key in de;
  }
}

/** `{{ 'key' | t }}` / `{{ 'key' | t: { n: 3 } }}`. Impure so it reacts to language changes. */
@Pipe({ name: 't', pure: false })
export class TPipe implements PipeTransform {
  private i18n = inject(I18n);
  transform(key: TranslationKey | string, params?: Params): string {
    return this.i18n.t(key, params);
  }
}
