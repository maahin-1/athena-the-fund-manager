// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Feed, type SocketLike } from '../src/feed';
import { CHAT_FOOTER, DEFAULT_WIDE_PX, FIRST_POLL_MS, FIRST_POLL_WINDOW_MS, POLL_MS, STRIP_PX } from '../src/chat';
import { VERDICT_NOTICE } from '../src/disclaimer';
import type { PanelState } from '../src/layout';
import { LinkBus } from '../src/links';
import type { AppContext } from '../src/panels/base';
import { ChatPanel } from '../src/panels/chat';

const respond = (status: number, body: unknown): Response => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const CARD_ID = '0123456789abcdef';
const idle = { id: 1, state: 'idle', seconds: 0, step: null, reply: null, card: null, disclaimer: false, steps: 0, error: null };
const NEMO = { source: 'openrouter:nvidia/nemotron-3-ultra-550b-a55b:free', provider: 'openrouter', model: 'nvidia/nemotron-3-ultra-550b-a55b:free', family: 'nvidia', family_name: 'NVIDIA', line: 'Nemotron', route: 'api' };
const CLAUDE = { source: 'claude-code:default', provider: 'claude-code', model: 'default', family: 'anthropic', family_name: 'Anthropic', line: 'Claude', route: 'agent' };
const connectionsBody = (chatModel: unknown) => ({ providers: [], agents: [], others: [], notes: [], warning: null, chat_model: chatModel, settings_problem: null });
const entry = (over: Record<string, unknown> = {}) => ({ at: '2026-12-21T10:00:00Z', role: 'assistant', text: 'hi', disclaimer: false, ...over });

class FakeSocket implements SocketLike {
  onopen: ((ev: unknown) => void) | null = null;
  onclose: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  send(): void {}
  close(): void {}
}

interface Rig {
  ctx: AppContext;
  states: Record<string, PanelState>;
  changed: ReturnType<typeof vi.fn>;
  sizeColumn: ReturnType<typeof vi.fn>;
  width: { px: number };
}

function rig(states: Record<string, PanelState> = { 'chat-1': { type: 'chat', group: 'none' } }): Rig {
  const feed = new Feed('ws://test', () => new FakeSocket(), () => 0);
  const changed = vi.fn();
  const sizeColumn = vi.fn();
  const width = { px: 340 };
  const ctx = { feed, bus: new LinkBus(), state: (id: string) => states[id]!, changed, retitle: () => {}, linkChanged: () => {}, sizeColumn, columnWidth: () => width.px } as unknown as AppContext;
  return { ctx, states, changed, sizeColumn, width };
}

/** A fake server: each call is answered from the current values of `server`. */
const server = {
  history: { entries: [] as unknown[], problem: '' },
  job: { ...idle } as Record<string, unknown>,
  post: { status: 202, body: { job: 2 } } as { status: number; body: unknown },
  connections: { status: 200, body: connectionsBody(null) as unknown } as { status: number; body: unknown },
  jobFails: 0, // the next this many job reads throw (a network failure) before the job is answered again
  jobGarbage: false, // the job read answers 200 with a body this page cannot read
  connectionsHang: false, // /api/connections never answers
};
let calls: { method: string; url: string; body: unknown }[] = [];

beforeEach(() => {
  vi.useFakeTimers();
  server.history = { entries: [], problem: '' };
  server.job = { ...idle };
  server.post = { status: 202, body: { job: 2 } };
  server.connections = { status: 200, body: connectionsBody(null) };
  server.jobFails = 0;
  server.jobGarbage = false;
  server.connectionsHang = false;
  calls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (url === '/api/chat/history') return respond(200, method === 'DELETE' ? { deleted: 1 } : server.history);
      if (url === '/api/chat/job') {
        if (server.jobFails > 0) {
          server.jobFails -= 1;
          throw new TypeError('network down');
        }
        return server.jobGarbage ? respond(200, { nonsense: true }) : respond(200, server.job);
      }
      if (url === '/api/chat' || url === '/api/chat/confirm') return respond(server.post.status, server.post.body);
      if (url === '/api/connections') {
        if (server.connectionsHang) return new Promise<Response>(() => {});
        return respond(server.connections.status, server.connections.body);
      }
      return respond(404, {});
    }),
  );
});

