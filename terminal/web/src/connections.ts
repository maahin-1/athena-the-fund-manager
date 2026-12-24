import { readBadge, type ModelBadge } from './chat';
import { readTypedIds } from './modelpicker';

/** The Connections view's data and wording, with no DOM. Nothing here holds a key, a token or a broker value: the server says "connected", "set" or "not set", and every reader copies only the fields named
 * here, so a field the server should not have sent (a planted `key` or `token`) goes no further. Everything the server says is untrusted text: the views draw it with `textContent` only. */

export type ProviderState = 'connected' | 'off' | 'needs_key';
export type AgentState = 'connected' | 'ready' | 'needs_check' | 'needs_ack' | 'not_detected' | 'not_supported';
export type ProbeResult = 'read' | 'blocked' | 'did_not_try' | 'failed';
export type ConnectWay = 'oauth' | 'key';

const PROVIDER_STATES: readonly string[] = ['connected', 'off', 'needs_key'];
const AGENT_STATES: readonly string[] = ['connected', 'ready', 'needs_check', 'needs_ack', 'not_detected', 'not_supported'];
const PROBE_RESULTS: readonly string[] = ['read', 'blocked', 'did_not_try', 'failed'];
const WAYS: readonly string[] = ['oauth', 'key'];

/** A model the person can use now. */
export interface UsableModel {
  model: string;
  line: string;
  family: string;
  familyName: string;
}

export interface ProviderConn {
  name: string;
  label: string;
  state: ProviderState;
  connect: ConnectWay[];
  /** Where to get a key, as text. */
  keyHint: string;
  models: UsableModel[];
}

export interface AgentConn {
  name: string;
  label: string;
  state: AgentState;
  reason: string;
  /** What to install, when the state is `not_detected`. */
  install: string;
  found: boolean;
  supported: boolean;
  enabled: boolean;
  chosen: boolean;
  /** Whether the server can open this agent's own sign-in. The Sign in button is shown only when it says so. */
  canSignIn: boolean;
  models: UsableModel[];
  /** An agent whose own tools cannot be switched off (Codex, Gemini CLI): it has a warning to accept and is used only where it is picked. */
  contained: boolean;
  /** Whether the server holds an acceptance of the warning's present version. */
  acknowledged: boolean;
  ackText: string;
  ackVersion: string;
  /** Null when the agent cannot say. */
  signedIn: boolean | null;
  signInNote: string;
  /** The last sandbox probe of a checked agent: information only. */
  probe: { result: ProbeResult; at: string } | null;
  version: string;
}

export interface OtherConn {
  name: string;
  label: string;
  state: AgentState;
  reason: string;
}

export interface ConnectionsData {
  chatModel: ModelBadge | null;
  /** Why the chat has no model when one is set up (a fixed line from the server), or null. */
  chatNote: string | null;
  providers: ProviderConn[];
  agents: AgentConn[];
  others: OtherConn[];
  notes: string[];
  warning: string | null;
  /** Why a key or settings file could not be read (a fixed line from the server), or null. */
  problem: string | null;
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown, fallback = ''): string => (typeof v === 'string' ? v : fallback);
const textOrNull = (v: unknown): string | null => (typeof v === 'string' && v ? v : null);

function readModels(v: unknown): UsableModel[] {
  if (!Array.isArray(v)) return [];
  const out: UsableModel[] = [];
  for (const m of v) {
    if (!isObject(m) || typeof m.model !== 'string' || !m.model) continue;
    out.push({ model: m.model, line: str(m.line, 'Unknown'), family: str(m.family, 'unknown'), familyName: str(m.family_name, 'Unknown') });
  }
  return out;
}

function readProvider(v: unknown): ProviderConn | null {
  if (!isObject(v) || typeof v.name !== 'string' || !v.name || typeof v.state !== 'string' || !PROVIDER_STATES.includes(v.state)) return null;
  const connect = Array.isArray(v.connect) ? v.connect.filter((w): w is ConnectWay => typeof w === 'string' && WAYS.includes(w)) : [];
  return { name: v.name, label: str(v.label, v.name), state: v.state as ProviderState, connect, keyHint: str(v.key_hint), models: readModels(v.models) };
}

