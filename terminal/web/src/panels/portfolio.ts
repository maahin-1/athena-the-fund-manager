import type { Quote } from '../feed';
import { readBrokerGuide, type BrokerGuide } from '../connections';
import { age, pct, price, signed } from '../format';
import { failureText, fetchedOnThisClock, readPortfolio, rows, totals, watched, type Book, type Portfolio, type Row, type Totals } from '../portfolio';
import { el, Panel, type AppContext } from './base';
import { renderBrokerGuide } from './brokerguide';

/** How often the server is asked while the page is on screen. Never faster, even after a failure: the server does not back off, and every miss may log in to the broker. A hidden tab asks nothing. */
export const POLL_MS = 30_000;
/** How often the ages on the screen are redrawn between fetches. */
const REPAINT_MS = 5_000;
/** The table is rebuilt on a quote tick at most this often. */
const TICK_PAINT_MS = 1_000;
/** The width of the column when it is a strip, and the width it opens to when no earlier width was saved. */
export const STRIP_PX = 150;
export const DEFAULT_WIDE_PX = 300;

/** What the broker tab says when no broker is connected and the guide for connecting one could not be read: one plain sentence. */
export const NO_BROKER_FALLBACK = 'No broker is connected, and the guide for connecting one could not be read.';

/** What the guide read goes through: not asked yet (or asked again after a failure), under way, drawn, or failed. */
type GuideRead = 'idle' | 'loading' | 'ok' | 'failed';

type Tab = 'broker' | 'paper';

const dir = (n: number | null): string => (n === null ? 'flat' : n > 0 ? 'up' : n < 0 ? 'dn' : 'flat');

/** Funds and holdings from the broker (read only) and from the paper book, with live profit and loss. Polls the server every 30 seconds; the prices come from the feed. */
export class PortfolioPanel extends Panel {
  private data: Portfolio | null = null;
  private okAt = 0; // when the server read the broker for the last good answer (this page's clock, from the answer's `fetched_at` and the feed's server skew)
  private endedAt = 0; // when the last fetch ended, good or not (this page's clock): the next one is no sooner than POLL_MS after it
  private problem = ''; // why the last fetch failed; empty when it did not
  private timer: ReturnType<typeof setTimeout> | null = null;
  private repaint: ReturnType<typeof setInterval> | null = null;
  private inFlight = false;
  private guide: BrokerGuide | null = null;
  private guideEl: HTMLElement | null = null; // drawn once per read and put back on every repaint, so what it says about a copy is not lost
  private guideRead: GuideRead = 'idle';
  private tickTimer: ReturnType<typeof setTimeout> | null = null;
  private lastTickPaint = 0;
  private readonly head = el('div', 'pf-head');
  private readonly strip = el('div', 'pf-strip');
  private readonly tabs = el('div', 'pf-tabs');
  private readonly status = el('div', 'note pf-status');
  private readonly content = el('div', 'pf-content');
  private readonly collapse = el('button', 'gbtn pf-collapse');

  constructor(id: string, ctx: AppContext) {
    super(id, ctx);
    this.element.classList.add('portfolio');
    this.setTitle('Portfolio');
    document.addEventListener('visibilitychange', this.onVisibility);
    this.start();
  }

  /** A hidden tab stops the timer; showing it again fetches once, and no sooner than POLL_MS after the last fetch ended. */
  private readonly onVisibility = (): void => {
    if (this.disposed) return;
    if (document.hidden) {
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      return;
    }
    this.paint();
    this.schedule();
  };

  protected wantsLinkedSymbol(): boolean {
    return false;
  }

  private get tab(): Tab {
    return this.state.tab === 'paper' ? 'paper' : 'broker';
  }

  private get shrunk(): boolean {
    return this.state.shrunk === true;
  }

