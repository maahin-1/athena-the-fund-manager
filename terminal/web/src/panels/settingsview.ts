import { POLL_MS } from '../chat';
import {
  brokerDataRecipients, BROKER_TOOLS_NOTICE, canEnableAgent, CHECK_NOTICE, FREE_MODELS_NOTICE, JUDGE_LABEL, NO_PRIVATE_ROUTE, readCheck, readStatus, settingsBody, SUBSCRIPTION_WARNING,
  type AgentRow, type CheckStatus, type ModelsStatus, type SettingsForm,
} from '../settings';
import { el } from './base';

interface ChatSettings {
  brokerTools: boolean;
  allowFree: boolean;
}

async function json(r: Response): Promise<unknown> {
  try {
    return await r.json();
  } catch {
    return null;
  }
}

/** The server's own `error` text when it sent one (a fixed line it wrote), else the status. Drawn as text. */
function why(status: number, body: unknown): string {
  const error = typeof body === 'object' && body !== null ? (body as { error?: unknown }).error : null;
  return typeof error === 'string' && error ? error : `the server answered ${status}`;
}

const row = (cls = ''): HTMLElement => el('div', `set-row ${cls}`.trim());

function checkbox(label: string, on: boolean, disabled: boolean, onChange: (on: boolean) => void, cls: string): HTMLElement {
  const box = el('label', `set-check ${cls}`);
  const input = el('input');
  input.type = 'checkbox';
  input.checked = on;
  input.disabled = disabled;
  input.addEventListener('change', () => onChange(input.checked));
  box.append(input, el('span', '', label));
  return box;
}

/** The settings area of the chat column: keys, providers and their order, the coding agent, the judge and the broker tools. A key field is never filled from anything the server sent.
 * Everything the server or an agent says is drawn with `textContent`. */
export class SettingsView {
  readonly element = el('div', 'settings');
  private status: ModelsStatus | null = null;
  private chat: ChatSettings | null = null;
  private problem = '';
  private ack = false; // the box beside the subscription warning
  private check: CheckStatus | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private disposed = false;
  private readonly keyInputs = new Map<string, HTMLInputElement>();

  constructor() {
    this.paint();
    void this.refresh();
  }

  async refresh(): Promise<void> {
    try {
      const r = await fetch('/api/models/status');
      const body = await json(r);
      if (this.disposed) return;
      if (r.ok) {
        this.status = readStatus(body);
        this.problem = this.status ? '' : 'the server sent model settings this page cannot read';
      } else this.problem = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.problem = 'the server could not be reached';
    }
    try {
      const r = await fetch('/api/chat/settings');
      const body = (await json(r)) as { broker_tools?: unknown; allow_free_private?: unknown } | null;
      if (this.disposed) return;
      if (r.ok && body && typeof body.broker_tools === 'boolean') this.chat = { brokerTools: body.broker_tools, allowFree: body.allow_free_private === true };
    } catch {
      /* the model part of the page tells that the server is down */
    }
    this.paint();
  }

  // ---- changes -------------------------------------------------------------------------------------------------------------------------

  private form(): SettingsForm {
    const s = this.status!;
    const enabled: Record<string, boolean> = {};
    for (const p of s.providers) enabled[p.name] = p.enabled;
    for (const a of s.agents) enabled[a.name] = a.enabled;
    // No saved order: send none (an empty list), so the router's built-in order stays in force until the person moves a provider.
    return { enabled, order: s.orderSaved ? [...s.order] : [], agent: s.agents.find((a) => a.chosen)?.name ?? null, judgeOtherFamily: s.judgeOtherFamily, acknowledged: this.ack };
  }

  private async saveModels(change: (f: SettingsForm) => void): Promise<void> {
    if (!this.status) return;
    const form = this.form();
    change(form);
    try {
      const r = await fetch('/api/models/settings', { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify(settingsBody(form, this.status.agents.map((a) => a.name))) });
      if (!r.ok) this.problem = why(r.status, await json(r));
      else this.problem = '';
    } catch {
      this.problem = 'the server could not be reached';
    }
    await this.refresh();
  }

