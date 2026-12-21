// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buildBacktestRequest, renderBacktestReport, runBacktest, type BacktestReport, type BacktestSymbol, type ComparisonRow } from '../src/backtestview';

const panel = (rule: string) => ({ rule, description: 'Buy when the trend is up.', rows: [['Total return', '+12.0%', '+31.0%']] as [string, string, string][], facts: [], blinded_identical: true, curve: null });
const window_ = (from: string, moved: string | null = null) => ({ requested_from: '2019-01-01', requested_to: '2023-12-31', from, to: '2023-12-29', bars: 1200, warmup_bars: 330, moved, clipped: null });
const symbol = (name: string, from = '2019-01-01', moved: string | null = null): BacktestSymbol => ({
  symbol: name, identifier: name, ok: true, error: null, window: window_(from, moved), notes: [], assumptions: 'costs of 15 bps a side are assumed', panels: [panel('trend')],
});
const row = (name: string, from: string, differs = false): ComparisonRow => ({
  symbol: name, rule: 'trend', from, to: '2023-12-29', total_return: 0.12, benchmark_total_return: 0.31, excess_return: -0.19, cagr: 0.03, max_drawdown: -0.2, sharpe: 0.4, trades: 7, win_rate: 0.5, window_differs: differs,
});
const report = (over: Partial<BacktestReport> = {}): BacktestReport => ({
  version: 1, request: { symbols: ['SBIN', 'TCS'], from: '2019-01-01', to: '2023-12-31', rule: null, presets: [], strategies: [], saved: [] },
  symbols: [symbol('SBIN'), symbol('TCS')], comparison: [row('SBIN', '2019-01-01'), row('TCS', '2019-01-01')], not_run: [], limitations: ['Prices are adjusted with every action known today.'], disclaimer: 'Not advice.', ...over,
});

afterEach(() => vi.unstubAllGlobals());

function fakeFetch(status: number, body: unknown) {
  const fn = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } }));
  vi.stubGlobal('fetch', fn);
  return fn;
}

describe('the backtest request', () => {
  it('sends symbols, from and to and leaves out empty dates', async () => {
    const fn = fakeFetch(200, report());
    await runBacktest({ symbols: ['SBIN', 'TCS'], from: '2019-01-01', to: '2023-12-31' });
    await runBacktest({ symbols: ['SBIN'], from: '', to: undefined });
    const sent = fn.mock.calls.map((c) => JSON.parse((c[1] as RequestInit).body as string));
    expect(sent[0]).toEqual({ symbols: ['SBIN', 'TCS'], from: '2019-01-01', to: '2023-12-31' });
    expect(sent[1]).toEqual({ symbols: ['SBIN'] });
    const built = buildBacktestRequest('sbin', 'tcs, infy  WIPRO,tcs', '', '2023-12-31');
    expect(built).toEqual({ ok: true, request: { symbols: ['SBIN', 'TCS', 'INFY', 'WIPRO'], to: '2023-12-31' } });
  });

  it('refuses a start after the end and more than ten symbols before sending', () => {
    const fn = fakeFetch(200, report());
    const late = buildBacktestRequest('SBIN', '', '2024-02-01', '2024-01-01');
    expect(late).toMatchObject({ ok: false, error: expect.stringContaining('after the end') });
    const eleven = buildBacktestRequest('A1', 'B1 C1 D1 E1 F1 G1 H1 I1 J1 K1', '', '');
    expect(eleven).toMatchObject({ ok: false, error: expect.stringContaining('at most 10') });
    expect(buildBacktestRequest('A1', 'B1 C1 D1 E1 F1 G1 H1 I1 J1', '', '').ok).toBe(true); // ten is allowed
    expect(buildBacktestRequest('SBIN', 'not a;ticker!', '', '')).toMatchObject({ ok: false });
    expect(buildBacktestRequest('SBIN', '', 'yesterday', '')).toMatchObject({ ok: false });
    expect(fn).not.toHaveBeenCalled();
  });

  it("shows the server's reason for a 400, and the reason of each symbol for a 422", async () => {
    fakeFetch(400, { error: 'the start date is after the end date' });
    expect(await runBacktest({ symbols: ['SBIN'] })).toEqual({ ok: false, error: 'the start date is after the end date' });
    fakeFetch(422, { error: 'no symbol could be backtested; each reason is under symbols', symbols: [{ symbol: 'ZZZ', error: 'no instrument matches' }] });
    const failed = await runBacktest({ symbols: ['ZZZ'] });
    expect(failed.ok).toBe(false);
    expect(!failed.ok && failed.error).toContain('ZZZ: no instrument matches');
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
    expect(await runBacktest({ symbols: ['SBIN'] })).toEqual({ ok: false, error: 'Could not reach the server.' });
  });
});