  protected build(): void {
    this.collapse.type = 'button';
    this.collapse.addEventListener('click', () => {
      const shrinking = !this.shrunk;
      if (shrinking) {
        const now = this.ctx.columnWidth(this.id);
        if (now > STRIP_PX) this.state.wide = Math.round(now); // what opening it again gives back
        this.ctx.sizeColumn(this.id, STRIP_PX);
      } else this.ctx.sizeColumn(this.id, this.state.wide ?? DEFAULT_WIDE_PX);
      this.state.shrunk = shrinking;
      this.ctx.changed();
      this.paint();
    });
    for (const [tab, label] of [['broker', 'Broker'], ['paper', 'Paper']] as const) {
      const b = el('button', 'btn pf-tab', label);
      b.type = 'button';
      b.dataset.tab = tab;
      b.setAttribute('role', 'tab');
      b.addEventListener('click', () => {
        this.state.tab = tab;
        this.ctx.changed();
        this.paint();
      });
      this.tabs.append(b);
    }
    this.tabs.setAttribute('role', 'tablist');
    this.body.append(this.head, this.strip, this.tabs, this.status, this.content);
    this.repaint = setInterval(() => {
      if (!document.hidden) this.paint();
    }, REPAINT_MS);
    this.paint();
    this.schedule(); // at once when the page is on screen; a hidden page waits until it is shown
  }

  // ---- fetching ------------------------------------------------------------------------------------------------------------------------