const opened: ChatPanel[] = [];
afterEach(() => {
  for (const p of opened.splice(0)) p.dispose();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

const settle = async (ms = 0): Promise<void> => {
  await vi.advanceTimersByTimeAsync(ms);
};
const open = async (r: Rig = rig()): Promise<ChatPanel> => {
  const p = new ChatPanel('chat-1', r.ctx);
  opened.push(p);
  document.body.append(p.element);
  await settle();
  return p;
};
const q = <T extends HTMLElement>(p: ChatPanel, sel: string): T => p.element.querySelector(sel) as T;
const text = (p: ChatPanel): string => p.element.textContent ?? '';
const type = (p: ChatPanel, value: string): HTMLTextAreaElement => {
  const box = q<HTMLTextAreaElement>(p, '.chat-input');
  box.value = value;
  return box;
};
const enter = (box: HTMLElement, shift = false): KeyboardEvent => {
  const e = new KeyboardEvent('keydown', { key: 'Enter', shiftKey: shift, bubbles: true, cancelable: true });
  box.dispatchEvent(e);
  return e;
};
const tab = (p: ChatPanel, view: string): HTMLButtonElement => q<HTMLButtonElement>(p, `.chat-tab[data-view="${view}"]`);
const badge = (p: ChatPanel): string => q(p, '.chat-badge-text').textContent ?? '';
const posts = () => calls.filter((c) => c.method === 'POST');

describe('the chat panel', () => {
  it('panel sends a message, shows working, then the reply', async () => {
    const p = await open();
    expect(text(p)).toContain('No messages yet today.');
    expect(text(p)).toContain(CHAT_FOOTER);
    const box = type(p, '  What is SBIN? ');
    server.job = { ...idle, id: 2, state: 'running', step: { n: 2, tool: 'research', say: 'reading' } };
    const e = enter(box);
    expect(e.defaultPrevented).toBe(true);
    await settle();
    expect(posts()).toEqual([{ method: 'POST', url: '/api/chat', body: { text: 'What is SBIN?' } }]);
    expect(text(p)).toContain('working: step 2 of 8, research');
    expect(text(p)).toContain('What is SBIN?'); // the message shows at once
    expect(box.disabled).toBe(true);
    expect(q(p, '.chat-strip').textContent).toContain('working');
    server.history = { entries: [entry({ role: 'user', text: 'What is SBIN?' }), entry({ text: 'A bank.' })], problem: '' };
    server.job = { ...idle, id: 2, state: 'done', reply: 'A bank.', steps: 2 };
    await settle(POLL_MS);
    expect(text(p)).toContain('A bank.');
    expect(text(p)).not.toContain('working');
    expect(box.disabled).toBe(false);
    expect(box.value).toBe('');
  });

  it('Shift+Enter is a new line, and an empty message is not sent', async () => {
    const p = await open();
    const box = type(p, 'a');
    expect(enter(box, true).defaultPrevented).toBe(false);
    type(p, '   ');
    enter(box);
    await settle();
    expect(posts()).toEqual([]);
  });

  it('draws a reply as text: no markup, no image, no link', async () => {
    server.history = { entries: [entry({ text: '<img src=x onerror=alert(1)> [a](http://example.com) ![i](http://example.com/p.png)' })], problem: '' };
    const p = await open();
    expect(p.element.querySelector('.chat-log img, .chat-log a, .chat-log script')).toBeNull();
    expect(text(p)).toContain('<img src=x onerror=alert(1)>');
  });

  it('a card shows Run and Dismiss and posts the decision', async () => {
    server.history = { entries: [entry({ role: 'user', text: 'backtest SBIN' }), entry({ role: 'card', text: 'Run a backtest?', card: { id: CARD_ID, kind: 'tool', title: 'Run a backtest?', lines: ['SBIN', '2 years'] } })], problem: '' };
    const p = await open();
    expect(text(p)).toContain('Run a backtest?');
    expect(text(p)).toContain('2 years');
    q(p, '.chat-card-run').click();
    await settle();
    expect(posts()).toEqual([{ method: 'POST', url: '/api/chat/confirm', body: { action: CARD_ID, decision: 'run' } }]);
    // Dismiss, on a fresh panel
    document.body.replaceChildren();
    calls = [];
    server.job = { ...idle };
    const second = await open();
    q(second, '.chat-card-dismiss').click();
    await settle();
    expect(posts()).toEqual([{ method: 'POST', url: '/api/chat/confirm', body: { action: CARD_ID, decision: 'dismiss' } }]);
  });

  it('a card that is not the last thing of the day has no buttons', async () => {
    server.history = { entries: [entry({ role: 'card', text: 'x', card: { id: CARD_ID, kind: 'tool', title: 'Run?', lines: [] } }), entry({ role: 'note', text: 'dismissed' })], problem: '' };
    const p = await open();
    expect(q(p, '.chat-card')).not.toBeNull();
    expect(q(p, '.chat-card-run')).toBeNull();
  });

  it('a reply with a rating shows the verdict notice', async () => {
    server.history = { entries: [entry({ text: 'SBIN is rated Buy.', disclaimer: true }), entry({ text: 'Thanks.' })], problem: '' };
    const p = await open();
    const notices = [...p.element.querySelectorAll('.chat-notice')].map((n) => n.textContent);
    expect(notices).toEqual([VERDICT_NOTICE]); // under the rating only
  });

  it('a turn still running after a reload is polled again', async () => {
    server.job = { ...idle, id: 5, state: 'running', step: { n: 1, tool: null, say: '' } };
    const p = await open();
    expect(text(p)).toContain('working: step 1 of 8');
    expect(q<HTMLTextAreaElement>(p, '.chat-input').disabled).toBe(true);
    const before = calls.filter((c) => c.url === '/api/chat/job').length;
    await settle(FIRST_POLL_MS);
    expect(calls.filter((c) => c.url === '/api/chat/job').length).toBe(before + 1);
    server.history = { entries: [entry({ text: 'done now' })], problem: '' };
    server.job = { ...idle, id: 5, state: 'done', reply: 'done now' };
    await settle(FIRST_POLL_MS);
    expect(text(p)).toContain('done now');
    const after = calls.filter((c) => c.url === '/api/chat/job').length;
    await settle(POLL_MS * 4);
    expect(calls.filter((c) => c.url === '/api/chat/job').length).toBe(after); // polls only while a turn runs
  });

  it('polls the job every FIRST_POLL_MS in the first FIRST_POLL_WINDOW_MS of a turn and every POLL_MS after', async () => {
    expect([FIRST_POLL_MS, FIRST_POLL_WINDOW_MS, POLL_MS]).toEqual([400, 4000, 1500]);
    const p = await open();
    server.job = { ...idle, id: 2, state: 'running' };
    enter(type(p, 'hello'));
    await settle();
    const jobs = (): number => calls.filter((c) => c.url === '/api/chat/job').length;
    const base = jobs();
    await settle(FIRST_POLL_MS - 1);
    expect(jobs()).toBe(base);
    await settle(1);
    expect(jobs()).toBe(base + 1);
    await settle(FIRST_POLL_MS);
    expect(jobs()).toBe(base + 2); // still 400 ms apart early on
    await settle(FIRST_POLL_WINDOW_MS); // t = 4800: the poll at 4000 was the first outside the window, so the next is due at 5500
    await settle(700);
    const late = jobs(); // just after the poll at 5500
    await settle(POLL_MS - 1);
    expect(jobs()).toBe(late);
    await settle(1);
    expect(jobs()).toBe(late + 1);
    await settle(POLL_MS - 1);
    expect(jobs()).toBe(late + 1);
    await settle(1);
    expect(jobs()).toBe(late + 2); // 1500 ms apart later
    server.job = { ...idle, id: 2, state: 'done', reply: 'x' };
    await settle(POLL_MS);
    const stopped = jobs();
    await settle(POLL_MS * 4);
    expect(jobs()).toBe(stopped); // no polling once the job is done
  });

  it('a failed turn shows its fixed text', async () => {
    const p = await open();
    server.job = { ...idle, id: 2, state: 'failed', error: 'the chat gave an answer this page cannot read' };
    enter(type(p, 'hello'));
    await settle(POLL_MS);
    expect(text(p)).toContain('the chat gave an answer this page cannot read');
  });

  it('a second message while a turn runs says so', async () => {
    const p = await open();
    server.post = { status: 409, body: { job: 1 } };
    server.job = { ...idle, state: 'running' };
    enter(type(p, 'again'));
    await settle();
    expect(text(p)).toContain('a turn is already running');
  });

  it('Clear asks first, then deletes and reloads', async () => {
    server.history = { entries: [entry()], problem: '' };
    const p = await open();
    q(p, '.chat-clear-btn').click();
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
    q(p, '.chat-clear-no').click();
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
    q(p, '.chat-clear-btn').click();
    expect(q(p, '.chat-clear-ask').textContent).toContain('Delete all saved chat history, every day, and any waiting card');
    expect(q(p, '.chat-clear-yes').textContent).toBe('Delete all saved chat history');
    server.history = { entries: [], problem: '' };
    q(p, '.chat-clear-yes').click();
    await settle();
    expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/chat/history')).toBe(true);
    expect(text(p)).toContain('No messages yet today.');
  });

  it('collapsed state is saved and restored', async () => {
    const r = rig();
    const p = await open(r);
    expect(p.element.classList.contains('chat-collapsed')).toBe(false);
    q(p, '.chat-collapse').click();
    expect(r.states['chat-1']!.shrunk).toBe(true);
    expect(r.states['chat-1']!.wide).toBe(340);
    expect(r.sizeColumn).toHaveBeenLastCalledWith('chat-1', STRIP_PX);
    expect(r.changed).toHaveBeenCalled();
    expect(p.element.classList.contains('chat-collapsed')).toBe(true);
    // a new panel from the saved state
    p.dispose();
    document.body.replaceChildren();
    const again = await open(rig(r.states));
    expect(again.element.classList.contains('chat-collapsed')).toBe(true);
    q(again, '.chat-collapse').click();
    expect(r.states['chat-1']!.shrunk).toBe(false);
  });

  it('opening a strip that has no saved width gives the default', async () => {
    const r = rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } });
    const p = await open(r);
    q(p, '.chat-collapse').click();
    expect(r.sizeColumn).toHaveBeenLastCalledWith('chat-1', DEFAULT_WIDE_PX);
  });

  it('the Settings tab switches the view and the Chat tab returns to the conversation', async () => {
    const r = rig();
    const p = await open(r);
    tab(p, 'settings').click();
    await settle();
    expect(r.states['chat-1']!.view).toBe('settings');
    expect(q(p, '.chat-main').hidden).toBe(true);
    expect(q(p, '.settings')).not.toBeNull();
    tab(p, 'chat').click();
    expect(r.states['chat-1']!.view).toBe('chat');
    expect(q(p, '.chat-main').hidden).toBe(false);
    expect(q(p, '.settings')).toBeNull(); // dropped, so no key field outlives it
  });

  it('the Help tab shows the help text in the column and the Chat tab returns', async () => {
    const r = rig();
    const p = await open(r);
    tab(p, 'help').click();
    expect(r.states['chat-1']!.view).toBe('help');
    expect(q(p, '.chat-side').textContent).toContain('Using Athena safely');
    expect(q(p, '.chat-main').hidden).toBe(true);
    tab(p, 'chat').click();
    expect(r.states['chat-1']!.view).toBe('chat');
  });

  it('the help view shows its text after a reload, and the settings view its area', async () => {
    const r = rig({ 'chat-1': { type: 'chat', group: 'none', view: 'help' } });
    const p = await open(r);
    expect(q(p, '.chat-side').hidden).toBe(false);
    expect(q(p, '.chat-side').textContent).toContain('Using Athena safely');
    expect(q(p, '.chat-side').textContent).toContain('may breach the vendor');
    tab(p, 'settings').click();
    expect(q(p, '.settings')).not.toBeNull();
    expect(q(p, '.help-text')).toBeNull();
  });

  it('the strip says working while a turn runs', async () => {
    server.job = { ...idle, state: 'running' };
    const p = await open(rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } }));
    expect(q(p, '.chat-strip').textContent).toBe('no modelworking'); // the model line and the working state, and nothing else
  });
});

