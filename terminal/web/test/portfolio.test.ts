import { describe, expect, it } from 'vitest';
import { AGE_LIVE_MS } from '../src/feed';
import { deserialize, markPortfolioOffered, offerPortfolio, PANEL_TYPES, PORTFOLIO_OFFERED_KEY, PRESET_NAMES, PRESETS, serialize, type LayoutModel } from '../src/layout';
import { baseSymbol, failureText, fetchedOnThisClock, readPortfolio, rows, totals, watched, type Close, type Holding, type Row } from '../src/portfolio';

const NOW = Date.UTC(2026, 11, 19, 10, 0, 0);
const hold = (symbol: string, quantity: number, average_price: number): Holding => ({ symbol, exchange: 'NSE', quantity, average_price });
const quotes = (entries: Record<string, { l: number; t: number | null }>): Map<string, { l: number; t: number | null }> => new Map(Object.entries(entries));
const closes: Record<string, Close> = { TCS: { close: 4000, date: '2026-12-18' }, SBIN: { close: 800, date: '2026-12-18' } };

describe('rows', () => {
  it('uses a live quote within AGE_LIVE_MS, else the stored close, else null', () => {
    const q = quotes({
      SBIN: { l: 810, t: NOW - AGE_LIVE_MS }, // exactly at the limit: still live
      TCS: { l: 4100, t: NOW - AGE_LIVE_MS - 1 }, // one millisecond over: not live, so the stored close
      INFY: { l: 1500, t: NOW - 1000 }, // live, and no stored close needed
    });
    const [sbin, tcs, infy, none] = rows([hold('SBIN', 1, 700), hold('TCS', 1, 3000), hold('INFY', 1, 1400), hold('NOPE', 1, 10)], closes, q, NOW);
    expect(sbin).toMatchObject({ last: 810, lastSource: 'live', lastLabel: 'live' });
    expect(tcs).toMatchObject({ last: 4000, lastSource: 'close', lastLabel: 'close 2026-12-18' });
    expect(infy).toMatchObject({ last: 1500, lastSource: 'live' });
    expect(none).toMatchObject({ last: null, lastSource: null, lastLabel: '', value: null, pnl: null, pnlPct: null });
  });

  it('uses the stored close when there is no quote at all, and when the quote has no exchange time', () => {
    const [a, b] = rows([hold('SBIN', 2, 700), hold('TCS', 1, 3000)], closes, quotes({ TCS: { l: 4200, t: null } }), NOW);
    expect(a).toMatchObject({ last: 800, lastSource: 'close' });
    expect(b).toMatchObject({ last: 4000, lastSource: 'close' }); // an unknown age is never called live
  });

  it('computes value and P&L per holding', () => {
    const [r] = rows([hold('SBIN', 10, 100)], {}, quotes({ SBIN: { l: 110, t: NOW } }), NOW);
    expect(r).toMatchObject({ symbol: 'SBIN', quantity: 10, average: 100, last: 110, value: 1100, pnl: 100, pnlPct: 10 });
    const [loss] = rows([hold('SBIN', 10, 100)], {}, quotes({ SBIN: { l: 90, t: NOW } }), NOW);
    expect(loss).toMatchObject({ value: 900, pnl: -100, pnlPct: -10 });
  });

  it('has no percent when the holding cost nothing', () => {
    const [r] = rows([hold('GIFT', 5, 0)], {}, quotes({ GIFT: { l: 10, t: NOW } }), NOW);
    expect(r).toMatchObject({ value: 50, pnl: 50, pnlPct: null });
  });

  it('labels a stale quote with its age, not as live', () => {
    const [five, hours, unknown] = rows(
      [hold('A', 1, 10), hold('B', 1, 10), hold('C', 1, 10)],
      {},
      quotes({ A: { l: 12, t: NOW - 5 * 60_000 }, B: { l: 12, t: NOW - 3 * 3_600_000 }, C: { l: 12, t: null } }),
      NOW,
    );
    expect(five).toMatchObject({ last: 12, lastSource: 'stale', lastLabel: '5m old' });
    expect(hours).toMatchObject({ lastSource: 'stale', lastLabel: '3h old' });
    expect(unknown).toMatchObject({ lastSource: 'stale', lastLabel: 'age unknown' });
    for (const r of [five, hours, unknown]) expect(r.lastLabel).not.toContain('live');
  });

  it('has no percent for a quantity of zero', () => {
    const [r] = rows([hold('SBIN', 0, 100)], {}, quotes({ SBIN: { l: 110, t: NOW } }), NOW);
    expect(r).toMatchObject({ value: 0, pnl: 0, pnlPct: null });
  });

  it('finds the price of a broker symbol with a series suffix under the plain name, and prefers the name as given', () => {
    const q = quotes({ SBIN: { l: 810, t: NOW }, 'IDEA-BE': { l: 9, t: NOW } });
    const c: Record<string, Close> = { TCS: { close: 4000, date: '2026-12-18' } };
    const [sbin, tcs, idea, bz, none] = rows([hold('SBIN-EQ', 1, 700), hold('TCS-EQ', 1, 3000), hold('IDEA-BE', 1, 8), hold('YES-BZ', 1, 20), hold('NOPE-EQ', 1, 5)], c, q, NOW);
    expect(sbin).toMatchObject({ symbol: 'SBIN-EQ', last: 810, lastSource: 'live' }); // the row keeps the broker's name
    expect(tcs).toMatchObject({ last: 4000, lastSource: 'close' });
    expect(idea).toMatchObject({ last: 9 }); // its own name has a quote: used as given
    expect(bz.last).toBeNull();
    expect(none.last).toBeNull();
    expect(baseSymbol('SBIN-EQ')).toBe('SBIN');
    expect(baseSymbol('M&M')).toBe('M&M');
  });

  it('strips only the cash-market series suffixes, upper case, and leaves every other name alone', () => {
    for (const series of ['EQ', 'BE', 'BZ', 'SM', 'ST']) expect(baseSymbol(`SBIN-${series}`)).toBe('SBIN');
    for (const name of ['BAJAJ-AUTO', 'MCDOWELL-N', 'FOO-N1', 'FOO-NA', 'X-BL', 'FOO-E', 'FOO-EQX', 'FOO-eq', 'EQ', '-EQ-X']) expect(baseSymbol(name)).toBe(name);
    // none of those is looked up under a made-up shorter name
    const q = quotes({ BAJAJ: { l: 1, t: NOW }, MCDOWELL: { l: 2, t: NOW }, FOO: { l: 3, t: NOW } });
    const list = rows([hold('BAJAJ-AUTO', 1, 10), hold('MCDOWELL-N', 1, 10), hold('FOO-N1', 1, 10), hold('FOO-NA', 1, 10), hold('SBIN-EQ', 1, 10)], { SBIN: { close: 800, date: '2026-12-18' } }, q, NOW);
    expect(list.map((r) => r.last)).toEqual([null, null, null, null, 800]);
  });

  it('finds a lower-case broker symbol under its upper-case plain name', () => {
    const [r] = rows([hold('sbin-eq', 1, 700)], {}, quotes({ SBIN: { l: 810, t: NOW } }), NOW);
    expect(r).toMatchObject({ symbol: 'sbin-eq', last: 810, lastSource: 'live' });
  });

  it('ignores a quote or close that is not a usable price', () => {
    const bad = { SBIN: { close: 0, date: '2026-12-18' } };
    const [r] = rows([hold('SBIN', 1, 10)], bad, quotes({ SBIN: { l: Number.NaN, t: NOW } }), NOW);
    expect(r).toMatchObject({ last: null, lastSource: null });
  });

  it('does not take a close from the object prototype', () => {
    const [r] = rows([hold('constructor', 1, 10)], {}, quotes({}), NOW);
    expect(r?.last).toBeNull();
  });
});

