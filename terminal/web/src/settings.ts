/** The settings area's data and wording, with no DOM. Nothing here holds a key: the server only ever says "set" or "not set". */

import type { PickerView } from './modelpicker';

/** The Python text (`athena.agent.t_status.SUBSCRIPTION_WARNING`); a test keeps the two equal. */
export const SUBSCRIPTION_WARNING = "Using a subscription this way may breach the vendor's terms and can get your account limited.";
export const BROKER_TOOLS_NOTICE = 'Broker tools send your funds, holdings and orders to the model provider you chose. Free model tiers may keep or learn from what you send.';
/** What the free-models switch covers: with broker tools on, a private turn leaves these out unless the switch is on (`FREE_SUFFIX` and `FREE_PROVIDERS` in `athena/llm/router.py`). */
export const FREE_TIER_PROVIDERS: readonly string[] = ['openrouter', 'nvidia'];
export const FREE_MODELS_NOTICE = "Let the chat use free model tiers while broker tools are on: OpenRouter's free models and NVIDIA's free catalogue. They may keep or learn from what you send.";
export const NO_PRIVATE_ROUTE = 'With free models left out, no model is set up to receive broker data: the chat would say that no model is set up. Add an OpenAI key or a coding agent, or allow free models.';
export const CHECK_NOTICE = "Check sends one prompt to this coding agent, on your own subscription or account, and uses some of its allowance.";
export const JUDGE_LABEL = 'Ask a judge from another model family than the analysts, when one is set up';

/** The coding agents whose own tools cannot be switched off (`models::CONTAINED_AGENTS` in Rust). Broker data is never sent to one. */
export const CONTAINED_AGENTS: readonly string[] = ['codex', 'gemini-cli'];

export interface ProviderRow {
  name: string;
  key: 'set' | 'not set';
  enabled: boolean;
}

export interface AgentRow {
  name: string;
  found: boolean;
  supported: boolean;
  reason: string;
  enabled: boolean;
  chosen: boolean;
  check: string;
}