describe('the model badge, tabs and strip', () => {
  it('the badge shows the next model from /api/connections', async () => {
    server.connections.body = connectionsBody(NEMO);
    const p = await open();
    expect(calls.some((c) => c.method === 'GET' && c.url === '/api/connections')).toBe(true);
    expect(badge(p)).toBe('next: Nemotron · NVIDIA · API key (openrouter)');
    expect(q(p, '.chat-badge-dot').classList.contains('ok')).toBe(true);
  });

  it('with no model set up the badge says so and its dot is not green', async () => {
    server.connections.body = connectionsBody(null);
    const p = await open();
    expect(badge(p)).toBe('no model set up');
    expect(q(p, '.chat-badge-dot').classList.contains('ok')).toBe(false);
  });

  it('a model withheld for broker tools is not called "no model set up", in the header or the strip', async () => {
    const note = 'no model for chat while broker tools are on';
    server.connections.body = { ...connectionsBody(null), chat_note: note };
    const p = await open();
    expect(badge(p)).toBe(note);
    expect(q(p, '.chat-strip-line').textContent).toBe(note);
    expect(q(p, '.chat-badge-dot').classList.contains('ok')).toBe(false);
    server.job = { ...idle, id: 2, state: 'running' };
    enter(type(p, 'what is SBIN'));
    await settle();
    expect(q(p, '.chat-strip').textContent).toBe(`${note}working`);
    server.job = { ...idle, id: 2, state: 'failed', error: 'no model' };
    await settle(POLL_MS);
    server.connections.body = connectionsBody(null); // broker tools off and still nothing: the reason goes
    tab(p, 'help').click();
    tab(p, 'chat').click();
    await settle();
    expect(badge(p)).toBe('no model set up');
    expect(q(p, '.chat-strip-line').textContent).toBe('no model');
  });

  it('a connections answer that cannot be read does not claim that no model is set up', async () => {
    server.connections = { status: 502, body: { error: 'the connections could not be reached now' } };
    const p = await open();
    expect(badge(p)).not.toContain('no model set up');
    expect(badge(p)).toBe('the model could not be read');
    expect(q(p, '.chat-badge-dot').classList.contains('ok')).toBe(false);
  });

  it('the badge shows the model that answered after a done job', async () => {
    server.connections.body = connectionsBody(NEMO);
    const p = await open();
    server.job = { ...idle, id: 2, state: 'running', step: { n: 1, tool: null, say: '' } };
    enter(type(p, 'what is SBIN'));
    await settle();
    expect(badge(p)).toBe('next: Nemotron · NVIDIA · API key (openrouter)'); // still the next model while the turn runs
    server.history = { entries: [entry({ role: 'user', text: 'what is SBIN' }), entry({ text: 'A bank.' })], problem: '' };
    server.job = { ...idle, id: 2, state: 'done', reply: 'A bank.', steps: 2, route: 'model', model: CLAUDE };
    await settle(POLL_MS);
    expect(badge(p)).toBe('Claude · Anthropic · coding agent (claude-code)'); // not prefixed: this is the one that answered
    expect(q(p, '.chat-badge-dot').classList.contains('ok')).toBe(true);
  });

  it('a fast answer shows answered directly', async () => {
    server.connections.body = connectionsBody(null); // no model at all: the direct answer still works
    const p = await open();
    server.job = { ...idle, id: 2, state: 'running' };
    enter(type(p, 'price of SBIN'));
    await settle();
    server.history = { entries: [entry({ role: 'user', text: 'price of SBIN' }), entry({ text: 'SBIN closed at 800.' })], problem: '' };
    server.job = { ...idle, id: 2, state: 'done', reply: 'SBIN closed at 800.', steps: 1, route: 'fast', model: null };
    await settle(POLL_MS);
    expect(badge(p)).toBe('answered directly · no model');
    expect(q(p, '.chat-badge-dot').classList.contains('ok')).toBe(true); // green: the fast path can answer
  });

  it('a done job with no readable badge keeps the next-model line', async () => {
    server.connections.body = connectionsBody(NEMO);
    server.job = { ...idle, id: 3, state: 'done', reply: 'x', steps: 1, route: 'model', model: { source: 5 } };
    const p = await open();
    expect(badge(p)).toBe('next: Nemotron · NVIDIA · API key (openrouter)');
  });

  it('tabs switch views and keep state.view', async () => {
    const r = rig();
    const p = await open(r);
    const list = q(p, '.chat-tabs');
    expect(list.getAttribute('role')).toBe('tablist');
    const tabs = [...list.querySelectorAll<HTMLButtonElement>('button[role="tab"]')];
    expect(tabs.map((t) => t.textContent)).toEqual(['Chat', 'Connections', 'Settings', 'Help']);
    expect(tabs.map((t) => t.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false', 'false']);
    for (const view of ['connections', 'settings', 'help', 'chat']) {
      tab(p, view).click();
      await settle();
      expect(r.states['chat-1']!.view).toBe(view);
      expect(tabs.map((t) => t.getAttribute('aria-selected') === 'true')).toEqual(['chat', 'connections', 'settings', 'help'].map((v) => v === view));
      expect(q(p, '.chat-main').hidden).toBe(view !== 'chat');
      expect(q(p, '.chat-side').hidden).toBe(view === 'chat');
      expect(q(p, '.conn') !== null).toBe(view === 'connections');
      expect(q(p, '.settings') !== null).toBe(view === 'settings');
      expect(q(p, '.help-text') !== null).toBe(view === 'help');
    }
    expect(r.changed).toHaveBeenCalled();
    // the saved view is where a new panel starts
    tab(p, 'connections').click();
    p.dispose();
    document.body.replaceChildren();
    const again = await open(rig(r.states));
    expect(tab(again, 'connections').getAttribute('aria-selected')).toBe('true');
    expect(q(again, '.conn')).not.toBeNull();
  });

  it('leaving a tab reads the next model again, so a changed order shows', async () => {
    server.connections.body = connectionsBody(NEMO);
    const p = await open();
    tab(p, 'settings').click();
    await settle();
    server.connections.body = connectionsBody(CLAUDE);
    tab(p, 'chat').click();
    await settle();
    expect(badge(p)).toBe('next: Claude · Anthropic · coding agent (claude-code)');
  });

  it('the badge opens Connections', async () => {
    const r = rig();
    const p = await open(r);
    q<HTMLButtonElement>(p, 'button.chat-badge').click();
    await settle();
    expect(r.states['chat-1']!.view).toBe('connections');
    expect(q(p, '.conn')).not.toBeNull();
    expect(tab(p, 'connections').getAttribute('aria-selected')).toBe('true');
  });

  it('the open-connections event expands a strip and shows Connections', async () => {
    const r = rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } });
    const p = await open(r);
    expect(p.element.classList.contains('chat-collapsed')).toBe(true);
    document.dispatchEvent(new CustomEvent('athena:open-connections', { detail: { section: 'broker' } }));
    await settle();
    expect(r.states['chat-1']!.shrunk).toBe(false);
    expect(r.sizeColumn).toHaveBeenLastCalledWith('chat-1', DEFAULT_WIDE_PX);
    expect(p.element.classList.contains('chat-collapsed')).toBe(false);
    expect(r.states['chat-1']!.view).toBe('connections');
    expect(q(p, '.conn')).not.toBeNull();
  });

  it('the open-connections listener is removed on dispose', async () => {
    const r = rig();
    const p = await open(r);
    p.dispose();
    document.dispatchEvent(new CustomEvent('athena:open-connections', { detail: {} }));
    await settle();
    expect(r.states['chat-1']!.view).toBeUndefined();
  });

  it('the strip shows the model line', async () => {
    server.connections.body = connectionsBody(NEMO);
    const p = await open(rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } }));
    expect(q(p, '.chat-strip').textContent).toBe('Nemotron');
    server.job = { ...idle, state: 'running' };
    const busy = await open(rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } }));
    expect(q(busy, '.chat-strip').textContent).toBe('Nemotronworking');
    server.connections.body = connectionsBody(null);
    const none = await open(rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } }));
    expect(q(none, '.chat-strip').textContent).toContain('no model');
  });

  it('while a turn runs after a fast answer the strip shows the model that will answer, not the old route', async () => {
    server.connections.body = connectionsBody(CLAUDE);
    const p = await open(rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } }));
    server.job = { ...idle, id: 2, state: 'running' };
    enter(type(p, 'price of SBIN'));
    await settle();
    server.history = { entries: [entry({ role: 'user', text: 'price of SBIN' }), entry({ text: 'SBIN closed at 800.' })], problem: '' };
    server.job = { ...idle, id: 2, state: 'done', reply: 'SBIN closed at 800.', steps: 1, route: 'fast', model: null };
    await settle(POLL_MS);
    expect(q(p, '.chat-strip').textContent).toBe('answered directly'); // the answer that was made
    server.job = { ...idle, id: 3, state: 'running' };
    enter(type(p, 'is SBIN a good buy'));
    await settle();
    expect(q(p, '.chat-strip').textContent).toBe('Claudeworking'); // the model that will answer, never "answered directly working"
    expect(q(p, '.chat-strip').textContent).not.toContain('answered directly');
    server.job = { ...idle, id: 3, state: 'done', reply: 'Maybe.', steps: 2, route: 'model', model: CLAUDE };
    await settle(POLL_MS);
    expect(q(p, '.chat-strip').textContent).toBe('Claude');
  });

  it('Clear sits in the footer and is hidden off the Chat tab', async () => {
    const p = await open();
    const foot = q(p, '.chat-foot');
    expect(foot.querySelector('.chat-clear-btn')).not.toBeNull();
    expect(foot.querySelector('.chat-footer')!.textContent).toBe(CHAT_FOOTER);
    expect(q(p, '.chat-head .chat-clear-btn')).toBeNull();
    expect(q<HTMLButtonElement>(p, '.chat-clear-btn').hidden).toBe(false);
    tab(p, 'settings').click();
    await settle();
    expect(q<HTMLButtonElement>(p, '.chat-clear-btn').hidden).toBe(true);
    expect(foot.textContent).toContain(CHAT_FOOTER); // the footer line stays
    tab(p, 'chat').click();
    expect(q<HTMLButtonElement>(p, '.chat-clear-btn').hidden).toBe(false);
  });
});