describe('totals', () => {
  const list = (): Row[] =>
    rows([hold('SBIN', 10, 100), hold('TCS', 1, 3000), hold('NOPE', 4, 50)], { TCS: { close: 3300, date: '2026-12-18' } }, quotes({ SBIN: { l: 110, t: NOW } }), NOW);

  it('sums only priced rows and reports priced of count', () => {
    const t = totals(list());
    expect(t.priced).toBe(2);
    expect(t.count).toBe(3);
    expect(t.value).toBe(1100 + 3300);
    expect(t.pnl).toBe(100 + 300);
    expect(t.invested).toBe(1000 + 3000 + 200); // the unpriced holding still cost something
    expect(t.pnlPct).toBeCloseTo((400 * 100) / 4000, 10); // of what the priced rows cost
  });

  it('has no value, P&L or percent when nothing is priced', () => {
    const t = totals(rows([hold('NOPE', 4, 50)], {}, quotes({}), NOW));
    expect(t).toEqual({ invested: 200, value: null, pnl: null, pnlPct: null, priced: 0, count: 1 });
    expect(totals([])).toEqual({ invested: 0, value: null, pnl: null, pnlPct: null, priced: 0, count: 0 });
  });
});

const book = { funds: { cash: 1000, reserved: 100, available: 900 }, holdings: [{ symbol: 'SBIN', exchange: 'NSE', quantity: 3, average_price: 700.5 }] };

