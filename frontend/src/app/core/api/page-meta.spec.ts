import { describe, expect, it } from 'vitest';
import { metaComplete, parseMeta, sameMeta, toDraft, yearValid } from './page-meta';

describe('page metadata helpers', () => {
  it('accepts four-digit years from 1900 to the given maximum', () => {
    expect(yearValid('1900', 2026)).toBe(true);
    expect(yearValid('2026', 2026)).toBe(true);
    for (const bad of ['1899', '2027', '', '77', '19777', '19a7', '-1977', '1977.5'])
      expect(yearValid(bad, 2026)).toBe(false);
  });

  it('parses a valid draft into a trimmed request body', () => {
    expect(
      parseMeta({ ringer: ' L. Jenni ', year: '1977', first_ring_no: ' A 535501 ' }, 2026),
    ).toEqual({ ringer: 'L. Jenni', year: 1977, first_ring_no: 'A 535501' });
    expect(parseMeta({ ringer: 'A', year: '1977', first_ring_no: '  ' }, 2026)).toEqual({
      ringer: 'A',
      year: 1977,
      first_ring_no: null,
    });
  });

  it('rejects drafts without ringer, with a bad year or with too long fields', () => {
    for (const draft of [
      { ringer: '  ', year: '1977', first_ring_no: '' },
      { ringer: 'A', year: '', first_ring_no: '' },
      { ringer: 'A', year: '1850', first_ring_no: '' },
      { ringer: 'x'.repeat(121), year: '1977', first_ring_no: '' },
      { ringer: 'A', year: '1977', first_ring_no: 'x'.repeat(41) },
    ])
      expect(parseMeta(draft, 2026)).toBeNull();
  });

  it('treats a page as complete only with ringer and year', () => {
    expect(metaComplete({ ringer: 'A', year: 1977, first_ring_no: null })).toBe(true);
    expect(metaComplete({ ringer: 'A', year: null, first_ring_no: 'X' })).toBe(false);
    expect(metaComplete({ ringer: null, year: 1977, first_ring_no: null })).toBe(false);
    expect(metaComplete(null)).toBe(false);
  });

  it('round-trips stored metadata through the draft', () => {
    const meta = { ringer: 'A', year: 1977, first_ring_no: null };
    expect(toDraft(meta)).toEqual({ ringer: 'A', year: '1977', first_ring_no: '' });
    expect(toDraft(null)).toEqual({ ringer: '', year: '', first_ring_no: '' });
    expect(sameMeta(parseMeta(toDraft(meta), 2026)!, meta)).toBe(true);
    expect(sameMeta({ ringer: 'B', year: 1977 }, meta)).toBe(false);
  });
});