  private async saveKey(provider: string): Promise<void> {
    const input = this.keyInputs.get(provider);
    if (!input || !input.value) return;
    try {
      const r = await fetch(`/api/models/keys/${provider}`, { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ value: input.value }) });
      input.value = ''; // empty after every save, good or not
      this.problem = r.ok ? '' : why(r.status, await json(r));
    } catch {
      input.value = '';
      this.problem = 'the server could not be reached';
    }
    await this.refresh();
  }

  private async deleteKey(provider: string): Promise<void> {
    const input = this.keyInputs.get(provider);
    if (input) input.value = '';
    try {
      const r = await fetch(`/api/models/keys/${provider}`, { method: 'DELETE' });
      this.problem = r.ok ? '' : why(r.status, await json(r));
    } catch {
      this.problem = 'the server could not be reached';
    }
    await this.refresh();
  }

  private async saveChat(change: (c: ChatSettings) => void): Promise<void> {
    const next = { ...(this.chat ?? { brokerTools: false, allowFree: false }) };
    change(next);
    try {
      const r = await fetch('/api/chat/settings', { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ broker_tools: next.brokerTools, allow_free_private: next.allowFree }) });
      this.problem = r.ok ? '' : why(r.status, await json(r));
    } catch {
      this.problem = 'the server could not be reached';
    }
    await this.refresh();
  }

  private async startCheck(agent: string): Promise<void> {
    try {
      const r = await fetch('/api/models/check', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ agent, acknowledged: this.ack }) });
      const body = await json(r);
      if (this.disposed) return;
      if (r.status === 202) {
        this.check = readCheck(body);
        this.problem = '';
        this.poll();
      } else this.problem = r.status === 409 ? 'a check is already running' : why(r.status, body);
    } catch {
      this.problem = 'the server could not be reached';
    }
    this.paint();
  }

  /** Poll the check while it runs, and only then. */
  private poll(): void {
    if (this.disposed || this.timer) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.pollOnce();
    }, POLL_MS);
  }

  private async pollOnce(): Promise<void> {
    try {
      const r = await fetch('/api/models/check');
      const next = r.ok ? readCheck(await json(r)) : null;
      if (this.disposed) return;
      if (next) this.check = next;
    } catch {
      /* the next poll tells */
    }
    if (this.check?.state === 'running') this.poll();
    else if (this.check) void this.refresh(); // a passed check changes what the status says
    this.paint();
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------------------------

  private paint(): void {
    if (this.disposed) return;
    this.element.replaceChildren();
    const problem = el('div', 'note pf-bad set-problem');
    problem.textContent = this.problem;
    problem.hidden = !this.problem;
    this.element.append(problem);
    const s = this.status;
    if (!s) {
      this.element.append(el('div', 'note', this.problem ? '' : 'loading…'));
      this.element.append(this.chatSection(null));
      return;
    }
    if (s.settingsProblem) this.element.append(el('div', 'note pf-bad', s.settingsProblem));
    this.element.append(this.keysSection(s), this.providersSection(s), this.agentsSection(s), this.judgeSection(s), this.chatSection(s));
  }

  private section(title: string, cls: string): HTMLElement {
    const box = el('section', `set-section ${cls}`);
    box.append(el('h3', 'set-title', title));
    return box;
  }

  private keysSection(s: ModelsStatus): HTMLElement {
    const box = this.section('Keys', 'set-keys');
    box.append(el('div', 'note', 'A key is kept in this computer’s .athena folder and sent only to its own provider. It is never shown again.'));
    for (const p of s.providers) {
      let input = this.keyInputs.get(p.name);
      if (!input) {
        input = el('input', 'set-key-input');
        input.type = 'password';
        input.autocomplete = 'off';
        input.spellcheck = false;
        this.keyInputs.set(p.name, input);
      }
      input.setAttribute('aria-label', `${p.name} key`);
      const line = row('set-key');
      line.dataset.provider = p.name;
      const save = el('button', 'btn set-key-save', 'Save');
      const del = el('button', 'btn set-key-delete', 'Delete');
      save.type = del.type = 'button';
      save.addEventListener('click', () => void this.saveKey(p.name));
      del.addEventListener('click', () => void this.deleteKey(p.name));
      line.append(el('span', 'set-name', p.name), el('span', `set-state ${p.key === 'set' ? 'up' : 'flat'}`, p.key), input, save, del);
      box.append(line);
    }
    return box;
  }

  private providersSection(s: ModelsStatus): HTMLElement {
    const box = this.section('Providers', 'set-providers');
    box.append(el('div', 'note', 'The chat and the analyses try these in this order.'));
    const byName = new Map(s.providers.map((p) => [p.name, p]));
    s.order.forEach((name, i) => {
      const p = byName.get(name);
      if (!p) return;
      const line = row('set-provider');
      line.dataset.provider = name;
      const up = el('button', 'btn set-up', '↑');
      const down = el('button', 'btn set-down', '↓');
      up.type = down.type = 'button';
      up.disabled = i === 0;
      down.disabled = i === s.order.length - 1;
      up.setAttribute('aria-label', `move ${name} up`);
      down.setAttribute('aria-label', `move ${name} down`);
      const move = (by: number): void =>
        void this.saveModels((f) => {
          f.order = [...s.order]; // a move saves the whole order that is shown
          const at = f.order.indexOf(name);
          const to = at + by;
          if (at < 0 || to < 0 || to >= f.order.length) return;
          [f.order[at], f.order[to]] = [f.order[to]!, f.order[at]!];
        });
      up.addEventListener('click', () => move(-1));
      down.addEventListener('click', () => move(1));
      line.append(checkbox(name, p.enabled, false, (on) => void this.saveModels((f) => void (f.enabled[name] = on)), 'set-provider-on'), up, down);
      box.append(line);
    });
    return box;
  }

  private agentsSection(s: ModelsStatus): HTMLElement {
    const box = this.section('Coding agent', 'set-agents');
    const warning = row('set-warning');
    const anyOff = s.agents.some((a) => !a.enabled);
    warning.append(el('div', 'set-warning-text', SUBSCRIPTION_WARNING));
    if (anyOff) warning.append(checkbox('I understand, and I accept the risk to my account', this.ack, false, (on) => { this.ack = on; this.paint(); }, 'set-ack'));
    box.append(warning, el('div', 'note set-check-note', CHECK_NOTICE));
    for (const a of s.agents) box.append(this.agentRow(a));
    return box;
  }

  private agentRow(a: AgentRow): HTMLElement {
    const line = row('set-agent');
    line.dataset.agent = a.name;
    const can = canEnableAgent(a);
    line.append(el('span', 'set-name', a.name), el('span', 'note set-found', `${a.found ? 'found' : 'not found'}, ${a.supported ? 'supported' : 'not supported'}`));
    if (!can.ok) {
      line.append(el('div', 'note set-reason', can.why)); // no switch: the reason instead
      return line;
    }
    const mayEnable = a.enabled || this.ack;
    line.append(checkbox('switched on', a.enabled, !mayEnable, (on) => void this.saveModels((f) => {
      f.enabled[a.name] = on;
      if (on) f.agent = a.name;
      else if (f.agent === a.name) f.agent = null;
      f.acknowledged = this.ack;
    }), 'set-agent-on'));
    if (!mayEnable) line.append(el('div', 'note set-hint', 'Tick the box beside the warning to switch it on or to check it.'));
    const check = el('button', 'btn set-agent-check', 'Check');
    check.type = 'button';
    check.title = CHECK_NOTICE;
    check.disabled = this.check?.state === 'running' || !mayEnable; // a check uses the subscription: the warning must be accepted first, unless the agent is already on
    check.addEventListener('click', () => void this.startCheck(a.name));
    line.append(check, el('span', 'note set-checked', a.check));
    if (this.check && this.check.agent === a.name && this.check.state !== 'idle') {
      line.append(el('div', `note set-check-result${this.check.state === 'failed' || (this.check.state === 'done' && !this.check.passed) ? ' pf-bad' : ''}`, this.check.state === 'running' ? `checking… ${this.check.seconds} s` : this.check.line));
    }
    return line;
  }

  private judgeSection(s: ModelsStatus): HTMLElement {
    const box = this.section('Judge', 'set-judge');
    box.append(checkbox(JUDGE_LABEL, s.judgeOtherFamily, false, (on) => void this.saveModels((f) => void (f.judgeOtherFamily = on)), 'set-judge-on'));
    if (s.judgeNote) box.append(el('div', 'note set-judge-note', s.judgeNote));
    return box;
  }

  private chatSection(s: ModelsStatus | null): HTMLElement {
    const box = this.section('Chat', 'set-chat');
    box.append(el('div', 'note set-broker-notice', BROKER_TOOLS_NOTICE)); // shown before the switch is on
    if (s) {
      const to = brokerDataRecipients(s, this.chat?.allowFree === true);
      box.append(el('div', `note set-recipients${to.length === 0 ? ' pf-bad' : ''}`, to.length ? `With broker tools on, this would go to: ${to.join(', ')}.` : NO_PRIVATE_ROUTE));
    }
    const c = this.chat;
    box.append(checkbox('Let the chat use broker tools', c?.brokerTools ?? false, c === null, (on) => void this.saveChat((n) => void (n.brokerTools = on)), 'set-broker-on'));
    box.append(checkbox(FREE_MODELS_NOTICE, c?.allowFree ?? false, c === null, (on) => void this.saveChat((n) => void (n.allowFree = on)), 'set-free-on'));
    return box;
  }

  dispose(): void {
    this.disposed = true;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }
}
