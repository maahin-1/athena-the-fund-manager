import { describe, expect, it } from 'vitest';
import { badgeText, CHAT_FOOTER, liveCardId, messageToSend, noticeFor, readBadge, readHistory, readJob, stepText, type ChatEntry, type JobStatus } from '../src/chat';
import { VERDICT_NOTICE } from '../src/disclaimer';
import { CHAT_OFFERED_KEY, deserialize, offerChat, PRESET_NAMES, PRESETS, serialize } from '../src/layout';

const job = (over: Record<string, unknown> = {}) => ({ id: 3, state: 'running', seconds: 4, step: null, reply: null, card: null, disclaimer: false, steps: 0, error: null, ...over });

describe('readJob', () => {
  it('readJob reads each state and refuses an unknown one', () => {
    for (const state of ['idle', 'running', 'done', 'failed']) expect(readJob(job({ state }))?.state).toBe(state);
    expect(readJob(job({ state: 'paused' }))).toBeNull();
    expect(readJob(job({ state: 7 }))).toBeNull();
    expect(readJob(null)).toBeNull();
    expect(readJob([])).toBeNull();
    const done = readJob(job({ state: 'done', reply: 'Hello', disclaimer: true, steps: 2, card: { id: '0123456789abcdef', kind: 'tool', title: 'Run?', lines: ['a', 4, 'b'] } }))!;
    expect(done.reply).toBe('Hello');
    expect(done.disclaimer).toBe(true);
    expect(done.card?.lines).toEqual(['a', 'b']); // a line that is not text is dropped
    expect(readJob(job({ state: 'failed', error: 'the chat gave an answer this page cannot read' }))?.error).toBe('the chat gave an answer this page cannot read');
  });

  it('stepText names the step and the tool', () => {
    const at = (step: unknown): JobStatus => readJob(job({ step }))!;
    expect(stepText(at({ n: 2, tool: 'research', say: 'reading' }))).toBe('working: step 2 of 8, research');
    expect(stepText(at({ n: 1, tool: null, say: '' }))).toBe('working: step 1 of 8');
    expect(stepText(at(null))).toBe('working');
  });
});

const BADGE = { source: 'openrouter:nvidia/nemotron-3-ultra-550b-a55b:free', provider: 'openrouter', model: 'nvidia/nemotron-3-ultra-550b-a55b:free', family: 'nvidia', family_name: 'NVIDIA', line: 'Nemotron', route: 'api' };
const AGENT_BADGE = { source: 'claude-code:default', provider: 'claude-code', model: 'default', family: 'anthropic', family_name: 'Anthropic', line: 'Claude', route: 'agent' };

describe('the job route and the model badge', () => {
  it('readJob reads route and a model badge', () => {
    const fast = readJob(job({ state: 'done', route: 'fast', model: null }))!;
    expect(fast.route).toBe('fast');
    expect(fast.model).toBeNull();
    const viaModel = readJob(job({ state: 'done', route: 'model', model: BADGE }))!;
    expect(viaModel.route).toBe('model');
    expect(viaModel.model).toEqual({ source: BADGE.source, provider: 'openrouter', model: BADGE.model, family: 'nvidia', familyName: 'NVIDIA', line: 'Nemotron', route: 'api' });
    expect(readJob(job({ state: 'done', route: 'weird' }))!.route).toBe('model'); // an unknown route is the model's
    expect(readJob(job())!.route).toBe('model'); // a status with no route (an older server)
    expect(readBadge(AGENT_BADGE)?.route).toBe('agent');
    expect(readBadge({ ...BADGE, route: 'unknown' })?.route).toBe('unknown');
  });

  it('readJob drops a badge of the wrong shape', () => {
    for (const bad of [5, 'x', [], { ...BADGE, route: 'elsewhere' }, { ...BADGE, line: 4 }, { ...BADGE, family_name: undefined }, { ...BADGE, provider: null }, { ...BADGE, source: '' }]) {
      expect(readBadge(bad), JSON.stringify(bad)).toBeNull();
      const j = readJob(job({ state: 'done', reply: 'kept', model: bad }))!;
      expect(j.model).toBeNull();
      expect(j.reply).toBe('kept'); // the job itself is still read
    }
    const extra = readBadge({ ...BADGE, key: 'SECRET', token: 'T' })!;
    expect(Object.keys(extra).sort()).toEqual(['family', 'familyName', 'line', 'model', 'provider', 'route', 'source']); // a planted field is not carried
  });

  it('badgeText for api, agent, fast, none and next', () => {
    expect(badgeText(readBadge(BADGE), {})).toBe('Nemotron · NVIDIA · API key (openrouter)');
    expect(badgeText(readBadge(AGENT_BADGE), {})).toBe('Claude · Anthropic · coding agent (claude-code)');
    expect(badgeText(readBadge(BADGE), { next: true })).toBe('next: Nemotron · NVIDIA · API key (openrouter)');
    expect(badgeText(null, {})).toBe('no model set up');
    expect(badgeText(null, { next: true })).toBe('no model set up'); // nothing is next
    expect(badgeText(null, { route: 'fast' })).toBe('answered directly · no model');
    expect(badgeText(readBadge(BADGE), { route: 'fast' })).toBe('answered directly · no model'); // a fast answer used no model, whatever the badge says
    expect(badgeText(readBadge(BADGE), { route: 'model' })).toBe('Nemotron · NVIDIA · API key (openrouter)');
    expect(badgeText(readBadge({ ...BADGE, route: 'unknown' }), {})).toBe('Nemotron · NVIDIA (openrouter)');
  });

  it('badgeText says why there is no model when the server gave a reason', () => {
    const note = 'no model for chat while broker tools are on';
    expect(badgeText(null, { next: true, note })).toBe(note);
    expect(badgeText(null, { note: null })).toBe('no model set up');
    expect(badgeText(readBadge(BADGE), { note })).toBe('Nemotron · NVIDIA · API key (openrouter)'); // a model wins over a reason
    expect(badgeText(null, { route: 'fast', note })).toBe('answered directly · no model');
  });
});

