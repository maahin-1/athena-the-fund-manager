import { describe, expect, it } from 'vitest';
import { judgeConflict, listStatus, MODEL_ID, optionGroups, picksBody, readPicker, readRefresh, relativeTime, staleRoutes, type Pick, type PickerView } from '../src/modelpicker';

const m = (model: string, family: string, familyName: string, line: string, over: Record<string, unknown> = {}) => ({ model, label: model, cost: 'paid', family, family_name: familyName, line, ...over });
const route = (name: string, label: string, models: unknown[], over: Record<string, unknown> = {}) => ({ route: name, label, kind: 'api', usable: true, state: 'connected', reason: '', models, ...over });

const raw = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  roles: ['specialist', 'judge', 'chat'],
  routes: [
    route('claude-code', 'Claude Code', [m('opus', 'anthropic', 'Anthropic', 'Claude', { cost: 'subscription' }), m('sonnet', 'anthropic', 'Anthropic', 'Claude', { cost: 'subscription' })], { kind: 'agent' }),
    route('openai', 'OpenAI key', [m('gpt-5.4', 'openai', 'OpenAI', 'GPT')]),
    route('openrouter', 'OpenRouter', [m('anthropic/claude-x', 'anthropic', 'Anthropic', 'Claude'), m('nvidia/nemotron:free', 'nvidia', 'NVIDIA', 'Nemotron', { cost: 'free' })]),
    route('codex', 'Codex', [], { kind: 'agent', usable: false, state: 'not_supported', reason: 'cannot be locked down' }),
  ],
  picks: { specialist: null, judge: null, chat: null },
  judge_other_family: true,
  analyst_family: 'anthropic',
  conflict: null,
  custom_tools_note: 'Not supported here.',
  problem: null,
  ...over,
});

const view = (over: Record<string, unknown> = {}): PickerView => readPicker(raw(over))!;
const pick = (r: string, model: string, fallback = true): Pick => ({ route: r, model, fallback });

describe('readPicker', () => {
  it('readPicker rejects malformed views', () => {
    expect(readPicker(null)).toBeNull();
    expect(readPicker('x')).toBeNull();
    expect(readPicker([])).toBeNull();
    expect(readPicker(raw({ routes: 'nope' }))).toBeNull();
    expect(readPicker(raw({ roles: [1] }))).toBeNull();
    expect(readPicker(raw({ picks: null }))).toBeNull();
    expect(readPicker(raw({ routes: [{ route: 'x' }] }))).toBeNull();
    expect(readPicker(raw({ routes: [route('a', 'A', [{ model: 'x' }])] }))).toBeNull();
    expect(readPicker(raw({ picks: { specialist: { route: 'openai', model: 3, fallback: true }, judge: null, chat: null } }))).toBeNull();
    expect(readPicker(raw({ judge_other_family: 'yes' }))).toBeNull();
  });

  it('takes the typed ids of an other API only as a list of strings, on the route or in its custom block', () => {
    const custom = (over: Record<string, unknown>) => readPicker(raw({ routes: [route('custom:ollama', 'Ollama', [], { kind: 'custom', ...over })] }));
    for (const good of [{}, { typed_ids: [] }, { typed_ids: ['llama3.1:8b'] }, { custom: { typed_ids: ['a', 'b'] } }, { custom: {} }]) expect(custom(good), JSON.stringify(good)).not.toBeNull();
    for (const bad of [{ typed_ids: 'a' }, { typed_ids: null }, { typed_ids: [1] }, { custom: { typed_ids: 'a' } }]) expect(custom(bad), JSON.stringify(bad)).toBeNull();
  });

  it('reads a well formed view', () => {
    const v = view({ picks: { specialist: { route: 'claude-code', model: 'sonnet', fallback: true, badge: { family_name: 'Anthropic', line: 'Claude', route: 'agent', bad: 3 }, cost: 'subscription', issue: null }, judge: null, chat: null } });
    expect(v.routes).toHaveLength(4);
    expect(v.routes[0]!.models[0]!.familyName).toBe('Anthropic');
    expect(v.picks.specialist?.badge).toEqual({ family_name: 'Anthropic', line: 'Claude', route: 'agent' });
    expect(v.picks.judge).toBeNull();
    expect(v.judgeOtherFamily).toBe(true);
  });
});

const list = (over: Record<string, unknown> = {}) => ({ source: 'detected', at: '2026-12-24T09:00:00+00:00', stale: false, error: null, shown: 1, total: 1, ...over });
const NOW = Date.parse('2026-12-24T12:05:00+00:00');

