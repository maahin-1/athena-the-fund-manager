// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { readHistory } from '../src/chat';
import type { AnalysisData } from '../src/panels/analysis';
import { readModelsUsed, modelsUsedOfText, modelsUsedText } from '../src/modelsused';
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

  it('says once for each contained agent that answered that its tools could not be switched off', () => {
    const codex = { answered: ['codex:default'], asked: 'codex:default', badge: { ...GPT, route: 'agent', model: 'default' }, contained: true };
    const rows = readModelsUsed([
      row(codex),
      judge({ ...codex, answered: ['cache (codex:default)'], from_cache: 1 }),
      judge({ role: 'chat', answered: ['gemini-cli:<b>x</b>'], fallback: true, contained: true }),
    ]);
    const line = modelsUsedLine(rows)!;
    expect(line.textContent!.endsWith(' (Codex: tools could not be switched off; none were used) (Gemini CLI: tools could not be switched off; none were used)')).toBe(true);
    expect(line.textContent!.split('(Codex:')).toHaveLength(2);
    expect(line.querySelector('b')).toBeNull();
    // the chat's tool result and card carry the same rows
    const h = readHistory({ entries: [{ at: '', role: 'tool', text: JSON.stringify({ models_used: [row(codex)] }), tool: 'analyse', ok: true }], problem: '' })!;
    expect(modelsUsedLine(h.entries[0].modelsUsed)!.textContent).toContain('(Codex: tools could not be switched off; none were used)');
  });

  it('says nothing about tools unless the row is marked contained', () => {
    for (const rows of [[row()], [row({ answered: ['codex:default'] })], [row({ contained: 'yes' })], [row({ contained: false })]]) {
      expect(modelsUsedLine(readModelsUsed(rows))!.textContent).not.toContain('switched off');
    }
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

describe('models used out of cut chat text', () => {
  const CUT = '\n[cut: the rest is not shown]';
  const cutAt = (whole: string, n: number): string => whole.slice(0, n) + CUT;

  it('a 24,000-character result cut at 8000 with the marker still shows the line', () => {
    const whole = JSON.stringify({ models_used: [row(), judge()], report: 'x'.repeat(24000) });
    expect(whole.length).toBeGreaterThan(24000);
    const text = cutAt(whole, 8000);
    expect(() => JSON.parse(text)).toThrow();
    expect(modelsUsedOfText(text).map((r) => r.role)).toEqual(['specialist', 'judge']);
    const nested = JSON.stringify({ ok: true, data: { models_used: [judge()], report: 'y'.repeat(24000) } });
    expect(modelsUsedOfText(cutAt(nested, 8000)).map((r) => r.role)).toEqual(['judge']);
  });

  it('complete JSON, top level and under data, still reads', () => {
    expect(modelsUsedOfText(JSON.stringify({ models_used: [row()] })).map((r) => r.role)).toEqual(['specialist']);
    expect(modelsUsedOfText(JSON.stringify({ ok: true, data: { models_used: [judge()], report: 'x' } })).map((r) => r.role)).toEqual(['judge']);
    expect(modelsUsedOfText(`  \n{ "models_used" :\n [ ${JSON.stringify(row())} ] , "a": 1}`).map((r) => r.role)).toEqual(['specialist']);
  });

  it('a malformed prefix shows nothing and never throws', () => {
    const bad = [
      '', 'models_used', '{', '{"models_used"', '{"models_used":', '{"models_used": ', '{"models_used": {}}', '{"models_used": "x"}', '{"models_used": [', '{"models_used": [{"role": "spec',
      '{"models_used": [}', '{"models_used": [{"a": 1]}', '{"models_used": [1,]}', '[{"models_used": []}]', '{"models_used" [1]}', 'x {"models_used": [' + JSON.stringify(row()) + ']}',
      '{"data": {"models_used": [' + JSON.stringify(row()) + '', '{"ok": true, "data": {"models_used": [{"role": "judge"',
    ];
    for (const text of bad) {
      expect(() => modelsUsedOfText(text), text).not.toThrow();
      expect(modelsUsedOfText(text), text).toEqual([]);
    }
  });

  it('brackets, braces, quotes and escapes inside a string do not confuse the scanner', () => {
    const tricky = row({ asked: 'claude-code:so]nn[et "x" \\ } {', answered: ['claude-code:so]nn[et "x" \\ } {'] });
    const whole = JSON.stringify({ models_used: [tricky, judge()], report: 'z'.repeat(20000) });
    const rows = modelsUsedOfText(cutAt(whole, 6000));
    expect(rows.map((r) => r.role)).toEqual(['specialist', 'judge']);
    expect(rows[0].asked).toBe('claude-code:so]nn[et "x" \\ } {');
  });

  it('models_used that is not the first key of a cut text shows nothing: no guessing', () => {
    const late = JSON.stringify({ ok: true, data: { report: 'x'.repeat(30000), models_used: [row()] } });
    expect(modelsUsedOfText(cutAt(late, 8000))).toEqual([]); // the list is after the cut, and a text before it is never searched
    const lateTop = JSON.stringify({ report: 'x'.repeat(100), models_used: [row()], more: 'y'.repeat(100) });
    expect(modelsUsedOfText(cutAt(lateTop, 150))).toEqual([]);
    const trap = JSON.stringify({ report: 'see "models_used": [] and {"models_used": ' + JSON.stringify([row()]) + '}', pad: 'z'.repeat(9000) });
    expect(modelsUsedOfText(cutAt(trap, 8000))).toEqual([]); // the words inside a string are not the key
    expect(modelsUsedOfText(cutAt(JSON.stringify({ ok: true, data: { note: 'a', models_used: [row()], pad: 'z'.repeat(9000) } }), 8000))).toEqual([]); // not first under data (cut text)
  });
});
