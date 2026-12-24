import { readBadge, type ModelBadge } from './chat';

/** The Connections view's data and wording, with no DOM. Nothing here holds a key, a token or a broker value: the server says "connected", "set" or "not set", and every reader copies only the fields named
 * here, so a field the server should not have sent (a planted `key` or `token`) goes no further. Everything the server says is untrusted text: the views draw it with `textContent` only. */

export type ProviderState = 'connected' | 'off' | 'needs_key';
export type AgentState = 'connected' | 'ready' | 'needs_check' | 'not_detected' | 'not_supported';
export type ConnectWay = 'oauth' | 'key';

const PROVIDER_STATES: readonly string[] = ['connected', 'off', 'needs_key'];
const AGENT_STATES: readonly string[] = ['connected', 'ready', 'needs_check', 'not_detected', 'not_supported'];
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
}

export interface OtherConn {
  name: string;
  label: string;
  state: AgentState;
  reason: string;
}

export interface ConnectionsData {
  chatModel: ModelBadge | null;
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

function readAgent(v: unknown): AgentConn | null {
  if (!isObject(v) || typeof v.name !== 'string' || !v.name || typeof v.state !== 'string' || !AGENT_STATES.includes(v.state)) return null;
  return {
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
