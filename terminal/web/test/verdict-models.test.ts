// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { readHistory } from '../src/chat';
import type { AnalysisData } from '../src/panels/analysis';
import { readModelsUsed, modelsUsedText } from '../src/modelsused';
import { readVerdict } from '../src/verdictdata';
import { modelsUsedLine } from '../src/verdictview';

const CLAUDE = { source: 'claude-code:sonnet', provider: 'claude-code', model: 'sonnet', family: 'anthropic', family_name: 'Anthropic', line: 'Claude', route: 'agent' };
const GPT = { source: 'openai:gpt-5.4', provider: 'openai', model: 'gpt-5.4', family: 'openai', family_name: 'OpenAI', line: 'GPT', route: 'api' };
const row = (over: Record<string, unknown> = {}) => ({ role: 'specialist', asked: 'claude-code:sonnet', answered: ['claude-code:sonnet'], fallback: false, from_cache: 0, badge: CLAUDE, answered_badges: [CLAUDE], ...over });
const judge = (over: Record<string, unknown> = {}) => row({ role: 'judge', asked: 'openai:gpt-5.4', answered: ['openai:gpt-5.4'], badge: GPT, answered_badges: [GPT], ...over });

const data = (payload: Record<string, unknown>): AnalysisData => ({
  symbol: 'TCS', name: null, kind: 'stock', market_day: '2026-10-22', screen: null, technical: null, fundamentals: null,
  verdict: { made_at: '2026-10-24 12:06:00', data_as_of: '2026-10-22', close: 100, payload },
});
const base = { verdict: { verdict: 'Hold', conviction: 10, raw_conviction: 30 }, specialists: {} };

describe('models used', () => {
  it('models used line marks fallback', () => {
    const rows = readModelsUsed([row(), judge({ answered: ['nvidia:nemotron'], fallback: true })]);
    const parts = modelsUsedText(rows);
    expect(parts).toEqual([
      { text: 'analysts Claude · Anthropic · agent (sonnet)', warn: false },
      { text: 'judge asked openai:gpt-5.4, answered nvidia:nemotron (fallback)', warn: true },
    ]);
    const line = modelsUsedLine(rows)!;
    expect(line.textContent).toBe('Models: analysts Claude · Anthropic · agent (sonnet) · judge asked openai:gpt-5.4, answered nvidia:nemotron (fallback)');
    const warned = line.querySelectorAll('.models-warn');
    expect(warned).toHaveLength(1);
    expect(warned[0].textContent).toContain('(fallback)');
    expect(line.querySelector('.models-warn')?.textContent).not.toContain('analysts');
  });

  it('cache hit shown as from cache', () => {
    const rows = readModelsUsed([row({ answered: ['cache (claude-code:sonnet)'], from_cache: 1 }), judge({ from_cache: 0 })]);
    const parts = modelsUsedText(rows);
    expect(parts[0]).toEqual({ text: 'analysts Claude · Anthropic · agent (sonnet) · from cache', warn: false });
    expect(parts[1].text).not.toContain('from cache');
    // a cached answer of another model is still a fallback, and is worded with the real model, not "cache (...)"
    const other = modelsUsedText(readModelsUsed([row({ answered: ['cache (openai:gpt-5.4)'], fallback: true, from_cache: 1 })]));
    expect(other[0].warn).toBe(true);
    expect(other[0].text).toBe('analysts asked claude-code:sonnet, answered openai:gpt-5.4 (fallback) · from cache');
  });

  it('absent field draws nothing', () => {
    for (const bad of [undefined, null, 5, 'x', {}, [], [null, 3, 'x', {}], [row({ role: 7 })], [row({ asked: '' })], [row({ answered: 'x' })], [row({ badge: 4 })]]) {
      expect(readModelsUsed(bad), JSON.stringify(bad)).toEqual([]);
    }
    expect(modelsUsedText([])).toEqual([]);
    expect(modelsUsedLine([])).toBeNull();
    const old = readVerdict(data(base))!;
    expect(old.modelsUsed).toEqual([]);
    const withIt = readVerdict(data({ ...base, models_used: [row(), 'junk', judge()] }))!;
    expect(withIt.modelsUsed.map((r) => r.role)).toEqual(['specialist', 'judge']); // an unreadable entry is skipped, the rest kept
  });

  it('keeps only the fields it knows and draws text only', () => {
    const rows = readModelsUsed([row({ key: 'SECRET', badge: { ...CLAUDE, line: '<img src=x onerror=alert(1)>', token: 'T' } })]);
    expect(Object.keys(rows[0]).sort()).toEqual(['answered', 'asked', 'badge', 'fallback', 'fromCache', 'role']);
    expect(Object.keys(rows[0].badge)).not.toContain('token');
    const line = modelsUsedLine(rows)!;
    expect(line.querySelector('img')).toBeNull();
    expect(line.textContent).toContain('<img src=x onerror=alert(1)>');
  });

  it('a chat tool result and a card carry the same list', () => {
    const text = JSON.stringify({ ok: true, data: { report: 'x', models_used: [row()] } });
    const bare = JSON.stringify({ models_used: [judge()] });
    const h = readHistory({ entries: [
      { at: '', role: 'tool', text, tool: 'analyse', ok: true },
      { at: '', role: 'tool', text: bare, tool: 'analyse', ok: true },
      { at: '', role: 'tool', text: '{"models_used": [{"role": "spec', tool: 'analyse', ok: true }, // cut
      { at: '', role: 'tool', text: 'not json', tool: 'quote', ok: true },
      { at: '', role: 'assistant', text: 'hello' },
      { at: '', role: 'card', text: '', card: { id: 'a', kind: 'tool', title: 'Run?', lines: [], models_used: [judge()] } },
    ], problem: '' })!;
    expect(h.entries[0].modelsUsed.map((r) => r.role)).toEqual(['specialist']);
    expect(h.entries[1].modelsUsed.map((r) => r.role)).toEqual(['judge']);
    expect(h.entries[2].modelsUsed).toEqual([]);
    expect(h.entries[3].modelsUsed).toEqual([]);
    expect(h.entries[4].modelsUsed).toEqual([]);
    expect(h.entries[5].card?.modelsUsed.map((r) => r.role)).toEqual(['judge']);
  });
});