describe('readHistory', () => {
  const entry = (over: Record<string, unknown> = {}) => ({ at: '2026-12-21T10:00:00Z', role: 'assistant', text: 'hi', disclaimer: false, ...over });

  it('reads entries and the problem text, and refuses a shape it does not know', () => {
    const h = readHistory({ entries: [entry({ role: 'user', text: 'q' }), entry()], problem: '' })!;
    expect(h.entries.map((e) => e.role)).toEqual(['user', 'assistant']);
    expect(readHistory({ entries: [], problem: 'the chat file could not be read' })?.problem).toBe('the chat file could not be read');
    expect(readHistory({ entries: [entry({ role: 'robot' })] })).toBeNull();
    expect(readHistory({ entries: [entry({ role: 'card' })] })).toBeNull(); // a card entry with no card
    expect(readHistory({ entries: 'x' })).toBeNull();
    expect(readHistory(null)).toBeNull();
  });

  it('a card entry carries its id, title and lines', () => {
    const h = readHistory({ entries: [entry({ role: 'card', card: { id: 'a'.repeat(16), kind: 'tool', title: 'Run a backtest?', lines: ['SBIN'] } })] })!;
    expect(h.entries[0]!.card).toEqual({ id: 'a'.repeat(16), kind: 'tool', title: 'Run a backtest?', lines: ['SBIN'], open: null, modelsUsed: [] });
  });
});

describe('the notice and the card', () => {
  const e = (disclaimer: boolean): ChatEntry => ({ at: '', role: 'assistant', text: 'x', tool: null, ok: null, card: null, disclaimer, modelsUsed: [] });

  it('a reply with a rating gets the verdict notice, the others none', () => {
    expect(noticeFor(e(true))).toBe(VERDICT_NOTICE);
    expect(noticeFor(e(false))).toBeNull();
  });

  it('only a card that ends the day is live', () => {
    const card: ChatEntry = { ...e(false), role: 'card', card: { id: 'b'.repeat(16), kind: 'tool', title: 't', lines: [], open: null, modelsUsed: [] } };
    expect(liveCardId([e(false), card])).toBe('b'.repeat(16));
    expect(liveCardId([card, e(false)])).toBeNull();
    expect(liveCardId([])).toBeNull();
    // the server says: open true is live wherever it is, open false never is
    const withOpen = (open: boolean): ChatEntry => ({ ...card, card: { ...card.card!, open } });
    expect(liveCardId([withOpen(true), e(false)])).toBe('b'.repeat(16));
    expect(liveCardId([e(false), withOpen(false)])).toBeNull();
  });

  it('messageToSend trims, and refuses an empty or a too long message', () => {
    expect(messageToSend('  hello \n')).toBe('hello');
    expect(messageToSend('   ')).toBeNull();
    expect(messageToSend('x'.repeat(4001))).toBeNull();
    expect(messageToSend('x'.repeat(4000))).not.toBeNull();
  });

  it('the footer is the D15 line', () => {
    expect(CHAT_FOOTER).toBe('Answers are written by a language model and can be wrong. Not investment advice.');
  });
});

describe('layouts', () => {
  it('layout presets include the chat column and old saved layouts without it still load', () => {
    for (const name of PRESET_NAMES) {
      const m = PRESETS[name]();
      const chats = Object.entries(m.panels).filter(([, p]) => p.type === 'chat');
      if (name === 'M') {
        expect(chats).toEqual([]);
        continue;
      }
      expect(chats.map(([id]) => id)).toEqual(['chat-1']);
      expect(m.panels['chat-1']!.shrunk).toBe(true); // starts as a strip
      const placement = m.arrangement!.find((p) => p.id === 'chat-1')!;
      expect(placement.direction).toBe('right');
      expect(placement.ref).toBeUndefined(); // its own column at the edge of the whole layout
      expect(m.arrangement!.at(-1)!.id).toBe('chat-1'); // the last one docked, so the right-most
      expect(deserialize(serialize(m)).panels['chat-1']!.type).toBe('chat');
    }
    // a layout saved before the chat existed
    const old = PRESETS.A();
    delete old.panels['chat-1'];
    old.arrangement = old.arrangement!.filter((p) => p.id !== 'chat-1');
    const loaded = deserialize(serialize(old));
    expect(Object.values(loaded.panels).some((p) => p.type === 'chat')).toBe(false);
  });

  it('the chat column is offered once to a saved layout that has none', () => {
    const memory = new Map<string, string>();
    const storage = { getItem: (k: string) => memory.get(k) ?? null, setItem: (k: string, v: string) => void memory.set(k, v) };
    const old = PRESETS.A();
    delete old.panels['chat-1'];
    expect(offerChat(old, storage)).toBe(true);
    expect(memory.get(CHAT_OFFERED_KEY)).toBe('1');
    expect(offerChat(old, storage)).toBe(false); // never again, even if it is closed later
    const fresh = new Map<string, string>();
    expect(offerChat(PRESETS.A(), { getItem: (k) => fresh.get(k) ?? null, setItem: (k, v) => void fresh.set(k, v) })).toBe(false); // it already has one
    expect(offerChat(old, { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } })).toBe(true); // unreadable storage never stops the offer
  });
});
