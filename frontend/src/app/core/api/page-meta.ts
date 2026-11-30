/** Page metadata (ringer, year, first ring number): validation shared by the upload dialog and the review. */

import type { PageMeta, PageMetaUpdate } from './api.types';

/** Same bounds as the backend (`schemas.check_year`). */
export const MIN_YEAR = 1900;
export const MAX_RINGER = 120;
export const MAX_RING_NO = 40;

/** The form's text fields, as typed. */
export interface MetaDraft {
  ringer: string;
  year: string;
  first_ring_no: string;
}

export function toDraft(meta: PageMeta | null | undefined): MetaDraft {
  return {
    ringer: meta?.ringer ?? '',
    year: meta?.year?.toString() ?? '',
    first_ring_no: meta?.first_ring_no ?? '',
  };
}

/** Ringer and year are set: the page can be finished. */
export function metaComplete(meta: PageMeta | null | undefined): boolean {
  return !!meta?.ringer && meta.year !== null && meta.year !== undefined;
}

export function yearValid(year: string, maxYear = new Date().getFullYear()): boolean {
  if (!/^\d{4}$/.test(year.trim())) return false;
  const n = Number(year);
  return n >= MIN_YEAR && n <= maxYear;
}

/** The request body for a draft, or null while it is incomplete or invalid. */
export function parseMeta(draft: MetaDraft, maxYear?: number): PageMetaUpdate | null {
  const ringer = draft.ringer.trim(),
    ringNo = draft.first_ring_no.trim();
  if (!ringer || ringer.length > MAX_RINGER || ringNo.length > MAX_RING_NO) return null;
  if (!yearValid(draft.year, maxYear)) return null;
  return { ringer, year: Number(draft.year), first_ring_no: ringNo || null };
}

export function sameMeta(a: PageMetaUpdate, b: PageMeta | null): boolean {
  return (
    a.ringer === (b?.ringer ?? '') &&
    a.year === b?.year &&
    (a.first_ring_no ?? null) === (b?.first_ring_no ?? null)
  );
}