  /** The next fetch, POLL_MS after the last one ended (at once if none has). Nothing is scheduled while the tab is hidden, while one is running or while one is already waiting. */
  private schedule(): void {
    if (this.disposed || document.hidden || this.inFlight || this.timer) return;
    const wait = Math.max(0, this.endedAt + POLL_MS - Date.now());
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.poll();
    }, wait);
  }

  /** One fetch, then the next one POLL_MS after it ends: a slow or failed answer never makes the next ask come sooner. */
  private async poll(): Promise<void> {
    if (this.inFlight || this.disposed || document.hidden) return;
    this.inFlight = true;
    try {
      await this.load();
    } finally {
      this.inFlight = false;
      this.endedAt = Date.now();
      this.schedule();
    }
  }

  private async load(): Promise<void> {
    let fresh: Portfolio | null = null;
    let problem = '';
    try {
      const r = await fetch('/api/portfolio');
      let body: unknown = null;
      try {
        body = await r.json();
      } catch {
        /* a body that is not JSON is told by the status below */
      }
      if (r.ok) {
        fresh = readPortfolio(body);
        if (!fresh) problem = 'the server sent a portfolio this page cannot read';
      } else problem = failureText(r.status, body);
    } catch {
      problem = 'the server could not be reached';
    }
    if (this.disposed) return;
    if (fresh) {
      this.data = fresh;
      this.okAt = fetchedOnThisClock(fresh.fetchedAt, this.ctx.feed.serverSkewMs, Date.now());
      this.problem = '';
      if (this.guideRead === 'failed') this.guideRead = 'idle'; // the next paint asks again: one try per poll, never per repaint
      this.ctx.feed.need(this.id, watched(fresh)); // replaces the last list, so a symbol no longer held is let go
    } else this.problem = problem; // the last good data stays
    this.paint();
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------------------------

  protected onQuotes(quotes: Quote[]): void {
    if (!this.data) return;
    const held = new Set(watched(this.data));
    if (!quotes.some((q) => held.has(q.s))) return;
    // the first tick paints at once; the ones after it within a second wait for one paint at the end of that second
    if (this.tickTimer) return;
    const wait = this.lastTickPaint + TICK_PAINT_MS - Date.now();
    if (wait <= 0) {
      this.lastTickPaint = Date.now();
      this.paint();
    } else {
      this.tickTimer = setTimeout(() => {
        this.tickTimer = null;
        this.lastTickPaint = Date.now();
        this.paint();
      }, wait);
    }
  }

  private book(): { book: Book | null; name: string; note: string } {
    const d = this.data;
    if (!d) return { book: null, name: '', note: '' };
    if (this.tab === 'paper') return { book: d.paper, name: 'paper', note: '' };
    if (d.broker === null) return { book: null, name: '', note: '' }; // the guide (or its fallback sentence) is drawn in its place
    if ('error' in d.broker) return { book: null, name: d.broker.name, note: `not connected: ${d.broker.error}` };
    return { book: d.broker, name: d.broker.name, note: '' };
  }

  private paint(): void {
    if (this.disposed) return;
    const tab = this.tab;
    const shrunk = this.shrunk;
    this.element.classList.toggle('pf-collapsed', shrunk);
    this.collapse.textContent = shrunk ? '▾' : '▴';
    this.collapse.title = shrunk ? 'Show the portfolio' : 'Shrink to a strip with the profit or loss';
    this.collapse.setAttribute('aria-label', shrunk ? 'expand portfolio' : 'collapse portfolio');
    this.collapse.setAttribute('aria-expanded', String(!shrunk));
    this.tabs.querySelectorAll<HTMLButtonElement>('button[data-tab]').forEach((b) => {
      b.classList.toggle('on', b.dataset.tab === tab);
      b.setAttribute('aria-selected', String(b.dataset.tab === tab));
    });
    const { book, name, note } = this.book();
    const now = Date.now();
    const list = book ? rows(book.holdings, this.data?.closes ?? {}, this.ctx.feed.quotes, now) : [];
    const sum = totals(list);
    this.paintHead(book, name);
    this.paintStrip(book, sum, tab);
    this.paintStatus(now);
    this.content.replaceChildren();
    if (!this.data) {
      this.content.append(el('div', 'note', this.problem ? '' : 'loading…'));
    } else if (note) {
      this.content.append(el('div', `note${note.startsWith('not connected') ? ' pf-bad' : ''}`, note));
    } else if (tab === 'broker' && this.data.broker === null) {
      this.content.append(this.noBroker());
    } else if (book) {
      this.content.append(this.summary(sum), this.table(list));
    }
  }

  /** The broker tab with no broker: the guide from the server, or one plain sentence while it cannot be read. Asks for the guide once, here, and never from a repaint that already asked. */
  private noBroker(): HTMLElement {
    if (this.guideRead === 'idle') void this.loadGuide();
    if (this.guideEl && this.guide) return this.guideEl;
    if (this.guideRead === 'failed') return el('div', 'note pf-no-broker', NO_BROKER_FALLBACK);
    return el('div', 'note pf-no-broker', 'loading…');
  }

  private async loadGuide(): Promise<void> {
    this.guideRead = 'loading';
    let guide: BrokerGuide | null = null;
    try {
      const r = await fetch('/api/brokers/guide');
      let body: unknown = null;
      try {
        body = await r.json();
      } catch {
        /* a body that is not JSON is told by the status */
      }
      if (r.ok) guide = readBrokerGuide(body); // any other answer: the page falls back to its one sentence
    } catch {
      /* the fallback sentence tells */
    }
    if (this.disposed) return;
    this.guide = guide;
    this.guideEl = guide ? renderBrokerGuide(guide, { refresh: () => void this.refreshNow(), openConnections: () => this.openConnections() }) : null;
    this.guideRead = guide ? 'ok' : 'failed';
    this.paint();
  }

  /** The Refresh button: read the guide and the portfolio once each, now. A fetch already running is not doubled. The 30 second cadence starts again from this one. */
  private async refreshNow(): Promise<void> {
    const guide = this.loadGuide();
    if (!this.inFlight && !this.disposed) {
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      this.inFlight = true;
      try {
        await this.load();
      } finally {
        this.inFlight = false;
        this.endedAt = Date.now();
        this.schedule();
      }
    }
    await guide;
  }

  /** Ask the chat column to show its Connections view at the broker section. Nothing is sent but the section's name. */
  private openConnections(): void {
    document.dispatchEvent(new CustomEvent('athena:open-connections', { detail: { section: 'broker' } }));
  }

  private paintHead(book: Book | null, name: string): void {
    this.head.replaceChildren();
    const mode = this.data ? el('span', 'chip flat pf-mode', this.data.mode) : el('span', 'chip flat pf-mode', '…');
    mode.title = 'The trading mode the server is in';
    this.head.append(mode);
    if (book) {
      const fact = (k: string, v: number): void => {
        this.head.append(el('span', 'k', k), el('span', 'v', price(v)));
      };
      if (name && name !== 'paper') this.head.append(el('span', 'pf-name', name));
      fact('Cash', book.funds.cash);
      fact('Available', book.funds.available);
    }
    this.head.append(this.collapse);
  }

  private paintStrip(book: Book | null, sum: Totals, tab: Tab): void {
    this.strip.replaceChildren();
    const label = tab === 'paper' ? 'Paper' : 'Broker';
    this.strip.append(el('span', 'pf-strip-k', `${label} P&L`));
    if (book && sum.pnl !== null) {
      const text = `${signed(sum.pnl)}${sum.pnlPct === null ? '' : ` (${pct(sum.pnlPct)})`}`;
      this.strip.append(el('span', `pf-strip-v ${dir(sum.pnl)}`, text));
    } else this.strip.append(el('span', 'pf-strip-v flat', '—'));
  }

  private paintStatus(now: number): void {
    this.status.classList.toggle('pf-bad', this.problem !== '');
    if (!this.problem) {
      this.status.textContent = '';
      return;
    }
    // the last good data stays on screen, with how old it is
    this.status.textContent = this.data ? `last updated ${age(now - this.okAt)} ago: ${this.problem}` : this.problem;
  }

  private summary(sum: Totals): HTMLElement {
    const box = el('div', 'pf-summary');
    box.append(el('span', 'k', 'Invested'), el('span', 'v', price(sum.invested)));
    box.append(el('span', 'k', 'Value'), el('span', 'v', sum.value === null ? '—' : price(sum.value)));
    const pnl = sum.pnl === null ? '—' : `${signed(sum.pnl)}${sum.pnlPct === null ? '' : ` (${pct(sum.pnlPct)})`}`;
    box.append(el('span', 'k', 'P&L'), el('span', `v ${dir(sum.pnl)}`, pnl));
    if (sum.priced < sum.count) box.append(el('span', 'k', 'Priced'), el('span', 'v', `${sum.priced} of ${sum.count}`));
    return box;
  }

  private table(list: Row[]): HTMLElement {
    if (list.length === 0) return el('div', 'note', this.tab === 'paper' ? 'The paper book holds nothing yet.' : 'No holdings.');
    const table = el('table', 'wl pf-table');
    const head = el('tr', 'wl-head');
    for (const [i, h] of ['Symbol', 'Qty', 'Avg', 'Last', 'Value', 'P&L', 'P&L %'].entries()) head.append(el('th', i === 0 ? '' : 'num', h));
    table.append(head);
    for (const r of list) {
      const tr = el('tr', 'wl-row pf-row');
      tr.dataset.symbol = r.symbol;
      const sym = el('td', 'sym', r.symbol);
      const last = el('td', 'num');
      last.append(el('span', 'pf-last', r.last === null ? '—' : price(r.last)));
      if (r.lastLabel) {
        const label = el('span', `pf-src pf-src-${r.lastSource ?? 'none'}`, r.lastLabel);
        label.title = r.lastSource === 'live' ? 'a live quote' : r.lastSource === 'close' ? 'the stored daily close; there is no live quote' : 'an old quote; there is no stored close';
        last.append(label);
      }
      const cls = dir(r.pnl);
      tr.append(
        sym,
        el('td', 'num', String(r.quantity)),
        el('td', 'num', price(r.average)),
        last,
        el('td', 'num', r.value === null ? '—' : price(r.value)),
        el('td', `num ${cls}`, r.pnl === null ? '—' : signed(r.pnl)),
        el('td', `num ${cls}`, r.pnlPct === null ? '—' : pct(r.pnlPct)),
      );
      table.append(tr);
    }
    return table;
  }

  dispose(): void {
    document.removeEventListener('visibilitychange', this.onVisibility);
    if (this.timer) clearTimeout(this.timer);
    if (this.repaint) clearInterval(this.repaint);
    if (this.tickTimer) clearTimeout(this.tickTimer);
    super.dispose(); // sets disposed and lets the feed forget this panel's symbols
  }
}