describe('the model lists', () => {
  const one = (over: Record<string, unknown> = {}, models = [m('gpt-5.4', 'openai', 'OpenAI', 'GPT', { source: 'detected', group: 'chat' })]) => readPicker(raw({ routes: [route('openai', 'OpenAI', models, over)] }));

  it('readPicker accepts list fields and rejects bad ones', () => {
    const v = one({ list: list({ error: 'timed out', shown: 500, total: 812, at: null, stale: true }) })!;
    expect(v.routes[0]!.list).toEqual({ source: 'detected', at: null, stale: true, error: 'timed out', shown: 500, total: 812 });
    expect(v.routes[0]!.models[0]).toMatchObject({ source: 'detected', group: 'chat' });
    const old = one()!; // a view without the block is still read
    expect(old.routes[0]!.list).toBeNull();
    expect(one({}, [m('x', 'openai', 'OpenAI', 'GPT')])!.routes[0]!.models[0]).toMatchObject({ source: 'built-in', group: 'chat' });
    const bad: unknown[] = ['x', 5, [], list({ source: 'failed' }), list({ at: 5 }), list({ stale: 'no' }), list({ error: 7 }), list({ shown: '1' }), list({ total: -1 }), list({ shown: 1.5 })];
    for (const b of bad) expect(one({ list: b }), JSON.stringify(b)).toBeNull();
    for (const over of [{ group: 'image' }, { group: 3 }, { source: 'web' }, { source: null }]) expect(one({}, [m('x', 'openai', 'OpenAI', 'GPT', over)]), JSON.stringify(over)).toBeNull();
  });

  it('relative times', () => {
    const at = (ms: number): string => new Date(NOW - ms).toISOString();
    expect([0, 59_000, -5000, 60_000, 59 * 60_000, 3 * 3_600_000, 47 * 3_600_000, 72 * 3_600_000].map((ms) => relativeTime(at(ms), NOW))).toEqual(['just now', 'just now', 'just now', '1 min ago', '59 min ago', '3 h ago', '47 h ago', '3 d ago']);
    expect(relativeTime(null, NOW)).toBe('');
    expect(relativeTime('soon', NOW)).toBe('');
  });

  it('one status line for each way a list can be', () => {
    const status = (over: Record<string, unknown>, name = 'openai', extra: Record<string, unknown> = {}): string =>
      listStatus(readPicker(raw({ routes: [route(name, name, [], { list: list(over), ...extra })] }))!.routes[0]!, NOW);
    expect(status({ shown: 12, total: 12 })).toBe('detected 3 h ago · showing 12');
    expect(status({ shown: 500, total: 812 })).toBe('detected 3 h ago · showing 500 of 812');
    expect(status({ source: 'bundled', shown: 12, total: 12 }, 'codex')).toBe('the list bundled with Codex, read 3 h ago · showing 12');
    expect(status({ source: 'built-in', at: null }, 'claude-code')).toBe('built-in list (Claude Code cannot list its models)');
    expect(status({ source: 'built-in', at: null }, 'gemini-cli')).toBe('built-in list (Gemini CLI cannot list its models)');
    expect(status({ source: 'built-in', at: null })).toBe('built-in list');
    expect(status({ source: 'built-in', error: 'could not be reached' }, 'custom:x', { kind: 'custom' })).toBe('could not be reached (built-in: the ids you typed)');
    expect(status({ error: 'answered HTTP 500', shown: 3, total: 3 })).toBe('answered HTTP 500, tried 3 h ago (showing the last list read) · showing 3');
  });

  it('only a usable route with a stale list asks for a refresh, twelve at most', () => {
    const rows = [route('openai', 'A', [], { list: list({ stale: true }) }), route('nvidia', 'B', [], { list: list() }), route('openrouter', 'C', [], { usable: false, list: list({ stale: true }) }), route('claude-code', 'D', [])];
    expect(staleRoutes(readPicker(raw({ routes: rows }))!)).toEqual(['openai']);
    const many = Array.from({ length: 15 }, (_, i) => route(`custom:c${i}`, 'c', [], { list: list({ stale: true }) }));
    expect(staleRoutes(readPicker(raw({ routes: many }))!)).toHaveLength(12);
  });

  it('reads the state of a refresh job', () => {
    expect(readRefresh({ state: 'running', seconds: 2, result: null })).toEqual({ state: 'running', problem: '' });
    expect(readRefresh({ state: 'done', result: { ok: true, data: { routes: [] } } })).toEqual({ state: 'done', problem: '' });
    expect(readRefresh({ state: 'done', result: { ok: false, error: 'no such route', hint: 'pick another' } })).toEqual({ state: 'done', problem: 'the lists could not be refreshed: no such route (pick another)' });
    expect(readRefresh({ state: 'failed', result: { ok: false, error: 'the refresh took too long and was stopped' } })).toEqual({ state: 'failed', problem: 'the lists could not be refreshed: the refresh took too long and was stopped' });
    expect(readRefresh({ state: 'idle', result: null })).toEqual({ state: 'idle', problem: '' });
    for (const bad of [null, 'x', {}, { state: 'busy' }]) expect(readRefresh(bad)).toBeNull();
  });

  it('other models are grouped last and only when asked for, or when already chosen', () => {
    const v = readPicker(raw({ routes: [route('openai', 'OpenAI', [m('tts-1', 'openai', 'OpenAI', 'GPT', { group: 'other' }), m('gpt-5.4', 'openai', 'OpenAI', 'GPT')]), route('nvidia', 'NVIDIA', [m('nemotron', 'nvidia', 'NVIDIA', 'Nemotron')])] }))!;
    const labels = (o?: Parameters<typeof optionGroups>[2]): string[] => optionGroups(v, 'specialist', o).flatMap((g) => g.options.map((x) => `${g.label} | ${x.value}`));
    expect(labels()).toEqual(['OpenAI · via OpenAI | openai gpt-5.4', 'NVIDIA · via NVIDIA | nvidia nemotron']);
    const other = 'Other (embeddings, image, audio…) · via OpenAI | openai tts-1';
    expect(labels({ showOther: true })[2]).toBe(other);
    expect(labels({ keep: 'openai tts-1' })[2]).toBe(other);
  });
});