describe('reading the server answer', () => {
  it('reads a connected broker, a broker error and no broker', () => {
    const ok = readPortfolio({ mode: 'paper', broker: { name: 'angel', ...book }, paper: book, closes: { SBIN: { close: 800, date: '2026-12-18' } }, fetched_at: '2026-12-19T10:00:00.000Z' });
    expect(ok?.broker).toMatchObject({ name: 'angel', holdings: [{ symbol: 'SBIN', quantity: 3 }] });
    expect(ok?.closes).toEqual({ SBIN: { close: 800, date: '2026-12-18' } });
    const failed = readPortfolio({ mode: 'paper', broker: { name: 'angel', error: 'login refused' }, paper: book, closes: {} });
    expect(failed?.broker).toEqual({ name: 'angel', error: 'login refused' });
    expect(readPortfolio({ mode: 'paper', broker: null, paper: book, closes: {} })?.broker).toBeNull();
  });

  it('refuses a body of the wrong shape and leaves out a holding it cannot read', () => {
    expect(readPortfolio(null)).toBeNull();
    expect(readPortfolio({ mode: 'paper', broker: null, closes: {} })).toBeNull(); // no paper book
    expect(readPortfolio({ mode: 'paper', broker: { name: 'a' }, paper: book, closes: {} })).toBeNull(); // neither an error nor a book
    const odd = readPortfolio({ mode: 'paper', broker: null, paper: { ...book, holdings: [...book.holdings, { symbol: 'X', quantity: 'many' }, 5] }, closes: {} });
    expect(odd?.paper.holdings.map((h) => h.symbol)).toEqual(['SBIN']);
  });

  it('lists the symbols of both books once each', () => {
    const p = readPortfolio({ mode: 'paper', broker: { name: 'a', ...book, holdings: [...book.holdings, { symbol: 'TCS', exchange: 'NSE', quantity: 1, average_price: 1 }] }, paper: book, closes: {} });
    expect(watched(p)).toEqual(['SBIN', 'TCS']);
    expect(watched(null)).toEqual([]);
    const suffixed = readPortfolio({ mode: 'paper', broker: { name: 'a', ...book, holdings: [{ symbol: 'SBIN-EQ', exchange: 'NSE', quantity: 1, average_price: 1 }] }, paper: { ...book, holdings: [] }, closes: {} });
    expect(watched(suffixed)).toEqual(['SBIN', 'SBIN-EQ']); // the feed's name is watched too
  });

  it('never shows a missing broker error as the word null', () => {
    for (const error of [null, 5, '', { code: 1 }]) {
      const p = readPortfolio({ mode: 'paper', broker: { name: 'angel', error }, paper: book, closes: {} });
      expect(p?.broker).toEqual({ name: 'angel', error: 'the broker gave no reason' });
    }
  });

  it('words a failed fetch from the status and body', () => {
    expect(failureText(502, { error: 'helper failed', hint: 'run athena dashboard start' })).toBe('helper failed - run athena dashboard start');
    expect(failureText(503, { error: 'unavailable', reason: 'queue_full' })).toBe('portfolio unavailable (queue_full)');
    expect(failureText(500, null)).toBe('the server answered 500');
  });
});

