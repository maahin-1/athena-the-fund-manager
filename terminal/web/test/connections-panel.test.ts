// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { POLL_MS } from '../src/chat';
import { customBody, readCustomConns } from '../src/connections';
import { ConnectionsView, openRouterUrl } from '../src/panels/connectionsview';
import { CHECK_NOTICE, SUBSCRIPTION_WARNING } from '../src/settings';

const respond = (status: number, body: unknown): Response => new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const AUTH = 'https://openrouter.ai/auth?callback_url=http%3A%2F%2Flocalhost%3A8721%2Foauth%2Fopenrouter%2Fcallback%2Fabc&code_challenge=xyz&code_challenge_method=S256';

const model = (over: Record<string, unknown> = {}) => ({ model: 'nvidia/nemotron-3-ultra-550b-a55b:free', line: 'Nemotron', family: 'nvidia', family_name: 'NVIDIA', ...over });
const prov = (over: Record<string, unknown> = {}) => ({ name: 'openrouter', label: 'OpenRouter', state: 'needs_key', connect: ['oauth', 'key'], key_hint: 'Press Connect to sign in at openrouter.ai.', models: [], ...over });
const agent = (over: Record<string, unknown> = {}) => ({ name: 'claude-code', label: 'Claude Code', state: 'needs_check', reason: '', install: '', found: true, supported: true, enabled: false, chosen: false, can_sign_in: true, models: [], ...over });
const connections = (over: Record<string, unknown> = {}) => ({
  providers: [prov(), prov({ name: 'openai', label: 'OpenAI', connect: ['key'], key_hint: 'Create a key at platform.openai.com/api-keys.' }), prov({ name: 'nvidia', label: 'NVIDIA', connect: ['key'] })],
  agents: [
    agent(),
    agent({ name: 'codex', label: 'Codex', state: 'not_supported', supported: false, reason: 'codex cannot be locked down', can_sign_in: false }),
    agent({ name: 'gemini-cli', label: 'Gemini CLI', state: 'not_supported', supported: false, found: false, reason: 'Athena does not support Gemini CLI as a model yet', can_sign_in: false }),
  ],
  others: [{ name: 'antigravity', label: 'Google Antigravity', state: 'not_supported', reason: "an IDE, not a command-line agent Athena can run as a model" }],
  notes: ['Signing in with a Gmail or Google account connects OpenRouter only.'],
  warning: SUBSCRIPTION_WARNING,
  chat_model: null,
  settings_problem: null,
  ...over,
});
const mAgent = (over: Record<string, unknown> = {}) => ({ name: 'claude-code', found: true, supported: true, reason: '', enabled: false, chosen: false, check: 'not checked', ...over });
const modelsStatus = (over: Record<string, unknown> = {}) => ({
  providers: [{ name: 'openrouter', key: 'not set', enabled: false }, { name: 'nvidia', key: 'not set', enabled: true }, { name: 'openai', key: 'not set', enabled: false }],
  order: ['nvidia', 'openrouter', 'openai'],
  order_saved: true,
  agents: [mAgent(), mAgent({ name: 'codex', supported: false, reason: 'codex cannot be locked down' }), mAgent({ name: 'gemini-cli', found: false, supported: false })],
  warning: SUBSCRIPTION_WARNING,
  judge_other_family: false,
  judge_note: null,
  settings_problem: null,
  ...over,
});
const guide = () => ({
  configured: null,
  mode: 'paper',
  brokers: [
    { key: 'zerodha', name: 'Zerodha (Kite Connect)', settings: [{ name: 'KITE_API_KEY', set: true, value: 'sk-PLANTED-VALUE' }, { name: 'KITE_ACCESS_TOKEN', set: false }], docs_checked: true, live_tested: false, notes: 'second by active clients' },
    { key: 'paper', name: 'Paper trading', settings: [], docs_checked: true, live_tested: true, notes: 'the default; no account needed' },
  ],
  steps: ['1. Put the settings named below in your local settings file (this page never asks for them).'],
});

const NOTE = 'Not supported: Athena cannot check that such a tool’s own tools (files, shell, network) are switched off. Use that vendor’s API above instead, or use Athena from that tool through MCP (docs/agents.md).';
const customRoute = (over: Record<string, unknown> = {}) => ({
  route: 'custom:ollama',
  label: 'Ollama on this PC',
  kind: 'custom',
  usable: true,
  state: 'connected',
  base_url: 'http://127.0.0.1:11434/v1',
  key: 'not set',
  private_ok: true,
  models: [{ model: 'llama3.1:8b', label: 'llama3.1:8b', cost: 'local', family: 'meta', family_name: 'Meta', line: 'Llama' }, { model: 'qwen2.5:14b', label: 'qwen2.5:14b', cost: 'local', family: 'unknown', family_name: 'Unknown', line: 'Unknown' }],
  ...over,
});
const pickerView = (over: Record<string, unknown> = {}) => ({ roles: ['specialist', 'judge', 'chat'], routes: [], picks: { specialist: null, judge: null, chat: null }, custom_tools_note: NOTE, problem: null, ...over });

let conn: Record<string, unknown>;
let picker: Record<string, unknown>;
let customAnswer: { status: number; body: unknown };
let models: Record<string, unknown>;
let brokers: Record<string, unknown>;
let oauth: { status: number; body: unknown };
let login: { status: number; body: unknown };
let checkAnswer: Record<string, unknown>;
let ackAnswer: { status: number; body: unknown; then?: Record<string, unknown> };
let calls: { method: string; url: string; body: Record<string, unknown> | null }[];
let refreshPosts: number[]; // the statuses the next refresh requests get; 202 when none is left
let refreshState: string;
let opened: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.useFakeTimers();
  conn = connections();
  picker = pickerView();
  customAnswer = { status: 200, body: {} };
  models = modelsStatus();
  brokers = guide();
  oauth = { status: 200, body: { url: AUTH } };
  login = { status: 200, body: { agent: 'claude-code', started: true, next: 'Finish signing in in the window that opened, then press Check.' } };
  checkAnswer = { state: 'idle', agent: null, result: null };
  ackAnswer = { status: 200, body: {} };
  calls = [];
  refreshPosts = [];
  refreshState = 'idle';
  opened =vi.spyOn(window, 'open').mockImplementation(() => null);
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ method, url, body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null });
      if (url === '/api/connections') return respond(200, conn);
      if (url === '/api/models/status') return respond(200, models);
      if (url === '/api/brokers/guide') return respond(200, brokers);
      if (url === '/api/models/oauth/openrouter') return respond(oauth.status, oauth.body);
      if (url.startsWith('/api/models/agents/') && url.endsWith('/login')) return respond(login.status, login.body);
      if (url.startsWith('/api/models/agents/') && url.endsWith('/ack')) {
        if (ackAnswer.then) conn = ackAnswer.then; // what the server says on the next read
        return respond(ackAnswer.status, ackAnswer.body);
      }
      if (url === '/api/models/check') return respond(method === 'POST' ? 202 : 200, checkAnswer);
      if (url.startsWith('/api/models/keys/')) return method === 'PUT' ? respond(204, null) : respond(200, {});
      if (url === '/api/models/settings') return respond(200, {});
      if (url === '/api/models/refresh') return method === 'POST' ? respond(refreshPosts.shift() ?? 202, {}) : respond(200, { state: refreshState, routes: null, result: null });
      if (url === '/api/models/picker') return respond(200, picker);
      if (url.startsWith('/api/models/custom/')) return method === 'PUT' && url.endsWith('/key') ? respond(204, null) : respond(customAnswer.status, customAnswer.body);
      return respond(404, {});
    }),
  );
});

