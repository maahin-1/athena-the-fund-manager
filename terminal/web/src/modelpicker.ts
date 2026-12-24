/** The model picker's data and rules, with no DOM. The server's `models_picker` view is read here; nothing in it is a key (a custom
 * connection only says "set" or "not set"). Every string a caller draws from here goes in through `textContent`. */

import { familyOfPick } from './families';

/** The same pattern as Python's `agent_client.MODEL_ID` and Rust's `model_id_ok`: 1 to 100 characters. */
export const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._:/[\]-]{0,99}$/;
export const MODEL_ID_TEXT = 'A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit.';
export const SAME_FAMILY_SUFFIX = '(same family as the analysts)';
export const OTHER_VALUE = '__other__';
export const AUTOMATIC_VALUE = '';
const OTHER_GROUP ='Other (embeddings, image, audio…)';
/** The most routes one refresh request may name (`REFRESH_ROUTES_MAX` in Rust). */
const REFRESH_ROUTES_MAX = 12;

export interface PickerModel {
  model: string;
  label: string;
  cost: string;
  family: string;
  familyName: string;
  line: string;
  /** Where the row came from, and whether it is a chat model or one for something else. */
  source: 'detected' | 'bundled' | 'built-in';
  group: 'chat' | 'other';
}

/** Where a route's model names came from and how old they are. */
export interface ModelList {
  source: 'detected' | 'bundled' | 'built-in';
  at: string | null;
  stale: boolean;
  /** A fixed line from the server about the last attempt to read the list, or null. */
  error: string | null;
  shown: number;
  total: number;
}

export interface PickerRoute {
  route: string;
  label: string;
  kind: 'api' | 'agent' | 'custom';
  usable: boolean;
  state: string;
  reason: string;
  /** Whether broker data may be sent here: a custom connection on this computer. Only the server says so; false when it does not. */
  privateOk: boolean;
  models: PickerModel[];
  /** Null when the server sent no block. */
  list: ModelList | null;
}

export interface Pick {
  route: string;
  model: string;
  fallback: boolean;
}

export type ShownPick = Pick & { badge: Record<string, string>; cost: string; issue: string | null };

export interface PickerView {
  roles: string[];
  routes: PickerRoute[];
  picks: Record<string, ShownPick | null>;
  judgeOtherFamily: boolean;
  analystFamily: string;
  conflict: string | null;
  customToolsNote: string;
  problem: string | null;
}

export interface OptionGroup {
  label: string;
  options: { value: string; text: string; disabled: boolean }[];
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown): string | null => (typeof v === 'string' ? v : null);
const nonEmpty = (v: unknown): string | null => (typeof v === 'string' && v ? v : null);

const LIST_SOURCES: readonly unknown[] = ['detected', 'bundled', 'built-in'];
const isSource = (v: unknown): v is ModelList['source'] => LIST_SOURCES.includes(v);
const isCount = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v >= 0;

function readList(v: unknown): ModelList | null {
  if (!isObject(v)) return null;
  const { source, at, stale, error, shown, total } = v;
  if (!isSource(source) || (at !== null && typeof at !== 'string') || typeof stale !== 'boolean') return null;
  if ((error !== null && typeof error !== 'string') || !isCount(shown) || !isCount(total)) return null;
  return { source, at, stale, error, shown, total };
}

function readModel(m: unknown): PickerModel | null {
  if (!isObject(m)) return null;
  const { model, label, cost, family, family_name: familyName, line, source = 'built-in', group = 'chat' } = m;
  if (typeof model !== 'string' || !model || typeof family !== 'string') return null;
  if (!isSource(source) || (group !== 'chat' && group !== 'other')) return null;
  return { model, label: str(label) || model, cost: str(cost) ?? 'unknown', family, familyName: str(familyName) || family, line: str(line) ?? '', source, group };
}

/** The model ids a person typed for an other API (`typed_ids`), on the route object or in its `custom` block. Undefined when the server sent none, null when it is not a list of strings. */
export function readTypedIds(route: Record<string, unknown>): string[] | null | undefined {
  const v = route.typed_ids !== undefined ? route.typed_ids : isObject(route.custom) ? route.custom.typed_ids : undefined;
  if (v === undefined) return undefined;
  return Array.isArray(v) && v.every((id) => typeof id === 'string') ? (v as string[]) : null;
}

function readRoute(r: unknown): PickerRoute | null {
  if (!isObject(r) || typeof r.route !== 'string' || !r.route || typeof r.usable !== 'boolean' || !Array.isArray(r.models)) return null;
  const models: PickerModel[] = [];
  for (const m of r.models) {
    const one = readModel(m);
    if (!one) return null;
    models.push(one);
  }
  const kind = r.kind === 'agent' || r.kind === 'custom' ? r.kind : 'api';
  const list = r.list === undefined ? null : readList(r.list);
  if (r.list !== undefined && !list) return null;
  if (kind === 'custom' && readTypedIds(r) === null) return null;
  return { route: r.route, label: str(r.label) || r.route, kind, usable: r.usable, state: str(r.state) ?? '', reason: str(r.reason) ?? '', privateOk: r.private_ok === true, models, list };
}

