import { POLL_MS } from '../chat';
import { readBrokerGuide, readConnections, stateLabel, type AgentConn, type BrokerGuide, type ConnectionsData, type ProbeResult, type ProviderConn, type UsableModel } from '../connections';
import { CHECK_NOTICE, formOf, readCheck, readStatus, settingsBody, SUBSCRIPTION_WARNING, type CheckStatus, type ModelsStatus, type SettingsForm } from '../settings';
import { readPicker, readRefresh, staleRoutes } from '../modelpicker';
import { el } from './base';
import { renderBrokerGuide } from './brokerguide';
import { CustomApis } from './customapis';
import { checkbox, json, postRefresh, row, section, why } from './viewkit';

/** How long the page waits for OpenRouter to show a key after Connect. */
export const CONNECT_WINDOW_MS = 3 * 60_000;

/** The sign-in address, only when it is on OpenRouter's own site over https (no other host, port, or user part). Nothing else is ever opened for the person. */
export function openRouterUrl(v: unknown): string | null {
  if (typeof v !== 'string') return null;
  let url: URL;
  try {
    url = new URL(v);
  } catch {
    return null;
  }
  if (url.protocol !== 'https:' || url.hostname !== 'openrouter.ai' || url.port !== '' || url.username !== '' || url.password !== '') return null;
  return url.href;
}

export interface ConnectionsOptions {
  /** Called with each Connections status that was read, so the chat column's badge can follow it. */
  onData?: (data: ConnectionsData) => void;
}

interface Note {
  text: string;
  bad: boolean;
}

const modelText = (m: UsableModel): string => `${m.line} · ${m.familyName} · ${m.model}`;