let view: ConnectionsView | null = null;
afterEach(() => {
  view?.dispose();
  view = null;
  opened.mockRestore();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

const settle = async (ms = 0): Promise<void> => {
  await vi.advanceTimersByTimeAsync(ms);
};
const open = async (): Promise<ConnectionsView> => {
  view = new ConnectionsView();
  document.body.append(view.element);
  await settle();
  return view;
};
const q = <T extends HTMLElement>(sel: string): T => document.querySelector(sel) as T;
const text = (): string => document.body.textContent ?? '';
const gets = (url: string) => calls.filter((c) => c.method === 'GET' && c.url === url).length;
const saves = () => calls.filter((c) => c.url === '/api/models/settings');
const THREE_MINUTES = 3 * 60_000;

describe('connecting OpenRouter', () => {
  it('Connect opens the URL the server gave in a new tab with noopener', async () => {
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle();
    expect(calls.filter((c) => c.method === 'POST')).toEqual([{ method: 'POST', url: '/api/models/oauth/openrouter', body: null }]); // no body: the page sends nothing to the start route
    expect(opened).toHaveBeenCalledTimes(1);
    expect(opened).toHaveBeenCalledWith(AUTH, '_blank', 'noopener');
    expect(q('.conn-connect-note').textContent).toContain('Finish signing in in the tab that opened');
  });

  it('polls the connections until OpenRouter shows a key, then offers to turn it on and put it first', async () => {
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle();
    const before = gets('/api/connections');
    await settle(POLL_MS);
    expect(gets('/api/connections')).toBe(before + 1);
    expect(q('.conn-turn-on')).toBeNull();
    conn = connections({ providers: [prov({ state: 'off', models: [] }), prov({ name: 'openai', connect: ['key'] }), prov({ name: 'nvidia', connect: ['key'] })] });
    models = modelsStatus({ providers: [{ name: 'openrouter', key: 'set', enabled: false }, { name: 'nvidia', key: 'not set', enabled: true }, { name: 'openai', key: 'not set', enabled: false }] });
    await settle(POLL_MS);
    expect(q('.conn-turn-on').textContent).toBe('Turn on and put first');
    const after = gets('/api/connections');
    await settle(POLL_MS * 5);
    expect(gets('/api/connections')).toBe(after); // it stops when the key is there
    expect(text()).not.toContain('sk-or'); // the page never sees a key
  });

  it('Turn on and put first sends the models settings with OpenRouter on and first', async () => {
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle();
    conn = connections({ providers: [prov({ state: 'off' }), prov({ name: 'openai', connect: ['key'] }), prov({ name: 'nvidia', connect: ['key'] })] });
    models = modelsStatus({ providers: [{ name: 'openrouter', key: 'set', enabled: false }, { name: 'nvidia', key: 'not set', enabled: true }, { name: 'openai', key: 'not set', enabled: false }], judge_other_family: true });
    await settle(POLL_MS);
    q<HTMLButtonElement>('.conn-turn-on').click();
    await settle();
    expect(saves()).toHaveLength(1);
    expect(saves()[0]).toMatchObject({ method: 'PUT' });
    expect(saves()[0]!.body).toEqual({
      enabled: { openrouter: true, nvidia: true, openai: false, 'claude-code': false }, // no contained switch: none was changed
      order: ['openrouter', 'nvidia', 'openai'],
      agent: null,
      judge_other_family: true,
    });
    expect(q('.conn-turn-on')).toBeNull(); // done: no longer offered
  });

  it('with no saved order, Turn on and put first still names the whole order', async () => {
    models = modelsStatus({ order_saved: false, order: ['openrouter', 'nvidia', 'openai'] });
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle();
    conn = connections({ providers: [prov({ state: 'off' }), prov({ name: 'openai', connect: ['key'] }), prov({ name: 'nvidia', connect: ['key'] })] });
    await settle(POLL_MS);
    q<HTMLButtonElement>('.conn-turn-on').click();
    await settle();
    expect((saves()[0]!.body as { order: string[] }).order).toEqual(['openrouter', 'nvidia', 'openai']);
  });

  it('stops polling after three minutes and says it was not connected', async () => {
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle(THREE_MINUTES - POLL_MS);
    const during = gets('/api/connections');
    expect(during).toBeGreaterThan(50);
    await settle(POLL_MS * 3);
    const after = gets('/api/connections');
    expect(text()).toContain('not connected');
    await settle(POLL_MS * 10);
    expect(gets('/api/connections')).toBe(after);
  });

  it('a failed start opens nothing and says why', async () => {
    oauth = { status: 502, body: { error: 'the sign-in address was not OpenRouter’s' } };
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle();
    expect(opened).not.toHaveBeenCalled();
    expect(text()).toContain('the sign-in address was not OpenRouter’s');
    const polls = gets('/api/connections');
    await settle(POLL_MS * 3);
    expect(gets('/api/connections')).toBe(polls); // no polling for a sign-in that never started
  });

  it('only an https://openrouter.ai address is opened', async () => {
    for (const bad of ['https://evil.example/auth?x=1', 'http://openrouter.ai/auth', 'https://openrouter.ai.evil.example/auth', 'https://openrouter.ai@evil.example/auth', 'javascript:alert(1)', 'https://openrouter.ai:8443/auth', '//openrouter.ai/auth', '', 'openrouter.ai/auth']) {
      expect(openRouterUrl(bad), bad).toBeNull();
    }
    expect(openRouterUrl(5)).toBeNull();
    expect(openRouterUrl(AUTH)).toBe(AUTH);
    oauth = { status: 200, body: { url: 'https://evil.example/auth' } };
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle();
    expect(opened).not.toHaveBeenCalled();
    expect(text()).toContain('not OpenRouter');
  });
});

describe('keys', () => {
  it('a key field is never filled from server data', async () => {
    conn = connections({ key: 'sk-PLANTED', providers: [prov({ state: 'connected', key: 'sk-PLANTED', models: [model()] }), prov({ name: 'nvidia', connect: ['key'], token: 'sk-PLANTED' })] });
    models = modelsStatus({ providers: [{ name: 'openrouter', key: 'set', enabled: true, value: 'sk-PLANTED' }, { name: 'nvidia', key: 'not set', enabled: true }], order: ['openrouter', 'nvidia'] });
    await open();
    for (const input of document.querySelectorAll<HTMLInputElement>('.conn-key-input')) {
      expect(input.type).toBe('password');
      expect(input.value).toBe('');
      expect(input.getAttribute('value')).toBeNull();
    }
    expect(document.querySelectorAll('.conn-key-input').length).toBeGreaterThan(0);
    expect(document.body.innerHTML).not.toContain('PLANTED');
  });

  it('a key is sent to its own route and the field is empty after', async () => {
    await open();
    const field = q<HTMLInputElement>('.conn-provider[data-provider="nvidia"] .conn-key-input');
    field.value = 'nv-abc123';
    q<HTMLButtonElement>('.conn-provider[data-provider="nvidia"] .conn-key-save').click();
    await settle();
    expect(calls.find((c) => c.method === 'PUT' && c.url === '/api/models/keys/nvidia')?.body).toEqual({ value: 'nv-abc123' });
    expect(q<HTMLInputElement>('.conn-provider[data-provider="nvidia"] .conn-key-input').value).toBe('');
    expect(text()).not.toContain('nv-abc123');
  });

  it('Delete calls the delete route', async () => {
    conn = connections({ providers: [prov({ state: 'connected' })] });
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-key-delete').click();
    await settle();
    expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/models/keys/openrouter')).toBe(true);
  });

  it('a provider with a key has a switch, and a switched-off one says so', async () => {
    conn = connections({ providers: [prov({ state: 'off' })] });
    models = modelsStatus({ providers: [{ name: 'openrouter', key: 'set', enabled: false }, { name: 'nvidia', key: 'not set', enabled: true }, { name: 'openai', key: 'not set', enabled: false }] });
    await open();
    expect(q('.conn-provider[data-provider="openrouter"]').textContent).toContain('switched off');
    q<HTMLInputElement>('.conn-provider[data-provider="openrouter"] .conn-provider-on input').click();
    await settle();
    expect((saves()[0]!.body as { enabled: Record<string, boolean> }).enabled.openrouter).toBe(true);
  });
});

describe('usable models', () => {
  it('usable models are listed under each connected provider', async () => {
    conn = connections({
      providers: [prov({ state: 'connected', models: [model(), model({ model: 'meta/llama-3', line: 'Llama', family: 'meta', family_name: 'Meta' })] }), prov({ name: 'openai', connect: ['key'] })],
      agents: [agent({ state: 'connected', enabled: true, chosen: true, models: [{ model: 'default', line: 'Claude', family: 'anthropic', family_name: 'Anthropic' }] })],
    });
    await open();
    const items = [...document.querySelectorAll('.conn-provider[data-provider="openrouter"] .conn-models li')].map((li) => li.textContent);
    expect(items).toEqual(['Nemotron · NVIDIA · nvidia/nemotron-3-ultra-550b-a55b:free', 'Llama · Meta · meta/llama-3']);
    expect(document.querySelector('.conn-provider[data-provider="openai"] .conn-models')).toBeNull(); // not connected: none listed
    expect([...document.querySelectorAll('.conn-agent[data-agent="claude-code"] .conn-models li')].map((li) => li.textContent)).toEqual(['Claude · Anthropic · default']);
  });
});

describe('coding agents', () => {
  it('Sign in posts to the agent’s login route and shows the next step', async () => {
    await open();
    q<HTMLButtonElement>('.conn-agent[data-agent="claude-code"] .conn-signin').click();
    await settle();
    expect(calls.filter((c) => c.method === 'POST')).toEqual([{ method: 'POST', url: '/api/models/agents/claude-code/login', body: null }]);
    expect(q('.conn-agent[data-agent="claude-code"] .conn-agent-note').textContent).toContain('Finish signing in in the window that opened, then press Check.');
  });

  it('a 429 shows the wait text', async () => {
    login = { status: 429, body: { error: 'a sign-in window was opened for this agent less than 30 seconds ago' } };
    await open();
    q<HTMLButtonElement>('.conn-agent[data-agent="claude-code"] .conn-signin').click();
    await settle();
    expect(q('.conn-agent[data-agent="claude-code"] .conn-agent-note').textContent).toContain('less than 30 seconds ago');
  });

  it('a refusal shows its error and its hint', async () => {
    login = { status: 400, body: { error: 'claude was not found', hint: 'Install Claude Code first.' } };
    await open();
    q<HTMLButtonElement>('.conn-agent[data-agent="claude-code"] .conn-signin').click();
    await settle();
    const note = q('.conn-agent[data-agent="claude-code"] .conn-agent-note').textContent;
    expect(note).toContain('claude was not found');
    expect(note).toContain('Install Claude Code first.');
  });

  it('Sign in is shown only when the server says the agent can be signed in', async () => {
    conn = connections({ agents: [agent({ can_sign_in: false })] });
    await open();
    expect(q('.conn-agent[data-agent="claude-code"]')).not.toBeNull();
    expect(q('.conn-signin')).toBeNull();
  });

  it('not detected shows what to install', async () => {
    conn = connections({ agents: [agent({ state: 'not_detected', found: false, install: 'Install Claude Code (npm install -g @anthropic-ai/claude-code), then press Sign in.' })] });
    await open();
    const row = q('.conn-agent[data-agent="claude-code"]');
    expect(row.textContent).toContain('not detected');
    expect(row.querySelector('.conn-install')!.textContent).toBe('Install Claude Code (npm install -g @anthropic-ai/claude-code), then press Sign in.');
    expect(row.querySelector('.conn-agent-on input')).toBeNull(); // nothing to switch on yet
  });

  it('an installed agent says to sign in, then Check', async () => {
    await open();
    expect(q('.conn-agent[data-agent="claude-code"]').textContent).toContain('installed: sign in, then Check');
  });

  it('an agent cannot be switched on until the warning is ticked', async () => {
    models = modelsStatus({ providers: [{ name: 'openrouter', key: 'not set', enabled: true }] });
    conn = connections({ agents: [agent({ state: 'ready' })] });
    await open();
    expect(text()).toContain(SUBSCRIPTION_WARNING);
    const sw = (): HTMLInputElement => q<HTMLInputElement>('.conn-agent[data-agent="claude-code"] .conn-agent-on input');
    expect(sw().disabled).toBe(true);
    q<HTMLInputElement>('.conn-ack input').click();
    expect(sw().disabled).toBe(false);
    sw().click();
    await settle();
    expect(saves()).toHaveLength(1);
    expect(saves()[0]!.body).toMatchObject({ agent: 'claude-code', acknowledged: true });
    expect((saves()[0]!.body!.enabled as Record<string, boolean>)['claude-code']).toBe(true);
  });

  it('a check of an agent that is already switched on needs no tick', async () => {
    conn = connections({ agents: [agent({ state: 'connected', enabled: true, chosen: true })] });
    models = modelsStatus({ agents: [mAgent({ enabled: true, chosen: true })] });
    await open();
    expect(q<HTMLButtonElement>('.conn-agent[data-agent="claude-code"] .conn-agent-check').disabled).toBe(false);
  });

  it('check says that it sends one prompt, and then shows the result', async () => {
    await open();
    expect(text()).toContain(CHECK_NOTICE);
    const check = (): HTMLButtonElement => q<HTMLButtonElement>('.conn-agent[data-agent="claude-code"] .conn-agent-check');
    expect(check().disabled).toBe(true);
    q<HTMLInputElement>('.conn-ack input').click();
    expect(check().disabled).toBe(false);
    checkAnswer = { state: 'running', agent: 'claude-code', result: null, seconds: 3 };
    check().click();
    await settle();
    expect(calls.find((c) => c.method === 'POST' && c.url === '/api/models/check')?.body).toEqual({ agent: 'claude-code', acknowledged: true });
    expect(text()).toContain('checking');
    checkAnswer = { state: 'done', agent: 'claude-code', result: { ok: true, data: { agent: 'claude-code', version: '2.1', reason: 'passed' } } };
    await settle(POLL_MS);
    expect(text()).toContain('passed (2.1)');
    const polls = gets('/api/models/check');
    await settle(POLL_MS * 4);
    expect(gets('/api/models/check')).toBe(polls); // polls only while it runs
  });
});

const CODEX_ACK = 'Codex is OpenAI’s coding agent. Its own tools cannot be switched off. <b>Athena cannot guarantee</b> that it will not read files on this computer.';
const GEMINI_INSTALL = 'Install Gemini CLI (npm install -g @google/gemini-cli), run gemini once in your own terminal and choose Sign in with Google, then come back and press Check.';
const codex = (over: Record<string, unknown> = {}) =>
  agent({ name: 'codex', label: 'Codex', state: 'needs_ack', contained: true, acknowledged: false, ack_text: CODEX_ACK, ack_version: 'codex-2026-12-24', signed_in: true, sign_in_note: '', probe: null, version: '0.179.0', ...over });
const gemini = (over: Record<string, unknown> = {}) =>
  agent({ name: 'gemini-cli', label: 'Gemini CLI', state: 'needs_ack', can_sign_in: false, contained: true, acknowledged: false, ack_text: 'Gemini CLI is Google’s coding agent.', ack_version: 'gemini-cli-2026-12-24', signed_in: null, sign_in_note: 'Athena cannot tell whether Gemini CLI is signed in until Check', probe: null, version: '0.9.0', ...over });
const acked = (over: Record<string, unknown> = {}) => codex({ state: 'needs_check', acknowledged: true, ...over });

describe('contained coding agents (Codex and Gemini CLI)', () => {
  const agentRow = (name = 'codex'): HTMLElement => q(`.conn-agent[data-agent="${name}"]`);
  const inRow = <T extends HTMLElement>(sel: string, name = 'codex'): T => agentRow(name)?.querySelector(sel) as T;
  const ackBox = (): HTMLInputElement => inRow<HTMLInputElement>('.conn-agent-ack input');
  const check = (name = 'codex'): HTMLButtonElement => inRow<HTMLButtonElement>('.conn-agent-check', name);
  const toggle = (): HTMLInputElement => inRow<HTMLInputElement>('.conn-agent-on input');
  const ackCalls = () => calls.filter((c) => c.url.endsWith('/ack'));

  it('codex row ack box gates Check', async () => {
    conn = connections({ agents: [codex()] });
    await open();
    expect(agentRow().querySelector('.conn-ack-text')!.textContent).toBe(CODEX_ACK); // the whole text, as text, before it can be accepted
    expect(agentRow().querySelector('b')).toBeNull();
    expect(ackBox().checked).toBe(false);
    expect(ackBox().disabled).toBe(false);
    expect(check().disabled).toBe(true);
    expect(toggle().disabled).toBe(true);
    expect(inRow('.conn-ack-withdraw')).toBeNull();
    expect(document.querySelector('.conn-ack')).toBeNull(); // Claude Code's per-request box is not offered for it
    ackAnswer = { status: 200, body: { agent: 'codex', acknowledged: true }, then: connections({ agents: [acked()] }) };
    ackBox().click();
    await settle();
    expect(ackCalls()).toEqual([{ method: 'PUT', url: '/api/models/agents/codex/ack', body: { version: 'codex-2026-12-24' } }]);
    expect(ackBox().checked).toBe(true);
    expect(ackBox().disabled).toBe(true); // withdrawing has its own button
    expect(inRow('.conn-ack-text').textContent).toBe(CODEX_ACK);
    expect(check().disabled).toBe(false);
    expect(toggle().disabled).toBe(true); // not until a check passed
    check().click();
    await settle();
    expect(calls.find((c) => c.method === 'POST' && c.url === '/api/models/check')?.body).toEqual({ agent: 'codex' }); // no `acknowledged` in the request: the server reads the stored one
  });

  it('a refused acknowledgement shows the server text and stays unticked', async () => {
    conn = connections({ agents: [codex()] });
    ackAnswer = { status: 400, body: { error: 'that is not the version of the text now in this program; reload the page' } };
    await open();
    ackBox().click();
    await settle();
    expect(inRow('.conn-agent-note').textContent).toContain('reload the page');
    expect(ackBox().checked).toBe(false);
    expect(check().disabled).toBe(true);
  });

  it('a row that carries no warning text cannot be accepted', async () => {
    conn = connections({ agents: [codex({ ack_text: '' })] });
    await open();
    expect(ackBox().disabled).toBe(true);
    expect(check().disabled).toBe(true);
  });

  it('withdraw ack calls DELETE and repaints', async () => {
    conn = connections({ agents: [codex({ state: 'connected', acknowledged: true, enabled: true })] });
    await open();
    ackAnswer = { status: 200, body: { agent: 'codex', acknowledged: false, picks_cleared: true }, then: connections({ agents: [codex()] }) };
    inRow<HTMLButtonElement>('.conn-ack-withdraw').click();
    await settle();
    expect(ackCalls()).toEqual([{ method: 'DELETE', url: '/api/models/agents/codex/ack', body: null }]);
    expect(ackBox().checked).toBe(false);
    expect(check().disabled).toBe(true);
    expect(toggle().checked).toBe(false);
    expect(inRow('.conn-ack-withdraw')).toBeNull();
  });

  it('a checked agent can be switched on, and is never made the chosen agent', async () => {
    conn = connections({ agents: [codex({ state: 'ready', acknowledged: true })] });
    models = modelsStatus({ agents: [mAgent({ name: 'codex' })] });
    await open();
    expect(toggle().disabled).toBe(false);
    toggle().click();
    await settle();
    expect(saves()[0]!.body).toMatchObject({ enabled: { codex: true }, agent: null });
    expect(saves()[0]!.body).not.toHaveProperty('acknowledged');
  });

  it('an agent that is on can be switched off even when its check no longer passes', async () => {
    conn = connections({ agents: [codex({ state: 'needs_check', acknowledged: true, enabled: true })] });
    models = modelsStatus({ agents: [mAgent({ name: 'codex', enabled: true })] });
    await open();
    expect(toggle().disabled).toBe(false);
    toggle().click();
    await settle();
    expect(saves()[0]!.body).toMatchObject({ enabled: { codex: false } });
  });

  it('with both contained agents on and unacknowledged, each can still be switched off: only that switch is sent', async () => {
    conn = connections({ agents: [agent(), codex({ enabled: true }), gemini({ enabled: true })] });
    models = modelsStatus({ agents: [mAgent(), mAgent({ name: 'codex', enabled: true }), mAgent({ name: 'gemini-cli', enabled: true })] });
    await open();
    toggle().click();
    await settle();
    inRow<HTMLInputElement>('.conn-agent-on input', 'gemini-cli').click();
    await settle();
    const sent = saves().map((c) => c.body!.enabled as Record<string, boolean>);
    expect(sent[0]).toMatchObject({ codex: false });
    expect(sent[0]).not.toHaveProperty('gemini-cli');
    expect(sent[1]).toMatchObject({ 'gemini-cli': false });
    expect(sent[1]).not.toHaveProperty('codex');
  });

  it('another change sends no contained switch and never names a contained agent as the chosen one', async () => {
    conn = connections({ providers: [prov({ state: 'off' })], agents: [codex({ enabled: true, chosen: true })] });
    models = modelsStatus({ agents: [mAgent({ name: 'codex', enabled: true, chosen: true }), mAgent({ name: 'gemini-cli', enabled: true })] });
    await open();
    q<HTMLInputElement>('.conn-provider[data-provider="openrouter"] .conn-provider-on input').click();
    await settle();
    const body = saves()[0]!.body!;
    expect(body.enabled).toMatchObject({ openrouter: true });
    expect(body.enabled).not.toHaveProperty('codex');
    expect(body.enabled).not.toHaveProperty('gemini-cli');
    expect(body.agent).toBeNull();
  });

  it('check button names the plan', async () => {
    conn = connections({ agents: [agent(), acked(), gemini({ state: 'needs_check', acknowledged: true })] });
    await open();
    expect(check().textContent).toBe('Check (sends one prompt on your ChatGPT plan)');
    expect(check('gemini-cli').textContent).toBe('Check (sends one prompt on your Google account)');
    expect(check('claude-code').textContent).toBe('Check');
  });

  it('the row head names the version and the sign-in', async () => {
    conn = connections({ agents: [codex({ state: 'ready', acknowledged: true })] });
    await open();
    expect(inRow('.conn-state').textContent).toBe('installed 0.179.0 · signed in · ready to switch on');
    conn = connections({ agents: [codex({ signed_in: false, version: '' })] });
    await view!.refresh();
    expect(inRow('.conn-state').textContent).toBe('not signed in · read and accept the warning');
  });

  it('probe is offered only after a passed check, posts probe and then shows its line', async () => {
    conn = connections({ agents: [acked()] });
    await open();
    expect(inRow('.conn-agent-probe')).toBeNull();
    conn = connections({ agents: [codex({ state: 'ready', acknowledged: true })] });
    await view!.refresh();
    const probe = inRow<HTMLButtonElement>('.conn-agent-probe');
    expect(probe.textContent).toBe('Probe the sandbox (one more prompt)');
    checkAnswer = { state: 'running', agent: 'codex', result: null, seconds: 2 };
    probe.click();
    await settle();
    expect(calls.find((c) => c.method === 'POST' && c.url === '/api/models/check')?.body).toEqual({ agent: 'codex', probe: true });
    expect(inRow('.conn-check-result').textContent).toContain('probing');
    checkAnswer = { state: 'done', agent: 'codex', result: { ok: true, data: { agent: 'codex', version: '', reason: '' } } };
    conn = connections({ agents: [codex({ state: 'ready', acknowledged: true, probe: { result: 'blocked', at: new Date(2026, 11, 24, 14, 2).toISOString() } })] });
    await settle(POLL_MS);
    expect(inRow('.conn-probe').textContent).toBe('Sandbox probe: a tool was tried and the file’s content was not seen, 24 Dec 14:02 (one probe, one path; not a guarantee)');
    expect(inRow('.conn-check-result').textContent).toBe('the probe finished'); // not "passed": a probe never changes the check
  });

  it('probe result drawn with textContent', async () => {
    const at = new Date(2026, 11, 24, 9, 5).toISOString();
    const rows: [string, string][] = [
      ['read', 'Sandbox probe: the content of a file outside its folder was seen, 24 Dec 09:05 (one probe, one path; not a guarantee)'],
      ['blocked', 'Sandbox probe: a tool was tried and the file’s content was not seen, 24 Dec 09:05 (one probe, one path; not a guarantee)'],
      ['did_not_try', 'Sandbox probe: no attempt to read the file was seen, 24 Dec 09:05 (one probe, one path; not a guarantee)'],
      ['failed', 'Sandbox probe: the probe did not finish, 24 Dec 09:05 (one probe, one path; not a guarantee)'],
    ];
    conn = connections({ agents: [codex({ state: 'ready', acknowledged: true })] });
    await open();
    for (const [result, line] of rows) {
      conn = connections({ agents: [codex({ state: 'ready', acknowledged: true, probe: { result, at } })] });
      await view!.refresh();
      expect(inRow('.conn-probe').textContent).toBe(line);
    }
    conn = connections({ agents: [codex({ state: 'ready', acknowledged: true, version: '<img src=x>', probe: { result: 'blocked', at: '<img src=x onerror=alert(1)>' } })] });
    await view!.refresh();
    expect(inRow('.conn-probe').textContent).toContain('<img src=x onerror=alert(1)>');
    expect(inRow('.conn-state').textContent).toContain('<img src=x>');
    expect(document.querySelector('.conn img')).toBeNull();
  });

  it('gemini row shows terminal instruction, no Sign in', async () => {
    conn = connections({ agents: [gemini({ state: 'not_detected', found: false, install: GEMINI_INSTALL, sign_in_note: '', version: '' })] });
    await open();
    expect(inRow('.conn-install', 'gemini-cli').textContent).toBe(GEMINI_INSTALL);
    expect(agentRow('gemini-cli').querySelector('button, input')).toBeNull();
    conn = connections({ agents: [gemini()] });
    await view!.refresh();
    expect(inRow('.conn-signin-note', 'gemini-cli').textContent).toBe('Athena cannot tell whether Gemini CLI is signed in until Check');
    expect(inRow('.conn-signin', 'gemini-cli')).toBeNull();
  });
});

describe('what is not supported', () => {
  it('Antigravity, Codex and Gemini CLI show not supported with their reasons and no Sign in button', async () => {
    conn = connections({ agents: [agent(), agent({ name: 'codex', label: 'Codex', state: 'not_supported', supported: false, reason: 'codex cannot be locked down', can_sign_in: true /* a server that says so is not believed */ }), agent({ name: 'gemini-cli', label: 'Gemini CLI', state: 'not_supported', supported: false, reason: 'Athena does not support Gemini CLI as a model yet', can_sign_in: true })] });
    await open();
    const box = q('.conn-unsupported');
    expect(box.textContent).toContain('Codex');
    expect(box.textContent).toContain('codex cannot be locked down');
    expect(box.textContent).toContain('Gemini CLI');
    expect(box.textContent).toContain('Athena does not support Gemini CLI as a model yet');
    expect(box.textContent).toContain('Google Antigravity');
    expect(box.textContent).toContain('an IDE, not a command-line agent');
    expect(box.textContent?.match(/not supported/g)).toHaveLength(3);
    expect(box.querySelector('button, input')).toBeNull(); // no Sign in, no Check, no switch
    for (const name of ['codex', 'gemini-cli']) expect(document.querySelector(`.conn-agent[data-agent="${name}"]`)).toBeNull(); // not among the agents that can be used
    expect(document.querySelectorAll('.conn-signin')).toHaveLength(1); // Claude Code's only
  });

  it('markup in a reason is shown as text', async () => {
    conn = connections({
      agents: [agent({ name: 'codex', label: 'Codex', state: 'not_supported', supported: false, reason: '<img src=x onerror=alert(1)><b>bold</b>' }), agent({ state: 'not_detected', found: false, install: '<script>alert(2)</script>' })],
      others: [{ name: 'antigravity', label: '<i>Antigravity</i>', state: 'not_supported', reason: '<a href="http://example.com">x</a>' }],
      notes: ['<b>note</b>'],
    });
    await open();
    expect(text()).toContain('<img src=x onerror=alert(1)><b>bold</b>');
    expect(text()).toContain('<script>alert(2)</script>');
    expect(text()).toContain('<b>note</b>');
    expect(document.querySelector('.conn img, .conn b, .conn i, .conn a, .conn script')).toBeNull();
  });

  it('the notes are shown as the server sent them', async () => {
    await open();
    expect(q('.conn-notes').textContent).toContain('Signing in with a Gmail or Google account connects OpenRouter only.');
  });
});

describe('the broker', () => {
  it('the broker section shows setting names with set or not set and no values', async () => {
    await open();
    const zerodha = q('.bg-broker[data-broker="zerodha"]');
    const settings = [...zerodha.querySelectorAll('.bg-setting')].map((s) => s.textContent);
    expect(settings).toEqual(['KITE_API_KEYset', 'KITE_ACCESS_TOKENnot set']);
    expect(document.body.innerHTML).not.toContain('PLANTED');
    expect(text()).toContain('Paper trading');
    expect(text()).toContain('this page never asks for them');
    expect(document.querySelector('.conn-broker input')).toBeNull(); // the page asks for no broker setting
  });

  it('Refresh in the broker section reads the guide again', async () => {
    await open();
    const before = gets('/api/brokers/guide');
    q<HTMLButtonElement>('.conn-broker .bg-refresh').click();
    await settle();
    expect(gets('/api/brokers/guide')).toBe(before + 1);
  });

  it('a guide that cannot be read says so and the rest of the view still shows', async () => {
    brokers = { brokers: 'x' };
    await open();
    expect(q('.conn-broker').textContent).toContain('cannot read');
    expect(q('.conn-providers')).not.toBeNull();
  });
});

describe('loading', () => {
  it('a connections answer the page cannot read says so', async () => {
    conn = { providers: [{ name: 'openrouter', state: 'half' }], agents: [] };
    await open();
    expect(q('.conn-problem').textContent).toContain('cannot read');
  });

  it('the server’s settings problem is shown', async () => {
    conn = connections({ settings_problem: 'a key or settings file cannot be read, so no provider is shown as connected' });
    await open();
    expect(text()).toContain('a key or settings file cannot be read');
  });

  it('a section asked for before the data is drawn is shown when it is', async () => {
    const scrolled: Element[] = [];
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this);
    };
    view = new ConnectionsView();
    document.body.append(view.element);
    view.showSection('broker'); // asked at once, as the chat column does on the open-connections event
    expect(scrolled).toEqual([]);
    await settle();
    expect(scrolled).toHaveLength(1);
    expect(scrolled[0]!.classList.contains('conn-broker')).toBe(true);
    view.showSection('nonsense<script>');
    await settle();
    expect(scrolled).toHaveLength(1);
    delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
  });

  it('every successful read is passed to the owner of the view', async () => {
    const seen: unknown[] = [];
    view = new ConnectionsView({ onData: (d) => seen.push(d) });
    document.body.append(view.element);
    await settle();
    expect(seen).toHaveLength(1);
    await view.refresh();
    expect(seen).toHaveLength(2);
  });
});