const LOST = 'lost contact with the dashboard; reload the page';
const jobs = (): number => calls.filter((c) => c.url === '/api/chat/job').length;
const statusLine = (p: ChatPanel): string => q(p, '.chat-status').textContent ?? '';
const RUNNING = { ...idle, id: 5, state: 'running', step: { n: 1, tool: null, say: '' } };

describe('a poll that fails while a turn runs', () => {
  it('one failed poll is tried again and the reply then shows', async () => {
    server.job = { ...RUNNING };
    const p = await open(); // found running after a reload
    const base = jobs();
    server.jobFails = 1;
    await settle(FIRST_POLL_MS); // this poll throws
    expect(jobs()).toBe(base + 1);
    expect(text(p)).toContain('working');
    server.history = { entries: [entry({ text: 'back again' })], problem: '' };
    server.job = { ...idle, id: 5, state: 'done', reply: 'back again' };
    await settle(1499);
    expect(jobs()).toBe(base + 1); // the retry waits 1500 ms
    await settle(1);
    expect(jobs()).toBe(base + 2);
    expect(text(p)).toContain('back again');
    expect(text(p)).not.toContain('working');
    expect(statusLine(p)).toBe('');
    expect(q<HTMLTextAreaElement>(p, '.chat-input').disabled).toBe(false);
  });

  it('a reply this page cannot read is retried the same way', async () => {
    server.job = { ...RUNNING };
    const p = await open();
    const base = jobs();
    server.jobGarbage = true;
    await settle(FIRST_POLL_MS);
    expect(jobs()).toBe(base + 1);
    server.jobGarbage = false;
    server.history = { entries: [entry({ text: 'readable now' })], problem: '' };
    server.job = { ...idle, id: 5, state: 'done', reply: 'readable now' };
    await settle(POLL_MS);
    expect(text(p)).toContain('readable now');
  });

  it('the retry waits 1500, then 3000, then 5000 ms and stays at 5000', async () => {
    server.job = { ...RUNNING };
    await open();
    const base = jobs();
    server.jobFails = 1000;
    await settle(FIRST_POLL_MS);
    expect(jobs()).toBe(base + 1);
    for (const [i, wait] of [1500, 3000, 5000, 5000, 5000].entries()) {
      await settle(wait - 1);
      expect(jobs()).toBe(base + 1 + i);
      await settle(1);
      expect(jobs()).toBe(base + 2 + i);
    }
  });

  it('12 failures in a row show a plain notice and polling stops', async () => {
    server.job = { ...RUNNING };
    const p = await open();
    const base = jobs();
    server.jobFails = 1000;
    await settle(60000); // 12 failed polls take 400 + 1500 + 3000 + 5000 x 9 ms
    expect(jobs()).toBe(base + 12);
    expect(statusLine(p)).toContain(LOST);
    expect(q(p, '.chat-status').classList.contains('pf-bad')).toBe(true);
    expect(q(p, '.chat-status').children.length).toBe(0); // plain text
    expect(vi.getTimerCount()).toBe(0); // nothing is left to fire
    await settle(120000);
    expect(jobs()).toBe(base + 12);
  });

  it('11 failures show no notice', async () => {
    server.job = { ...RUNNING };
    const p = await open();
    const base = jobs();
    server.jobFails = 11;
    await settle(60000);
    expect(statusLine(p)).not.toContain(LOST);
    expect(jobs()).toBeGreaterThan(base + 11); // the 12th read was answered and polling goes on
  });

  it('a good poll resets the failure count and the wait', async () => {
    server.job = { ...RUNNING };
    const p = await open();
    server.jobFails = 11;
    await settle(60000);
    server.jobFails = 11; // eleven more: 22 in all, but never 12 in a row
    await settle(60000);
    expect(statusLine(p)).not.toContain(LOST);
    server.history = { entries: [entry({ text: 'still there' })], problem: '' };
    server.job = { ...idle, id: 5, state: 'done', reply: 'still there' };
    await settle(POLL_MS);
    expect(text(p)).toContain('still there');
  });

  it('after a good poll the wait starts again at 1500 ms', async () => {
    server.job = { ...RUNNING };
    await open();
    server.jobFails = 2;
    await settle(FIRST_POLL_MS + 1500); // two failures: the next retry would wait 3000
    await settle(3000); // answered: running
    const base = jobs();
    server.jobFails = 2;
    await settle(POLL_MS); // fails once
    expect(jobs()).toBe(base + 1);
    await settle(1499);
    expect(jobs()).toBe(base + 1);
    await settle(1);
    expect(jobs()).toBe(base + 2); // 1500 ms, not 3000
  });

  it('a read that starts while a retry is waiting does not make a second timer', async () => {
    server.job = { ...RUNNING };
    const p = await open();
    server.jobFails = 1;
    await settle(FIRST_POLL_MS);
    const waiting = vi.getTimerCount();
    const read = (p as unknown as { loadJob(): Promise<void> }).loadJob.bind(p);
    server.jobFails = 3;
    await read();
    await read();
    await read(); // all fail
    expect(vi.getTimerCount()).toBe(waiting);
    await read(); // answered: still running
    expect(vi.getTimerCount()).toBe(waiting);
  });

  it('dispose clears the waiting retry', async () => {
    server.job = { ...RUNNING };
    const p = await open();
    server.jobFails = 1000;
    await settle(FIRST_POLL_MS);
    const waiting = vi.getTimerCount();
    p.dispose();
    expect(vi.getTimerCount()).toBe(waiting - 1);
    const base = jobs();
    await settle(60000);
    expect(jobs()).toBe(base);
  });

  it('a failed first read with no turn known to run does not start polling', async () => {
    server.jobFails = 1;
    await open();
    const base = jobs();
    await settle(60000);
    expect(jobs()).toBe(base);
  });
});