/** A check sends one prompt: the button of a contained agent names whose allowance it uses. */
const CHECK_PLAN: Record<string, string> = { codex: 'Check (sends one prompt on your ChatGPT plan)', 'gemini-cli': 'Check (sends one prompt on your Google account)' };
export const PROBE_BUTTON = 'Probe the sandbox (one more prompt)';
// what was seen, not what is true: an unseen content does not prove it was not read
const PROBE_WORDS: Record<ProbeResult, string> = {
  read: 'the content of a file outside its folder was seen',
  blocked: 'a tool was tried and the file’s content was not seen',
  did_not_try: 'no attempt to read the file was seen',
  failed: 'the probe did not finish',
};
/** How many times in a row the refresh job's state may fail to be read before the page stops asking. */
const REFRESH_POLL_TRIES = 5;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "24 Dec 14:02" in local time, or the server's own words when they are not a time. */
function dayTime(at: string): string {
  const d = new Date(at);
  if (Number.isNaN(d.getTime())) return at;
  const two = (n: number): string => String(n).padStart(2, '0');
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${two(d.getHours())}:${two(d.getMinutes())}`;
}

const probeText = (p: { result: ProbeResult; at: string }): string => `Sandbox probe: ${PROBE_WORDS[p.result]}, ${dayTime(p.at)} (one probe, one path; not a guarantee)`;

/** The head of a row: for a contained agent that was found, its version and whether it is signed in come before the state. */
function headState(a: AgentConn): string {
  if (!a.contained || !a.found) return stateLabel(a.state);
  const signedIn = a.signedIn === null ? '' : a.signedIn ? 'signed in' : 'not signed in';
  const state = a.state === 'needs_check' ? 'press Check' : stateLabel(a.state);
  return [a.version ? `installed ${a.version}` : '', signedIn, state].filter(Boolean).join(' · ');
}

/** The Connections area of the chat column: each model provider and coding agent with its state and the models usable now, the broker guide, and what is not supported and why.
 * A key field is never filled from anything the server sent, and the page never sees a key, a code or a sign-in state: OpenRouter's sign-in runs in its own tab and the page only asks the server whether a key is set.
 * Everything the server or an agent says is drawn with `textContent`. */
export class ConnectionsView {
  readonly element = el('div', 'conn');
  private data: ConnectionsData | null = null;
  private status: ModelsStatus | null = null; // the model settings, to change one thing in and save
  private guide: BrokerGuide | null = null;
  private loadProblem = '';
  private statusProblem = '';
  private guideProblem = '';
  private actionProblem = '';
  private ack = false; // the box beside the subscription warning
  private check: CheckStatus | null = null;
  private probing = false; // the job being watched is a sandbox probe, not a check
  private readonly ackBusy = new Set<string>(); // agents whose acceptance is being stored or withdrawn
  private checkTimer: ReturnType<typeof setTimeout> | null = null;
  private connectTimer: ReturnType<typeof setTimeout> | null = null;
  private connectDeadline = 0;
  private starting = false; // the start request is in flight
  private connectNote: Note | null = null;
  private offerFirst = false; // OpenRouter just connected: offer to switch it on and put it first
  private readonly agentNotes = new Map<string, Note>();
  private disposed = false;
  private readonly keyInputs = new Map<string, HTMLInputElement>();
  private pendingSection = '';
  private askedOnOpen = false;
  private readonly waitingRoutes = new Set<string>(); // asked for while another refresh ran: asked again when that one ends
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;
  private refreshMisses = 0;
  // "Other APIs (OpenAI-compatible)" and the "Other coding tools" row: it reads and draws itself
  private readonly custom = new CustomApis((route) => { if (route) this.refreshLists([route]); }, (view) => this.refreshStale(view));

  constructor(private readonly options: ConnectionsOptions = {}) {
    this.paint();
    void this.refresh();
  }

  async refresh(): Promise<void> {
    await Promise.all([this.loadConnections(), this.loadStatus(), this.loadGuide(), this.custom.load()]);
    this.paint();
  }

  /** Bring a section into view (`broker`, `providers`, `agents`, `unsupported`, `notes`): now when it is drawn, else as soon as it is. */
  showSection(name: string): void {
    this.pendingSection = name.replace(/[^a-z]/g, '');
    this.flushSection();
  }

  private flushSection(): void {
    if (!this.pendingSection) return;
    const target = this.element.querySelector<HTMLElement>(`.conn-${this.pendingSection}`);
    if (!target) {
      if (this.data) this.pendingSection = ''; // drawn, and not there: nothing to wait for
      return;
    }
    this.pendingSection = '';
    target.scrollIntoView?.({ block: 'start' });
  }

  // ---- reading -------------------------------------------------------------------------------------------------------------------------

  private async loadConnections(): Promise<void> {
    try {
      const r = await fetch('/api/connections');
      const body = await json(r);
      if (this.disposed) return;
      if (r.ok) {
        const data = readConnections(body);
        if (data) {
          this.data = data;
          this.loadProblem = '';
          this.options.onData?.(data);
        } else this.loadProblem = 'the server sent connections this page cannot read';
      } else this.loadProblem = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.loadProblem = 'the server could not be reached';
    }
  }

  private async loadStatus(): Promise<void> {
    try {
      const r = await fetch('/api/models/status');
      const body = await json(r);
      if (this.disposed) return;
      if (r.ok) {
        this.status = readStatus(body);
        this.statusProblem = this.status ? '' : 'the server sent model settings this page cannot read';
      } else this.statusProblem = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.statusProblem = 'the server could not be reached';
    }
  }

  private async loadGuide(): Promise<void> {
    try {
      const r = await fetch('/api/brokers/guide');
      const body = await json(r);
      if (this.disposed) return;
      if (r.ok) {
        this.guide = readBrokerGuide(body);
        this.guideProblem = this.guide ? '' : 'the server sent a broker guide this page cannot read';
      } else this.guideProblem = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.guideProblem = 'the server could not be reached';
    }
  }

  // ---- the model lists ------------------------------------------------------------------------------------------------------------------

  /** A connection changed, so its model list may have: ask for it again (no prompt is sent). Nothing waits for it; the Settings view reads the result.
   * A refresh that is already running may have started before the change (with the old key), so a 409 is asked again once that job has ended. */
  private refreshLists(routes: readonly string[]): void {
    void postRefresh(routes).then(
      (r) => {
        if (this.disposed || r.status !== 409) return;
        for (const route of routes) this.waitingRoutes.add(route);
        this.waitForRefresh();
      },
      () => undefined, // a failure changes nothing here: the last list stays, and Settings asks again when it is old
    );
  }

  private waitForRefresh(): void {
    if (this.disposed || this.refreshTimer) return;
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.pollRefreshOnce();
    }, POLL_MS);
  }

  private async pollRefreshOnce(): Promise<void> {
    if (this.waitingRoutes.size === 0) return;
    let job: ReturnType<typeof readRefresh> = null;
    try {
      const r = await fetch('/api/models/refresh');
      job = r.ok ? readRefresh(await json(r)) : null;
    } catch {
      /* counted below */
    }
    if (this.disposed) return;
    this.refreshMisses = job ? 0 : this.refreshMisses + 1;
    if (job?.state === 'running' || (!job && this.refreshMisses < REFRESH_POLL_TRIES)) {
      this.waitForRefresh();
      return;
    }
    const routes = [...this.waitingRoutes];
    this.waitingRoutes.clear();
    this.refreshMisses = 0;
    if (job && routes.length) this.refreshLists(routes);
  }

  /** Opening this view with a list that is old or was never read asks for it once. */
  private refreshStale(view: unknown): void {
    if (this.askedOnOpen) return;
    const picker = readPicker(view);
    if (!picker) return;
    this.askedOnOpen = true;
    const stale = staleRoutes(picker);
    if (stale.length) this.refreshLists(stale);
  }

  // ---- changes -------------------------------------------------------------------------------------------------------------------------

  /** Save the model settings with one change. True when the server took them. */
  private async saveModels(change: (f: SettingsForm, s: ModelsStatus) => void): Promise<boolean> {
    const s = this.status;
    if (!s) return false;
    this.actionProblem = '';
    const form = formOf(s, this.ack);
    change(form, s);
    let saved = false;
    try {
      const r = await fetch('/api/models/settings', { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify(settingsBody(form, s.agents.map((a) => a.name))) });
      if (r.ok) saved = true;
      else this.actionProblem = why(r.status, await json(r));
    } catch {
      this.actionProblem = 'the server could not be reached';
    }
    if (this.disposed) return false;
    await this.refresh();
    return saved;
  }

  private async saveKey(provider: string): Promise<void> {
    const input = this.keyInputs.get(provider);
    if (!input || !input.value) return;
    this.actionProblem = '';
    try {
      const r = await fetch(`/api/models/keys/${encodeURIComponent(provider)}`, { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ value: input.value }) });
      input.value = ''; // empty after every save, good or not
      if (r.ok) this.refreshLists([provider]);
      else this.actionProblem = why(r.status, await json(r));
    } catch {
      input.value = '';
      this.actionProblem = 'the server could not be reached';
    }
    await this.refresh();
  }

  private async deleteKey(provider: string): Promise<void> {
    const input = this.keyInputs.get(provider);
    if (input) input.value = '';
    this.actionProblem = '';
    try {
      const r = await fetch(`/api/models/keys/${encodeURIComponent(provider)}`, { method: 'DELETE' });
      if (r.ok) this.refreshLists([provider]);
      else this.actionProblem = why(r.status, await json(r));
    } catch {
      this.actionProblem = 'the server could not be reached';
    }
    await this.refresh();
  }

  // ---- OpenRouter's sign-in ------------------------------------------------------------------------------------------------------------

  /** Ask the server for OpenRouter's sign-in address, open it in a new tab, and then ask the server, until OpenRouter shows a key or three minutes pass. */
  private async connect(): Promise<void> {
    if (this.starting) return;
    this.starting = true;
    this.actionProblem = '';
    this.connectNote = null;
    this.paint();
    let url: string | null = null;
    try {
      const r = await fetch('/api/models/oauth/openrouter', { method: 'POST' });
      const body = await json(r);
      if (this.disposed) return;
      if (!r.ok) this.actionProblem = why(r.status, body);
      else {
        url = openRouterUrl(typeof body === 'object' && body !== null ? (body as { url?: unknown }).url : null);
        if (!url) this.actionProblem = 'the sign-in address was not OpenRouter’s, so nothing was opened';
      }
    } catch {
      if (this.disposed) return;
      this.actionProblem = 'the server could not be reached';
    }
    this.starting = false;
    if (!url) {
      this.paint();
      return;
    }
    window.open(url, '_blank', 'noopener'); // a new tab that cannot reach this page; the answer to the sign-in goes to the server, not here
    this.connectNote = { text: 'Finish signing in in the tab that opened at openrouter.ai. This page waits up to 3 minutes. If no tab opened, allow pop-ups for this page and press Connect again.', bad: false };
    this.connectDeadline = Date.now() + CONNECT_WINDOW_MS;
    this.paint();
    this.pollConnect();
  }

  private pollConnect(): void {
    if (this.disposed) return;
    if (this.connectTimer) clearTimeout(this.connectTimer);
    this.connectTimer = setTimeout(() => {
      this.connectTimer = null;
      void this.pollConnectOnce();
    }, POLL_MS);
  }

  private async pollConnectOnce(): Promise<void> {
    await this.loadConnections();
    if (this.disposed) return;
    const openrouter = this.data?.providers.find((p) => p.name === 'openrouter');
    if (openrouter && openrouter.state !== 'needs_key') {
      this.connectNote = { text: 'OpenRouter is connected.', bad: false };
      this.offerFirst = true;
      this.refreshLists(['openrouter']);
      await this.loadStatus(); // the settings the next step changes
      this.paint();
      return;
    }
    if (Date.now() >= this.connectDeadline) {
      this.connectNote = { text: 'OpenRouter was not connected after 3 minutes. Press Connect to try again.', bad: true };
      this.paint();
      return;
    }
    this.paint();
    this.pollConnect();
  }

  /** A successful connect stores the key only. This is the person's own choice to switch OpenRouter on and put it first, through the same settings route as everything else. */
  private async turnOnFirst(): Promise<void> {
    const saved = await this.saveModels((f, s) => {
      f.enabled.openrouter = true;
      f.order = ['openrouter', ...s.order.filter((n) => n !== 'openrouter')];
    });
    if (this.disposed) return;
    if (saved) {
      this.offerFirst = false;
      this.connectNote = { text: 'OpenRouter is switched on and first in the order.', bad: false };
    }
    this.paint();
  }

  // ---- coding agents -------------------------------------------------------------------------------------------------------------------

  private async signIn(name: string): Promise<void> {
    this.agentNotes.delete(name);
    try {
      const r = await fetch(`/api/models/agents/${encodeURIComponent(name)}/login`, { method: 'POST' });
      const body = (await json(r)) as { next?: unknown; error?: unknown; hint?: unknown } | null;
      if (this.disposed) return;
      if (r.ok) this.agentNotes.set(name, { text: typeof body?.next === 'string' && body.next ? body.next : 'A sign-in window was opened.', bad: false });
      else this.agentNotes.set(name, { text: [why(r.status, body), typeof body?.hint === 'string' ? body.hint : ''].filter(Boolean).join(' '), bad: true });
    } catch {
      if (this.disposed) return;
      this.agentNotes.set(name, { text: 'the server could not be reached', bad: true });
    }
    this.paint();
  }

  /** Accept a contained agent's warning (the version of the text shown), or with `null` withdraw it. The server does the rest. */
  private async changeAck(name: string, version: string | null): Promise<void> {
    if (this.ackBusy.has(name)) return;
    this.ackBusy.add(name);
    this.agentNotes.delete(name);
    this.paint();
    const url = `/api/models/agents/${encodeURIComponent(name)}/ack`;
    try {
      const r = await fetch(url, version === null ? { method: 'DELETE' } : { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ version }) });
      if (!r.ok) {
        const body = (await json(r)) as { hint?: unknown } | null;
        this.agentNotes.set(name, { text: [why(r.status, body), typeof body?.hint === 'string' ? body.hint : ''].filter(Boolean).join(' '), bad: true });
      } else if (version === null && this.check?.agent === name && this.check.state !== 'running') this.check = null; // the check is forgotten with it
    } catch {
      this.agentNotes.set(name, { text: 'the server could not be reached', bad: true });
    }
    if (this.disposed) return;
    await this.refresh();
    this.ackBusy.delete(name);
    this.paint();
  }

  private async startCheck(body: { agent: string; acknowledged?: boolean; probe?: boolean }): Promise<void> {
    this.actionProblem = '';
    try {
      const r = await fetch('/api/models/check', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
      const answer = await json(r);
      if (this.disposed) return;
      if (r.status === 202) {
        this.probing = body.probe === true;
        this.check = readCheck(answer);
        this.pollCheck();
      } else this.actionProblem = r.status === 409 ? 'a check is already running' : why(r.status, answer);
    } catch {
      this.actionProblem = 'the server could not be reached';
    }
    this.paint();
  }

  /** Poll the check while it runs, and only then. */
  private pollCheck(): void {
    if (this.disposed || this.checkTimer) return;
    this.checkTimer = setTimeout(() => {
      this.checkTimer = null;
      void this.pollCheckOnce();
    }, POLL_MS);
  }

  private async pollCheckOnce(): Promise<void> {
    try {
      const r = await fetch('/api/models/check');
      const next = r.ok ? readCheck(await json(r)) : null;
      if (this.disposed) return;
      if (next) this.check = next;
    } catch {
      /* the next poll tells */
    }
    if (this.check?.state === 'running') this.pollCheck();
    else if (this.check) {
      if (this.check.passed && !this.probing && this.check.agent === 'codex') this.refreshLists(['codex']); // of the agents, only Codex can list its models
      void this.refresh(); // a passed check changes what the status says
    }
    this.paint();
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------------------------

  private paint(): void {
    if (this.disposed) return;
    const focused = [...this.keyInputs.values()].find((input) => input === document.activeElement);
    this.element.replaceChildren();
    const problems = [this.loadProblem, this.statusProblem, this.actionProblem].filter(Boolean);
    const problem = el('div', 'note pf-bad conn-problem');
    problem.textContent = problems.join(' · ');
    problem.hidden = problems.length === 0;
    const top = row('conn-top');
    const refresh = el('button', 'btn conn-refresh', 'Refresh');
    refresh.type = 'button';
    refresh.addEventListener('click', () => void this.refresh());
    top.append(refresh);
    this.element.append(problem, top);
    const d = this.data;
    if (!d) {
      if (!this.loadProblem) this.element.append(el('div', 'note', 'loading…'));
      return;
    }
    if (d.problem) this.element.append(el('div', 'note pf-bad conn-settings-problem', d.problem));
    this.element.append(this.providersSection(d), this.agentsSection(d), this.custom.apis, this.custom.tools, this.unsupportedSection(d), this.brokerSection(), this.notesSection(d));
    this.flushSection();
    focused?.focus(); // a repaint (the sign-in poll) must not take the cursor out of a key field
  }

  private providersSection(d: ConnectionsData): HTMLElement {
    const box = section('Model providers', 'conn-providers');
    box.append(el('div', 'note', 'A key is kept in this computer’s .athena folder and sent only to its own provider. It is never shown again.'));
    for (const p of d.providers) box.append(this.providerRow(p));
    return box;
  }

  private providerRow(p: ProviderConn): HTMLElement {
    const line = el('div', 'conn-provider');
    line.dataset.provider = p.name;
    const head = row('conn-head');
    head.append(el('span', 'set-name', p.label), el('span', `conn-state ${p.state === 'connected' ? 'up' : 'flat'}`, stateLabel(p.state)));
    line.append(head);
    if (p.keyHint) line.append(el('div', 'note conn-hint', p.keyHint));
    const actions = row('conn-actions');
    if (p.connect.includes('oauth') && p.state === 'needs_key') {
      const connect = el('button', 'btn conn-connect', 'Connect');
      connect.type = 'button';
      connect.disabled = this.starting;
      connect.addEventListener('click', () => void this.connect());
      actions.append(connect);
    }
    if (p.state !== 'needs_key') actions.append(checkbox('switched on', p.state === 'connected', this.status === null, (on) => void this.saveModels((f) => void (f.enabled[p.name] = on)), 'conn-provider-on'));
    if (p.name === 'openrouter' && this.offerFirst && p.state !== 'needs_key') {
      const turnOn = el('button', 'btn conn-turn-on', 'Turn on and put first');
      turnOn.type = 'button';
      turnOn.disabled = this.status === null;
      turnOn.addEventListener('click', () => void this.turnOnFirst());
      actions.append(turnOn);
    }
    line.append(actions);
    if (p.name === 'openrouter' && this.connectNote) line.append(el('div', `note conn-connect-note${this.connectNote.bad ? ' pf-bad' : ''}`, this.connectNote.text));
    if (p.connect.includes('key')) {
      let input = this.keyInputs.get(p.name);
      if (!input) {
        input = el('input', 'conn-key-input');
        input.type = 'password';
        input.autocomplete = 'off';
        input.spellcheck = false;
        this.keyInputs.set(p.name, input);
      }
      input.setAttribute('aria-label', `${p.label} key`);
      const keys = row('conn-key');
      const save = el('button', 'btn conn-key-save', 'Save key');
      save.type = 'button';
      save.addEventListener('click', () => void this.saveKey(p.name));
      keys.append(input, save);
      if (p.state !== 'needs_key') {
        const del = el('button', 'btn conn-key-delete', 'Delete key');
        del.type = 'button';
        del.addEventListener('click', () => void this.deleteKey(p.name));
        keys.append(del);
      }
      line.append(keys);
    }
    if (p.state === 'connected' && p.models.length > 0) line.append(this.modelList(p.models));
    return line;
  }

  private modelList(models: readonly UsableModel[]): HTMLElement {
    const list = el('ul', 'conn-models');
    for (const m of models) list.append(el('li', '', modelText(m)));
    return list;
  }

  private agentsSection(d: ConnectionsData): HTMLElement {
    const box = section('Coding agents', 'conn-agents');
    const usable = d.agents.filter((a) => a.state !== 'not_supported');
    const anyOff = usable.some((a) => !a.contained && (a.state === 'needs_check' || a.state === 'ready') && !a.enabled); // a contained agent has its own box
    const warning = row('set-warning');
    warning.append(el('div', 'set-warning-text conn-warning', d.warning ?? SUBSCRIPTION_WARNING));
    if (anyOff) warning.append(checkbox('I understand, and I accept the risk to my account', this.ack, false, (on) => { this.ack = on; this.paint(); }, 'conn-ack'));
    box.append(warning, el('div', 'note conn-check-note', CHECK_NOTICE));
    if (usable.length === 0) box.append(el('div', 'note', 'No coding agent that this program can use was found.'));
    for (const a of usable) box.append(this.agentRow(a));
    return box;
  }

  private agentRow(a: AgentConn): HTMLElement {
    const line = el('div', 'conn-agent');
    line.dataset.agent = a.name;
    const head = row('conn-head');
    head.append(el('span', 'set-name', a.label), el('span', `conn-state ${a.state === 'connected' ? 'up' : 'flat'}`, headState(a)));
    line.append(head);
    const found = a.state !== 'not_detected';
    if (!found) line.append(el('div', 'note conn-install', a.install || 'not found on this computer; install it and sign in'));
    if (a.contained && (found || a.acknowledged)) line.append(this.ackBox(a));
    if (a.signInNote) line.append(el('div', 'note conn-signin-note', a.signInNote));
    const actions = row('conn-actions');
    if (a.canSignIn) {
      const signIn = el('button', 'btn conn-signin', 'Sign in');
      signIn.type = 'button';
      signIn.title = "Opens the coding agent's own sign-in in a new window. Athena never sees what you type there.";
      signIn.addEventListener('click', () => void this.signIn(a.name));
      actions.append(signIn);
    }
    if (found && a.contained) this.containedControls(a, actions);
    else if (found) {
      const mayEnable = a.enabled || this.ack;
      actions.append(checkbox('switched on', a.enabled, !mayEnable || this.status === null, (on) => void this.saveModels((f) => {
        f.enabled[a.name] = on;
        if (on) f.agent = a.name;
        else if (f.agent === a.name) f.agent = null;
        f.acknowledged = this.ack;
      }), 'conn-agent-on'));
      // a check uses the subscription: the warning must be accepted first, unless the agent is already on
      actions.append(this.checkButton('Check', !mayEnable, () => void this.startCheck({ agent: a.name, acknowledged: this.ack })));
      if (!mayEnable) line.append(el('div', 'note conn-hint', 'Tick the box beside the warning to switch it on or to check it.'));
    }
    line.append(actions);
    if (a.probe) line.append(el('div', `note conn-probe${a.probe.result === 'read' ? ' pf-bad' : ''}`, probeText(a.probe)));
    const note = this.agentNotes.get(a.name);
    if (note) line.append(el('div', `note conn-agent-note${note.bad ? ' pf-bad' : ''}`, note.text));
    if (this.check && this.check.agent === a.name && this.check.state !== 'idle') line.append(this.checkResult(this.check));
    if (a.state === 'connected' && a.models.length > 0) line.append(this.modelList(a.models));
    return line;
  }

  /** The warning of a contained agent, in full, and the box that accepts it. An accepted warning is taken back with its own button. */
  private ackBox(a: AgentConn): HTMLElement {
    const box = el('div', 'conn-ack-box');
    box.append(el('div', 'set-warning-text conn-ack-text', a.ackText));
    const busy = this.ackBusy.has(a.name);
    const readable = a.ackText !== '' && a.ackVersion !== ''; // nothing can be accepted that was not shown
    const line = row('conn-ack-line');
    line.append(checkbox('I have read this', a.acknowledged, a.acknowledged || busy || !readable, (on) => {
      if (on) void this.changeAck(a.name, a.ackVersion);
    }, 'conn-agent-ack'));
    if (a.acknowledged) {
      const withdraw = el('button', 'btn conn-ack-withdraw', 'Withdraw');
      withdraw.type = 'button';
      withdraw.title = 'Switches it off, forgets its check and clears the picks that name it.';
      withdraw.disabled = busy;
      withdraw.addEventListener('click', () => void this.changeAck(a.name, null));
      line.append(withdraw);
    }
    box.append(line);
    return box;
  }

  /** Check once the warning is accepted, then the switch and the probe once a check passed. A contained agent is never made the chosen agent. */
  private containedControls(a: AgentConn, actions: HTMLElement): void {
    const checked = a.state === 'ready' || a.state === 'connected';
    actions.append(this.checkButton(CHECK_PLAN[a.name] ?? 'Check', !a.acknowledged, () => void this.startCheck({ agent: a.name })));
    if (checked) {
      const probe = el('button', 'btn conn-agent-probe', PROBE_BUTTON);
      probe.type = 'button';
      probe.disabled = this.check?.state === 'running';
      probe.addEventListener('click', () => void this.startCheck({ agent: a.name, probe: true }));
      actions.append(probe);
    }
    // the only place a contained switch enters a save (`formOf` holds none)
    actions.append(checkbox('switched on', a.enabled, !(a.enabled || a.state === 'ready') || this.status === null, (on) => void this.saveModels((f) => void (f.enabled[a.name] = on)), 'conn-agent-on'));
  }

  private checkButton(text: string, blocked: boolean, onClick: () => void): HTMLButtonElement {
    const check = el('button', 'btn conn-agent-check', text);
    check.type = 'button';
    check.title = CHECK_NOTICE;
    check.disabled = blocked || this.check?.state === 'running';
    check.addEventListener('click', onClick);
    return check;
  }

  private checkResult(c: CheckStatus): HTMLElement {
    const bad = c.state === 'failed' || (c.state === 'done' && !c.passed);
    let text = c.line;
    if (c.state === 'running') text = `${this.probing ? 'probing' : 'checking'}… ${c.seconds} s`;
    else if (this.probing && !bad) text = 'the probe finished'; // its result is the row's probe line; a probe never changes the check
    return el('div', `note conn-check-result${bad ? ' pf-bad' : ''}`, text);
  }

  /** What cannot be used as a model, each with the server's reason. No button, no switch: nothing to press. */
  private unsupportedSection(d: ConnectionsData): HTMLElement {
    const box = section('Not supported', 'conn-unsupported');
    const rows = [
      ...d.agents.filter((a) => a.state === 'not_supported').map((a) => ({ name: a.name, label: a.label, state: a.state, reason: a.reason || a.install })),
      ...d.others.map((o) => ({ name: o.name, label: o.label, state: o.state, reason: o.reason })),
    ];
    if (rows.length === 0) box.append(el('div', 'note', 'Nothing is listed here.'));
    for (const r of rows) {
      const line = el('div', 'conn-unsup');
      line.dataset.name = r.name;
      const head = row('conn-head');
      head.append(el('span', 'set-name', r.label), el('span', 'conn-state flat', stateLabel(r.state)));
      line.append(head);
      if (r.reason) line.append(el('div', 'note conn-reason', r.reason));
      box.append(line);
    }
    return box;
  }

  private brokerSection(): HTMLElement {
    const box = section('Broker', 'conn-broker');
    if (this.guide) box.append(renderBrokerGuide(this.guide, { refresh: () => void this.reloadGuide() }));
    else box.append(el('div', 'note pf-bad conn-guide-problem', this.guideProblem || 'loading…'));
    return box;
  }

  private async reloadGuide(): Promise<void> {
    await this.loadGuide();
    this.paint();
  }

  private notesSection(d: ConnectionsData): HTMLElement {
    const box = section('Notes', 'conn-notes');
    if (d.notes.length === 0) box.append(el('div', 'note', 'Nothing to add.'));
    for (const n of d.notes) box.append(el('div', 'note', n));
    return box;
  }

  dispose(): void {
    this.disposed = true;
    this.custom.dispose();
    if (this.checkTimer) clearTimeout(this.checkTimer);
    if (this.connectTimer) clearTimeout(this.connectTimer);
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.checkTimer = null;
    this.connectTimer = null;
    this.refreshTimer = null;
    for (const input of this.keyInputs.values()) input.value = '';
  }
}
