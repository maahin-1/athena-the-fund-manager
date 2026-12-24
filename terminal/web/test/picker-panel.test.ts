// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { POLL_MS } from '../src/chat';
import { PickerPanel } from '../src/panels/pickerview';

const respond = (status: number, body: unknown): Response => new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const flush = async (): Promise<void> => {
  for (let i = 0; i < 5; i++) await new Promise<void>((done) => setTimeout(done, 0)); // a Response body is read across macrotasks
};

const m = (model: string, family: string, familyName: string, line: string, cost = 'paid') => ({ model, label: model, cost, family, family_name: familyName, line });
const route = (name: string, label: string, models: unknown[], over: Record<string, unknown> = {}) => ({ route: name, label, kind: 'api', usable: true, state: 'connected', reason: '', models, ...over });

const view = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  roles: ['specialist', 'judge', 'chat'],
  routes: [
    route('claude-code', 'Claude Code', [m('opus', 'anthropic', 'Anthropic', 'Claude', 'subscription'), m('sonnet', 'anthropic', 'Anthropic', 'Claude', 'subscription')], { kind: 'agent' }),
    route('openai', 'OpenAI key', [m('gpt-5.4', 'openai', 'OpenAI', 'GPT')]),
    route('codex', 'Codex', [], { kind: 'agent', usable: false, state: 'not_supported', reason: 'its apply_patch tool cannot be switched off' }),
  ],
  picks: { specialist: null, judge: null, chat: null },
  judge_other_family: true,
  analyst_family: 'anthropic',
  conflict: null,
  custom_tools_note: 'Other coding tools are not supported.',
  problem: null,
  ...over,
});
const sonnetPick = { route: 'claude-code', model: 'sonnet', fallback: true, badge: { family_name: 'Anthropic', line: 'Claude', route: 'agent' }, cost: 'subscription', issue: null };

let current: Record<string, unknown>;
let calls: { method: string; url: string; body: unknown }[];
let putStatus: number;
let putBody: unknown;
let refreshPost: { status: number; body: unknown }[]; // one answer per POST; the last one repeats
let job: Record<string, unknown>;

