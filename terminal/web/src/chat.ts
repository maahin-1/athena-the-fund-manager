import { VERDICT_NOTICE } from './disclaimer';
import { modelsUsedOfText, readModelsUsed, type ModelUsed } from './modelsused';

/** The chat's data and wording, with no DOM. Everything the model, a tool or a card says is untrusted text: the panel draws it with `textContent` only. */

export const POLL_MS = 1500;
/** The chat panel asks for the running turn this often during the first FIRST_POLL_WINDOW_MS of it (a quick answer shows sooner), then every POLL_MS. */
export const FIRST_POLL_MS = 400;
export const FIRST_POLL_WINDOW_MS = 4000;
/** After a poll of a running turn fails or cannot be read, the next one waits these long (the first, the second, then the last every time). */
export const RETRY_POLL_MS: readonly number[] = [1500, 3000, 5000];
/** This many failed polls in a row and the page stops asking and says so. */
export const MAX_POLL_FAILURES = 12;
export const LOST_CONTACT = 'lost contact with the dashboard; reload the page';
/** The most steps one message gets (the Python loop's `MAX_STEPS`). */
export const MAX_STEPS = 8;
/** The longest message the server takes (characters). */
export const MESSAGE_MAX = 4000;
/** Decision D15. Not compliance-reviewed wording. */
export const CHAT_FOOTER = 'Answers are written by a language model and can be wrong. Not investment advice.';
/** The width of the chat column when it is a strip, and the width it opens to when no earlier width was saved. */
export const STRIP_PX = 150;
export const DEFAULT_WIDE_PX = 340;

export type Role = 'user' | 'assistant' | 'tool' | 'card' | 'note';
const ROLES: readonly Role[] = ['user', 'assistant', 'tool', 'card', 'note'];

export interface ChatCard {
  id: string;
  kind: string;
  title: string;
  lines: string[];
  open: boolean | null; // true only while the server says the card can still be clicked; null when the server does not say
  modelsUsed: ModelUsed[]; // which models answered, when the card carries the list; empty otherwise
}

export interface ChatEntry {
  at: string;
  role: Role;
  text: string;
  tool: string | null;
  ok: boolean | null;
  card: ChatCard | null;
  disclaimer: boolean;
  modelsUsed: ModelUsed[]; // for an analyse result: which models answered each role; empty for every other entry
}

export type JobState = 'idle' | 'running' | 'done' | 'failed';
const STATES: readonly JobState[] = ['idle', 'running', 'done', 'failed'];

export interface JobStep {
  n: number;
  tool: string | null;
  say: string;
}

/** The model that answered, or the one that would: `athena.llm.families.describe` as the server sends it, with its two-word names in camelCase. */
export interface ModelBadge {
  source: string;
  provider: string;
  model: string;
  family: string;
  familyName: string;
  line: string;
  route: 'api' | 'agent' | 'unknown';
}