describe('the backtest report', () => {
  it('draws a comparison table only for several symbols and flags a different window', () => {
    const many = renderBacktestReport(report({ comparison: [row('SBIN', '2019-01-01'), row('TCS', '2020-06-01', true)] })).element;
    expect(many.querySelectorAll('.btcomparison .btcompare tr[data-symbol]')).toHaveLength(2);
    expect(many.querySelector('tr[data-symbol="TCS"]')?.classList.contains('btdiffers')).toBe(true);
    expect(many.querySelector('tr[data-symbol="SBIN"]')?.classList.contains('btdiffers')).toBe(false);
    expect(many.textContent).toContain('not like for like');
    expect(many.textContent).toContain('+12.0%');
    const one = renderBacktestReport(report({ symbols: [symbol('SBIN')], comparison: [row('SBIN', '2019-01-01')] })).element;
    expect(one.querySelector('.btcompare')).toBeNull();
  });

  it('draws one card per symbol with its window line and moved-start note, each said once', () => {
    const moved = 'The start 2019-01-01 was moved to 2019-05-06: only 100 trading days of history exist before it.';
    const tcs = { ...symbol('TCS', '2019-05-06', moved), notes: [moved, 'Prices adjusted for 1 recorded split.'] }; // the worker puts the moved sentence in the notes too
    const cards = renderBacktestReport(report({ symbols: [symbol('SBIN'), tcs] })).element;
    const boxes = [...cards.querySelectorAll('.backtest')];
    expect(boxes.map((b) => (b as HTMLElement).dataset.symbol)).toEqual(['SBIN', 'TCS']);
    expect(boxes[0].querySelector('.btwindow')?.textContent).toBe('Window 2019-01-01 to 2023-12-29 (1200 trading days; 330 earlier bars only warm the indicators)');
    expect(boxes[0].querySelector('.btmoved')).toBeNull();
    expect(boxes[1].querySelector('.btmoved')?.textContent).toBe(moved);
    expect(boxes[1].textContent!.split(moved).length - 1).toBe(1); // not again as a note
    expect(boxes[1].textContent).toContain('Prices adjusted for 1 recorded split.');
    expect(boxes[1].querySelector('.btpanel[data-rule="trend"] .bttable')?.textContent).toContain('+31.0%');
  });

  it('lists failed and not-run symbols', () => {
    const failed: BacktestSymbol = { symbol: 'ZZZ', identifier: null, ok: false, error: 'no instrument matches ZZZ', window: null, notes: [], assumptions: '', panels: [] };
    const shown = renderBacktestReport(report({ symbols: [symbol('SBIN'), failed], comparison: [row('SBIN', '2019-01-01')], not_run: ['INFY', 'WIPRO'] })).element;
    expect(shown.querySelector('.btfailed')?.textContent).toContain('ZZZ: not run - no instrument matches ZZZ');
    expect(shown.querySelector('.btfailed')?.textContent).toContain('Not run, the time limit came first: INFY, WIPRO');
    expect(shown.querySelectorAll('.backtest')).toHaveLength(1);
    expect(shown.textContent).toContain('Not advice.');
  });
});
