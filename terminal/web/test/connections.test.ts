import { describe, expect, it } from 'vitest';
import registry from '../../../src/athena/brokers/registry.py?raw';
import { BROKER_KEYS, checkCommand, readBrokerGuide, readConnections, stateLabel } from '../src/connections';

const model = (over: Record<string, unknown> = {}) => ({ model: 'nvidia/nemotron-3-ultra-550b-a55b:free', line: 'Nemotron', family: 'nvidia', family_name: 'NVIDIA', ...over });
const provider = (over: Record<string, unknown> = {}) => ({ name: 'openrouter', label: 'OpenRouter', state: 'connected', connect: ['oauth', 'key'], key_hint: 'Press Connect.', models: [model()], ...over });
const agent = (over: Record<string, unknown> = {}) => ({ name: 'claude-code', label: 'Claude Code', state: 'ready', reason: '', install: '', found: true, supported: true, enabled: false, chosen: false, can_sign_in: true, models: [], ...over });
const body = (over: Record<string, unknown> = {}) => ({
  providers: [provider(), provider({ name: 'openai', label: 'OpenAI', state: 'needs_key', connect: ['key'], models: [] }), provider({ name: 'nvidia', label: 'NVIDIA', state: 'off', connect: ['key'], models: [] })],
  agents: [
    agent({ state: 'connected', enabled: true, chosen: true, models: [{ model: 'default', line: 'Claude', family: 'anthropic', family_name: 'Anthropic' }] }),
    agent({ name: 'codex', label: 'Codex', state: 'not_supported', supported: false, reason: 'its apply_patch tool cannot be switched off', can_sign_in: false }),
    agent({ name: 'gemini-cli', label: 'Gemini CLI', state: 'not_detected', found: false, install: 'Install it.', can_sign_in: false }),
    agent({ name: 'x', label: 'X', state: 'needs_check' }),
  ],
  others: [{ name: 'antigravity', label: 'Google Antigravity', state: 'not_supported', reason: 'an IDE' }],
  notes: ['a note', 4, 'another'],
  warning: 'the warning',
  chat_model: { source: 'claude-code:default', provider: 'claude-code', model: 'default', family: 'anthropic', family_name: 'Anthropic', line: 'Claude', route: 'agent' },
  settings_problem: null,
  ...over,
});