/** The fields of a contained agent. A row without them reads as none; one with a field of another type is not a row this page knows. */
function readContained(v: Record<string, unknown>): Pick<AgentConn, 'contained' | 'acknowledged' | 'ackText' | 'ackVersion' | 'signedIn' | 'signInNote' | 'probe' | 'version'> | null {
  const { contained = false, acknowledged = false, ack_text: ackText = '', ack_version: ackVersion = '', signed_in: signedIn = null, sign_in_note: signInNote = '', probe = null, version = '' } = v;
  if (typeof contained !== 'boolean' || typeof acknowledged !== 'boolean' || (signedIn !== null && typeof signedIn !== 'boolean')) return null;
  if (typeof ackText !== 'string' || typeof ackVersion !== 'string' || typeof signInNote !== 'string' || typeof version !== 'string') return null;
  let seen: AgentConn['probe'] = null;
  if (probe !== null) {
    if (!isObject(probe) || typeof probe.result !== 'string' || !PROBE_RESULTS.includes(probe.result) || typeof probe.at !== 'string') return null;
    seen = { result: probe.result as ProbeResult, at: probe.at };
  }
  return { contained, acknowledged, ackText, ackVersion, signedIn, signInNote, probe: seen, version };
}

function readAgent(v: unknown): AgentConn | null {
  if (!isObject(v) || typeof v.name !== 'string' || !v.name || typeof v.state !== 'string' || !AGENT_STATES.includes(v.state)) return null;
  const own = readContained(v);
  if (!own) return null;
  return {
    ...own,
    name: v.name,
    label: str(v.label, v.name),
    state: v.state as AgentState,
    reason: str(v.reason),
    install: str(v.install),
    found: v.found === true,
    supported: v.supported === true,
    enabled: v.enabled === true,
    chosen: v.chosen === true,
    canSignIn: v.can_sign_in === true,
    models: readModels(v.models),
  };
}

function readOther(v: unknown): OtherConn | null {
  if (!isObject(v) || typeof v.name !== 'string' || !v.name || typeof v.state !== 'string' || !AGENT_STATES.includes(v.state)) return null;
  return { name: v.name, label: str(v.label, v.name), state: v.state as AgentState, reason: str(v.reason) };
}

/** What `GET /api/connections` answers. Null when it is not that shape, or when any provider, agent or other tool names a state this page does not know. */
export function readConnections(body: unknown): ConnectionsData | null {
  if (!isObject(body) || !Array.isArray(body.providers) || !Array.isArray(body.agents)) return null;
  const providers: ProviderConn[] = [];
  for (const raw of body.providers) {
    const p = readProvider(raw);
    if (!p) return null;
    providers.push(p);
  }
  const agents: AgentConn[] = [];
  for (const raw of body.agents) {
    const a = readAgent(raw);
    if (!a) return null;
    agents.push(a);
  }
  const others: OtherConn[] = [];
  for (const raw of Array.isArray(body.others) ? body.others : []) {
    const o = readOther(raw);
    if (!o) return null;
    others.push(o);
  }
  return {
    chatModel: readBadge(body.chat_model),
    chatNote: textOrNull(body.chat_note),
    providers,
    agents,
    others,
    notes: Array.isArray(body.notes) ? body.notes.filter((n): n is string => typeof n === 'string') : [],
    warning: textOrNull(body.warning),
    problem: textOrNull(body.settings_problem),
  };
}

const LABELS: Record<ProviderState | AgentState, string> = {
  connected: 'connected',
  off: 'switched off',
  needs_key: 'needs a key',
  ready: 'ready to switch on',
  needs_check: 'installed: sign in, then Check',
  needs_ack: 'read and accept the warning',
  not_detected: 'not detected',
  not_supported: 'not supported',
};

export function stateLabel(state: ProviderState | AgentState): string {
  return LABELS[state];
}

// ---- the broker guide ------------------------------------------------------------------------------------------------------------------

export interface BrokerSetting {
  name: string;
  set: boolean;
}

export interface BrokerEntry {
  key: string;
  name: string;
  settings: BrokerSetting[];
  docsChecked: boolean;
  liveTested: boolean;
  notes: string;
}

export interface BrokerGuide {
  configured: string | null;
  mode: string;
  brokers: BrokerEntry[];
  steps: string[];
}

function readBroker(v: unknown): BrokerEntry | null {
  if (!isObject(v) || typeof v.key !== 'string' || !v.key || typeof v.name !== 'string') return null;
  const settings: BrokerSetting[] = [];
  for (const s of Array.isArray(v.settings) ? v.settings : []) {
    if (!isObject(s) || typeof s.name !== 'string' || !s.name) continue;
    settings.push({ name: s.name, set: s.set === true }); // a boolean only: anything else, a value included, reads as not set and is not carried
  }
  return { key: v.key, name: v.name, settings, docsChecked: v.docs_checked === true, liveTested: v.live_tested === true, notes: str(v.notes) };
}

