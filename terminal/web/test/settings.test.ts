// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { POLL_MS } from '../src/chat';
import { SettingsView } from '../src/panels/settingsview';
import { brokerDataRecipients, BROKER_TOOLS_NOTICE, canEnableAgent, CHECK_NOTICE, FREE_MODELS_NOTICE, NO_PRIVATE_ROUTE, readCheck, readStatus, SUBSCRIPTION_WARNING, settingsBody } from '../src/settings';

const respond = (status: number, body: unknown): Response => new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const agent = (over: Record<string, unknown> = {}) => ({ name: 'claude-code', found: true, supported: true, reason: '', enabled: false, chosen: false, check: 'not checked', ...over });
const status = (over: Record<string, unknown> = {}) => ({
  providers: [{ name: 'openrouter', key: 'set', enabled: true }, { name: 'nvidia', key: 'not set', enabled: true }, { name: 'openai', key: 'not set', enabled: false }],
  order: ['openrouter', 'nvidia', 'openai'],
  agents: [agent(), agent({ name: 'codex', supported: false, reason: 'codex cannot be locked down' }), agent({ name: 'gemini-cli', found: false })],
  warning: SUBSCRIPTION_WARNING,
  judge_other_family: false,
  judge_note: null,
  last_answer: null,
  settings_problem: null,
  ...over,
});

let model: Record<string, unknown>;
let chat: { broker_tools: boolean; allow_free_private: boolean };
let checkAnswer: Record<string, unknown>;
let calls: { method: string; url: string; body: Record<string, unknown> | null }[];

beforeEach(() => {
  vi.useFakeTimers();
  model = status();
  chat = { broker_tools: false, allow_free_private: false };
  checkAnswer = { state: 'idle', agent: null, result: null };
  calls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ method, url, body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null });
      if (url === '/api/models/status') return respond(200, model);
      if (url === '/api/chat/settings') return respond(200, method === 'PUT' ? chat : chat);
      if (url === '/api/models/check') return respond(method === 'POST' ? 202 : 200, checkAnswer);
      if (url.startsWith('/api/models/keys/')) return method === 'PUT' ? respond(204, null) : respond(200, model);
      if (url === '/api/models/settings') return respond(200, {});
      return respond(404, {});
    }),
  );
});

