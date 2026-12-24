import { POLL_MS } from '../chat';
import { readBrokerGuide, readConnections, stateLabel, type AgentConn, type BrokerGuide, type ConnectionsData, type ProviderConn, type UsableModel } from '../connections';
import { CHECK_NOTICE, formOf, readCheck, readStatus, settingsBody, SUBSCRIPTION_WARNING, type CheckStatus, type ModelsStatus, type SettingsForm } from '../settings';
import { el } from './base';
import { renderBrokerGuide } from './brokerguide';
import { CustomApis } from './customapis';
import { checkbox, json, row, section, why } from './viewkit';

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
  private readonly custom = new CustomApis(); // "Other APIs (OpenAI-compatible)" and the "Other coding tools" row: it reads and draws itself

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
      if (!r.ok) this.actionProblem = why(r.status, await json(r));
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
      if (!r.ok) this.actionProblem = why(r.status, await json(r));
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

  private async startCheck(agent: string): Promise<void> {
    this.actionProblem = '';
    try {
      const r = await fetch('/api/models/check', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ agent, acknowledged: this.ack }) });
      const body = await json(r);
      if (this.disposed) return;
      if (r.status === 202) {
        this.check = readCheck(body);
        this.pollCheck();
      } else this.actionProblem = r.status === 409 ? 'a check is already running' : why(r.status, body);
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
    else if (this.check) void this.refresh(); // a passed check changes what the status says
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
    const anyOff = usable.some((a) => (a.state === 'needs_check' || a.state === 'ready') && !a.enabled);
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
    head.append(el('span', 'set-name', a.label), el('span', `conn-state ${a.state === 'connected' ? 'up' : 'flat'}`, stateLabel(a.state)));
    line.append(head);
    if (a.state === 'not_detected') line.append(el('div', 'note conn-install', a.install || 'not found on this computer; install it and sign in'));
    const actions = row('conn-actions');
    if (a.canSignIn) {
      const signIn = el('button', 'btn conn-signin', 'Sign in');
      signIn.type = 'button';
      signIn.title = "Opens the coding agent's own sign-in in a new window. Athena never sees what you type there.";
      signIn.addEventListener('click', () => void this.signIn(a.name));
      actions.append(signIn);
    }
    if (a.state !== 'not_detected') {
      const mayEnable = a.enabled || this.ack;
      actions.append(checkbox('switched on', a.enabled, !mayEnable || this.status === null, (on) => void this.saveModels((f) => {
        f.enabled[a.name] = on;
        if (on) f.agent = a.name;
        else if (f.agent === a.name) f.agent = null;
        f.acknowledged = this.ack;
      }), 'conn-agent-on'));
      const check = el('button', 'btn conn-agent-check', 'Check');
      check.type = 'button';
      check.title = CHECK_NOTICE;
      check.disabled = this.check?.state === 'running' || !mayEnable; // a check uses the subscription: the warning must be accepted first, unless the agent is already on
      check.addEventListener('click', () => void this.startCheck(a.name));
      actions.append(check);
      if (!mayEnable) line.append(el('div', 'note conn-hint', 'Tick the box beside the warning to switch it on or to check it.'));
    }
    line.append(actions);
    const note = this.agentNotes.get(a.name);
    if (note) line.append(el('div', `note conn-agent-note${note.bad ? ' pf-bad' : ''}`, note.text));
    if (this.check && this.check.agent === a.name && this.check.state !== 'idle') {
      line.append(el('div', `note conn-check-result${this.check.state === 'failed' || (this.check.state === 'done' && !this.check.passed) ? ' pf-bad' : ''}`, this.check.state === 'running' ? `checking… ${this.check.seconds} s` : this.check.line));
    }
    if (a.state === 'connected' && a.models.length > 0) line.append(this.modelList(a.models));
    return line;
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
    this.checkTimer = null;
    this.connectTimer = null;
    for (const input of this.keyInputs.values()) input.value = '';
  }
}