/** What `GET /api/brokers/guide` answers: each broker and the names of the settings it needs, each only "set" or "not set". Null when it is not that shape. */
export function readBrokerGuide(body: unknown): BrokerGuide | null {
  if (!isObject(body) || !Array.isArray(body.brokers)) return null;
  const brokers: BrokerEntry[] = [];
  for (const raw of body.brokers) {
    const b = readBroker(raw);
    if (!b) return null;
    brokers.push(b);
  }
  return {
    configured: textOrNull(body.configured),
    mode: str(body.mode, 'unknown'),
    brokers,
    steps: Array.isArray(body.steps) ? body.steps.filter((s): s is string => typeof s === 'string') : [],
  };
}

/** The keys of `athena.brokers.registry.BROKERS`, in its order. A test keeps the two equal. */
export const BROKER_KEYS: readonly string[] = ['paper', 'groww', 'zerodha', 'angelone', 'icici', 'upstox', 'dhan'];

/** The command a person can copy to check one broker's setup, for a key from `BROKER_KEYS` only. Nothing the server sent is put into it. */
export function checkCommand(key: string): string | null {
  return typeof key === 'string' && BROKER_KEYS.includes(key) ? `python -m athena.brokers check --broker ${key}` : null;
}

// ---- other OpenAI-compatible APIs and the coding-tools note ----------------------------------------------------------------------------------

/** One API the person added. The key is only ever "set" or "not set": the server never sends it and the page never asks. */
export interface CustomConn {
  id: string;
  label: string;
  baseUrl: string;
  models: string[];
  key: 'set' | 'not set';
  /** How many models the server listed itself, when it did: `models` then does not hold the typed ids. */
  listed?: number;
  /** The ids as the person typed them, when the server sent any. */
  typedIds?: string[];
}

/** What the Connections view says about other coding tools when the server sent no note of its own. Design section 3.7. */
export const OTHER_TOOLS_TITLE = 'Other coding tools (opencode, any command-line tool)';
export const OTHER_TOOLS_NOTE =
  'Not supported: Athena cannot check that such a tool’s own tools (files, shell, network) are switched off. Use that vendor’s API above instead, or use Athena from that tool through MCP (docs/agents.md).';

/** The fixed refusals of design section 6. The server's own refusal (the same text) is authoritative; these only spare a round trip. */
export const REFUSE = {
  scheme: 'A base URL starts with https://, or http://127.0.0.1 or http://localhost for a program on this computer.',
  credentials: 'A base URL cannot hold a user name, password, ?query or #fragment. Put the key in the key field.',
  private: 'This address is on a private network. Use this computer (127.0.0.1 or localhost) or a public https address.',
  ipv6: 'An IPv6 address cannot be used yet; use a host name.',
  longUrl: 'A base URL is at most 200 ASCII characters with no spaces.',
  badId: 'A name is 1 to 24 lowercase letters, digits and -, starting with a letter.',
  clash: 'That name belongs to a built-in provider or coding agent.',
  label: 'A label is 1 to 40 characters with no control characters.',
  modelId: 'A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit.',
  modelCount: 'A connection lists 1 to 8 model ids.',
  tooMany: 'At most 4 other APIs can be added.',
} as const;

/** The limits of design section 5.2 (Python `custom.py` is the source; a test on the Rust side keeps its twin equal). */
export const CUSTOM_LIMITS = { idMax: 24, labelMax: 40, baseUrlMax: 200, modelsMax: 8, connectionsMax: 4, modelIdMax: 100 } as const;

const CUSTOM_ID = /^[a-z][a-z0-9-]{0,23}$/;
const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._:/[\]-]{0,99}$/;
const BUILT_IN_NAMES: readonly string[] = ['openrouter', 'nvidia', 'openai', 'claude-code', 'codex', 'gemini-cli'];
const PRIVATE_SUFFIXES: readonly string[] = ['.localhost', '.local', '.internal', '.lan', '.home.arpa', '.intranet'];

/** The refusal for a custom name, or null when it is fine. */
export function customIdProblem(id: string): string | null {
  if (!CUSTOM_ID.test(id)) return REFUSE.badId;
  if (BUILT_IN_NAMES.includes(id)) return REFUSE.clash;
  return null;
}

function readCustomConn(v: unknown): CustomConn | null {
  if (!isObject(v) || v.kind !== 'custom' || typeof v.route !== 'string' || !v.route.startsWith('custom:')) return null;
  const id = v.route.slice('custom:'.length);
  if (!CUSTOM_ID.test(id) || typeof v.base_url !== 'string' || !v.base_url) return null;
  const typed = readTypedIds(v);
  if (typed === null) return null;
  const models: string[] = [];
  let listed = 0;
  for (const m of Array.isArray(v.models) ? v.models : []) {
    if (!isObject(m) || typeof m.model !== 'string' || !m.model) continue;
    if (m.source === 'detected' || m.source === 'bundled') listed++; // the server's own list, which the typed ids are not part of
    else models.push(m.model);
  }
  // Only the exact word "set" reads as set; anything else, a key value included, is dropped and reads as "not set".
  return { id, label: str(v.label, id), baseUrl: v.base_url, models, key: v.key === 'set' ? 'set' : 'not set', ...(listed ? { listed } : {}), ...(typed?.length ? { typedIds: [...typed] } : {}) };
}

