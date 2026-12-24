import { describe, expect, it } from 'vitest';
import { judgeConflict, MODEL_ID, optionGroups, picksBody, readPicker, type Pick, type PickerView } from '../src/modelpicker';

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

  it('reads a well formed view', () => {
    const v = view({ picks: { specialist: { route: 'claude-code', model: 'sonnet', fallback: true, badge: { family_name: 'Anthropic', line: 'Claude', route: 'agent', bad: 3 }, cost: 'subscription', issue: null }, judge: null, chat: null } });
    expect(v.routes).toHaveLength(4);
    expect(v.routes[0]!.models[0]!.familyName).toBe('Anthropic');
    expect(v.picks.specialist?.badge).toEqual({ family_name: 'Anthropic', line: 'Claude', route: 'agent' });
    expect(v.picks.judge).toBeNull();
    expect(v.judgeOtherFamily).toBe(true);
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
