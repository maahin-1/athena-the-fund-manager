import { ColorType, createChart, createSeriesMarkers, LineSeries, type IChartApi, type SeriesMarker, type Time } from 'lightweight-charts';
import type { StrategyTree } from './formula/strategy';
import { el } from './panels/base';

export interface BacktestCurve {
  days: string[];
  strategy: number[];
  buy_and_hold: number[];
  entries: string[];
  exits: string[];
}

export interface BacktestPanelData {
  rule: string;
  description: string;
  rows: [string, string, string][]; // measure, strategy, buy and hold
  facts: string[];
  blinded_identical: boolean;
  curve?: BacktestCurve | null;
}

export interface BacktestWindow {
  requested_from: string | null;
  requested_to: string | null;
  from: string;
  to: string;
  bars: number;
  warmup_bars: number;
  moved: string | null;
  clipped: string | null;
}

export interface BacktestSymbol {
  symbol: string;
  identifier: string | null;
  ok: boolean;
  error: string | null;
  window: BacktestWindow | null;
  notes: string[];
  assumptions: string;
  panels: BacktestPanelData[];
}

export interface ComparisonRow {
  symbol: string;
  rule: string;
  from: string;
  to: string;
  total_return: number;
  benchmark_total_return: number;
  excess_return: number;
  cagr: number | null;
  max_drawdown: number | null;
  sharpe: number | null;
  trades: number;
  win_rate: number | null;
  window_differs: boolean;
}

/** The worker's answer (`athena.backtest.request.report_json`, version 1). */
export interface BacktestReport {
  version: 1;
  request: { symbols: string[]; from: string | null; to: string | null; rule: string | null; presets: string[]; strategies: string[]; saved: string[] };
  symbols: BacktestSymbol[];
  comparison: ComparisonRow[];
  not_run: string[];
  limitations: string[];
  disclaimer: string;
}

export interface BacktestRequest {
  symbols: string[];
  from?: string;
  to?: string;
  rule?: 'trend' | 'persona' | 'both';
  preset?: string;
  strategy?: StrategyTree;
  saved?: string;
}

export type BacktestResult = { ok: true; data: BacktestReport } | { ok: false; error: string };

export const MAX_SYMBOLS = 10;
const TICKER = /^[A-Z0-9][A-Z0-9&.-]{0,19}$/;

/** The request the form describes, or why it cannot be sent: the symbol on show first, then those typed after "compare with" (commas or spaces), each a ticker,
 *  at most ten in all; dates (empty means the default window) in order. Nothing is sent when this refuses. */
export function buildBacktestRequest(symbol: string, compare: string, from: string, to: string, extra: Partial<BacktestRequest> = {}): { ok: true; request: BacktestRequest } | { ok: false; error: string } {
  const symbols: string[] = [];
  for (const raw of [symbol, ...compare.split(/[\s,;]+/)]) {
    const t = raw.trim().toUpperCase();
    if (!t) continue;
    if (!TICKER.test(t)) return { ok: false, error: `"${raw.trim().slice(0, 24)}" is not a ticker such as SBIN or M&M.` };
    if (!symbols.includes(t)) symbols.push(t);
  }
  if (!symbols.length) return { ok: false, error: 'Give a symbol first.' };
  if (symbols.length > MAX_SYMBOLS) return { ok: false, error: `A backtest takes at most ${MAX_SYMBOLS} symbols; ${symbols.length} were given.` };
  const day = /^\d{4}-\d{2}-\d{2}$/;
  if ((from && !day.test(from)) || (to && !day.test(to))) return { ok: false, error: 'Dates are written like 2024-01-31.' };
  if (from && to && from > to) return { ok: false, error: `The start ${from} is after the end ${to}.` };
  const request: BacktestRequest = { symbols, ...extra };
  if (from) request.from = from;
  if (to) request.to = to;
  return { ok: true, request };
}

/** Replay the built-in rules, or the strategy given, over one or more symbols, from the date given or the long default history, against buy and hold. Takes a few
 *  seconds to about a minute for each symbol. A refusal shows the server's reason. */
