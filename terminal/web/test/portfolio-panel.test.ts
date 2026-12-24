// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Feed, type Quote, type SocketLike } from '../src/feed';
import type { PanelState } from '../src/layout';
import { LinkBus } from '../src/links';
import type { AppContext } from '../src/panels/base';
import { DEFAULT_WIDE_PX, NO_BROKER_FALLBACK, POLL_MS, PortfolioPanel, STRIP_PX } from '../src/panels/portfolio';

const SBIN = { symbol: 'SBIN', exchange: 'NSE', quantity: 10, average_price: 100 };
const TCS = { symbol: 'TCS', exchange: 'NSE', quantity: 2, average_price: 3000 };
const book = (holdings = [SBIN]) => ({ funds: { cash: 5000, reserved: 500, available: 4500 }, holdings });
const answer = (over: Record<string, unknown> = {}) => ({
  mode: 'paper',
  broker: { name: 'angel', ...book([SBIN, TCS]) },
  paper: book([{ symbol: 'INFY', exchange: 'NSE', quantity: 1, average_price: 1000 }]),
  closes: { SBIN: { close: 105, date: '2026-12-18' }, TCS: { close: 3100, date: '2026-12-18' }, INFY: { close: 1100, date: '2026-12-18' } },
  fetched_at: '2026-12-19T10:00:00.000Z',
  ...over,
});

const respond = (status: number, body: unknown): Response => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

class FakeSocket implements SocketLike {
  sent: string[] = [];
  onopen: ((ev: unknown) => void) | null = null;
  onclose: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  send(data: string): void {
    this.sent.push(data);
  }
  close(): void {}
  /** The symbols of the last `watch` message, or null if none was sent. */
  get watching(): string[] | null {
    const last = [...this.sent].reverse().map((s) => JSON.parse(s) as { type: string; symbols?: string[] }).find((m) => m.type === 'watch');
    return last?.symbols ?? null;
  }
}

const quote = (s: string, l: number, t: number | null): Quote => ({ s, l, pc: l, o: null, h: null, lo: null, v: null, avg: null, h52: null, l52: null, lb: null, ub: null, t, b: [], a: [], src: 'stream' });

interface Rig {
  ctx: AppContext;
  feed: Feed;
  socket: FakeSocket;
  states: Record<string, PanelState>;
  changed: ReturnType<typeof vi.fn>;
  sizeColumn: ReturnType<typeof vi.fn>;
  /** The width the fake dock reports for the panel's group. */
  width: { px: number };
}

function rig(states: Record<string, PanelState> = { 'portfolio-1': { type: 'portfolio', group: 'none' } }): Rig {
  const socket = new FakeSocket();
  const feed = new Feed('ws://test', () => socket, () => 0);
  feed.connect();
  socket.onopen?.({});
  const changed = vi.fn();
  const sizeColumn = vi.fn();
  const width = { px: 420 };
  const ctx = {
    feed,
    bus: new LinkBus(),
    state: (id: string) => states[id]!,
    changed,
    retitle: () => {},
    linkChanged: () => {},
    sizeColumn,
    columnWidth: () => width.px,
  } as unknown as AppContext;
  return { ctx, feed, socket, states, changed, sizeColumn, width };
}

/** Let the pending fetch and its promise chain finish. */
const settle = async (): Promise<void> => {
  await vi.advanceTimersByTimeAsync(0);
};

let fetchMock: ReturnType<typeof vi.fn>;
const NOW = Date.UTC(2026, 11, 19, 10, 0, 0);

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  fetchMock = vi.fn(async () => respond(200, answer()));
  vi.stubGlobal('fetch', fetchMock);
});

const opened: PortfolioPanel[] = [];