function readPick(p: unknown): ShownPick | null | undefined {
  if (p === null) return null;
  if (!isObject(p) || typeof p.route !== 'string' || typeof p.model !== 'string' || !p.route || !p.model) return undefined;
  const badge: Record<string, string> = {};
  if (isObject(p.badge)) for (const [k, v] of Object.entries(p.badge)) if (typeof v === 'string') badge[k] = v;
  return { route: p.route, model: p.model, fallback: p.fallback !== false, badge, cost: str(p.cost) ?? '', issue: nonEmpty(p.issue) };
}

/** The `models_picker` data from `GET /api/models/picker`. Null when it is not that shape. */
export function readPicker(body: unknown): PickerView | null {
  if (!isObject(body) || !Array.isArray(body.roles) || !Array.isArray(body.routes) || !isObject(body.picks)) return null;
  if (!body.roles.every((r) => typeof r === 'string') || typeof body.judge_other_family !== 'boolean') return null;
  const routes: PickerRoute[] = [];
  for (const r of body.routes) {
    const one = readRoute(r);
    if (!one) return null;
    routes.push(one);
  }
  const roles = body.roles as string[];
  const picks: Record<string, ShownPick | null> = {};
  for (const role of roles) {
    const one = readPick(body.picks[role] ?? null);
    if (one === undefined) return null;
    picks[role] = one;
  }
  return {
    roles,
    routes,
    picks,
    judgeOtherFamily: body.judge_other_family,
    analystFamily: str(body.analyst_family) ?? '',
    conflict: nonEmpty(body.conflict),
    customToolsNote: str(body.custom_tools_note) ?? '',
    problem: nonEmpty(body.problem),
  };
}

// ---- options ---------------------------------------------------------------------------------------------------------------------------

/** One select value for a (route, model). Neither part holds a space, so the first space splits them. */
export const optionValue = (route: string, model: string): string => `${route} ${model}`;

export function parseOptionValue(value: string): { route: string; model: string } | null {
  const at = value.indexOf(' ');
  if (at <= 0 || at === value.length - 1) return null;
  return { route: value.slice(0, at), model: value.slice(at + 1) };
}

/** The listed model of a pick, or null when the id was typed (a model the curated list does not know). */
export function findModel(v: PickerView, p: Pick | null): { route: PickerRoute; model: PickerModel } | null {
  if (!p) return null;
  const route = v.routes.find((r) => r.route === p.route);
  const model = route?.models.find((m) => m.model === p.model);
  return route && model ? { route, model } : null;
}

const KNOWN = (family: string): boolean => family !== '' && family !== 'unknown';

/** The select's groups for a role: one per (route, family), in the route order the server sent, usable routes only. While the judge rule
 * is on, a judge option of the analysts' family is disabled and says so. The models that are not for chat come last, one group per
 * route, and only when `showOther` asks for them; `keep` (the value now chosen) is offered either way. */
export function optionGroups(v: PickerView, role: string, opts: { showOther?: boolean; keep?: string } = {}): OptionGroup[] {
  const chat: OptionGroup[] = [];
  const other: OptionGroup[] = [];
  for (const r of v.routes) {
    if (!r.usable) continue;
    const byFamily = new Map<string, OptionGroup>();
    let rest: OptionGroup | undefined;
    for (const m of r.models) {
      const value = optionValue(r.route, m.model);
      let group: OptionGroup | undefined;
      if (m.group === 'other') {
        if (!opts.showOther && opts.keep !== value) continue;
        if (!rest) other.push((rest = { label: `${OTHER_GROUP} · via ${r.label}`, options: [] }));
        group = rest;
      } else {
        group = byFamily.get(m.family);
        if (!group) {
          group = { label: `${m.familyName} · via ${r.label}`, options: [] };
          byFamily.set(m.family, group);
          chat.push(group);
        }
      }
      const same = role === 'judge' && v.judgeOtherFamily && KNOWN(v.analystFamily) && m.family === v.analystFamily;
      group.options.push({ value, text: `${m.label} · ${m.cost}${same ? ` ${SAME_FAMILY_SUFFIX}` : ''}`, disabled: same });
    }
  }
  return [...chat, ...other];
}

/** How many models the folded group holds. */
export function otherCount(v: PickerView): number {
  return v.routes.reduce((n, r) => n + (r.usable ? r.models.filter((m) => m.group === 'other').length : 0), 0);
}

// ---- the lists --------------------------------------------------------------------------------------------------------------------------