export interface JobStatus {
  id: number;
  state: JobState;
  seconds: number;
  step: JobStep | null;
  reply: string | null;
  card: ChatCard | null;
  disclaimer: boolean;
  steps: number;
  /** `fast` when the answer was made with no model (a price from the stored close), else `model`. Anything else the server sends is `model`. */
  route: 'model' | 'fast';
  /** The model that answered; null when the server named none or sent a badge of another shape. */
  model: ModelBadge | null;
  error: string | null;
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const num = (v: unknown, fallback = 0): number => (typeof v === 'number' && Number.isFinite(v) ? v : fallback);

export function readCard(v: unknown): ChatCard | null {
  if (!isObject(v) || typeof v.id !== 'string' || typeof v.title !== 'string') return null;
  const lines = Array.isArray(v.lines) ? v.lines.filter((l): l is string => typeof l === 'string') : [];
  return { id: v.id, kind: typeof v.kind === 'string' ? v.kind : '', title: v.title, lines, open: typeof v.open === 'boolean' ? v.open : null, modelsUsed: readModelsUsed(v.models_used) };
}

function readEntry(v: unknown): ChatEntry | null {
  if (!isObject(v) || typeof v.text !== 'string' || typeof v.role !== 'string' || !ROLES.includes(v.role as Role)) return null;
  const role = v.role as Role;
  const card = role === 'card' ? readCard(v.card) : null;
  if (role === 'card' && !card) return null;
  return {
    at: typeof v.at === 'string' ? v.at : '',
    role,
    text: v.text,
    tool: typeof v.tool === 'string' ? v.tool : null,
    ok: typeof v.ok === 'boolean' ? v.ok : null,
    card,
    disclaimer: v.disclaimer === true,
    modelsUsed: role === 'tool' && v.ok !== false ? modelsUsedOfText(v.text) : [],
  };
}

/** What `GET /api/chat/history` answers: today's entries and a problem text ("" when the file read fine). Null when the answer is not that shape. */
export function readHistory(body: unknown): { entries: ChatEntry[]; problem: string } | null {
  if (!isObject(body) || !Array.isArray(body.entries)) return null;
  const entries: ChatEntry[] = [];
  for (const raw of body.entries) {
    const e = readEntry(raw);
    if (!e) return null;
    entries.push(e);
  }
  return { entries, problem: typeof body.problem === 'string' ? body.problem : '' };
}

const BADGE_ROUTES: readonly string[] = ['api', 'agent', 'unknown'];

/** A model badge: every field a text and the route one of the three known words, else null. Only these fields are copied, so nothing else the server sent is carried. */
export function readBadge(v: unknown): ModelBadge | null {
  if (!isObject(v)) return null;
  const { source, provider, model, family, family_name: familyName, line, route } = v;
  if (typeof source !== 'string' || !source || typeof provider !== 'string' || typeof model !== 'string' || typeof family !== 'string' || typeof familyName !== 'string' || typeof line !== 'string' || !line) return null;
  if (typeof route !== 'string' || !BADGE_ROUTES.includes(route)) return null;
  return { source, provider, model, family, familyName, line, route: route as ModelBadge['route'] };
}

/** The badge's wording: "Nemotron · NVIDIA · API key (openrouter)", "Claude · Anthropic · coding agent (claude-code)", "answered directly · no model" or "no model set up".
 * `next` is the model the next turn would ask, so it is prefixed "next: "; with no model there is nothing next, and the line is `note` (the server's reason, when a model is set up but not used) or the plain "no model set up". */
export function badgeText(b: ModelBadge | null, opts: { route?: 'model' | 'fast'; next?: boolean; note?: string | null }): string {
  if (opts.route === 'fast') return 'answered directly · no model';
  if (!b) return opts.note || 'no model set up';
  const how = b.route === 'api' ? ' · API key' : b.route === 'agent' ? ' · coding agent' : '';
  return `${opts.next ? 'next: ' : ''}${b.line} · ${b.familyName}${how} (${b.provider})`;
}

function readStep(v: unknown): JobStep | null {
  if (!isObject(v) || typeof v.n !== 'number') return null;
  return { n: v.n, tool: typeof v.tool === 'string' && v.tool ? v.tool : null, say: typeof v.say === 'string' ? v.say : '' };
}

/** What `GET /api/chat/job` answers. Null for an answer that is not that shape or names a state this page does not know. */
export function readJob(body: unknown): JobStatus | null {
  if (!isObject(body) || typeof body.state !== 'string' || !STATES.includes(body.state as JobState)) return null;
  return {
    id: num(body.id),
    state: body.state as JobState,
    seconds: num(body.seconds),
    step: readStep(body.step),
    reply: typeof body.reply === 'string' ? body.reply : null,
    card: readCard(body.card),
    disclaimer: body.disclaimer === true,
    steps: num(body.steps),
    route: body.route === 'fast' ? 'fast' : 'model',
    model: readBadge(body.model),
    error: typeof body.error === 'string' && body.error ? body.error : null,
  };
}

/** "working: step 2 of 8, research". Before the first step is reported it is just "working". */
export function stepText(s: JobStatus): string {
  if (!s.step) return 'working';
  return `working: step ${s.step.n} of ${MAX_STEPS}${s.step.tool ? `, ${s.step.tool}` : ''}`;
}

/** The verdict notice that goes under a reply that relays a rating. Always shown, never collapsed. */
export function noticeFor(entry: { disclaimer: boolean }): string | null {
  return entry.disclaimer ? VERDICT_NOTICE : null;
}

/** The message to send: trimmed, and null when it is empty or too long. */
export function messageToSend(raw: string): string | null {
  const text = raw.trim();
  return text && text.length <= MESSAGE_MAX && !text.includes('\0') ? text : null;
}

/** A card is live (Run and Dismiss shown) when the server says it is `open`. A server that does not say is read as before: only a card that ends the day is live, because a card
 * ends its turn, so anything after it means it was run, dismissed or replaced. */
export function liveCardId(entries: readonly ChatEntry[]): string | null {
  const last = entries[entries.length - 1];
  const open = [...entries].reverse().find((e) => e.role === 'card' && e.card?.open === true);
  if (open?.card) return open.card.id;
  if (entries.some((e) => e.role === 'card' && e.card?.open === false) && last?.card?.open === false) return null;
  return last && last.role === 'card' && last.card && last.card.open === null ? last.card.id : null;
}