afterEach(() => {
  for (const p of opened.splice(0)) p.dispose(); // a panel listens to the document's visibility: one left over would answer the next test's events
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

const text = (p: PortfolioPanel): string => p.element.textContent ?? '';
const open = async (r: Rig, id = 'portfolio-1'): Promise<PortfolioPanel> => {
  const p = new PortfolioPanel(id, r.ctx);
  opened.push(p);
  document.body.append(p.element);
  await settle();
  return p;
};
const click = (p: PortfolioPanel, selector: string): void => {
  (p.element.querySelector(selector) as HTMLElement).click();
};

describe('the portfolio panel', () => {
  it('shows not connected with the reason and no holdings table on a broker error', async () => {
    fetchMock.mockImplementation(async () => respond(200, answer({ broker: { name: 'angel', error: 'login refused <b>by</b> the broker' } })));
    const p = await open(rig());
    expect(text(p)).toContain('not connected: login refused <b>by</b> the broker');
    expect(p.element.querySelector('table')).toBeNull();
    expect(p.element.querySelector('.pf-content b')).toBeNull(); // the reason is text, not markup
  });

  describe('with no broker connected', () => {
    // what the server says on GET /api/brokers/guide: names and set or not set; a planted `value` must go no further
    const guide = {
      configured: null,
      mode: 'paper',
      brokers: [
        { key: 'zerodha', name: 'Zerodha', settings: [{ name: 'api_key', set: true, value: 'planted-secret-123' }, { name: 'api_secret', set: false }], docs_checked: true, live_tested: false, notes: 'a note <b>x</b>' },
        { key: 'angelone', name: 'Angel One', settings: [{ name: 'client_code', set: false }], docs_checked: true, live_tested: true, notes: '' },
      ],
      steps: ['Choose a broker below.', 'Put its settings in the settings file.'],
    };
    const GUIDE_URL = '/api/brokers/guide';
    const serve = (guideAnswer: () => Response | Promise<Response> = () => respond(200, guide)): void => {
      fetchMock.mockImplementation(async (url: string) => (url === GUIDE_URL ? guideAnswer() : respond(200, answer({ broker: null }))));
    };
    const calls = (url: string): number => fetchMock.mock.calls.filter((c) => c[0] === url).length;

    it('shows the guide, not the developer sentence', async () => {
      serve();
      const p = await open(rig());
      await settle();
      expect(p.element.querySelector('.broker-guide')).not.toBeNull();
      expect(p.element.querySelectorAll('.bg-broker').length).toBe(2);
      expect(text(p)).toContain('Choose a broker below.');
      expect(text(p)).not.toContain('set `broker` in .athena/broker.json');
      expect(text(p)).not.toContain('--broker NAME');
      expect(p.element.querySelector('table')).toBeNull();
    });

    it('shows the settings by name with set or not set only', async () => {
      serve();
      const p = await open(rig());
      await settle();
      const zerodha = p.element.querySelector('.bg-broker[data-broker="zerodha"]')!;
      const lines = [...zerodha.querySelectorAll('.bg-setting')].map((l) => l.textContent);
      expect(lines).toEqual(['api_keyset', 'api_secretnot set']);
      expect(text(p)).not.toContain('planted-secret-123');
      expect(p.element.querySelector('.broker-guide input')).toBeNull(); // no field to type a value into
      expect(p.element.querySelector('.broker-guide b')).toBeNull(); // the server's text is text, not markup
      expect(text(p)).toContain('a note <b>x</b>');
    });

    it('Copy check command writes the fixed command for that broker', async () => {
      const writeText = vi.fn(async () => {});
      vi.stubGlobal('navigator', { clipboard: { writeText } });
      serve();
      const p = await open(rig());
      await settle();
      click(p, '.bg-broker[data-broker="angelone"] .bg-copy');
      expect(writeText).toHaveBeenCalledTimes(1);
      expect(writeText).toHaveBeenCalledWith('python -m athena.brokers check --broker angelone');
      await settle();
      expect(p.element.querySelector('.bg-copied')?.textContent).toContain('Copied');
    });

    it('Open Connections dispatches the event with section broker', async () => {
      serve();
      const p = await open(rig());
      await settle();
      const seen: unknown[] = [];
      const on = (e: Event): void => void seen.push((e as CustomEvent).detail);
      document.addEventListener('athena:open-connections', on);
      try {
        click(p, '.bg-open');
      } finally {
        document.removeEventListener('athena:open-connections', on);
      }
      expect(seen).toEqual([{ section: 'broker' }]);
    });

    it('Refresh fetches /api/portfolio once', async () => {
      serve();
      const p = await open(rig());
      await settle();
      expect(calls('/api/portfolio')).toBe(1);
      click(p, '.bg-refresh');
      await settle();
      expect(calls('/api/portfolio')).toBe(2);
      expect(calls(GUIDE_URL)).toBe(2); // the guide is read again with it
      await vi.advanceTimersByTimeAsync(POLL_MS - 1);
      expect(calls('/api/portfolio')).toBe(2); // and the 30 s cadence starts again from this fetch
      await vi.advanceTimersByTimeAsync(1);
      expect(calls('/api/portfolio')).toBe(3);
    });

    it('the guide survives a repaint, with what was said about the copy', async () => {
      vi.stubGlobal('navigator', { clipboard: { writeText: async () => {} } });
      serve();
      const p = await open(rig());
      await settle();
      click(p, '.bg-copy');
      await settle();
      await vi.advanceTimersByTimeAsync(5_000); // the page repaints itself
      expect(p.element.querySelector('.bg-copied')?.textContent).toContain('Copied');
      expect(calls(GUIDE_URL)).toBe(1); // a repaint reads nothing
    });

    it('a guide that cannot be read falls back to one plain sentence', async () => {
      serve(() => respond(500, { error: 'broken' }));
      const p = await open(rig());
      await settle();
      expect(p.element.querySelector('.broker-guide')).toBeNull();
      expect(text(p)).toContain(NO_BROKER_FALLBACK);
      expect(p.element.querySelector('table')).toBeNull();
      serve(() => respond(200, { nothing: 'useful' })); // not that shape
      await vi.advanceTimersByTimeAsync(POLL_MS); // the next poll tries the guide again
      await settle();
      expect(text(p)).toContain(NO_BROKER_FALLBACK);
      serve(); // it is readable now
      await vi.advanceTimersByTimeAsync(POLL_MS);
      await settle();
      expect(p.element.querySelector('.broker-guide')).not.toBeNull();
      expect(text(p)).not.toContain(NO_BROKER_FALLBACK);
    });

    it('the paper tab still works', async () => {
      serve();
      const r = rig();
      const p = await open(r);
      await settle();
      click(p, 'button[data-tab="paper"]');
      expect(r.states['portfolio-1']!.tab).toBe('paper');
      expect(r.changed).toHaveBeenCalled();
      expect(p.element.querySelector('tr[data-symbol="INFY"]')).not.toBeNull();
      expect(p.element.querySelector('.broker-guide')).toBeNull();
      expect(text(p)).not.toContain(NO_BROKER_FALLBACK);
    });

    it('asks for the guide only while the broker tab shows no broker', async () => {
      fetchMock.mockImplementation(async (url: string) => (url === GUIDE_URL ? respond(200, guide) : respond(200, answer())));
      const p = await open(rig());
      await settle();
      expect(calls(GUIDE_URL)).toBe(0); // a broker is connected: holdings, no guide
      expect(p.element.querySelector('tr[data-symbol="SBIN"]')).not.toBeNull();
      expect(p.element.querySelector('.broker-guide')).toBeNull();
    });
  });

  it('shows the paper tab whatever the broker state is', async () => {
    fetchMock.mockImplementation(async () => respond(200, answer({ broker: { name: 'angel', error: 'down' } })));
    const r = rig({ 'portfolio-1': { type: 'portfolio', group: 'none', tab: 'paper' } });
    const p = await open(r);
    expect(p.element.querySelector('tr[data-symbol="INFY"]')).not.toBeNull();
    expect(text(p)).not.toContain('not connected');
  });

  it('shows the mode, cash and available funds, and the broker holdings with their P&L', async () => {
    const r = rig();
    const p = await open(r);
    expect(p.element.querySelector('.pf-mode')?.textContent).toBe('paper');
    expect(p.element.querySelector('.pf-head')?.textContent).toContain('5,000.00');
    expect(p.element.querySelector('.pf-head')?.textContent).toContain('4,500.00');
    r.feed.quotes.set('SBIN', quote('SBIN', 110, NOW));
    r.socket.onmessage?.({ data: JSON.stringify({ type: 'q', q: [quote('SBIN', 110, NOW)] }) });
    const row = p.element.querySelector('tr[data-symbol="SBIN"]')!;
    expect(row.textContent).toContain('110.00');
    expect(row.textContent).toContain('live');
    expect(row.textContent).toContain('+100.00'); // 10 x (110 - 100)
    expect(row.textContent).toContain('+10.00%');
    expect(p.element.querySelector('tr[data-symbol="TCS"]')?.textContent).toContain('close 2026-12-18');
  });

  it('keeps the last good data and its age when a fetch fails', async () => {
    const p = await open(rig());
    expect(p.element.querySelector('tr[data-symbol="SBIN"]')).not.toBeNull();
    fetchMock.mockImplementation(async () => respond(502, { error: 'helper failed', hint: 'run athena dashboard start' }));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(p.element.querySelector('tr[data-symbol="SBIN"]')).not.toBeNull(); // still there
    expect(p.element.querySelector('.pf-status')?.textContent).toBe('last updated 30s ago: helper failed - run athena dashboard start');
    fetchMock.mockImplementation(async () => {
      throw new TypeError('network');
    });
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(p.element.querySelector('.pf-status')?.textContent).toBe('last updated 1m ago: the server could not be reached');
    fetchMock.mockImplementation(async () => respond(503, { error: 'unavailable', reason: 'queue_full' }));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(p.element.querySelector('.pf-status')?.textContent).toContain('portfolio unavailable (queue_full)');
    fetchMock.mockImplementation(async () => respond(200, answer()));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(p.element.querySelector('.pf-status')?.textContent).toBe(''); // recovered
  });

  it('says what went wrong when the very first fetch fails', async () => {
    fetchMock.mockImplementation(async () => respond(503, { error: 'unavailable', reason: 'deadline' }));
    const p = await open(rig());
    expect(p.element.querySelector('.pf-status')?.textContent).toBe('portfolio unavailable (deadline)');
    expect(p.element.querySelector('table')).toBeNull();
  });

  it('asks on open and every 30 seconds, and never sooner, even after a failure', async () => {
    fetchMock.mockImplementation(async () => respond(502, { error: 'down', hint: '' }));
    const p = await open(rig());
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith('/api/portfolio');
    await vi.advanceTimersByTimeAsync(POLL_MS - 1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(POLL_MS - 1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    p.dispose();
    await vi.advanceTimersByTimeAsync(POLL_MS * 3);
    expect(fetchMock).toHaveBeenCalledTimes(3); // none after dispose
  });

  it("counts the age of a failed refresh from when the server read the broker, with the feed's skew", async () => {
    fetchMock.mockImplementation(async () => respond(200, answer({ fetched_at: '2026-12-19T09:59:30.000Z' }))); // read 30 s before it arrives
    const r = rig();
    r.feed.serverSkewMs = 10_000; // the server's clock is 10 s ahead: the read was 40 s ago on this page
    const p = await open(r);
    fetchMock.mockImplementation(async () => respond(502, { error: 'down', hint: '' }));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(p.element.querySelector('.pf-status')?.textContent).toBe('last updated 1m ago: down'); // 40 s + 30 s = 70 s, not the 30 s since it was received
  });

  it('waits 30 seconds after a slow answer, not from when it was asked', async () => {
    let release: (r: Response) => void = () => {};
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (release = resolve)));
    await open(rig());
    await vi.advanceTimersByTimeAsync(20_000);
    release(respond(200, answer()));
    await vi.advanceTimersByTimeAsync(POLL_MS - 1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  describe('while the tab is hidden', () => {
    let hidden = false;
    beforeEach(() => {
      hidden = false;
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    });
    afterEach(() => {
      delete (document as unknown as Record<string, unknown>).hidden;
    });
    const hide = (): void => {
      hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
    };
    const show = async (): Promise<void> => {
      hidden = false;
      document.dispatchEvent(new Event('visibilitychange'));
      await vi.advanceTimersByTimeAsync(0);
    };

    it('asks nothing while hidden, and once when shown if 30 seconds have passed', async () => {
      const p = await open(rig());
      expect(fetchMock).toHaveBeenCalledTimes(1);
      hide();
      await vi.advanceTimersByTimeAsync(POLL_MS * 4);
      expect(fetchMock).toHaveBeenCalledTimes(1); // the timer was stopped
      await show();
      expect(fetchMock).toHaveBeenCalledTimes(2); // one fetch at once: the last one ended more than 30 s ago
      await vi.advanceTimersByTimeAsync(POLL_MS - 1);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(1);
      expect(fetchMock).toHaveBeenCalledTimes(3); // and the 30 s cadence goes on
      p.dispose();
    });

    it('waits out the rest of the 30 seconds when shown again sooner', async () => {
      const p = await open(rig());
      await vi.advanceTimersByTimeAsync(10_000);
      hide();
      await show();
      expect(fetchMock).toHaveBeenCalledTimes(1); // the last fetch ended 10 s ago: not yet
      await vi.advanceTimersByTimeAsync(POLL_MS - 10_000 - 1);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(1);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      p.dispose();
    });

    it('does not fetch at all when it opens in a hidden tab, until it is shown', async () => {
      hidden = true;
      const p = await open(rig());
      await vi.advanceTimersByTimeAsync(POLL_MS * 2);
      expect(fetchMock).toHaveBeenCalledTimes(0);
      await show();
      expect(fetchMock).toHaveBeenCalledTimes(1);
      p.dispose();
    });

    it('does not start a second timer when shown twice, and a fetch under way finishes without scheduling while hidden', async () => {
      let release: (r: Response) => void = () => {};
      fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (release = resolve)));
      const p = await open(rig());
      hide();
      release(respond(200, answer()));
      await vi.advanceTimersByTimeAsync(POLL_MS * 3);
      expect(fetchMock).toHaveBeenCalledTimes(1); // answered while hidden: no next timer
      await show();
      await show();
      expect(fetchMock).toHaveBeenCalledTimes(2); // one fetch, not two
      p.dispose();
    });

    it('stops listening when it is disposed', async () => {
      const p = await open(rig());
      p.dispose();
      hide();
      await show();
      await vi.advanceTimersByTimeAsync(POLL_MS * 2);
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
  });

  it('collapsed state is saved and restored from PanelState', async () => {
    const r = rig();
    const p = await open(r);
    expect(p.element.classList.contains('pf-collapsed')).toBe(false);
    r.feed.quotes.set('SBIN', quote('SBIN', 110, NOW));
    r.feed.quotes.set('TCS', quote('TCS', 3050, NOW));
    click(p, '.pf-collapse');
    expect(r.states['portfolio-1']!.shrunk).toBe(true);
    expect(r.changed).toHaveBeenCalled();
    expect(p.element.classList.contains('pf-collapsed')).toBe(true);
    // 10 x +10 on SBIN and 2 x +50 on TCS: +200 on a cost of 7,000
    const strip = p.element.querySelector('.pf-strip-v')!;
    expect(strip.textContent).toBe('+200.00 (+2.86%)');
    expect(strip.classList.contains('up')).toBe(true);
    p.dispose();
    // a reload: a new panel on the same saved state
    const again = await open(rig(r.states), 'portfolio-1');
    expect(again.element.classList.contains('pf-collapsed')).toBe(true);
    expect(again.element.querySelector('.pf-collapse')?.getAttribute('aria-expanded')).toBe('false');
    click(again, '.pf-collapse');
    expect(r.states['portfolio-1']!.shrunk).toBe(false);
    expect(again.element.classList.contains('pf-collapsed')).toBe(false);
  });

  it('shrinking sizes the column to a strip and saves its width; opening it gives the width back', async () => {
    const r = rig();
    const p = await open(r);
    r.width.px = 412.4;
    click(p, '.pf-collapse');
    expect(r.sizeColumn).toHaveBeenLastCalledWith('portfolio-1', STRIP_PX);
    expect(STRIP_PX).toBe(150);
    expect(r.states['portfolio-1']!.wide).toBe(412);
    r.width.px = STRIP_PX;
    click(p, '.pf-collapse');
    expect(r.sizeColumn).toHaveBeenLastCalledWith('portfolio-1', 412);
    expect(r.sizeColumn).toHaveBeenCalledTimes(2);
    // shrunk again while it is already no wider than a strip: the saved width is not overwritten with the strip's
    r.width.px = 100;
    click(p, '.pf-collapse');
    expect(r.states['portfolio-1']!.wide).toBe(412);
  });

  it('opens to 300 px when no width was saved', async () => {
    const r = rig({ 'portfolio-1': { type: 'portfolio', group: 'none', shrunk: true } });
    const p = await open(r);
    expect(r.sizeColumn).not.toHaveBeenCalled(); // restoring a saved layout leaves the dock's own widths alone
    click(p, '.pf-collapse');
    expect(r.sizeColumn).toHaveBeenCalledWith('portfolio-1', DEFAULT_WIDE_PX);
    expect(DEFAULT_WIDE_PX).toBe(300);
  });

  it('rebuilds the table on quote ticks at most once a second', async () => {
    const r = rig();
    const p = await open(r);
    const tick = (price: number): void => {
      r.socket.onmessage?.({ data: JSON.stringify({ type: 'q', q: [quote('SBIN', price, Date.now())] }) });
    };
    const last = (): string => p.element.querySelector('tr[data-symbol="SBIN"] .pf-last')!.textContent!;
    tick(110);
    expect(last()).toBe('110.00'); // the first tick paints at once
    vi.advanceTimersByTime(300);
    tick(111);
    vi.advanceTimersByTime(300);
    tick(112);
    expect(last()).toBe('110.00'); // within the second: not yet
    vi.advanceTimersByTime(399);
    expect(last()).toBe('110.00');
    vi.advanceTimersByTime(1);
    expect(last()).toBe('112.00'); // one paint at the end of the second, with the newest price
    vi.advanceTimersByTime(1000);
    tick(113);
    expect(last()).toBe('113.00');
  });

  it('colours the strip red for a loss and keeps the chosen tab on reload', async () => {
    const r = rig({ 'portfolio-1': { type: 'portfolio', group: 'none', tab: 'paper', shrunk: true } });
    r.feed.quotes.set('INFY', quote('INFY', 900, NOW));
    const p = await open(r);
    const strip = p.element.querySelector('.pf-strip-v')!;
    expect(strip.textContent).toBe('-100.00 (-10.00%)');
    expect(strip.classList.contains('dn')).toBe(true);
    expect(p.element.querySelector('button[data-tab="paper"]')?.classList.contains('on')).toBe(true);
  });

  it('a stale quote is labelled with its age, not as live', async () => {
    const r = rig();
    r.feed.quotes.set('SBIN', quote('SBIN', 111, NOW - 10 * 60_000));
    r.feed.quotes.set('TCS', quote('TCS', 3200, NOW - 2 * 60_000));
    fetchMock.mockImplementation(async () => respond(200, answer({ closes: { TCS: { close: 3100, date: '2026-12-18' } } })));
    const p = await open(r);
    const sbin = p.element.querySelector('tr[data-symbol="SBIN"]')!.textContent!;
    expect(sbin).toContain('10m old'); // no stored close, so the old quote with its age
    expect(sbin).not.toContain('live');
    const tcs = p.element.querySelector('tr[data-symbol="TCS"]')!.textContent!;
    expect(tcs).toContain('close 2026-12-18');
    expect(tcs).not.toContain('live');
    // time passes with no new quote: a live label turns into an age by itself
    r.feed.quotes.set('SBIN', quote('SBIN', 111, NOW));
    r.socket.onmessage?.({ data: JSON.stringify({ type: 'q', q: [quote('SBIN', 111, NOW)] }) });
    expect(p.element.querySelector('tr[data-symbol="SBIN"]')!.textContent).toContain('live');
    await vi.advanceTimersByTimeAsync(3 * POLL_MS); // 90 s on, the quote is older than AGE_LIVE_MS
    expect(p.element.querySelector('tr[data-symbol="SBIN"]')!.textContent).not.toContain('live');
    expect(p.element.querySelector('tr[data-symbol="SBIN"]')!.textContent).toContain('2m old'); // no stored close for SBIN: its old quote, with its age
  });

  it('watches the symbols it holds, lets go of one no longer held, and releases all on dispose', async () => {
    const r = rig();
    const p = await open(r);
    expect(r.socket.watching).toEqual(['INFY', 'SBIN', 'TCS']); // both books
    fetchMock.mockImplementation(async () => respond(200, answer({ broker: { name: 'angel', ...book([SBIN]) } })));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(r.socket.watching).toEqual(['INFY', 'SBIN']); // TCS sold: its watch is gone
    fetchMock.mockImplementation(async () => respond(200, answer({ broker: null, paper: book([]) })));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(r.socket.watching).toEqual([]);
    fetchMock.mockImplementation(async () => respond(200, answer()));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(r.socket.watching).toEqual(['INFY', 'SBIN', 'TCS']);
    p.dispose();
    expect(r.socket.watching).toEqual([]);
  });

  it('keeps its watches when a fetch fails', async () => {
    const r = rig();
    await open(r);
    fetchMock.mockImplementation(async () => respond(502, { error: 'down', hint: '' }));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(r.socket.watching).toEqual(['INFY', 'SBIN', 'TCS']);
  });
});
