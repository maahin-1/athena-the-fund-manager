import { AGE_LIVE_MS, type Quote } from './feed';
import { age } from './format';

/** The numbers behind the portfolio column. No DOM here, so the sums are tested directly. */

export interface Holding {
  symbol: string;
  exchange: string;
  quantity: number;
  average_price: number;
}

export interface Funds {
  cash: number;
  reserved: number;
  available: number;
}

export interface Book {
  funds: Funds;
  holdings: Holding[];
}

/** A stored daily close and the day it is from (YYYY-MM-DD). */
export interface Close {
  close: number;
  date: string;
}

/** The broker as `/api/portfolio` reports it: not configured (null), configured but unreadable (an error), or read (a book). */
export type BrokerBook = null | { name: string; error: string } | ({ name: string } & Book);

export interface Portfolio {
  mode: string;
  broker: BrokerBook;
  paper: Book;
  closes: Record<string, Close>;
  fetchedAt: string;
}

/** The part of a feed quote the numbers need. */
export type QuoteLike = Pick<Quote, 'l' | 't'>;

export interface Row {
  symbol: string;
  exchange: string;
  quantity: number;
  average: number;
  last: number | null;
  /** live: a quote within AGE_LIVE_MS. close: the stored daily close. stale: an older quote, used only when there is no stored close. */
  lastSource: 'live' | 'close' | 'stale' | null;
  lastLabel: string;
  value: number | null;
  pnl: number | null;
  pnlPct: number | null;
}

export interface Totals {
  /** What the holdings cost: every row. */
  invested: number;
  /** Value and profit or loss sum only the priced rows. Null when no row is priced. */
  value: number | null;
  pnl: number | null;
  /** Profit or loss as a percent of what the priced rows cost. */
  pnlPct: number | null;
  priced: number;
  count: number;
}

const finite = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n);
const positive = (n: unknown): n is number => finite(n) && n > 0;

/** The holdings with a price each: the live quote if it is at most AGE_LIVE_MS old, else the stored close (labelled with its day), else an older quote labelled with its age, else none. */
export function rows(holdings: readonly Holding[], closes: Readonly<Record<string, Close>>, quotes: ReadonlyMap<string, QuoteLike>, now: number): Row[] {
  return holdings.map((h) => {
    const quote = quotes.get(h.symbol) ?? quotes.get(h.symbol.toUpperCase());
    const quoted = quote && positive(quote.l) ? quote : undefined;
    const quoteAge = quoted && finite(quoted.t) && quoted.t > 0 ? Math.max(0, now - quoted.t) : null; // a quote with no exchange time has an unknown age: it is not called live
    const stored = Object.hasOwn(closes, h.symbol) ? closes[h.symbol] : undefined;
    let last: number | null = null;
    let lastSource: Row['lastSource'] = null;
    let lastLabel = '';
    if (quoted && quoteAge !== null && quoteAge <= AGE_LIVE_MS) {
      [last, lastSource, lastLabel] = [quoted.l, 'live', 'live'];
    } else if (stored && positive(stored.close)) {
      [last, lastSource, lastLabel] = [stored.close, 'close', `close ${stored.date}`];
    } else if (quoted) {
      [last, lastSource, lastLabel] = [quoted.l, 'stale', quoteAge === null ? 'age unknown' : `${age(quoteAge)} old`];
    }
    const cost = h.quantity * h.average_price;
    const value = last === null ? null : h.quantity * last;
    const pnl = value === null ? null : value - cost;
    return {
      symbol: h.symbol,
      exchange: h.exchange,
      quantity: h.quantity,
      average: h.average_price,
      last,
      lastSource,
      lastLabel,
      value,
      pnl,
      pnlPct: pnl !== null && cost > 0 ? (pnl * 100) / cost : null,
    };
  });
}

export function totals(list: readonly Row[]): Totals {
  let invested = 0;
  let pricedCost = 0;
  let value = 0;
  let priced = 0;
  for (const r of list) {
    const cost = r.quantity * r.average;
    invested += cost;
    if (r.value !== null) {
      priced += 1;
      pricedCost += cost;
      value += r.value;
    }
  }
  const pnl = priced === 0 ? null : value - pricedCost;
  return { invested, value: priced === 0 ? null : value, pnl, pnlPct: pnl !== null && pricedCost > 0 ? (pnl * 100) / pricedCost : null, priced, count: list.length };
}

/** The symbols of every holding in both books, once each: what the panel asks the feed for. */
export function watched(p: Portfolio | null): string[] {
  if (!p) return [];
  const all = new Set<string>();
  for (const h of p.paper.holdings) all.add(h.symbol);
  if (p.broker && 'holdings' in p.broker) for (const h of p.broker.holdings) all.add(h.symbol);
  return [...all].sort();
}

// ---- reading the server's answer ---------------------------------------------------------------------------------------------------------

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

function readFunds(v: unknown): Funds | null {
  if (!isObject(v) || !finite(v.cash) || !finite(v.reserved) || !finite(v.available)) return null;
  return { cash: v.cash, reserved: v.reserved, available: v.available };
}

function readBook(v: unknown): Book | null {
  if (!isObject(v) || !Array.isArray(v.holdings)) return null;
  const funds = readFunds(v.funds);
  if (!funds) return null;
  const holdings: Holding[] = [];
  for (const h of v.holdings) {
    if (!isObject(h) || typeof h.symbol !== 'string' || !h.symbol || !finite(h.quantity) || !finite(h.average_price)) continue; // a row that cannot be read is left out, never guessed
    holdings.push({ symbol: h.symbol, exchange: typeof h.exchange === 'string' ? h.exchange : '', quantity: h.quantity, average_price: h.average_price });
  }
  return { funds, holdings };
}

/** The server's 200 body, or null when it is not the shape the panel needs. The broker's error text is kept as given. */
export function readPortfolio(body: unknown): Portfolio | null {
  if (!isObject(body) || typeof body.mode !== 'string') return null;
  const paper = readBook(body.paper);
  if (!paper) return null;
  let broker: BrokerBook = null;
  if (body.broker !== null && body.broker !== undefined) {
    const b = body.broker;
    if (!isObject(b) || typeof b.name !== 'string') return null;
    if (b.error !== undefined) broker = { name: b.name, error: String(b.error) };
    else {
      const book = readBook(b);
      if (!book) return null;
      broker = { name: b.name, ...book };
    }
  }
  const closes: Record<string, Close> = {};
  if (isObject(body.closes)) {
    for (const [symbol, c] of Object.entries(body.closes)) {
      if (isObject(c) && positive(c.close) && typeof c.date === 'string') closes[symbol] = { close: c.close, date: c.date };
    }
  }
  return { mode: body.mode, broker, paper, closes, fetchedAt: typeof body.fetched_at === 'string' ? body.fetched_at : '' };
}

/** What a failed fetch says, from the status and the body. Plain text, never HTML. */
export function failureText(status: number, body: unknown): string {
  const text = (v: unknown): string => (typeof v === 'string' ? v : v === undefined || v === null ? '' : JSON.stringify(v));
  const b = isObject(body) ? body : {};
  if (status === 502) return [text(b.error) || 'the portfolio could not be read', text(b.hint)].filter(Boolean).join(' - ');
  if (status === 503) return `portfolio unavailable${text(b.reason) ? ` (${text(b.reason)})` : ''}`;
  return `the server answered ${status}`;
}