describe('the layout', () => {
  it('presets include the portfolio panel and old saved layouts without it still load', () => {
    expect(PANEL_TYPES).toContain('portfolio');
    for (const name of PRESET_NAMES) {
      const model = PRESETS[name]();
      const ids = Object.entries(model.panels).filter(([, p]) => p.type === 'portfolio').map(([id]) => id);
      if (name === 'M') {
        expect(ids).toEqual([]); // the narrow layout stays one column of what a small screen needs
        continue;
      }
      expect(ids).toHaveLength(1);
      const place = model.arrangement?.find((p) => p.id === ids[0]);
      expect(place?.type).toBe('portfolio');
      expect(place).toMatchObject({ direction: 'right', size: 260 });
      expect(place?.ref).toBeUndefined(); // no reference panel: it docks at the right edge of the whole layout
      expect(model.panels[ids[0]!]?.group).toBe('none'); // it follows no symbol
      expect(deserialize(serialize(model)).panels[ids[0]!]?.type).toBe('portfolio');
    }
    // a layout saved before the portfolio panel existed
    const old = JSON.stringify({ version: 1, dock: null, arrangement: null, panels: { 'chart-1': { type: 'chart', group: 'blue', symbol: 'SBIN', range: '1D' }, 'notes-1': { type: 'notes', group: 'blue' } }, watchlist: ['SBIN'], theme: 'dark' });
    const loaded = deserialize(old);
    expect(Object.keys(loaded.panels)).toEqual(['chart-1', 'notes-1']);
    // and one saved with a portfolio panel keeps its tab and strip
    const withIt = deserialize(JSON.stringify({ ...JSON.parse(old), panels: { 'portfolio-1': { type: 'portfolio', group: 'none', tab: 'paper', shrunk: true } } }));
    expect(withIt.panels['portfolio-1']).toMatchObject({ tab: 'paper', shrunk: true });
  });
});

describe('the age of an answer', () => {
  it("counts from the time the server read the broker, on this page's clock", () => {
    const at = '2026-12-19T09:59:30.000Z';
    expect(fetchedOnThisClock(at, null, NOW)).toBe(NOW - 30_000);
    expect(fetchedOnThisClock(at, 5_000, NOW)).toBe(NOW - 35_000); // the server's clock is 5 s ahead of the page's: its 09:59:30 is 09:59:25 here
    expect(fetchedOnThisClock(at, -5_000, NOW)).toBe(NOW - 25_000);
  });

  it('is never in the future, and is now when the server sent no readable time', () => {
    expect(fetchedOnThisClock('2026-12-19T10:00:10.000Z', null, NOW)).toBe(NOW);
    expect(fetchedOnThisClock('', null, NOW)).toBe(NOW);
    expect(fetchedOnThisClock('not a time', 1000, NOW)).toBe(NOW);
  });
});

describe('offering the portfolio column to a saved layout', () => {
  const memory = (initial: Record<string, string> = {}) => {
    const data = { ...initial };
    return { data, getItem: (k: string) => data[k] ?? null, setItem: (k: string, v: string) => void (data[k] = v) };
  };
  const without = (): LayoutModel => deserialize(JSON.stringify({ version: 1, dock: null, arrangement: null, panels: { 'chart-1': { type: 'chart', group: 'blue', symbol: 'SBIN' } }, watchlist: ['SBIN'], theme: 'dark' }));
  const withColumn = (): LayoutModel => PRESETS.A();

  it('offers it once to a saved layout that has none, and writes the flag', () => {
    const store = memory();
    expect(offerPortfolio(without(), store)).toBe(true);
    expect(store.data[PORTFOLIO_OFFERED_KEY]).toBe('1');
    expect(offerPortfolio(without(), store)).toBe(false); // a user who closed it does not get it back
  });

  it('does not offer it when the flag is set, even to a layout with no column', () => {
    expect(offerPortfolio(without(), memory({ [PORTFOLIO_OFFERED_KEY]: '1' }))).toBe(false);
  });

  it('does not offer it to a layout that has one, and writes the flag so closing it later is final', () => {
    const store = memory();
    expect(offerPortfolio(withColumn(), store)).toBe(false);
    expect(store.data[PORTFOLIO_OFFERED_KEY]).toBe('1');
    expect(offerPortfolio(without(), store)).toBe(false);
  });

  it('marks the column as offered when a layout with one is shown', () => {
    const store = memory();
    markPortfolioOffered(store);
    expect(store.data[PORTFOLIO_OFFERED_KEY]).toBe('1');
  });

  it('still offers it once when storage cannot be read or written', () => {
    const blocked = {
      getItem: (): string | null => {
        throw new Error('blocked');
      },
      setItem: (): void => {
        throw new Error('blocked');
      },
    };
    expect(offerPortfolio(without(), blocked)).toBe(true);
    expect(() => markPortfolioOffered(blocked)).not.toThrow();
  });
});