describe('readConnections', () => {
  it('readConnections reads every state', () => {
    const c = readConnections(body())!;
    expect(c.providers.map((p) => [p.name, p.state])).toEqual([['openrouter', 'connected'], ['openai', 'needs_key'], ['nvidia', 'off']]);
    expect(c.providers[0]).toEqual({ name: 'openrouter', label: 'OpenRouter', state: 'connected', connect: ['oauth', 'key'], keyHint: 'Press Connect.', models: [{ model: 'nvidia/nemotron-3-ultra-550b-a55b:free', line: 'Nemotron', family: 'nvidia', familyName: 'NVIDIA' }] });
    expect(c.agents.map((a) => [a.name, a.state])).toEqual([['claude-code', 'connected'], ['codex', 'not_supported'], ['gemini-cli', 'not_detected'], ['x', 'needs_check']]);
    expect(readConnections(body({ agents: [agent({ state: 'ready' })] }))!.agents[0]!.state).toBe('ready');
    expect(c.agents[0]).toMatchObject({ label: 'Claude Code', enabled: true, chosen: true, canSignIn: true, found: true, supported: true });
    expect(c.agents[2]).toMatchObject({ install: 'Install it.', canSignIn: false });
    expect(c.agents[1]!.reason).toBe('its apply_patch tool cannot be switched off');
    expect(c.others).toEqual([{ name: 'antigravity', label: 'Google Antigravity', state: 'not_supported', reason: 'an IDE' }]);
    expect(c.notes).toEqual(['a note', 'another']); // a note that is not text is dropped
    expect(c.warning).toBe('the warning');
    expect(c.chatModel).toMatchObject({ line: 'Claude', route: 'agent' });
    expect(c.problem).toBeNull();
    expect(readConnections(body({ chat_model: null, warning: null, settings_problem: 'a file cannot be read' }))).toMatchObject({ chatModel: null, warning: null, problem: 'a file cannot be read' });
    expect(readConnections(body({ chat_model: 'x' }))!.chatModel).toBeNull(); // a badge of the wrong shape is no badge, and the page is still read
    expect(readConnections(null)).toBeNull();
    expect(readConnections([])).toBeNull();
    expect(readConnections({ providers: [], agents: 3 })).toBeNull();
  });

  it('readConnections copies the reason for no chat model only when it is text', () => {
    const note = 'no model for chat while broker tools are on';
    expect(readConnections(body({ chat_model: null, chat_note: note }))!.chatNote).toBe(note);
    expect(readConnections(body())!.chatNote).toBeNull();
    for (const bad of [null, '', 3, true, { text: note }, [note]]) expect(readConnections(body({ chat_note: bad }))!.chatNote, JSON.stringify(bad)).toBeNull();
  });

  it('readConnections rejects an unknown provider state', () => {
    expect(readConnections(body({ providers: [provider({ state: 'half' })] }))).toBeNull();
    expect(readConnections(body({ providers: [provider({ state: 'ready' })] }))).toBeNull(); // an agent word is not a provider state
    expect(readConnections(body({ providers: [provider({ name: 4 })] }))).toBeNull();
    expect(readConnections(body({ agents: [agent({ state: 'connected ' })] }))).toBeNull();
    expect(readConnections(body({ agents: [agent({ state: 'needs_key' })] }))).toBeNull();
    expect(readConnections(body({ others: [{ name: 'a', label: 'A', state: 'wow', reason: '' }] }))).toBeNull();
  });

  it('drops a planted key or token and keeps only known fields and well-formed models', () => {
    const c = readConnections(body({
      providers: [provider({ key: 'sk-PLANTED', models: [model({ token: 'T' }), { model: 4 }, 'x'] })],
      agents: [agent({ access_token: 'T' })],
      key: 'sk-PLANTED',
    }))!;
    expect(JSON.stringify(c)).not.toContain('PLANTED');
    expect(JSON.stringify(c)).not.toContain('"T"');
    expect(c.providers[0]!.models).toHaveLength(1);
    expect(Object.keys(c.providers[0]!.models[0]!).sort()).toEqual(['family', 'familyName', 'line', 'model']);
    expect(c.providers[0]!.connect).toEqual(['oauth', 'key']);
    expect(readConnections(body({ providers: [provider({ connect: ['oauth', 'password', 3] })] }))!.providers[0]!.connect).toEqual(['oauth']); // only the two ways this page has
  });
});

describe('contained agent rows', () => {
  const row = (over: Record<string, unknown> = {}) => agent({ name: 'codex', label: 'Codex', state: 'needs_ack', contained: true, acknowledged: false, ack_text: 'the warning', ack_version: 'codex-2026-12-24', signed_in: null, sign_in_note: '', probe: null, version: '0.179.0', ...over });

  it('reads the new fields', () => {
    const one = readConnections(body({ agents: [row({ signed_in: false, probe: { result: 'read', at: '2026-12-24T09:00:00+00:00', extra: 'x' } })] }))!.agents[0]!;
    expect(one).toMatchObject({ state: 'needs_ack', contained: true, acknowledged: false, ackText: 'the warning', ackVersion: 'codex-2026-12-24', signedIn: false, signInNote: '', version: '0.179.0' });
    expect(one.probe).toEqual({ result: 'read', at: '2026-12-24T09:00:00+00:00' });
    expect(readConnections(body({ agents: [agent()] }))!.agents[0]).toMatchObject({ contained: false, acknowledged: false, ackText: '', ackVersion: '', signedIn: null, signInNote: '', probe: null, version: '' });
    expect(stateLabel('needs_ack')).toBe('read and accept the warning');
  });

  it('a new field of the wrong type makes the whole answer unreadable', () => {
    const bad: Record<string, unknown>[] = [
      { contained: 'yes' }, { acknowledged: 1 }, { ack_text: 5 }, { ack_version: {} }, { signed_in: 'yes' }, { sign_in_note: 3 }, { version: 2 }, { probe: 'blocked' }, { probe: [] },
      { probe: { result: 'safe', at: 'x' } }, { probe: { result: 'blocked', at: 4 } }, { probe: { at: 'x' } },
    ];
    for (const over of bad) expect(readConnections(body({ agents: [row(over)] })), JSON.stringify(over)).toBeNull();
  });
});