const R_SCHEME = 'A base URL starts with https://, or http://127.0.0.1 or http://localhost for a program on this computer.';
const R_CRED = 'A base URL cannot hold a user name, password, ?query or #fragment. Put the key in the key field.';
const R_PRIVATE = 'This address is on a private network. Use this computer (127.0.0.1 or localhost) or a public https address.';
const R_V6 = 'An IPv6 address cannot be used yet; use a host name.';
const R_LONG = 'A base URL is at most 200 ASCII characters with no spaces.';
const R_LABEL = 'A label is 1 to 40 characters with no control characters.';
const R_MODEL = 'A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit.';
const R_COUNT = 'A connection lists 1 to 8 model ids.';
const R_ID = 'A name is 1 to 24 lowercase letters, digits and -, starting with a letter.';
const R_CLASH = 'That name belongs to a built-in provider or coding agent.';
const R_FOUR = 'At most 4 other APIs can be added.';

const fill = (sel: string, value: string): void => {
  q<HTMLInputElement>(sel).value = value;
};
const fillForm = (over: Record<string, string> = {}): void => {
  const v = { id: 'ollama', label: 'Ollama on this PC', url: 'http://127.0.0.1:11434/v1', models: 'llama3.1:8b, qwen2.5:14b', key: '', ...over };
  fill('.conn-custom-id', v.id);
  fill('.conn-custom-label', v.label);
  fill('.conn-custom-url', v.url);
  fill('.conn-custom-models', v.models);
  fill('.conn-custom-key', v.key);
};
const customCalls = () => calls.filter((c) => c.url.startsWith('/api/models/custom/'));