export async function runBacktest(request: BacktestRequest): Promise<BacktestResult> {
  const body: Record<string, unknown> = { symbols: request.symbols };
  for (const key of ['from', 'to', 'rule', 'preset', 'strategy', 'saved'] as const) if (request[key]) body[key] = request[key];
  try {
    const r = await fetch('/api/backtest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) {
      const failed = (await r.json().catch(() => ({}))) as { error?: string; symbols?: { symbol: string; error: string }[] };
      const reasons = (failed.symbols ?? []).map((s) => `${s.symbol}: ${s.error}`).join('; ');
      return { ok: false, error: [failed.error ?? 'The backtest could not be run.', reasons].filter(Boolean).join(' ') };
    }
    return { ok: true, data: (await r.json()) as BacktestReport };
  } catch {
    return { ok: false, error: 'Could not reach the server.' };
  }
}

const cssVar = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#888';

/** The strategy's value of 100 invested against buy and hold, with each entry and exit marked. */
function drawCurve(host: HTMLElement, curve: BacktestCurve): IChartApi {
  const chart = createChart(host, {
    autoSize: true,
    layout: { background: { type: ColorType.Solid, color: cssVar('--bg-panel') }, textColor: cssVar('--fg-dim'), fontFamily: 'inherit', attributionLogo: true },
    grid: { vertLines: { color: cssVar('--grid') }, horzLines: { color: cssVar('--grid') } },
    rightPriceScale: { borderColor: cssVar('--border') },
    timeScale: { borderColor: cssVar('--border'), fixLeftEdge: true, fixRightEdge: true },
  });
  const line = (values: number[], color: string, width: 1 | 2) => {
    const s = chart.addSeries(LineSeries, { color, lineWidth: width, priceLineVisible: false, lastValueVisible: true });
    s.setData(curve.days.map((d, i) => ({ time: d as Time, value: values[i] })));
    return s;
  };
  line(curve.buy_and_hold, cssVar('--fg-dim'), 1);
  const strategy = line(curve.strategy, cssVar('--ind1'), 2);
  const days = new Set(curve.days);
  const marks: SeriesMarker<Time>[] = [
    ...curve.entries.filter((d) => days.has(d)).map((d) => ({ time: d as Time, position: 'belowBar' as const, color: cssVar('--up'), shape: 'arrowUp' as const })),
    ...curve.exits.filter((d) => days.has(d)).map((d) => ({ time: d as Time, position: 'aboveBar' as const, color: cssVar('--dn'), shape: 'arrowDown' as const })),
  ].sort((a, b) => String(a.time).localeCompare(String(b.time)));
  createSeriesMarkers(strategy, marks);
  chart.timeScale().fitContent();
  return chart;
}

const pctText = (v: number | null, signed = false): string => (v === null || !Number.isFinite(v) ? '–' : `${signed && v > 0 ? '+' : ''}${(v * 100).toFixed(1)}%`);

/** One symbol as a card: its window and notes, then per rule a comparison table, the facts that do not fit it, the blinding check and the curve. */
export function renderBacktest(data: BacktestSymbol): { element: HTMLElement; dispose: () => void } {
  const box = el('section', 'rcard wide backtest');
  box.dataset.section = 'Backtest';
  box.dataset.symbol = data.identifier ?? data.symbol;
  box.append(el('h3', '', `Backtest · ${data.identifier ?? data.symbol}`));
  if (data.window) {
    const w = data.window;
    box.append(el('div', 'note btwindow', `Window ${w.from} to ${w.to} (${w.bars} trading days; ${w.warmup_bars} earlier bars only warm the indicators)`));
    for (const moved of [w.moved, w.clipped]) if (moved) box.append(el('div', 'flagline btmoved', moved));
  }
  for (const n of data.notes) if (n !== data.window?.moved && n !== data.window?.clipped) box.append(el('div', 'flagline', n)); // the worker repeats those two in the notes
  const charts: IChartApi[] = [];
  for (const p of data.panels) {
    const panel = el('div', 'btpanel');
    panel.dataset.rule = p.rule;
    panel.append(el('div', 'btrule', `${p.rule} rule`), el('div', 'note', p.description));
    const table = el('table', 'bttable');
    const head = el('tr');
    for (const h of ['Measure', 'Strategy', 'Buy and hold']) head.append(el('th', h === 'Measure' ? '' : 'num', h));
    table.append(head);
    for (const [measure, strategy, hold] of p.rows) {
      const tr = el('tr');
      tr.append(el('td', '', measure), el('td', 'num', strategy), el('td', 'num', hold));
      table.append(tr);
    }
    panel.append(table);
    for (const f of p.facts) panel.append(el('div', 'note', f));
    panel.append(
      el('div', p.blinded_identical ? 'note' : 'flagline', `Blinding check (ticker removed, dates shifted 28 years, prices rescaled to 100): ${p.blinded_identical ? 'same trades' : 'DIFFERENT trades, so the rule may depend on the name or the price level'}`),
    );
    if (p.curve && p.curve.days.length) {
      const host = el('div', 'curve');
      panel.append(host);
      const curve = p.curve;
      queueMicrotask(() => charts.push(drawCurve(host, curve))); // after the card is in the page, so the chart can measure its box
    }
    box.append(panel);
  }
  box.append(el('div', 'note', data.assumptions));
  return { element: box, dispose: () => charts.forEach((c) => c.remove()) };
}