/** Whether an other API in the view carries `typed_ids` of another type: the page then says it cannot read the view, rather than drop the row unsaid. */
export function typedIdsUnreadable(view: unknown): boolean {
  if (!isObject(view) || !Array.isArray(view.routes)) return false;
  return view.routes.some((r) => isObject(r) && r.kind === 'custom' && readTypedIds(r) === null);
}

/** The other APIs in what `GET /api/models/picker` answers. Malformed rows are skipped, and no field but those of `CustomConn` is copied. */
export function readCustomConns(view: unknown): CustomConn[] {
  if (!isObject(view) || !Array.isArray(view.routes)) return [];
  const out: CustomConn[] = [];
  for (const raw of view.routes) {
    const c = readCustomConn(raw);
    if (c) out.push(c);
  }
  return out;
}

/** The server's words about other coding tools (`custom_tools_note`, or a string or `{reason}` under `other_tools`), else the fixed text. */
export function readOtherToolsNote(view: unknown): string {
  if (isObject(view)) {
    const own = view.custom_tools_note ?? view.other_tools;
    if (typeof own === 'string' && own) return own;
    if (isObject(own) && typeof own.reason === 'string' && own.reason) return own.reason;
  }
  return OTHER_TOOLS_NOTE;
}

const IPV4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;

/** Whether a dotted-quad host is one the server would refuse (private, loopback other than 127.0.0.1, link-local, shared, test, multicast, reserved or unspecified). */
function privateIpv4(host: string): boolean {
  const m = IPV4.exec(host);
  if (!m) return false;
  const [a, b, c] = [Number(m[1]), Number(m[2]), Number(m[3])];
  if ([a, b, c, Number(m[4])].some((n) => n > 255)) return false;
  if (host === '127.0.0.1') return false;
  return (
    a === 0 || a === 10 || a === 127 || a >= 224 ||
    (a === 100 && b >= 64 && b <= 127) ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168) ||
    (a === 192 && b === 0 && (c === 0 || c === 2)) ||
    (a === 198 && (b === 18 || b === 19)) ||
    (a === 198 && b === 51 && c === 100) ||
    (a === 203 && b === 0 && c === 113)
  );
}

/** The refusal for a base URL, or null. A shape check of design section 3.6 only: the server also resolves names and decides. Never repeats the URL. */
function baseUrlProblem(url: string): string | null {
  if (url.length < 1 || url.length > CUSTOM_LIMITS.baseUrlMax || !/^[\x21-\x7e]+$/.test(url)) return REFUSE.longUrl;
  if (/[@?#]/.test(url)) return REFUSE.credentials;
  if (url.includes('[')) return REFUSE.ipv6;
  const m = /^(https?):\/\/([^/\\]*)(?:[/].*)?$/i.exec(url);
  if (!m) return REFUSE.scheme;
  const https = m[1]!.toLowerCase() === 'https';
  const authority = m[2]!;
  const port = authority.lastIndexOf(':');
  const host = (port >= 0 ? authority.slice(0, port) : authority).toLowerCase();
  if (!host || (port >= 0 && !/^\d{1,5}$/.test(authority.slice(port + 1)))) return REFUSE.scheme;
  if (privateIpv4(host) || PRIVATE_SUFFIXES.some((s) => host.endsWith(s))) return REFUSE.private;
  if (!https && host !== '127.0.0.1' && host !== 'localhost') return REFUSE.scheme;
  return null;
}

/**
 * The body of `PUT /api/models/custom/:id` from the form's three text fields, or the section 6 refusal text when the page can already tell. Nothing is sent for a refusal.
 * The model ids are the comma-separated text, trimmed, with empty pieces dropped.
 */
export function customBody(label: string, baseUrl: string, modelsText: string): { label: string; base_url: string; models: string[] } | string {
  const l = label.trim();
  if (l.length < 1 || l.length > CUSTOM_LIMITS.labelMax || /[\x00-\x1f\x7f]/.test(l)) return REFUSE.label;
  const url = baseUrl.trim();
  const urlProblem = baseUrlProblem(url);
  if (urlProblem) return urlProblem;
  const models = modelsText.split(',').map((s) => s.trim()).filter(Boolean);
  if (models.length < 1 || models.length > CUSTOM_LIMITS.modelsMax) return REFUSE.modelCount;
  if (!models.every((m) => MODEL_ID.test(m))) return REFUSE.modelId;
  return { label: l, base_url: url, models };
}