let view: SettingsView | null = null;
afterEach(() => {
  view?.dispose();
  view = null;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

const settle = async (ms = 0): Promise<void> => {
  await vi.advanceTimersByTimeAsync(ms);
};
const open = async (): Promise<SettingsView> => {
  view = new SettingsView();
  document.body.append(view.element);
  await settle();
  return view;
};
const q = <T extends HTMLElement>(sel: string): T => document.querySelector(sel) as T;
const text = (): string => document.body.textContent ?? '';
const saves = () => calls.filter((c) => c.url === '/api/models/settings');

describe('the settings data', () => {
  it('readStatus reads models_status and refuses another shape', () => {
    const s = readStatus(status())!;
    expect(s.providers.map((p) => [p.name, p.key, p.enabled])).toEqual([['openrouter', 'set', true], ['nvidia', 'not set', true], ['openai', 'not set', false]]);
    expect(s.agents).toHaveLength(3);
    expect(readStatus({ providers: [{ name: 'x', key: 'sk-secret' }], agents: [], order: [] })).toBeNull(); // a key is only ever "set" or "not set"
    expect(readStatus(null)).toBeNull();
  });

  it('canEnableAgent says why not', () => {
    expect(canEnableAgent(readStatus(status())!.agents[0]!).ok).toBe(true);
    expect(canEnableAgent(readStatus(status())!.agents[1]!)).toEqual({ ok: false, why: 'codex cannot be locked down' });
    expect(canEnableAgent(readStatus(status())!.agents[2]!).ok).toBe(false);
  });

  it('settingsBody holds acknowledged only when an agent is switched on', () => {
    const names = ['claude-code', 'codex'];
    const form = { enabled: { openrouter: true, 'claude-code': false }, order: ['openrouter'], agent: null, judgeOtherFamily: false, acknowledged: true };
    expect('acknowledged' in settingsBody(form, names)).toBe(false); // ticked, but nothing to acknowledge
    const on = settingsBody({ ...form, enabled: { ...form.enabled, 'claude-code': true }, agent: 'claude-code' }, names);
    expect(on).toEqual({ enabled: { openrouter: true, 'claude-code': true }, order: ['openrouter'], agent: 'claude-code', judge_other_family: false, acknowledged: true });
    expect('acknowledged' in settingsBody({ ...form, enabled: { 'claude-code': true }, acknowledged: false }, names)).toBe(false);
  });

  it('readCheck reads a passed and a failed check', () => {
    expect(readCheck({ state: 'done', agent: 'claude-code', result: { ok: true, data: { agent: 'claude-code', version: '2.1', reason: 'passed' } } })).toMatchObject({ passed: true, line: 'passed (2.1): passed' });
    expect(readCheck({ state: 'failed', agent: 'codex', result: { ok: false, error: 'took too long' } })?.line).toBe('failed: took too long');
    expect(readCheck({ state: 'sleeping' })).toBeNull();
  });

  it('broker data recipients are the keyed providers that are on and the chosen agent', () => {
    const s = readStatus(status({ agents: [agent({ enabled: true, chosen: true })] }))!;
    expect(brokerDataRecipients(s, true)).toEqual(['openrouter', 'claude-code']);
    expect(brokerDataRecipients(s)).toEqual(['claude-code']); // OpenRouter's free models and NVIDIA's catalogue are left out unless free models are allowed
    const keyed = readStatus(status({ providers: [{ name: 'nvidia', key: 'set', enabled: true }, { name: 'openai', key: 'set', enabled: true }] }))!;
    expect(brokerDataRecipients(keyed)).toEqual(['openai']);
    expect(brokerDataRecipients(keyed, true)).toEqual(['nvidia', 'openai']);
    expect(brokerDataRecipients(readStatus(status())!)).toEqual([]);
  });

  it('the notice names funds, holdings and orders', () => {
    for (const word of ['funds', 'holdings', 'orders']) expect(BROKER_TOOLS_NOTICE).toContain(word);
  });
});

describe('the settings area', () => {
  it('names the providers that would receive broker data, free ones only when allowed', async () => {
    model = status({ providers: [{ name: 'openrouter', key: 'set', enabled: true }, { name: 'openai', key: 'set', enabled: true }] });
    await open();
    expect(q('.set-recipients').textContent).toBe('With broker tools on, this would go to: openai.');
    chat.allow_free_private = true;
    await view!.refresh();
    await settle();
    expect(q('.set-recipients').textContent).toBe('With broker tools on, this would go to: openrouter, openai.');
  });

  it('a check of an agent that is already switched on needs no tick', async () => {
    model = status({ agents: [agent({ enabled: true, chosen: true })] });
    await open();
    expect(q<HTMLButtonElement>('.set-agent[data-agent="claude-code"] .set-agent-check').disabled).toBe(false);
  });

  it('a key field is empty after save and never shows a value', async () => {
    model = status({ providers: [{ name: 'openrouter', key: 'set', enabled: true }, { name: 'nvidia', key: 'not set', enabled: true }] });
    await open();
    const field = q<HTMLInputElement>('.set-key[data-provider="nvidia"] input');
    expect(field.type).toBe('password');
    expect(q('.set-key[data-provider="openrouter"] input').getAttribute('value')).toBeNull();
    expect((q<HTMLInputElement>('.set-key[data-provider="openrouter"] input')).value).toBe(''); // a key that is set is not sent back
    field.value = 'nv-abc123';
    q<HTMLButtonElement>('.set-key[data-provider="nvidia"] .set-key-save').click();
    await settle();
    expect(calls.find((c) => c.method === 'PUT' && c.url === '/api/models/keys/nvidia')?.body).toEqual({ value: 'nv-abc123' });
    expect(q<HTMLInputElement>('.set-key[data-provider="nvidia"] input').value).toBe('');
    expect(text()).not.toContain('nv-abc123');
    expect(text()).toContain('set');
  });

  it('Delete calls the delete route', async () => {
    await open();
    q<HTMLButtonElement>('.set-key[data-provider="openrouter"] .set-key-delete').click();
    await settle();
    expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/models/keys/openrouter')).toBe(true);
  });

  it('an agent cannot be switched on until the warning is ticked', async () => {
    await open();
    expect(text()).toContain(SUBSCRIPTION_WARNING);
    const sw = (): HTMLInputElement => q<HTMLInputElement>('.set-agent[data-agent="claude-code"] .set-agent-on input');
    expect(sw().disabled).toBe(true);
    q<HTMLInputElement>('.set-ack input').click();
    expect(sw().disabled).toBe(false);
    sw().click();
    await settle();
    expect(saves()).toHaveLength(1);
    expect(saves()[0]!.body).toMatchObject({ agent: 'claude-code', acknowledged: true });
    expect((saves()[0]!.body!.enabled as Record<string, boolean>)['claude-code']).toBe(true);
  });

  it('an unsupported agent shows its reason and no switch', async () => {
    await open();
    const codex = q('.set-agent[data-agent="codex"]');
    expect(codex.textContent).toContain('codex cannot be locked down');
    expect(codex.querySelector('input')).toBeNull();
    expect(codex.querySelector('.set-agent-check')).toBeNull();
    const gemini = q('.set-agent[data-agent="gemini-cli"]');
    expect(gemini.textContent).toContain('not found');
    expect(gemini.querySelector('input')).toBeNull();
  });

  it('check shows that it sends one prompt and then the result', async () => {
    await open();
    expect(text()).toContain(CHECK_NOTICE);
    expect(CHECK_NOTICE).toContain('one prompt');
    const check = (): HTMLButtonElement => q<HTMLButtonElement>('.set-agent[data-agent="claude-code"] .set-agent-check');
    expect(check().disabled).toBe(true); // a check uses the subscription: the warning is accepted first
    q<HTMLInputElement>('.set-ack input').click();
    expect(check().disabled).toBe(false);
    expect(CHECK_NOTICE).toContain('subscription');
    checkAnswer = { state: 'running', agent: 'claude-code', result: null, seconds: 3 };
    check().click();
    await settle();
    expect(calls.find((c) => c.method === 'POST' && c.url === '/api/models/check')?.body).toEqual({ agent: 'claude-code', acknowledged: true });
    expect(text()).toContain('checking');
    checkAnswer = { state: 'done', agent: 'claude-code', result: { ok: true, data: { agent: 'claude-code', version: '2.1', reason: 'passed' } } };
    await settle(POLL_MS);
    expect(text()).toContain('passed (2.1)');
    const polls = calls.filter((c) => c.method === 'GET' && c.url === '/api/models/check').length;
    await settle(POLL_MS * 4);
    expect(calls.filter((c) => c.method === 'GET' && c.url === '/api/models/check').length).toBe(polls); // polls only while it runs
  });

  it('the broker tools switch shows the notice before it is on', async () => {
    model = status();
    await open();
    expect(q<HTMLInputElement>('.set-broker-on input').checked).toBe(false);
    expect(text()).toContain(BROKER_TOOLS_NOTICE);
    expect(text()).toContain(NO_PRIVATE_ROUTE); // only OpenRouter has a key, and its models for the chat are free ones: no private route remains
    expect(FREE_MODELS_NOTICE).toContain('OpenRouter');
    expect(FREE_MODELS_NOTICE).toContain('NVIDIA');
    expect(text()).toContain(FREE_MODELS_NOTICE);
    q<HTMLInputElement>('.set-broker-on input').click();
    await settle();
    expect(calls.find((c) => c.method === 'PUT' && c.url === '/api/chat/settings')?.body).toEqual({ broker_tools: true, allow_free_private: false });
  });

  it('the order buttons move a provider and save the new order', async () => {
    await open();
    q<HTMLButtonElement>('.set-provider[data-provider="nvidia"] .set-up').click();
    await settle();
    expect(saves()[0]!.body!.order).toEqual(['nvidia', 'openrouter', 'openai']);
  });

  it('saving without touching the order saves no order while none is saved', async () => {
    model = status({ order: ['openrouter', 'nvidia', 'openai'], order_saved: false });
    await open();
    expect(readStatus(model)!.orderSaved).toBe(false);
    q<HTMLInputElement>('.set-judge-on input').click();
    await settle();
    expect(saves()[0]!.body!.order).toEqual([]); // the router's built-in order stays the one in force
  });

  it('saving without touching a saved order keeps it, and a status without the flag counts as none saved', async () => {
    model = status({ order: ['openai', 'openrouter', 'nvidia'], order_saved: true });
    await open();
    q<HTMLInputElement>('.set-judge-on input').click();
    await settle();
    expect(saves()[0]!.body!.order).toEqual(['openai', 'openrouter', 'nvidia']);
    const bare = status();
    delete (bare as Record<string, unknown>).order_saved;
    expect(readStatus(bare)!.orderSaved).toBe(false);
  });

  it('the judge box and its note, and server text is drawn as text', async () => {
    model = status({ judge_other_family: true, judge_note: '<b>no judge</b> of another family' });
    await open();
    expect(q('.set-judge-note').textContent).toBe('<b>no judge</b> of another family');
    expect(document.querySelector('.set-judge-note b')).toBeNull();
    q<HTMLInputElement>('.set-judge-on input').click();
    await settle();
    expect(saves()[0]!.body!.judge_other_family).toBe(false);
  });
});