/** The whole report: a comparison table when more than one symbol ran (rows measured over other days are flagged), one card per symbol that ran, the symbols that
 *  failed or were not run, the limits and the notice. */
export function renderBacktestReport(report: BacktestReport): { element: HTMLElement; dispose: () => void } {
  const box = el('div', 'btreport');
  const cards: { dispose: () => void }[] = [];
  const ran = report.symbols.filter((s) => s.ok);
  if (ran.length > 1 && report.comparison.length) {
    const table = el('table', 'bttable btcompare');
    const head = el('tr');
    for (const h of ['Symbol', 'Rule', 'From', 'To', 'Return', 'Buy and hold', 'Excess', 'Yearly', 'Drawdown', 'Trades']) head.append(el('th', ['Symbol', 'Rule', 'From', 'To'].includes(h) ? '' : 'num', h));
    table.append(head);
    for (const r of report.comparison) {
      const tr = el('tr', r.window_differs ? 'btdiffers' : '');
      tr.dataset.symbol = r.symbol;
      tr.append(
        el('td', '', r.symbol), el('td', '', r.rule), el('td', '', r.from), el('td', '', r.to),
        el('td', 'num', pctText(r.total_return, true)), el('td', 'num', pctText(r.benchmark_total_return, true)), el('td', 'num', pctText(r.excess_return, true)),
        el('td', 'num', pctText(r.cagr)), el('td', 'num', pctText(r.max_drawdown)), el('td', 'num', `${r.trades}${r.window_differs ? ' *' : ''}`),
      );
      table.append(tr);
    }
    const compare = el('section', 'rcard wide btcomparison');
    compare.append(el('h3', '', 'Comparison'), el('div', 'note', 'Each symbol against its own buy and hold: there is no combined curve.'), table);
    if (report.comparison.some((r) => r.window_differs)) compare.append(el('div', 'flagline', '* measured over other days, or another number of bars, than the other rows, so not like for like.'));
    box.append(compare);
  }
  for (const symbol of ran) {
    const card = renderBacktest(symbol);
    cards.push(card);
    box.append(card.element);
  }
  const failed = report.symbols.filter((s) => !s.ok);
  if (failed.length || report.not_run.length) {
    const list = el('div', 'flagline btfailed');
    for (const f of failed) list.append(el('div', '', `${f.symbol}: not run - ${f.error ?? 'no result'}`));
    if (report.not_run.length) list.append(el('div', '', `Not run, the time limit came first: ${report.not_run.join(', ')}`));
    box.append(list);
  }
  for (const text of report.limitations) box.append(el('div', 'note', text));
  box.append(el('div', 'note', 'A backtest shows what a rule would have done, not what it will do. It is not advice.'));
  if (report.disclaimer) box.append(el('div', 'note', report.disclaimer));
  return { element: box, dispose: () => cards.forEach((c) => c.dispose()) };
}
