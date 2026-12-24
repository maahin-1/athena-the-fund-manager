// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsView } from '../src/panels/settingsview';

const respond = (status: number, body: unknown): Response => new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const flush = async (): Promise<void> => {
  for (let i = 0; i < 6; i++) await new Promise<void>((done) => setTimeout(done, 0)); // a Response body is read across macrotasks
};

const REFUSAL = 'While "Judge from another family" is on, the judge must come from another family than the analysts: both are Anthropic. Pick a judge of another family, or switch that setting off.';

// the server's state: what is saved; a PUT changes it only when it is accepted
let judgeOn: boolean;
let settingsPut: { status: number; body: unknown };
let calls: { method: string; url: string }[];

const statusBody = (): Record<string, unknown> => ({
  providers: [{ name: 'openai', key: 'set', enabled: true }],
  order: ['openai'],
  order_saved: true,
  agents: [],
  judge_other_family: judgeOn,
});
const pickerBody = {
  roles: ['specialist', 'judge', 'chat'],
  routes: [{ route: 'openai', label: 'OpenAI key', kind: 'api', usable: true, state: 'connected', reason: '', models: [{ model: 'gpt-5.4', label: 'gpt-5.4', cost: 'paid', family: 'openai', family_name: 'OpenAI', line: 'GPT' }] }],
  picks: { specialist: null, judge: null, chat: null },
  judge_other_family: true,
  analyst_family: 'openai',
  conflict: null,
  custom_tools_note: '',
  problem: null,
};

beforeEach(() => {
  judgeOn = false;
  settingsPut = { status: 200, body: {} };
  calls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ method, url });
      if (url === '/api/models/status') return respond(200, statusBody());
      if (url === '/api/models/picker') return respond(200, pickerBody);
      if (url === '/api/chat/settings') return respond(200, { broker_tools: false, allow_free_private: false, always_use_model: false });
      if (url === '/api/models/settings' && method === 'PUT') {
        if (settingsPut.status === 200) judgeOn = (JSON.parse(String(init?.body)) as { judge_other_family: boolean }).judge_other_family;
        return respond(settingsPut.status, settingsPut.body);
      }
      return respond(404, { error: 'nothing here' });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const make = async (): Promise<SettingsView> => {
  const v = new SettingsView();
  await flush();
  return v;
};
const problem = (v: SettingsView): HTMLElement => v.element.querySelector<HTMLElement>('.set-problem')!;
const judgeBox = (v: SettingsView): HTMLInputElement => v.element.querySelector<HTMLInputElement>('.set-judge-on input')!;
const tick = async (box: HTMLInputElement, on: boolean): Promise<void> => {
  box.checked = on;
  box.dispatchEvent(new Event('change'));
  await flush();
};

describe('SettingsView save problems', () => {
  it('keeps the server text when turning the judge rule on is refused, and shows the real saved state', async () => {
    settingsPut = { status: 400, body: { error: REFUSAL } };
    const v = await make();
    expect(judgeBox(v).checked).toBe(false);
    await tick(judgeBox(v), true);
    expect(problem(v).textContent).toBe(REFUSAL);
    expect(problem(v).hidden).toBe(false);
    expect(judgeBox(v).checked).toBe(false); // the rule is still off on the server, and the box says so
    expect(calls.filter((c) => c.url === '/api/models/status').length).toBe(2); // the state was read again
  });

  it('keeps the server text when a provider save is refused', async () => {
    settingsPut = { status: 400, body: { error: 'That is not a provider order this program accepts.' } };
    const v = await make();
    const on = v.element.querySelector<HTMLInputElement>('.set-provider-on input')!;
    await tick(on, false);
    expect(problem(v).textContent).toBe('That is not a provider order this program accepts.');
    expect(v.element.querySelector<HTMLInputElement>('.set-provider-on input')!.checked).toBe(true); // the saved state, not the refused one
  });

  it('a successful save clears an older problem text', async () => {
    settingsPut = { status: 400, body: { error: REFUSAL } };
    const v = await make();
    await tick(judgeBox(v), true);
    expect(problem(v).textContent).toBe(REFUSAL);
    settingsPut = { status: 200, body: {} };
    await tick(judgeBox(v), true);
    expect(problem(v).textContent).toBe('');
    expect(problem(v).hidden).toBe(true);
    expect(judgeBox(v).checked).toBe(true);
  });

  it('keeps the server text when a chat setting is refused', async () => {
    const v = await make();
    vi.mocked(fetch).mockImplementationOnce(async () => respond(400, { error: 'That chat setting is not accepted.' }));
    const broker = v.element.querySelector<HTMLInputElement>('.set-broker-on input')!;
    await tick(broker, true);
    expect(problem(v).textContent).toBe('That chat setting is not accepted.');
  });
});
