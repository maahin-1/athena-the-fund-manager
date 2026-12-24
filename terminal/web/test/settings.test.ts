// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readPicker } from '../src/modelpicker';
import { SettingsView } from '../src/panels/settingsview';
import { brokerDataRecipients, BROKER_TOOLS_NOTICE, canEnableAgent, formOf, FREE_MODELS_NOTICE, NO_PRIVATE_ROUTE, readCheck,readStatus, SUBSCRIPTION_WARNING, settingsBody } from '../src/settings';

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
let chat: { broker_tools: boolean; allow_free_private: boolean; always_use_model?: boolean };
let calls: { method: string; url: string; body: Record<string, unknown> | null }[];

beforeEach(() => {
  vi.useFakeTimers();
  model = status();
  chat = { broker_tools: false, allow_free_private: false };
  calls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ method, url, body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null });
      if (url === '/api/models/status') return respond(200, model);
      if (url === '/api/chat/settings') return respond(200, method === 'PUT' ? chat : chat);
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

  it('a form holds no contained switch until one is changed, and never a contained agent as the chosen one', () => {
    const s = readStatus(status({ agents: [agent({ enabled: true }), agent({ name: 'codex', enabled: true, chosen: true }), agent({ name: 'gemini-cli', enabled: true })] }))!;
    const form = formOf(s, false);
    expect(form.enabled).toEqual({ openrouter: true, nvidia: true, openai: false, 'claude-code': true }); // the server reads `enable=codex` as a new switch-on
    expect(form.agent).toBeNull();
    expect(formOf(readStatus(status({ agents: [agent({ enabled: true, chosen: true })] }))!, false).agent).toBe('claude-code');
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

  it('never lists a contained coding agent among the recipients, even one a hand edit switched on and chose', () => {
    const s = readStatus(status({ providers: [{ name: 'openai', key: 'set', enabled: true }], agents: [agent({ name: 'codex', enabled: true, chosen: true }), agent({ name: 'gemini-cli', enabled: true, chosen: true })] }))!;
    expect(brokerDataRecipients(s, true)).toEqual(['openai']);
  });

  describe('custom routes among the broker data recipients (spec 3.6)', () => {
    const custom = (name: string, label: string, privateOk: boolean) => ({
      route: `custom:${name}`, label, kind: 'custom', usable: true, state: 'connected', reason: '', base_url: 'http://127.0.0.1:11434/v1', key: 'not set', private_ok: privateOk,
      models: [{ model: 'llama3.1:8b', label: 'llama3.1:8b', cost: 'local', family: 'meta', family_name: 'Meta', line: 'Llama' }],
    });
    const view = (chat: { route: string; model: string; fallback: boolean } | null, over: Record<string, unknown> = {}) =>
      readPicker({
        roles: ['specialist', 'judge', 'chat'],
        routes: [custom('ollama', 'Ollama on this PC', true), custom('vendor', 'Vendor API', false)],
        picks: { specialist: null, judge: null, chat: chat && { ...chat, badge: {}, cost: 'local', issue: null } },
        judge_other_family: false, analyst_family: '', conflict: null, custom_tools_note: '', problem: null,
        ...over,
      })!;
    const keyed = (): ReturnType<typeof readStatus> => readStatus(status({ providers: [{ name: 'openai', key: 'set', enabled: true }] }));

    it('no custom pick: the recipients are as before', () => {
      expect(brokerDataRecipients(keyed()!, false, view(null))).toEqual(['openai']);
      expect(brokerDataRecipients(keyed()!, false, null)).toEqual(['openai']);
    });

    it('a local custom chat pick is named by its label', () => {
      const v = view({ route: 'custom:ollama', model: 'llama3.1:8b', fallback: true });
      expect(brokerDataRecipients(keyed()!, false, v)).toEqual(['openai', 'Ollama on this PC']);
      expect(brokerDataRecipients(readStatus(status())!, false, v)).toEqual(['Ollama on this PC']); // it is a route of its own, with no key set or free tier to allow
    });

    it('a remote custom chat pick is not named: the server leaves it out of broker data chat', () => {
      const v = view({ route: 'custom:vendor', model: 'llama3.1:8b', fallback: true });
      expect(brokerDataRecipients(keyed()!, false, v)).toEqual(['openai']);
      expect(brokerDataRecipients(readStatus(status())!, false, v)).toEqual([]);
    });

    it('a local custom pick for another role, or a pick of a connection that is gone, is not named', () => {
      const other = view(null, { picks: { specialist: { route: 'custom:ollama', model: 'llama3.1:8b', fallback: true, badge: {}, cost: 'local', issue: null }, judge: null, chat: null } });
      expect(brokerDataRecipients(keyed()!, false, other)).toEqual(['openai']);
      expect(brokerDataRecipients(keyed()!, false, view({ route: 'custom:gone', model: 'x', fallback: true }))).toEqual(['openai']);
    });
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

  it('the recipients note names a local custom chat pick by its label, and not a remote one', async () => {
    const route = (name: string, label: string, privateOk: boolean) => ({ route: `custom:${name}`, label, kind: 'custom', usable: true, state: 'connected', reason: '', private_ok: privateOk, models: [{ model: 'm1', label: 'm1', cost: 'local', family: 'meta', family_name: 'Meta', line: 'Llama' }] });
    let chatPick = 'ollama';
    const base = fetch as unknown as (url: string, init?: RequestInit) => Promise<Response>;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url !== '/api/models/picker') return base(url, init);
      return respond(200, {
        roles: ['specialist', 'judge', 'chat'], routes: [route('ollama', 'Ollama on this PC', true), route('vendor', 'Vendor API', false)],
        picks: { specialist: null, judge: null, chat: { route: `custom:${chatPick}`, model: 'm1', fallback: true, badge: {}, cost: 'local', issue: null } },
        judge_other_family: false, analyst_family: '', conflict: null, custom_tools_note: '', problem: null,
      });
    }));
    model = status({ providers: [{ name: 'openai', key: 'set', enabled: true }] });
    await open();
    await settle();
    expect(q('.set-recipients').textContent).toBe('With broker tools on, this would go to: openai, Ollama on this PC.');
    chatPick = 'vendor';
    q<HTMLInputElement>('.set-judge-on input').click(); // a settings save re-reads the picker too
    await settle();
    expect(q('.set-recipients').textContent).toBe('With broker tools on, this would go to: openai.'); // a remote one is not sent broker data
  });

  it('settings has no key fields and no agent rows', async () => {
    await open();
    expect(document.querySelector('input[type="password"], .set-key, .set-key-input, .set-agent, .set-ack')).toBeNull();
    expect(text()).toContain('Connections tab'); // it says where they went
    expect(text()).toContain(SUBSCRIPTION_WARNING); // the vendor warning stays where the providers are ordered
    expect(calls.some((c) => c.url.startsWith('/api/models/keys/') || c.url === '/api/models/check')).toBe(false);
    expect(document.querySelectorAll('.set-provider')).toHaveLength(3); // the order is still here
  });

  it('the simple-answers box saves always_use_model inverted', async () => {
    chat = { broker_tools: false, allow_free_private: true }; // an answer with no always_use_model: the default, simple answers on
    await open();
    const box = (): HTMLInputElement => q<HTMLInputElement>('.set-simple-on input');
    expect(box().checked).toBe(true);
    expect(q('.set-simple-on').textContent).toBe('Answer simple questions without a model');
    box().click(); // off: always use the model
    await settle();
    const puts = (): { body: Record<string, unknown> | null }[] => calls.filter((c) => c.method === 'PUT' && c.url === '/api/chat/settings');
    expect(puts()[0]!.body).toEqual({ broker_tools: false, allow_free_private: true, always_use_model: true });
    chat = { broker_tools: false, allow_free_private: true, always_use_model: true };
    await view!.refresh();
    await settle();
    expect(box().checked).toBe(false);
    box().click(); // on again
    await settle();
    expect(puts()[1]!.body).toEqual({ broker_tools: false, allow_free_private: true, always_use_model: false });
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
    expect(calls.find((c) => c.method === 'PUT' && c.url === '/api/chat/settings')?.body).toEqual({ broker_tools: true, allow_free_private: false, always_use_model: false });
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

  it('an unrelated save resends no contained switch, so it is not refused after a lost or outdated acknowledgement', async () => {
    model = status({ agents: [agent(), agent({ name: 'codex', enabled: true, chosen: true }), agent({ name: 'gemini-cli', enabled: true })] });
    await open();
    q<HTMLInputElement>('.set-judge-on input').click();
    await settle();
    const body = saves()[0]!.body!;
    expect(Object.keys(body.enabled as object).sort()).toEqual(['claude-code', 'nvidia', 'openai', 'openrouter']);
    expect(body.agent).toBeNull();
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
