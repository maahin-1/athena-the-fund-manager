// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { POLL_MS } from '../src/chat';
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

let conn: Record<string, unknown>;
let models: Record<string, unknown>;
let brokers: Record<string, unknown>;
let oauth: { status: number; body: unknown };
let login: { status: number; body: unknown };
let checkAnswer: Record<string, unknown>;
let calls: { method: string; url: string; body: Record<string, unknown> | null }[];
let opened: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.useFakeTimers();
  conn = connections();
  models = modelsStatus();
  brokers = guide();
  oauth = { status: 200, body: { url: AUTH } };
  login = { status: 200, body: { agent: 'claude-code', started: true, next: 'Finish signing in in the window that opened, then press Check.' } };
  checkAnswer = { state: 'idle', agent: null, result: null };
  calls = [];
  opened = vi.spyOn(window, 'open').mockImplementation(() => null);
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
      if (url === '/api/models/check') return respond(method === 'POST' ? 202 : 200, checkAnswer);
      if (url.startsWith('/api/models/keys/')) return method === 'PUT' ? respond(204, null) : respond(200, {});
      if (url === '/api/models/settings') return respond(200, {});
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
      enabled: { openrouter: true, nvidia: true, openai: false, 'claude-code': false, codex: false, 'gemini-cli': false },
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