describe('optionGroups', () => {
  it('options grouped by family and route', () => {
    const groups = optionGroups(view(), 'specialist');
    expect(groups.map((g) => g.label)).toEqual(['Anthropic · via Claude Code', 'OpenAI · via OpenAI key', 'Anthropic · via OpenRouter', 'NVIDIA · via OpenRouter']);
    expect(groups[0]!.options.map((o) => o.text)).toEqual(['opus · subscription', 'sonnet · subscription']);
    expect(groups[3]!.options[0]!.text).toBe('nvidia/nemotron:free · free');
    expect(groups.flatMap((g) => g.options).every((o) => !o.disabled)).toBe(true);
    expect(groups.some((g) => g.label.includes('Codex'))).toBe(false); // an unusable route offers nothing
  });

  it('same-family judge options disabled when rule on', () => {
    const on = optionGroups(view(), 'judge').flatMap((g) => g.options);
    const sonnet = on.find((o) => o.text.startsWith('sonnet'))!;
    expect(sonnet.disabled).toBe(true);
    expect(sonnet.text).toContain('(same family as the analysts)');
    expect(on.find((o) => o.text.startsWith('gpt-5.4'))!.disabled).toBe(false);
    const off = optionGroups(view({ judge_other_family: false }), 'judge').flatMap((g) => g.options);
    expect(off.every((o) => !o.disabled)).toBe(true);
    const analysts = optionGroups(view(), 'specialist').flatMap((g) => g.options);
    expect(analysts.every((o) => !o.disabled)).toBe(true); // the rule only limits the judge
  });

  it('an unknown analyst family disables nothing', () => {
    const v = view({ analyst_family: 'unknown' });
    expect(optionGroups(v, 'judge').flatMap((g) => g.options).every((o) => !o.disabled)).toBe(true);
  });
});

describe('picksBody', () => {
  it('picksBody sends all three roles', () => {
    expect(picksBody({})).toEqual({ specialist: null, judge: null, chat: null });
    const body = picksBody({ specialist: { ...pick('claude-code', 'sonnet'), badge: { x: 'y' } } as Pick, judge: pick('openai', 'gpt-5.4', false), chat: null });
    expect(body).toEqual({ specialist: { route: 'claude-code', model: 'sonnet', fallback: true }, judge: { route: 'openai', model: 'gpt-5.4', fallback: false }, chat: null });
    expect(Object.keys(body)).toEqual(['specialist', 'judge', 'chat']);
  });
});

describe('MODEL_ID', () => {
  it('other model id validated by the same pattern', () => {
    for (const ok of ['sonnet', 'gpt-5.4', 'a', 'anthropic/claude-3.5:beta', 'm[1m]', 'A'.repeat(100)]) expect(MODEL_ID.test(ok), ok).toBe(true);
    for (const bad of ['', '-x', '.x', 'a b', 'a'.repeat(101), 'a\nb', 'x$', '<img>', 'a;b']) expect(MODEL_ID.test(bad), bad).toBe(false);
  });
});

describe('judgeConflict', () => {
  it('conflict text blocks save', () => {
    const v = view();
    const text = judgeConflict(v, { specialist: pick('claude-code', 'opus'), judge: pick('claude-code', 'sonnet'), chat: null });
    expect(text).toBe('While "Judge from another family" is on, the judge must come from another family than the analysts: both are Anthropic. Pick a judge of another family, or switch that setting off.');
  });

  it('uses the automatic analysts family when the specialist role is Automatic', () => {
    const v = view();
    expect(judgeConflict(v, { specialist: null, judge: pick('claude-code', 'sonnet'), chat: null })).toContain('both are Anthropic');
    expect(judgeConflict(v, { specialist: null, judge: pick('openai', 'gpt-5.4'), chat: null })).toBeNull();
  });

  it('no conflict when the rule is off, the judge is Automatic, or a family is unknown', () => {
    const picks = { specialist: pick('claude-code', 'opus'), judge: pick('claude-code', 'sonnet'), chat: null };
    expect(judgeConflict(view({ judge_other_family: false }), picks)).toBeNull();
    expect(judgeConflict(view(), { specialist: pick('claude-code', 'opus'), judge: null, chat: null })).toBeNull();
    expect(judgeConflict(view(), { specialist: pick('claude-code', 'opus'), judge: pick('openai', 'some-free-text-id'), chat: null })).toBeNull();
    expect(judgeConflict(view({ analyst_family: 'unknown' }), { specialist: null, judge: pick('claude-code', 'sonnet'), chat: null })).toBeNull();
  });
});