describe('the strip while a turn runs and the next model is not known', () => {
  const shrunkRig = (): Rig => rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } });
  const fastThenRunning = async (p: ChatPanel): Promise<void> => {
    server.job = { ...idle, id: 2, state: 'running' };
    enter(type(p, 'price of SBIN'));
    await settle();
    server.history = { entries: [entry({ role: 'user', text: 'price of SBIN' }), entry({ text: 'SBIN closed at 800.' })], problem: '' };
    server.job = { ...idle, id: 2, state: 'done', reply: 'SBIN closed at 800.', steps: 1, route: 'fast', model: null };
    await settle(POLL_MS);
    expect(q(p, '.chat-strip').textContent).toBe('answered directly');
    server.job = { ...idle, id: 3, state: 'running' };
    enter(type(p, 'is SBIN a good buy'));
    await settle();
  };

  it('with /api/connections failed the strip says just working, not the old route glued to it', async () => {
    server.connections = { status: 502, body: { error: 'the connections could not be reached now' } };
    const p = await open(shrunkRig());
    await fastThenRunning(p);
    expect(q(p, '.chat-strip').textContent).toBe('working');
  });

  it('with /api/connections still pending the strip says just working', async () => {
    server.connectionsHang = true;
    const p = await open(shrunkRig());
    await fastThenRunning(p);
    expect(q(p, '.chat-strip').textContent).toBe('working');
  });

  it('the answered route shows again once the turn has ended', async () => {
    server.connections = { status: 502, body: { error: 'x' } };
    const p = await open(shrunkRig());
    await fastThenRunning(p);
    server.job = { ...idle, id: 3, state: 'done', reply: 'Maybe.', steps: 1, route: 'fast', model: null };
    await settle(POLL_MS);
    expect(q(p, '.chat-strip').textContent).toBe('answered directly');
  });
});
