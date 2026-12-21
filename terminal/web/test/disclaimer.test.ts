// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { Bar } from '../src/bars';
import backtestSource from '../src/backtestview.ts?raw';
import { chartCredit } from '../src/chartcredit';
import labSource from '../src/chartlab/render.ts?raw';
import fundSource from '../src/fundamentals/chartbox.ts?raw';
import { renderLive, type LiveView } from '../src/live';
import type { AnalysisData } from '../src/panels/analysis';
import mainSource from '../src/main.ts?raw';
import { el } from '../src/panels/base';
import chartSource from '../src/panels/chart.ts?raw';
import { DetailsPanel } from '../src/panels/details';
import { VerdictPanel } from '../src/panels/verdict';
import { ResearchView } from '../src/research';
import { readVerdict } from '../src/verdictdata';

const VERDICT = 'Software-generated rating from public data, not investment advice or a recommendation. Not shown to beat simple baselines. Check the figures yourself; any trade is your decision.';
const GAUGE = 'A reading of common indicator rules, not a buy or sell recommendation.';

const data: AnalysisData = {
  symbol: 'TCS', name: null, kind: 'stock', market_day: '2026-10-22', screen: null, technical: null, fundamentals: null,
  verdict: { made_at: '2026-10-24 12:06:00', data_as_of: '2026-10-22', close: 100, payload: { verdict: { verdict: 'Buy', conviction: 10, raw_conviction: 30 }, specialists: {} } },
};

/** The draw methods, called on a bare object that has only what they read: no feed, bus or dock is needed. */
type Draw = Record<string, (this: unknown, ...args: unknown[]) => unknown>;

describe('the notice stands wherever a rating is shown', () => {
  it('on the Research verdict card, outside any collapsed part', () => {
    const proto = ResearchView.prototype as unknown as Draw;
    const card = proto.verdictCard.call({ busy: '', section: proto.section }, data, readVerdict(data)) as HTMLElement;
    expect(card.textContent).toContain(VERDICT);
    expect(card.querySelector('details')?.textContent ?? '').not.toContain(VERDICT);
  });

  it('on the Verdict panel', () => {
    const content = el('div');
    (VerdictPanel.prototype as unknown as Draw).draw.call({ content, busy: '' }, data);
    expect(content.textContent).toContain(VERDICT);
  });

  it('not on a panel that shows no rating', () => {
    const content = el('div');
    (VerdictPanel.prototype as unknown as Draw).draw.call({ content, busy: '' }, { ...data, verdict: null });
    expect(content.textContent).not.toContain(VERDICT);
  });

  it('on the live analysis', () => {
    const view: LiveView = { status: 'ok', query: 'TCS', identifier: 'TCS', name: 'TCS', asset_class: 'equity', match: 'ticker', verdict: { verdict: 'Sell', conviction: 5 }, specialists: [], skipped: {}, panels: [], candidates: [], notes: [] };
    expect(renderLive(view, () => {}).textContent).toContain(VERDICT);
  });

  it('under the technicals gauge', () => {
    const box = el('div');
    const bars = Array.from({ length: 260 }, (_, i) => ({ time: 1_700_000_000 + i * 86_400, open: 100 + i, high: 102 + i, low: 99 + i, close: 101 + i, volume: 1000 })) as unknown as Bar[];
    const self = { symbol: 'TCS', frame: '1D', bars, section: () => box, needBars: () => true, note: (t: string) => el('div', 'note', t) };
    (DetailsPanel.prototype as unknown as Draw).paintTech.call(self);
    expect(box.querySelector('.gauge')).not.toBeNull();
    expect(box.querySelector('.gauge')!.nextElementSibling!.textContent).toBe(GAUGE);
  });
});

describe('chart library licence', () => {
  it.each([
    ['backtestview.ts', backtestSource],
    ['chartlab/render.ts', labSource],
    ['fundamentals/chartbox.ts', fundSource],
    ['panels/chart.ts', chartSource],
  ])('%s keeps the TradingView attribution logo on', (_file, code) => {
    expect(code).toContain('createChart');
    expect(code).not.toMatch(/attributionLogo:\s*false/);
  });
});

describe('chart library attribution on the page', () => {
  it('names the library, its copyright and a link to TradingView', () => {
    const line = chartCredit();
    expect(line.textContent).toBe('Charts: TradingView Lightweight Charts™, Copyright (c) 2026 TradingView, Inc. https://www.tradingview.com/');
    const link = line.querySelector('a')!;
    expect(link.href).toBe('https://www.tradingview.com/');
    expect(link.rel).toContain('noopener');
  });

  it('is put on the terminal page itself', () => {
    expect(mainSource).toMatch(/root\.append\([^\n]*chartCredit\(\)/);
  });
});