beforeEach(() => {
  current = view();
  calls = [];
  putStatus = 200;
  putBody = { picks: {} };
  refreshPost = [{ status: 202, body: { state: 'running', routes: 'all', result: null } }];
  job = { state: 'running', routes: 'all', result: null };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (url === '/api/models/picker') return respond(200, current);
      if (url === '/api/models/refresh' && method === 'POST') {
        const answer = refreshPost.length > 1 ? refreshPost.shift()! : refreshPost[0]!;
        return respond(answer.status, answer.body);
      }
      if (url === '/api/models/refresh') return respond(200, job);
      if (url === '/api/models/picks' && method === 'PUT') {
        if (putStatus === 200) current = { ...current, picks: { ...(current.picks as object), ...(putBody as { picks: object }).picks } };
        return respond(putStatus, putBody);
      }
      return respond(404, { error: 'nothing here' });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const make = async (opts?: ConstructorParameters<typeof PickerPanel>[0]): Promise<PickerPanel> => {
  const p = new PickerPanel(opts);
  await flush();
  return p;
};
const select = (p: PickerPanel, role: string): HTMLSelectElement => p.element.querySelector<HTMLSelectElement>(`select.picker-select[data-role="${role}"]`)!;
const save = (p: PickerPanel): HTMLButtonElement => p.element.querySelector<HTMLButtonElement>('.picker-save')!;
const choose = (sel: HTMLSelectElement, value: string): void => {
  sel.value = value;
  sel.dispatchEvent(new Event('change'));
};

describe('PickerPanel', () => {
  it('disabled state when nothing connected shows Open Connections', async () => {
    current = view({ routes: [route('openai', 'OpenAI key', [], { usable: false, state: 'needs_key', reason: 'no key' }), route('claude-code', 'Claude Code', [], { kind: 'agent', usable: false, state: 'needs_check' })] });
    const open = vi.fn();
    const p = await make({ openConnections: open });
    expect(p.element.textContent).toContain('Connect a provider or coding agent first');
    const button = p.element.querySelector<HTMLButtonElement>('.picker-open')!;
    expect(button.textContent).toBe('Open Connections');
    button.click();
    expect(open).toHaveBeenCalledTimes(1);
    for (const role of ['specialist', 'judge', 'chat']) expect(select(p, role).disabled).toBe(true);
    expect(save(p).disabled).toBe(true);
    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual(['GET /api/models/picker']); // nothing else is fetched
  });

  it('badge row shows family, line, route and cost', async () => {
    current = view({ picks: { specialist: sonnetPick, judge: null, chat: null } });
    const p = await make();
    const row = p.element.querySelector('.picker-badge[data-role="specialist"]')!;
    expect(row.textContent).toContain('Claude · Anthropic · agent');
    expect(row.textContent).toContain('claude-code:sonnet');
    expect(row.textContent).toContain('subscription');
    expect(select(p, 'specialist').value).toBe('claude-code sonnet');
    expect(select(p, 'judge').value).toBe(''); // Automatic
  });

  it('issue text drawn with textContent', async () => {
    const evil = '<img src=x onerror=alert(1)> OpenRouter refused it';
    current = view({ picks: { specialist: { ...sonnetPick, issue: evil }, judge: null, chat: null }, problem: '<b>bad</b>' });
    const p = await make();
    const issue = p.element.querySelector('.picker-issue[data-role="specialist"]')!;
    expect(issue.textContent).toBe(evil);
    expect(p.element.querySelector('img')).toBeNull();
    expect(p.element.querySelector('b')).toBeNull();
    expect(p.element.textContent).toContain('<b>bad</b>');
  });

  it('a server string with markup in a label stays text', async () => {
    current = view({ routes: [route('openai', 'OpenAI <img src=x>', [m('gpt-5.4', 'openai', 'OpenAI', 'GPT')])] });
    const p = await make();
    expect(p.element.querySelector('img')).toBeNull();
    expect(p.element.querySelector('optgroup')!.getAttribute('label')).toBe('OpenAI · via OpenAI <img src=x>');
  });

  it('save PUTs /api/models/picks and repaints', async () => {
    const p = await make();
    expect(save(p).disabled).toBe(true); // nothing changed
    putBody = { picks: { judge: { route: 'openai', model: 'gpt-5.4', fallback: true, badge: { family_name: 'OpenAI', line: 'GPT', route: 'api' }, cost: 'paid', issue: null } } };
    choose(select(p, 'judge'), 'openai gpt-5.4');
    expect(save(p).disabled).toBe(false);
    save(p).click();
    await flush();
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.url).toBe('/api/models/picks');
    expect(put.body).toEqual({ specialist: null, judge: { route: 'openai', model: 'gpt-5.4', fallback: true }, chat: null });
    expect(calls.filter((c) => c.url === '/api/models/picker').length).toBe(2); // the view is read again after the save
    expect(select(p, 'judge').value).toBe('openai gpt-5.4');
    expect(save(p).disabled).toBe(true);
  });

  it('a refusal from the server is shown as text and the picks stay editable', async () => {
    putStatus = 400;
    putBody = { error: 'That route is not one this program knows.' };
    const p = await make();
    choose(select(p, 'chat'), 'openai gpt-5.4');
    save(p).click();
    await flush();
    expect(p.element.querySelector('.picker-problem')!.textContent).toBe('That route is not one this program knows.');
    expect(select(p, 'chat').value).toBe('openai gpt-5.4');
  });

  it('conflict text blocks save and the judge options are disabled', async () => {
    current = view({ picks: { specialist: sonnetPick, judge: null, chat: null } });
    const p = await make();
    const sameFamily = [...select(p, 'judge').options].find((o) => o.value === 'claude-code opus')!;
    expect(sameFamily.disabled).toBe(true);
    expect(sameFamily.textContent).toContain('(same family as the analysts)');
    expect([...select(p, 'judge').options].find((o) => o.value === 'openai gpt-5.4')!.disabled).toBe(false);
    // the analysts move to OpenAI: now an Anthropic judge is fine and an OpenAI judge conflicts
    choose(select(p, 'specialist'), 'openai gpt-5.4');
    expect([...select(p, 'judge').options].find((o) => o.value === 'claude-code opus')!.disabled).toBe(false);
    expect([...select(p, 'judge').options].find((o) => o.value === 'openai gpt-5.4')!.disabled).toBe(true);
  });

  it('shows the conflict when the saved picks conflict and the rule is on', async () => {
    const text = 'While "Judge from another family" is on, the judge must come from another family than the analysts: both are Anthropic. Pick a judge of another family, or switch that setting off.';
    current = view({ picks: { specialist: sonnetPick, judge: { ...sonnetPick, model: 'opus' }, chat: null }, conflict: text });
    const p = await make();
    expect(p.element.querySelector('.picker-conflict')!.textContent).toBe(text);
    choose(select(p, 'chat'), 'openai gpt-5.4');
    expect(save(p).disabled).toBe(true); // changed, but the conflict stands
  });

  it('other model id is checked by the same pattern and sent when valid', async () => {
    const p = await make();
    choose(select(p, 'chat'), '__other__');
    const id = p.element.querySelector<HTMLInputElement>('.picker-other-id[data-role="chat"]')!;
    const where = p.element.querySelector<HTMLSelectElement>('.picker-other-route[data-role="chat"]')!;
    expect([...where.options].map((o) => o.value)).toEqual(['claude-code', 'openai']); // usable routes only
    expect(save(p).disabled).toBe(true); // empty id
    id.value = 'bad id!';
    id.dispatchEvent(new Event('input'));
    expect(save(p).disabled).toBe(true);
    expect(p.element.querySelector('.picker-id-note[data-role="chat"]')!.textContent).toContain('A model id is 1 to 100 letters');
    id.value = 'gpt-5.5';
    where.value = 'openai';
    where.dispatchEvent(new Event('change'));
    id.dispatchEvent(new Event('input'));
    expect(save(p).disabled).toBe(false);
    save(p).click();
    await flush();
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ specialist: null, judge: null, chat: { route: 'openai', model: 'gpt-5.5', fallback: true } });
  });

  describe('a typed id and the judge rule', () => {
    const typed = (p: PickerPanel, role: string, routeName: string, id: string): void => {
      choose(select(p, role), '__other__');
      const where = p.element.querySelector<HTMLSelectElement>(`.picker-other-route[data-role="${role}"]`)!;
      where.value = routeName;
      where.dispatchEvent(new Event('change'));
      const field = p.element.querySelector<HTMLInputElement>(`.picker-other-id[data-role="${role}"]`)!;
      field.value = id;
      field.dispatchEvent(new Event('input'));
    };
    const hint = (p: PickerPanel, role: string): HTMLElement => p.element.querySelector<HTMLElement>(`.picker-family-hint[data-role="${role}"]`)!;

    it('a typed judge of the analysts family is refused before Save', async () => {
      current = view({ picks: { specialist: sonnetPick, judge: null, chat: null } });
      const p = await make();
      typed(p, 'judge', 'openai', 'claude-9'); // Python's rules: a claude-* id is Anthropic whatever route serves it
      expect(p.element.querySelector('.picker-conflict')!.textContent).toContain('both are Anthropic');
      expect(save(p).disabled).toBe(true);
      expect(hint(p, 'judge').hidden).toBe(true);
      typed(p, 'judge', 'openai', 'gpt-9');
      expect(save(p).disabled).toBe(false);
    });

    it('a typed id whose family is not known says so while the rule is on', async () => {
      current = view({ picks: { specialist: sonnetPick, judge: null, chat: null } });
      const p = await make();
      expect(hint(p, 'judge').hidden).toBe(true); // nothing typed yet
      typed(p, 'judge', 'openai', 'some-free-text-id');
      expect(hint(p, 'judge').hidden).toBe(false);
      expect(hint(p, 'judge').textContent).toContain('Family not known');
      expect(hint(p, 'specialist').hidden).toBe(true);
      expect(save(p).disabled).toBe(false); // an unknown family never blocks
      typed(p, 'judge', 'openai', 'gpt-9');
      expect(hint(p, 'judge').hidden).toBe(true);
    });

    it('no hint when the rule is off, for the chat, or for a listed model', async () => {
      current = view({ judge_other_family: false });
      const p = await make();
      typed(p, 'judge', 'openai', 'some-free-text-id');
      expect(hint(p, 'judge').hidden).toBe(true);
      expect(p.element.querySelector('.picker-family-hint[data-role="chat"]')).toBeNull();
    });
  });

  describe('the same-family note while the judge rule is off (spec 3.2)', () => {
    const opusPick = { ...sonnetPick, model: 'opus' };
    const note = (p: PickerPanel): HTMLElement | null => p.element.querySelector<HTMLElement>('.picker-same-family[data-role="judge"]');

    it('names the family when judge and analysts share one and the rule is off', async () => {
      current = view({ judge_other_family: false, picks: { specialist: sonnetPick, judge: opusPick, chat: null } });
      const p = await make();
      expect(note(p)!.textContent).toBe('judge and analysts are both Anthropic');
      expect(note(p)!.hidden).toBe(false);
      expect(p.element.querySelector('.picker-conflict')!.textContent).toBe(''); // not a conflict: it is allowed
    });

    it('also when the analysts are Automatic and their family is the server\'s', async () => {
      current = view({ judge_other_family: false, analyst_family: 'anthropic', picks: { specialist: null, judge: opusPick, chat: null } });
      const p = await make();
      expect(note(p)!.textContent).toBe('judge and analysts are both Anthropic');
    });

    it('follows the page\'s own unsaved choice', async () => {
      current = view({ judge_other_family: false, picks: { specialist: sonnetPick, judge: opusPick, chat: null } });
      const p = await make();
      choose(select(p, 'judge'), 'openai gpt-5.4');
      expect(note(p)!.hidden).toBe(true); // different families now
      choose(select(p, 'judge'), 'claude-code opus');
      expect(note(p)!.hidden).toBe(false);
    });

    it('is not shown while the rule is on (the conflict text is)', async () => {
      current = view({ judge_other_family: true, picks: { specialist: sonnetPick, judge: opusPick, chat: null } });
      const p = await make();
      expect(note(p)!.hidden).toBe(true);
      expect(note(p)!.textContent).toBe('');
    });

    it('is not shown for families that differ, or when the judge is Automatic', async () => {
      current = view({ judge_other_family: false, picks: { specialist: sonnetPick, judge: null, chat: null } });
      const p = await make();
      expect(note(p)!.hidden).toBe(true);
      choose(select(p, 'judge'), 'openai gpt-5.4');
      expect(note(p)!.hidden).toBe(true);
    });

    it('shows nothing when the family is not known', async () => {
      current = view({ judge_other_family: false, analyst_family: 'unknown', picks: { specialist: null, judge: null, chat: null } });
      const p = await make();
      const typedId = (role: string, id: string): void => {
        choose(select(p, role), '__other__');
        const where = p.element.querySelector<HTMLSelectElement>(`.picker-other-route[data-role="${role}"]`)!;
        where.value = 'openai';
        where.dispatchEvent(new Event('change'));
        const field = p.element.querySelector<HTMLInputElement>(`.picker-other-id[data-role="${role}"]`)!;
        field.value = id;
        field.dispatchEvent(new Event('input'));
      };
      typedId('judge', 'some-free-text-id');
      expect(note(p)!.hidden).toBe(true); // the analysts' family is not known either
      typedId('specialist', 'some-free-text-id'); // both typed, both of no known family: still nothing
      expect(note(p)!.hidden).toBe(true);
    });
  });

  it('the fallback box is sent', async () => {
    current = view({ picks: { specialist: sonnetPick, judge: null, chat: null } });
    const p = await make();
    const box = p.element.querySelector<HTMLInputElement>('.picker-fallback[data-role="specialist"] input')!;
    expect(box.checked).toBe(true);
    box.checked = false;
    box.dispatchEvent(new Event('change'));
    expect(save(p).disabled).toBe(false);
    save(p).click();
    await flush();
    expect((calls.find((c) => c.method === 'PUT')!.body as { specialist: { fallback: boolean } }).specialist.fallback).toBe(false);
  });

  it('lists the routes that are not available, with their reason', async () => {
    const p = await make();
    expect(p.element.querySelector('.picker-unsupported')!.textContent).toBe('Not available here: Codex (its apply_patch tool cannot be switched off)');
    expect(p.element.querySelector('.picker-tools-note')!.textContent).toBe('Other coding tools are not supported.');
  });

  it('contained route note in models line', async () => {
    current = view({ routes: [route('openai', 'OpenAI key', [m('gpt-5.4', 'openai', 'OpenAI', 'GPT')]), route('codex', 'Codex', [m('default', 'openai', 'OpenAI', 'GPT', 'subscription')], { kind: 'agent' }), route('gemini-cli', 'Gemini CLI', [], { kind: 'agent', usable: false, state: 'needs_ack', reason: 'its warning has not been accepted' })] });
    const p = await make();
    const line = p.element.querySelector('.picker-list[data-route="codex"]')!;
    expect(line.textContent).toContain('Codex');
    expect(line.querySelector('.picker-contained')!.textContent).toBe('its own tools cannot be switched off: an answer in which it used one is refused, and broker data is never sent to it');
    expect(p.element.querySelectorAll('.picker-contained')).toHaveLength(1); // not for another route, and not for one that offers nothing
  });

  describe('a long selected text', () => {
    it('is in the select\'s title (tooltip), for the saved pick and after a change', async () => {
      current = view({ picks: { specialist: sonnetPick, judge: null, chat: null } });
      const p = await make();
      expect(select(p, 'specialist').title).toBe('sonnet · subscription');
      expect(select(p, 'judge').title).toBe('Automatic');
      choose(select(p, 'judge'), 'openai gpt-5.4');
      expect(select(p, 'judge').title).toBe('gpt-5.4 · paid');
      choose(select(p, 'judge'), '__other__');
      expect(select(p, 'judge').title).toBe('Other model id…');
    });

    it('is also in the title for a typed pick the list does not offer', async () => {
      current = view({ picks: { specialist: { ...sonnetPick, model: 'my-typed-model-9' }, judge: null, chat: null } });
      const p = await make();
      expect(select(p, 'specialist').title).toBe('my-typed-model-9 · via Claude Code');
    });
  });

  describe('routes that are not connected', () => {
    const off = (p: PickerPanel): HTMLElement[] => [...p.element.querySelectorAll<HTMLElement>('.picker-route-off')];

    it('says why each one offers nothing, with the reason the view carries', async () => {
      current = view({
        routes: [
          route('claude-code', 'Claude Code', [m('opus', 'anthropic', 'Anthropic', 'Claude', 'subscription')], { kind: 'agent' }),
          route('openrouter', 'OpenRouter', [], { usable: false, state: 'needs_key', reason: 'no key is set' }),
          route('nvidia', 'NVIDIA', [], { usable: false, state: 'needs_key', reason: 'no key is set' }),
          route('gemini-cli', 'Gemini CLI', [], { kind: 'agent', usable: false, state: 'not_supported', reason: 'not checked' }),
        ],
      });
      const p = await make();
      expect(off(p).map((n) => n.dataset.route)).toEqual(['openrouter', 'nvidia']); // not Claude Code (usable) and not Gemini CLI (it is under "Not available here")
      expect(off(p)[0]!.textContent).toBe('OpenRouter is not connected: no key is set. Connect it in the Connections tab.');
      expect(p.element.querySelector('.picker-unsupported')!.textContent).toContain('Gemini CLI');
    });

    it('uses a fixed text when the view gives no reason, and is drawn as text', async () => {
      current = view({
        routes: [
          route('claude-code', 'Claude Code', [m('opus', 'anthropic', 'Anthropic', 'Claude', 'subscription')], { kind: 'agent' }),
          route('openai', 'OpenAI <img src=x>', [], { usable: false, state: 'needs_key', reason: '' }),
        ],
      });
      const p = await make();
      expect(off(p)[0]!.textContent).toBe('OpenAI <img src=x> is not connected. Connect it in the Connections tab.');
      expect(p.element.querySelector('img')).toBeNull();
    });

    it('is shown when nothing is connected, too, and not at all when every route is usable', async () => {
      current = view({ routes: [route('openai', 'OpenAI key', [], { usable: false, state: 'needs_key', reason: 'no key is set' })] });
      expect(off(await make()).length).toBe(1);
      current = view();
      expect(off(await make()).length).toBe(0);
    });
  });

  it('a view the page cannot read is reported and nothing is drawn from it', async () => {
    current = { routes: 'nope' };
    const p = await make();
    expect(p.element.querySelector('.picker-problem')!.textContent).toBe('the server sent a model picker this page cannot read');
    expect(p.element.querySelector('select')).toBeNull();
  });

  it('dispose stops later repaints', async () => {
    const p = await make();
    p.dispose();
    const before = p.element.textContent;
    await p.refresh();
    expect(p.element.textContent).toBe(before);
  });
});