export interface ModelsStatus {
  providers: ProviderRow[];
  order: string[];
  /** Whether an order is saved. When false, `order` is the router's built-in order and a save sends none. */
  orderSaved: boolean;
  agents: AgentRow[];
  warning: string | null;
  judgeOtherFamily: boolean;
  judgeNote: string | null;
  settingsProblem: string | null;
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const text = (v: unknown): string | null => (typeof v === 'string' && v ? v : null);

/** The `models_status` data the server sends at `/api/models/status`. Null when it is not that shape. */
export function readStatus(body: unknown): ModelsStatus | null {
  if (!isObject(body) || !Array.isArray(body.providers) || !Array.isArray(body.agents) || !Array.isArray(body.order)) return null;
  const providers: ProviderRow[] = [];
  for (const p of body.providers) {
    if (!isObject(p) || typeof p.name !== 'string' || (p.key !== 'set' && p.key !== 'not set')) return null;
    providers.push({ name: p.name, key: p.key, enabled: p.enabled !== false });
  }
  const agents: AgentRow[] = [];
  for (const a of body.agents) {
    if (!isObject(a) || typeof a.name !== 'string') return null;
    agents.push({
      name: a.name,
      found: a.found === true,
      supported: a.supported === true,
      reason: typeof a.reason === 'string' ? a.reason : '',
      enabled: a.enabled === true,
      chosen: a.chosen === true,
      check: typeof a.check === 'string' ? a.check : 'not checked',
    });
  }
  return {
    providers,
    order: body.order.filter((n): n is string => typeof n === 'string'),
    orderSaved: body.order_saved === true,
    agents,
    warning: text(body.warning),
    judgeOtherFamily: body.judge_other_family === true,
    judgeNote: text(body.judge_note),
    settingsProblem: text(body.settings_problem),
  };
}

/** May this agent be switched on? It must be installed and one this program can lock down. `why` says what stops it. */
export function canEnableAgent(a: AgentRow): { ok: boolean; why: string } {
  if (!a.supported) return { ok: false, why: a.reason || 'this program cannot use this coding agent safely' };
  if (!a.found) return { ok: false, why: 'not found on this computer; install it and sign in' };
  return { ok: true, why: '' };
}

/** The model providers that would receive broker data if broker tools were on: each provider with a key that is switched on, and the coding agent that is switched on and chosen (never a contained one). Unless free models are allowed, OpenRouter
 * (its models for the chat are the free ones) and NVIDIA (its catalogue is a free tier) are left out. A custom connection is named by its label when it is the chat pick and
 * the server marks it as on this computer (`privateOk`); a remote one is left out of broker data chat by the server, so it is not named (spec 3.6). */
export function brokerDataRecipients(s: ModelsStatus, allowFree = false, picker: PickerView | null = null): string[] {
  const keyed = s.providers.filter((p) => p.key === 'set' && p.enabled && (allowFree || !FREE_TIER_PROVIDERS.includes(p.name))).map((p) => p.name);
  const agents = s.agents.filter((a) => a.enabled && a.chosen && !CONTAINED_AGENTS.includes(a.name)).map((a) => a.name);
  const pick = picker?.picks.chat ?? null;
  const route = pick && pick.route.startsWith('custom:') ? picker?.routes.find((r) => r.route === pick.route) : undefined;
  const custom = route && route.kind === 'custom' && route.usable && route.privateOk ? [route.label] : [];
  return [...keyed, ...agents, ...custom];
}

export interface SettingsForm {
  enabled: Record<string, boolean>; // providers and coding agents
  order: string[];
  agent: string | null;
  judgeOtherFamily: boolean;
  acknowledged: boolean; // the warning's box
}

/** The form the status describes, to change one thing in and save. With no saved order it holds none (an empty list), so the router's built-in order stays in force until a person moves a provider.
 * It holds no contained agent's switch: the server reads `enable=codex` as a new switch-on and refuses it without a current acknowledgement, so only a switch the person changes is added. A contained agent is never `agent`. */
export function formOf(s: ModelsStatus, acknowledged: boolean): SettingsForm {
  const enabled: Record<string, boolean> = {};
  const agents = s.agents.filter((a) => !CONTAINED_AGENTS.includes(a.name));
  for (const p of s.providers) enabled[p.name] = p.enabled;
  for (const a of agents) enabled[a.name] = a.enabled;
  return { enabled, order: s.orderSaved ? [...s.order] : [], agent: agents.find((a) => a.chosen)?.name ?? null, judgeOtherFamily: s.judgeOtherFamily, acknowledged };
}

/** The body of `PUT /api/models/settings`. `acknowledged` is in it only when a coding agent is switched on and the box is ticked. */
export function settingsBody(form: SettingsForm, agentNames: readonly string[]): Record<string, unknown> {
  const agentOn = agentNames.some((n) => form.enabled[n] === true);
  return {
    enabled: form.enabled,
    order: form.order,
    agent: form.agent,
    judge_other_family: form.judgeOtherFamily,
    ...(agentOn && form.acknowledged ? { acknowledged: true } : {}),
  };
}

/** The state of the agent check: what `GET /api/models/check` answers. */
export interface CheckStatus {
  state: 'idle' | 'running' | 'done' | 'failed';
  agent: string | null;
  seconds: number;
  /** One line for the person: the result of a finished check, or why it failed. */
  line: string;
  passed: boolean;
}

export function readCheck(body: unknown): CheckStatus | null {
  if (!isObject(body) || (body.state !== 'idle' && body.state !== 'running' && body.state !== 'done' && body.state !== 'failed')) return null;
  const result = isObject(body.result) ? body.result : null;
  let line = '';
  let passed = false;
  if (result?.ok === true && isObject(result.data)) {
    passed = true;
    const version = text(result.data.version);
    line = `passed${version ? ` (${version})` : ''}${text(result.data.reason) ? `: ${text(result.data.reason)}` : ''}`;
  } else if (result) {
    line = `failed: ${text(result.error) ?? 'no reason given'}${text(result.hint) ? ` (${text(result.hint)})` : ''}`;
  }
  return { state: body.state, agent: text(body.agent), seconds: typeof body.seconds === 'number' ? body.seconds : 0, line, passed };
}