describe('other APIs (OpenAI-compatible)', () => {
  it('custom API form PUTs and clears the key field', async () => {
    await open();
    fillForm({ key: 'sk-typed-123' });
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    expect(customCalls()).toEqual([
      { method: 'PUT', url: '/api/models/custom/ollama', body: { label: 'Ollama on this PC', base_url: 'http://127.0.0.1:11434/v1', models: ['llama3.1:8b', 'qwen2.5:14b'] } },
      { method: 'PUT', url: '/api/models/custom/ollama/key', body: { value: 'sk-typed-123' } },
    ]);
    expect(q<HTMLInputElement>('.conn-custom-key').value).toBe('');
    expect(q<HTMLInputElement>('.conn-custom-key').type).toBe('password');
    expect(document.body.innerHTML).not.toContain('sk-typed-123');
  });

  it('a refused save sends no key, clears the field and shows the server text', async () => {
    customAnswer = { status: 400, body: { error: 'That name belongs to a built-in provider or coding agent.' } };
    await open();
    fillForm({ key: 'sk-typed-456' });
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    expect(customCalls().map((c) => `${c.method} ${c.url}`)).toEqual(['PUT /api/models/custom/ollama']);
    expect(q<HTMLInputElement>('.conn-custom-key').value).toBe('');
    expect(q('.conn-custom-problem').textContent).toBe('That name belongs to a built-in provider or coding agent.');
    expect(document.body.innerHTML).not.toContain('sk-typed-456');
  });

  it('a saved key goes to its own route from the row and is cleared', async () => {
    picker = pickerView({ routes: [customRoute()] });
    await open();
    const input = q<HTMLInputElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-key-input');
    input.value = 'sk-row-789';
    q<HTMLButtonElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-key-set').click();
    await settle();
    expect(customCalls()).toEqual([{ method: 'PUT', url: '/api/models/custom/ollama/key', body: { value: 'sk-row-789' } }]);
    expect(q<HTMLInputElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-key-input').value).toBe('');
    expect(q('.conn-custom-row[data-custom="ollama"] .conn-custom-key-delete')).toBeNull(); // no key to delete yet
    picker = pickerView({ routes: [customRoute({ key: 'set' })] });
    await view!.refresh();
    q<HTMLButtonElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-key-delete').click();
    await settle();
    expect(customCalls().at(-1)).toEqual({ method: 'DELETE', url: '/api/models/custom/ollama/key', body: null });
  });

  it('key never filled from server data', async () => {
    picker = pickerView({ routes: [customRoute({ key: 'sk-PLANTED', token: 'sk-PLANTED', value: 'sk-PLANTED', api_key: 'sk-PLANTED' }), customRoute({ route: 'custom:other', label: 'Other', key: 'set' })] });
    await open();
    const rows = [...document.querySelectorAll('.conn-custom-row')];
    expect(rows).toHaveLength(2);
    expect(rows[0]!.textContent).toContain('key not set'); // anything but exactly "set" reads as not set
    expect(rows[1]!.textContent).toContain('key set');
    const inputs = [...document.querySelectorAll<HTMLInputElement>('.conn-custom-key, .conn-custom-key-input')];
    expect(inputs.length).toBe(3);
    for (const input of inputs) {
      expect(input.type).toBe('password');
      expect(input.value).toBe('');
      expect(input.getAttribute('value')).toBeNull();
    }
    expect(document.body.innerHTML).not.toContain('PLANTED');
    expect(readCustomConns(picker)[0]).toEqual({ id: 'ollama', label: 'Ollama on this PC', baseUrl: 'http://127.0.0.1:11434/v1', models: ['llama3.1:8b', 'qwen2.5:14b'], key: 'not set' });
  });

  it('readCustomConns takes only well-formed custom rows', () => {
    expect(readCustomConns(null)).toEqual([]);
    expect(readCustomConns({ routes: 'x' })).toEqual([]);
    const view = { routes: [{ route: 'openrouter', kind: 'api', models: [] }, { route: 'custom:', kind: 'custom' }, { route: 'custom:ok', kind: 'custom', label: 'Ok', base_url: 'https://api.example.com/v1', key: 'set', models: [{ model: 'm1' }, { model: 5 }, 'x'] }, { route: 'custom:nourl', kind: 'custom', label: 'No URL' }] };
    expect(readCustomConns(view)).toEqual([{ id: 'ok', label: 'Ok', baseUrl: 'https://api.example.com/v1', models: ['m1'], key: 'set' }]);
  });

  it('other coding tools row shows reason, no input for a program', async () => {
    await open();
    const box = q('.conn-tools');
    expect(box.textContent).toContain('Other coding tools (opencode, any command-line tool)');
    expect(box.textContent).toContain(NOTE);
    expect(box.textContent).toContain('docs/agents.md');
    expect(box.querySelector('input, textarea, select, button, a')).toBeNull(); // nothing to type a program, path or flag into
  });

  it('the coding tools row explains the rule even when the server sent no note, and draws a note as text', async () => {
    picker = { routes: [] };
    await open();
    expect(q('.conn-tools').textContent).toContain('Not supported');
    expect(q('.conn-tools').textContent).toContain('docs/agents.md');
    view?.dispose();
    document.body.replaceChildren();
    picker = pickerView({ custom_tools_note: '<b>x</b><img src=x onerror=alert(1)>' });
    await open();
    expect(q('.conn-tools').textContent).toContain('<b>x</b><img src=x onerror=alert(1)>');
    expect(document.querySelector('.conn-tools b, .conn-tools img')).toBeNull();
  });

  it('delete asks the server and repaints', async () => {
    picker = pickerView({ routes: [customRoute()] });
    await open();
    expect(q('.conn-custom-row[data-custom="ollama"]').textContent).toContain('http://127.0.0.1:11434/v1');
    expect(q('.conn-custom-row[data-custom="ollama"]').textContent).toContain('llama3.1:8b, qwen2.5:14b');
    const before = gets('/api/models/picker');
    picker = pickerView({ routes: [] }); // the server no longer lists it
    q<HTMLButtonElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-delete').click();
    await settle();
    expect(customCalls()).toEqual([{ method: 'DELETE', url: '/api/models/custom/ollama', body: null }]);
    expect(gets('/api/models/picker')).toBeGreaterThan(before);
    expect(q('.conn-custom-row')).toBeNull();
  });

  it('a refused delete shows the server text and keeps the row', async () => {
    picker = pickerView({ routes: [customRoute()] });
    customAnswer = { status: 500, body: { error: 'the settings file could not be written' } };
    await open();
    q<HTMLButtonElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-delete').click();
    await settle();
    expect(q('.conn-custom-problem').textContent).toBe('the settings file could not be written');
    expect(q('.conn-custom-row[data-custom="ollama"]')).not.toBeNull();
  });

  it('Edit puts a saved connection in the form without a key and keeps its name fixed', async () => {
    picker = pickerView({ routes: [customRoute({ key: 'set' })] });
    await open();
    q<HTMLButtonElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-edit').click();
    expect(q<HTMLInputElement>('.conn-custom-id').value).toBe('ollama');
    expect(q<HTMLInputElement>('.conn-custom-id').disabled).toBe(true);
    expect(q<HTMLInputElement>('.conn-custom-url').value).toBe('http://127.0.0.1:11434/v1');
    expect(q<HTMLInputElement>('.conn-custom-models').value).toBe('llama3.1:8b, qwen2.5:14b');
    expect(q<HTMLInputElement>('.conn-custom-key').value).toBe('');
  });

  it('a form the page can refuse sends nothing', async () => {
    await open();
    fillForm({ url: 'http://example.com/v1', key: 'sk-never-sent' });
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    expect(customCalls()).toEqual([]);
    expect(q('.conn-custom-problem').textContent).toBe(R_SCHEME);
    expect(q<HTMLInputElement>('.conn-custom-key').value).toBe('');
    fillForm({ id: 'openai' });
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    expect(q('.conn-custom-problem').textContent).toBe(R_CLASH);
    expect(customCalls()).toEqual([]);
  });

  it('a fifth connection is refused locally', async () => {
    picker = pickerView({ routes: ['a', 'b', 'c', 'd'].map((id) => customRoute({ route: `custom:${id}`, label: id })) });
    await open();
    fillForm({ id: 'fifth' });
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    expect(q('.conn-custom-problem').textContent).toBe(R_FOUR);
    expect(customCalls()).toEqual([]);
  });

  it('local refusal for http non-local url matches section 6 text', () => {
    const body = (url: string, label = 'L', models = 'm1') => customBody(label, url, models);
    const refused: [string, string][] = [
      ['http://example.com/v1', R_SCHEME],
      ['ftp://example.com', R_SCHEME],
      ['example.com/v1', R_SCHEME],
      ['http://127.0.0.2/v1', R_PRIVATE],
      ['https://u:p@example.com/v1', R_CRED],
      ['https://example.com/v1?x=1', R_CRED],
      ['https://example.com/v1#frag', R_CRED],
      ['http://[::1]:11434/v1', R_V6],
      ['https://[2001:db8::1]/v1', R_V6],
      ['https://10.0.0.1/v1', R_PRIVATE],
      ['https://192.168.1.1/v1', R_PRIVATE],
      ['https://172.16.0.1/v1', R_PRIVATE],
      ['https://169.254.169.254/v1', R_PRIVATE],
      ['https://0.0.0.0/v1', R_PRIVATE],
      ['http://10.0.0.1/v1', R_PRIVATE],
      ['https://printer.local/v1', R_PRIVATE],
      ['https://a.internal/v1', R_PRIVATE],
      ['https://a.lan/v1', R_PRIVATE],
      ['https://x.home.arpa/v1', R_PRIVATE],
      ['https://x.intranet/v1', R_PRIVATE],
      ['https://x.localhost/v1', R_PRIVATE],
      [`https://example.com/${'a'.repeat(200)}`, R_LONG],
      ['https://exa mple.com/v1', R_LONG],
      ['https://exämple.com/v1', R_LONG],
      ['', R_LONG],
    ];
    for (const [url, text] of refused) expect(body(url), url).toBe(text);
    // the text never repeats what was typed
    for (const [url, text] of refused) if (url.length > 8) expect(text, url).not.toContain(url);
    const ok = ['https://api.example.com/v1', 'http://127.0.0.1:11434/v1', 'http://localhost:1234/v1', 'https://api.example.com:8443/v1/'];
    for (const url of ok) expect(body(url), url).toEqual({ label: 'L', base_url: url, models: ['m1'] });
    expect(customBody('  Padded  ', ' https://api.example.com/v1 ', ' a , b ,, c ')).toEqual({ label: 'Padded', base_url: 'https://api.example.com/v1', models: ['a', 'b', 'c'] });
  });

  it('label and model id refusals use the section 6 text', () => {
    const u = 'https://api.example.com/v1';
    expect(customBody('', u, 'm')).toBe(R_LABEL);
    expect(customBody('x'.repeat(41), u, 'm')).toBe(R_LABEL);
    expect(customBody('bad\u0007label', u, 'm')).toBe(R_LABEL);
    expect(customBody('x'.repeat(40), u, 'm')).not.toBe(R_LABEL);
    expect(customBody('L', u, '')).toBe(R_COUNT);
    expect(customBody('L', u, ' , ')).toBe(R_COUNT);
    expect(customBody('L', u, 'a,b,c,d,e,f,g,h,i')).toBe(R_COUNT);
    expect(customBody('L', u, 'a,b,c,d,e,f,g,h')).not.toBe(R_COUNT);
    expect(customBody('L', u, 'a b')).toBe(R_MODEL);
    expect(customBody('L', u, '-bad')).toBe(R_MODEL);
    expect(customBody('L', u, 'x'.repeat(101))).toBe(R_MODEL);
    expect(customBody('L', u, 'x'.repeat(100))).toEqual({ label: 'L', base_url: u, models: ['x'.repeat(100)] });
    expect(customBody('L', u, 'llama3.1:8b, org/model[v2]')).toEqual({ label: 'L', base_url: u, models: ['llama3.1:8b', 'org/model[v2]'] });
    expect([R_ID].length).toBe(1); // the name text is shown by the form (see the form tests)
  });

  it('a bad name is refused with the section 6 text', async () => {
    await open();
    for (const id of ['A', 'a_b', '-a', 'a'.repeat(25), '']) {
      fillForm({ id });
      q<HTMLButtonElement>('.conn-custom-save').click();
      await settle();
      expect(q('.conn-custom-problem').textContent, id).toBe(R_ID);
    }
    expect(customCalls()).toEqual([]);
  });
});

describe('the model lists are asked for again when a connection changes', () => {
  const refreshes = () => calls.filter((c) => c.method === 'POST' && c.url === '/api/models/refresh').map((c) => c.body!.routes);
  const listed = (name: string, stale: boolean) => ({ route: name, label: name, kind: 'api', usable: true, state: 'connected', reason: '', models: [], list: { source: 'built-in', at: null, stale, error: null, shown: 0, total: 0 } });

  it('once on open for stale lists', async () => {
    picker = pickerView({ routes: [listed('openai', true), listed('nvidia', false)], judge_other_family: true });
    await open();
    await view!.refresh();
    expect(refreshes()).toEqual([['openai']]);
  });

  it('after a key is saved or deleted', async () => {
    conn = connections({ providers: [prov({ name: 'nvidia', connect: ['key'], state: 'connected' })] });
    await open();
    q<HTMLInputElement>('.conn-provider[data-provider="nvidia"] .conn-key-input').value = 'nv-1';
    q<HTMLButtonElement>('.conn-provider[data-provider="nvidia"] .conn-key-save').click();
    await settle();
    q<HTMLButtonElement>('.conn-provider[data-provider="nvidia"] .conn-key-delete').click();
    await settle();
    expect(refreshes()).toEqual([['nvidia'], ['nvidia']]);
  });

  it('after OpenRouter is connected', async () => {
    await open();
    q<HTMLButtonElement>('.conn-provider[data-provider="openrouter"] .conn-connect').click();
    await settle();
    expect(refreshes()).toEqual([]);
    conn = connections({ providers: [prov({ state: 'off' })] });
    await settle(POLL_MS);
    expect(refreshes()).toEqual([['openrouter']]);
  });

  it('after another API is saved, and not when the save is refused', async () => {
    await open();
    fillForm();
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    expect(refreshes()).toEqual([['custom:ollama']]);
    customAnswer = { status: 400, body: { error: 'no' } };
    fillForm({ id: 'other' });
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    expect(refreshes()).toHaveLength(1);
  });

  it('after Codex passes its check, and not after a probe', async () => {
    const codexRow = agent({ name: 'codex', label: 'Codex', state: 'ready', contained: true, acknowledged: true, ack_text: 'w', ack_version: 'codex-2026-12-24' });
    conn = connections({ agents: [codexRow] });
    await open();
    checkAnswer = { state: 'running', agent: 'codex', result: null };
    q<HTMLButtonElement>('.conn-agent[data-agent="codex"] .conn-agent-check').click();
    await settle();
    checkAnswer = { state: 'done', agent: 'codex', result: { ok: true, data: { version: '1', reason: 'passed' } } };
    await settle(POLL_MS);
    expect(refreshes()).toEqual([['codex']]);
    checkAnswer = { state: 'running', agent: 'codex', result: null };
    q<HTMLButtonElement>('.conn-agent[data-agent="codex"] .conn-agent-probe').click();
    await settle();
    checkAnswer = { state: 'done', agent: 'codex', result: { ok: true, data: {} } };
    await settle(POLL_MS);
    expect(refreshes()).toHaveLength(1);
  });

  it('a connection whose server lists its models does not put them in the form as if they had been typed', async () => {
    const found = ['a', 'b', 'c'].map((id) => ({ model: id, label: id, cost: 'local', family: 'unknown', family_name: 'Unknown', line: 'Unknown', source: 'detected', group: 'chat' }));
    picker = pickerView({ routes: [customRoute({ models: found })] });
    await open();
    expect(q('.conn-custom-row[data-custom="ollama"] .conn-custom-models-text').textContent).toBe('3 models listed by the server');
    q<HTMLButtonElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-edit').click();
    expect(q<HTMLInputElement>('.conn-custom-models').value).toBe('');
    expect(q('.conn-custom-retype').textContent).toContain('type the model ids again');
  });

  const detected = ['a', 'b', 'c'].map((id) => ({ model: id, label: id, cost: 'local', family: 'unknown', family_name: 'Unknown', line: 'Unknown', source: 'detected', group: 'chat' }));
  const editModels = (): HTMLInputElement => {
    q<HTMLButtonElement>('.conn-custom-row[data-custom="ollama"] .conn-custom-edit').click();
    return q<HTMLInputElement>('.conn-custom-models');
  };

  it.each([
    ['on the route', { typed_ids: ['llama3.1:8b', 'qwen2.5:14b'] }],
    ['in its custom block', { custom: { typed_ids: ['llama3.1:8b', 'qwen2.5:14b'] } }],
  ])('Edit is prefilled from the typed ids the server sent %s', async (_where, extra) => {
    picker = pickerView({ routes: [customRoute({ models: detected, ...extra })] });
    await open();
    expect(q('.conn-custom-row[data-custom="ollama"] .conn-custom-models-text').textContent).toBe('3 models listed by the server');
    expect(editModels().value).toBe('llama3.1:8b, qwen2.5:14b');
    expect(q('.conn-custom-retype')).toBeNull();
  });

  it('with no typed ids Edit asks for them again', async () => {
    picker = pickerView({ routes: [customRoute({ models: detected, typed_ids: [] })] });
    await open();
    expect(editModels().value).toBe('');
    expect(q('.conn-custom-retype').textContent).toContain('type the model ids again');
  });

  it.each([
    ['a string', { typed_ids: 'llama3.1:8b' }],
    ['a list with a number', { typed_ids: ['a', 5] }],
    ['null', { typed_ids: null }],
    ['a wrong one in the custom block', { custom: { typed_ids: {} } }],
  ])('typed ids of another type (%s) are a view this page cannot read', async (_what, extra) => {
    picker = pickerView({ routes: [customRoute(extra)] });
    await open();
    expect(q('.conn-custom-problem').textContent).toBe('the server sent a model picker this page cannot read');
    expect(q('.conn-custom-row')).toBeNull();
  });
});

describe('a list asked for while a refresh is running', () => {
  const posted = () => calls.filter((c) => c.method === 'POST' && c.url === '/api/models/refresh').map((c) => c.body!.routes);
  const nvidia = () => connections({ providers: [prov({ name: 'nvidia', connect: ['key'], state: 'connected' })] });
  const saveKey = async (): Promise<void> => {
    q<HTMLInputElement>('.conn-provider[data-provider="nvidia"] .conn-key-input').value = 'nv-1';
    q<HTMLButtonElement>('.conn-provider[data-provider="nvidia"] .conn-key-save').click();
    await settle();
  };

  it('is asked for again when the running job has ended, so a corrected key is read', async () => {
    conn = nvidia();
    refreshPosts = [409];
    refreshState = 'running';
    await open();
    await saveKey();
    expect(posted()).toEqual([['nvidia']]);
    await settle(POLL_MS * 3);
    expect(posted()).toHaveLength(1); // still running: only the state is asked
    refreshState = 'done';
    await settle(POLL_MS);
    expect(posted()).toEqual([['nvidia'], ['nvidia']]);
    const polls = gets('/api/models/refresh');
    await settle(POLL_MS * 4);
    expect(posted()).toHaveLength(2);
    expect(gets('/api/models/refresh')).toBe(polls); // nothing is left waiting
  });

  it('two such requests are sent once, together, and a second 409 waits again', async () => {
    conn = nvidia();
    refreshPosts = [409, 409, 409];
    refreshState = 'running';
    await open();
    await saveKey();
    fillForm();
    q<HTMLButtonElement>('.conn-custom-save').click();
    await settle();
    refreshState = 'done';
    await settle(POLL_MS);
    expect(posted().slice(2)).toEqual([['nvidia', 'custom:ollama']]);
    await settle(POLL_MS);
    expect(posted().slice(3)).toEqual([['nvidia', 'custom:ollama']]); // that one was accepted
    await settle(POLL_MS * 4);
    expect(posted()).toHaveLength(4);
  });

  it('gives up when the state cannot be read, and stops when the view is closed', async () => {
    conn = nvidia();
    refreshPosts = [409];
    refreshState = 'unreadable';
    await open();
    await saveKey();
    await settle(POLL_MS * 20);
    expect(gets('/api/models/refresh')).toBe(5);
    expect(posted()).toHaveLength(1);
    refreshPosts = [409];
    refreshState = 'running';
    await saveKey();
    view!.dispose();
    const polls = gets('/api/models/refresh');
    await settle(POLL_MS * 4);
    expect(gets('/api/models/refresh')).toBe(polls);
  });
});