describe('stateLabel', () => {
  it('stateLabel words', () => {
    expect(stateLabel('connected')).toBe('connected');
    expect(stateLabel('off')).toBe('switched off');
    expect(stateLabel('needs_key')).toBe('needs a key');
    expect(stateLabel('needs_check')).toBe('installed: sign in, then Check');
    expect(stateLabel('not_detected')).toBe('not detected');
    expect(stateLabel('not_supported')).toBe('not supported');
    expect(stateLabel('ready')).toBe('ready to switch on');
  });
});

const guide = (over: Record<string, unknown> = {}) => ({
  configured: null,
  mode: 'paper',
  brokers: [
    { key: 'zerodha', name: 'Zerodha (Kite Connect)', settings: [{ name: 'KITE_API_KEY', set: true }, { name: 'KITE_ACCESS_TOKEN', set: false }], docs_checked: true, live_tested: false, notes: 'second by active clients' },
    { key: 'paper', name: 'Paper trading', settings: [], docs_checked: true, live_tested: true, notes: '' },
  ],
  steps: ['1. a', '2. b'],
  ...over,
});

describe('the broker guide', () => {
  it('readBrokerGuide keeps booleans only and drops unknown fields', () => {
    const g = readBrokerGuide(guide({ configured: 'zerodha' }))!;
    expect(g.configured).toBe('zerodha');
    expect(g.mode).toBe('paper');
    expect(g.steps).toEqual(['1. a', '2. b']);
    expect(g.brokers[0]).toEqual({
      key: 'zerodha', name: 'Zerodha (Kite Connect)',
      settings: [{ name: 'KITE_API_KEY', set: true }, { name: 'KITE_ACCESS_TOKEN', set: false }],
      docsChecked: true, liveTested: false, notes: 'second by active clients',
    });
    // a value in place of the boolean is never carried: the setting reads as not set, and no field but name and set survives
    const leaky = readBrokerGuide(guide({ brokers: [{ key: 'zerodha', name: 'Z', settings: [{ name: 'KITE_API_KEY', set: 'sk-SECRET', value: 'sk-SECRET' }, { name: 'B', set: true, value: 'v' }, { name: 4, set: true }], docs_checked: 'yes', live_tested: 1, notes: 'n', password: 'p' }] }))!;
    expect(leaky.brokers[0]!.settings).toEqual([{ name: 'KITE_API_KEY', set: false }, { name: 'B', set: true }]);
    expect(leaky.brokers[0]).toMatchObject({ docsChecked: false, liveTested: false });
    expect(JSON.stringify(leaky)).not.toContain('SECRET');
    expect(JSON.stringify(leaky)).not.toContain('password');
    expect(readBrokerGuide(guide({ configured: 7 }))!.configured).toBeNull();
    expect(readBrokerGuide(null)).toBeNull();
    expect(readBrokerGuide({ brokers: 'x' })).toBeNull();
    expect(readBrokerGuide(guide({ brokers: [{ name: 'no key', settings: [] }] }))).toBeNull();
  });

  it('checkCommand refuses a key not in the list', () => {
    expect(BROKER_KEYS).toEqual(['paper', 'groww', 'zerodha', 'angelone', 'icici', 'upstox', 'dhan']);
    // the list is the registry's own: a broker added there and not here fails this
    expect([...registry.matchAll(/^\s+BrokerInfo\("([a-z]+)"/gm)].map((m) => m[1])).toEqual([...BROKER_KEYS]);
    for (const key of BROKER_KEYS) expect(checkCommand(key)).toBe(`python -m athena.brokers check --broker ${key}`);
    for (const bad of ['', 'zerodha; rm -rf /', 'ZERODHA', 'zerodha ', '--broker x', '$(x)', 'constructor', '__proto__']) expect(checkCommand(bad), bad).toBeNull();
    expect(checkCommand(undefined as unknown as string)).toBeNull();
  });
});
