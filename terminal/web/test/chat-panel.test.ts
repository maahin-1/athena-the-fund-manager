// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Feed, type SocketLike } from '../src/feed';
import { CHAT_FOOTER, DEFAULT_WIDE_PX, POLL_MS, STRIP_PX } from '../src/chat';
import { VERDICT_NOTICE } from '../src/disclaimer';
import type { PanelState } from '../src/layout';
import { LinkBus } from '../src/links';
import type { AppContext } from '../src/panels/base';
import { ChatPanel } from '../src/panels/chat';

const respond = (status: number, body: unknown): Response => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const CARD_ID = '0123456789abcdef';
const idle = { id: 1, state: 'idle', seconds: 0, step: null, reply: null, card: null, disclaimer: false, steps: 0, error: null };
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
const server = { history: { entries: [] as unknown[], problem: '' }, job: { ...idle } as Record<string, unknown>, post: { status: 202, body: { job: 2 } } as { status: number; body: unknown } };
let calls: { method: string; url: string; body: unknown }[] = [];

beforeEach(() => {
  vi.useFakeTimers();
  server.history = { entries: [], problem: '' };
  server.job = { ...idle };
  server.post = { status: 202, body: { job: 2 } };
  calls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (url === '/api/chat/history') return respond(200, method === 'DELETE' ? { deleted: 1 } : server.history);
      if (url === '/api/chat/job') return respond(200, server.job);
      if (url === '/api/chat' || url === '/api/chat/confirm') return respond(server.post.status, server.post.body);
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
    await settle(POLL_MS);
    expect(calls.filter((c) => c.url === '/api/chat/job').length).toBe(before + 1);
    server.history = { entries: [entry({ text: 'done now' })], problem: '' };
    server.job = { ...idle, id: 5, state: 'done', reply: 'done now' };
    await settle(POLL_MS);
    expect(text(p)).toContain('done now');
    const after = calls.filter((c) => c.url === '/api/chat/job').length;
    await settle(POLL_MS * 4);
    expect(calls.filter((c) => c.url === '/api/chat/job').length).toBe(after); // polls only while a turn runs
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

  it('Settings switches the view and Back returns to the conversation', async () => {
    const r = rig();
    const p = await open(r);
    q(p, '.chat-settings-btn').click();
    await settle();
    expect(r.states['chat-1']!.view).toBe('settings');
    expect(q(p, '.chat-main').hidden).toBe(true);
    expect(q(p, '.settings')).not.toBeNull();
    q(p, '.chat-settings-btn').click();
    expect(r.states['chat-1']!.view).toBe('chat');
    expect(q(p, '.chat-main').hidden).toBe(false);
    expect(q(p, '.settings')).toBeNull(); // dropped, so no key field outlives it
  });

  it('Help shows the help text in the column and Back returns', async () => {
    const r = rig();
    const p = await open(r);
    q(p, '.chat-help-btn').click();
    expect(r.states['chat-1']!.view).toBe('help');
    expect(q(p, '.chat-side').textContent).toContain('Using Athena safely');
    expect(q(p, '.chat-main').hidden).toBe(true);
    q(p, '.chat-help-btn').click();
    expect(r.states['chat-1']!.view).toBe('chat');
  });

  it('the help view shows its text after a reload, and the settings view its area', async () => {
    const r = rig({ 'chat-1': { type: 'chat', group: 'none', view: 'help' } });
    const p = await open(r);
    expect(q(p, '.chat-side').hidden).toBe(false);
    expect(q(p, '.chat-side').textContent).toContain('Using Athena safely');
    expect(q(p, '.chat-side').textContent).toContain('may breach the vendor');
    q(p, '.chat-help-btn').click(); // Back
    q(p, '.chat-settings-btn').click();
    expect(q(p, '.settings')).not.toBeNull();
    expect(q(p, '.help-text')).toBeNull();
  });

  it('the strip says working while a turn runs', async () => {
    server.job = { ...idle, state: 'running' };
    const p = await open(rig({ 'chat-1': { type: 'chat', group: 'none', shrunk: true } }));
    expect(q(p, '.chat-strip').textContent).toBe('Chatworking');
  });
});