/** "just now", "5 min ago", "3 h ago", "4 d ago"; '' when `at` is not a time. */
export function relativeTime(at: string | null, now = Date.now()): string {
  const then = at === null ? Number.NaN : Date.parse(at);
  if (Number.isNaN(then)) return '';
  const minutes = Math.floor((now - then) / 60_000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.floor(hours / 24)} d ago`;
}

const NOT_LISTABLE: Record<string, string> = { 'claude-code': 'Claude Code cannot list its models', 'gemini-cli': 'Gemini CLI cannot list its models' };

/** What a route's menu is made of, in one line. After a failed attempt the server's `at` is that attempt's time, so it is worded so. */
export function listStatus(r: PickerRoute, now = Date.now()): string {
  const l = r.list;
  if (!l) return '';
  const ago = relativeTime(l.at, now);
  const builtIn = r.kind === 'custom' ? 'built-in: the ids you typed' : 'built-in list';
  let from: string;
  if (l.error !== null) from = l.source === 'built-in' ? `${l.error} (${builtIn})` : `${l.error}${ago ? `, tried ${ago}` : ''} (showing the last list read)`;
  else if (l.source === 'detected') from = ago ? `detected ${ago}` : 'detected';
  else if (l.source === 'bundled') from = `the list bundled with Codex${ago ? `, read ${ago}` : ''}`;
  else from = NOT_LISTABLE[r.route] ? `${builtIn} (${NOT_LISTABLE[r.route]})` : builtIn;
  const count = l.total > l.shown ? `showing ${l.shown} of ${l.total}` : l.source === 'built-in' ? '' : `showing ${l.shown}`;
  return count ? `${from} · ${count}` : from;
}

/** The routes whose list the server calls old or missing. */
export function staleRoutes(v: PickerView): string[] {
  return v.routes.filter((r) => r.usable && r.list?.stale === true).map((r) => r.route).slice(0, REFRESH_ROUTES_MAX);
}

/** The state of the refresh job: what `GET /api/models/refresh` answers. `problem` is why a finished job gave no lists. */
export function readRefresh(body: unknown): { state: 'idle' | 'running' | 'done' | 'failed'; problem: string } | null {
  if (!isObject(body) || (body.state !== 'idle' && body.state !== 'running' && body.state !== 'done' && body.state !== 'failed')) return null;
  const result = isObject(body.result) ? body.result : null;
  let problem = '';
  if (result?.ok === false) {
    const hint = nonEmpty(result.hint);
    problem = `the lists could not be refreshed: ${nonEmpty(result.error) ?? 'no reason given'}${hint ? ` (${hint})` : ''}`;
  }
  return { state: body.state, problem };
}

/** The family of a pick: the listed model's own, or, for a typed id the list does not know, the one the id's name gives by Python's rules (`families.ts`). */
export function pickFamily(v: PickerView, p: Pick): { family: string; name: string } {
  const found = findModel(v, p);
  return found ? { family: found.model.family, name: found.model.familyName } : familyOfPick(p.route, p.model);
}

/** The family name the analysts will use: the specialist pick's family, or the server's family for the Automatic chain. */
export function analystFamily(v: PickerView, picks: Record<string, Pick | null>): { family: string; name: string } {
  if (picks.specialist) return pickFamily(v, picks.specialist);
  const name = v.routes.flatMap((r) => r.models).find((m) => m.family === v.analystFamily)?.familyName;
  return { family: v.analystFamily, name: name ?? v.analystFamily };
}

/** The refusal the server would give, shown first so the person sees why Save is off. Null when there is none. */
export function judgeConflict(v: PickerView, picks: Record<string, Pick | null>): string | null {
  if (!v.judgeOtherFamily) return null;
  const judge = picks.judge ? pickFamily(v, picks.judge) : null;
  if (!judge || !KNOWN(judge.family)) return null;
  const analysts = analystFamily(v, picks);
  if (!KNOWN(analysts.family) || analysts.family !== judge.family) return null;
  const name = analysts.name || judge.name;
  return `While "Judge from another family" is on, the judge must come from another family than the analysts: both are ${name}. Pick a judge of another family, or switch that setting off.`;
}

/** Spec 3.2: while the judge rule is off, a judge and analysts of one known family are allowed, and the page says so in plain words (so the person knows why turning the rule on would be refused). Null when there is nothing to say. */
export function sameFamilyNote(v: PickerView, picks: Record<string, Pick | null>): string | null {
  if (v.judgeOtherFamily || !picks.judge) return null;
  const judge = pickFamily(v, picks.judge);
  if (!KNOWN(judge.family)) return null;
  const analysts = analystFamily(v, picks);
  if (!KNOWN(analysts.family) || analysts.family !== judge.family) return null;
  return `judge and analysts are both ${analysts.name || judge.name}`;
}

/** The `PUT /api/models/picks` body: all three roles, each a pick or null (Automatic). Only route, model and fallback are sent. */
export function picksBody(picks: Record<string, Pick | null>): { specialist: Pick | null; judge: Pick | null; chat: Pick | null } {
  const one = (p: Pick | null | undefined): Pick | null => (p ? { route: p.route, model: p.model, fallback: p.fallback } : null);
  return { specialist: one(picks.specialist), judge: one(picks.judge), chat: one(picks.chat) };
}