describe('the detected model lists', () => {
  const HOUR = 3_600_000;
  const list = (over: Record<string, unknown> = {}) => ({ source: 'detected', at: new Date(Date.now() - 3 * HOUR - 60_000).toISOString(), stale: false, error: null, shown: 2, total: 2, ...over });
  const builtIn = (over: Record<string, unknown> = {}) => list({ source: 'built-in', at: null, ...over });
  const openai = (over: Record<string, unknown> = {}, models = [m('gpt-5.4', 'openai', 'OpenAI', 'GPT'), m('gpt-6', 'openai', 'OpenAI', 'GPT')]) => route('openai', 'OpenAI', models, { list: list(), ...over });
  const claude = () => route('claude-code', 'Claude Code', [m('opus', 'anthropic', 'Anthropic', 'Claude', 'subscription')], { kind: 'agent', list: builtIn({ shown: 1, total: 1 }) });
  let panel: PickerPanel | null = null;

  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    panel?.dispose();
    panel = null;
    vi.useRealTimers();
  });

  const settle = async (ms = 0): Promise<void> => {
    await vi.advanceTimersByTimeAsync(ms);
  };
  const open = async (): Promise<PickerPanel> => {
    panel = new PickerPanel();
    await settle();
    return panel;
  };
  const line = (p: PickerPanel, name: string): string | null => p.element.querySelector(`.picker-list[data-route="${name}"]`)?.textContent ?? null;
  const button = (p: PickerPanel): HTMLButtonElement => p.element.querySelector<HTMLButtonElement>('.picker-refresh')!;
  const posts = () => calls.filter((c) => c.method === 'POST' && c.url === '/api/models/refresh');
  const reads = (url: string) => calls.filter((c) => c.method === 'GET' && c.url === url).length;
  const options = (p: PickerPanel, role: string): string[] => [...select(p, role).options].map((o) => o.value);

  it('detected time and built-in label', async () => {
    current = view({ routes: [openai(), claude(), route('custom:ollama', 'ollama', [m('llama', 'meta', 'Meta', 'Llama', 'local')], { kind: 'custom', list: builtIn({ error: 'could not be reached' }) })] });
    const p = await open();
    expect(line(p, 'openai')).toBe('OpenAI · detected 3 h ago · showing 2');
    expect(line(p, 'claude-code')).toBe('Claude Code · built-in list (Claude Code cannot list its models)');
    expect(line(p, 'custom:ollama')).toBe('Other API "ollama" · could not be reached (built-in: the ids you typed)');
    expect(posts()).toHaveLength(0); // nothing is stale
  });

  it('a route and a list error with markup stay text', async () => {
    current = view({ routes: [openai({ label: 'OpenAI <img src=x>', list: list({ error: '<b>no</b>' }) })] });
    const p = await open();
    expect(line(p, 'openai')).toContain('<b>no</b>');
    expect(p.element.querySelector('img, b')).toBeNull();
  });

  it('refresh button posts and polls', async () => {
    current = view({ routes: [openai(), claude()] });
    const p = await open();
    expect(button(p).textContent).toBe('Refresh models');
    button(p).click();
    await settle();
    expect(posts().map((c) => c.body)).toEqual([{ routes: 'all' }]);
    expect(button(p).disabled).toBe(true);
    await settle(POLL_MS * 2);
    expect(reads('/api/models/refresh')).toBe(2);
    expect(reads('/api/models/picker')).toBe(1);
    current = view({ routes: [openai({ list: list({ at: new Date().toISOString(), shown: 3, total: 3 }) }), claude()] });
    job = { state: 'done', routes: 'all', result: { ok: true, data: { routes: [] } } };
    await settle(POLL_MS);
    expect(reads('/api/models/picker')).toBe(2);
    expect(line(p, 'openai')).toBe('OpenAI · detected just now · showing 3');
    expect(button(p).disabled).toBe(false);
    await settle(POLL_MS * 5);
    expect(reads('/api/models/refresh')).toBe(3); // polls only while it runs
  });

  it('a job that failed is reported and the picker is still read again', async () => {
    current = view({ routes: [openai()] });
    const p = await open();
    button(p).click();
    await settle();
    job = { state: 'failed', routes: 'all', result: { ok: false, error: 'the refresh took too long and was stopped' } };
    await settle(POLL_MS);
    expect(reads('/api/models/picker')).toBe(2);
    expect(p.element.querySelector('.picker-refresh-note')!.textContent).toBe('the lists could not be refreshed: the refresh took too long and was stopped');
    expect(button(p).disabled).toBe(false);
  });

  it('a press while another refresh runs waits for it and then asks once more', async () => {
    current = view({ routes: [openai()] });
    refreshPost = [{ status: 409, body: { error: 'a refresh is running', routes: ['nvidia'] } }, { status: 202, body: {} }];
    const p = await open();
    button(p).click();
    await settle();
    job = { state: 'done', routes: ['nvidia'], result: { ok: true, data: { routes: [] } } };
    await settle(POLL_MS);
    expect(posts().map((c) => c.body)).toEqual([{ routes: 'all' }, { routes: 'all' }]);
    await settle(POLL_MS);
    expect(button(p).disabled).toBe(false);
    await settle(POLL_MS * 5);
    expect(posts()).toHaveLength(2);
  });

  it('a refused refresh shows the server text and does not poll', async () => {
    current = view({ routes: [openai()] });
    refreshPost = [{ status: 403, body: { error: 'the launch token is missing' } }];
    const p = await open();
    button(p).click();
    await settle(POLL_MS * 3);
    expect(p.element.querySelector('.picker-refresh-note')!.textContent).toBe('the launch token is missing');
    expect(reads('/api/models/refresh')).toBe(0);
    expect(button(p).disabled).toBe(false);
  });

  it('a job that stops answering is given up after a few tries', async () => {
    current = view({ routes: [openai()] });
    const p = await open();
    button(p).click();
    await settle();
    job = { state: 'gone' };
    await settle(POLL_MS * 30);
    expect(reads('/api/models/refresh')).toBe(5);
    expect(button(p).disabled).toBe(false);
  });

  it('dispose stops the polling', async () => {
    current = view({ routes: [openai({ list: list({ stale: true }) })] });
    const p = await open();
    p.dispose();
    await settle(POLL_MS * 5);
    expect(reads('/api/models/refresh')).toBe(0);
  });

  it('stale list triggers one refresh on open', async () => {
    current = view({ routes: [openai({ list: list({ stale: true }) }), claude()] });
    job = { state: 'done', routes: ['openai'], result: { ok: true, data: { routes: [] } } };
    const p = await open();
    expect(options(p, 'chat')).toContain('openai gpt-5.4'); // the cached list is shown at once
    expect(posts().map((c) => c.body)).toEqual([{ routes: ['openai'] }]);
    await settle(POLL_MS * 3); // still stale in the answer: no second request
    await p.refresh();
    await settle(POLL_MS * 3);
    expect(posts()).toHaveLength(1);
  });

  it('other group folded', async () => {
    const many = Array.from({ length: 500 }, (_, i) => ({ ...m(`embed-${i}`, 'openai', 'OpenAI', 'GPT'), group: 'other' }));
    current = view({ routes: [openai({ list: list({ shown: 500, total: 812 }) }, [m('gpt-5.4', 'openai', 'OpenAI', 'GPT'), ...many])] });
    const p = await open();
    expect(options(p, 'specialist')).toEqual(['', 'openai gpt-5.4', '__other__']);
    const fold = (on: boolean): void => {
      const box = p.element.querySelector<HTMLInputElement>('.picker-other-models input')!; // drawn anew after every change
      box.checked = on;
      box.dispatchEvent(new Event('change'));
    };
    expect(p.element.querySelector('.picker-other-models')!.textContent).toBe('Show other models (embeddings, image, audio…): 500');
    fold(true);
    expect(options(p, 'specialist')).toHaveLength(503);
    const groups = [...select(p, 'specialist').querySelectorAll('optgroup')].map((g) => g.label);
    expect(groups).toEqual(['OpenAI · via OpenAI', 'Other (embeddings, image, audio…) · via OpenAI']);
    choose(select(p, 'specialist'), 'openai embed-7');
    fold(false); // folded again: the chosen one stays
    expect(select(p, 'specialist').value).toBe('openai embed-7');
    expect(options(p, 'specialist')).toEqual(['', 'openai gpt-5.4', 'openai embed-7', '__other__']);
    expect(options(p, 'chat')).toEqual(['', 'openai gpt-5.4', '__other__']);
  });

  it('missing pick flagged, not removed', async () => {
    const issue = 'OpenAI no longer lists gpt-old (checked 14:02). Pick another model, or keep it if you know it still works.';
    const gone = { route: 'openai', model: 'gpt-old', fallback: true, badge: { family_name: 'OpenAI', line: 'GPT', route: 'api' }, cost: 'paid', issue };
    current = view({ routes: [openai()], picks: { specialist: gone, judge: null, chat: null } });
    const p = await open();
    for (let pass = 0; pass < 2; pass++) {
      expect(select(p, 'specialist').value).toBe('openai gpt-old');
      expect(p.element.querySelector('.picker-issue[data-role="specialist"]')!.textContent).toBe(issue);
      expect(p.element.querySelector('.picker-badge[data-role="specialist"]')!.textContent).toContain('openai:gpt-old');
      expect(save(p).disabled).toBe(true); // nothing changed: the pick is kept as it is
      await p.refresh();
    }
  });
});
