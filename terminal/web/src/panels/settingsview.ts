import {
  brokerDataRecipients, BROKER_TOOLS_NOTICE, formOf, FREE_MODELS_NOTICE, JUDGE_LABEL, NO_PRIVATE_ROUTE, readStatus, settingsBody, SUBSCRIPTION_WARNING,
  type ModelsStatus, type SettingsForm,
} from '../settings';
import type { PickerView } from '../modelpicker';
import { el } from './base';
import { PickerPanel } from './pickerview';
import { checkbox, json, row, section, why } from './viewkit';

interface ChatSettings {
  brokerTools: boolean;
  allowFree: boolean;
  alwaysUseModel: boolean;
}

/** The settings area of the chat column: the provider order, the judge, and the chat options (broker tools, free models, simple answers without a model). Keys and coding agents are in the Connections view.
 * Everything the server says is drawn with `textContent`. */
export class SettingsView {
  readonly element = el('div', 'settings');
  private status: ModelsStatus | null = null;
  private chat: ChatSettings | null = null;
  private problem = '';
  private disposed = false;
  private readonly picker: PickerPanel;
  private pickerView: PickerView | null = null;
  private recipients: HTMLElement | null = null;

  constructor(opts: { openConnections?: () => void } = {}) {
    this.picker = new PickerPanel({
      ...opts,
      onView: (v) => {
        this.pickerView = v;
        this.drawRecipients(); // only that line, so the picker's own fields keep their focus
      },
    });
    this.paint();
    void this.refresh();
  }

  /** Read the settings again. `keepProblem` is for a refused save: the server's refusal stays on the page while the controls are redrawn from what is really saved. */
  async refresh(keepProblem = false): Promise<void> {
    try {
      const r = await fetch('/api/models/status');
      const body = await json(r);
      if (this.disposed) return;
      if (r.ok) {
        this.status = readStatus(body);
        if (!this.status) this.problem = 'the server sent model settings this page cannot read';
        else if (!keepProblem) this.problem = '';
      } else this.problem = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.problem = 'the server could not be reached';
    }
    try {
      const r = await fetch('/api/chat/settings');
      const body = (await json(r)) as { broker_tools?: unknown; allow_free_private?: unknown; always_use_model?: unknown } | null;
      if (this.disposed) return;
      if (r.ok && body && typeof body.broker_tools === 'boolean') this.chat = { brokerTools: body.broker_tools, allowFree: body.allow_free_private === true, alwaysUseModel: body.always_use_model === true };
    } catch {
      /* the model part of the page tells that the server is down */
    }
    this.paint();
  }

  // ---- changes -------------------------------------------------------------------------------------------------------------------------

  private async saveModels(change: (f: SettingsForm) => void): Promise<void> {
    if (!this.status) return;
    const form = formOf(this.status, false);
    change(form);
    try {
      const r = await fetch('/api/models/settings', { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify(settingsBody(form, this.status.agents.map((a) => a.name))) });
      if (!r.ok) this.problem = why(r.status, await json(r));
      else this.problem = '';
    } catch {
      this.problem = 'the server could not be reached';
    }
    void this.picker.refresh(); // the judge rule and the provider order both change what the picker may offer and refuse
    await this.refresh(true); // the answer to this save (the refusal text, or none) stays; the controls show what is saved
  }

  private async saveChat(change: (c: ChatSettings) => void): Promise<void> {
    const next = { ...(this.chat ?? { brokerTools: false, allowFree: false, alwaysUseModel: false }) };
    change(next);
    try {
      const r = await fetch('/api/chat/settings', {
        method: 'PUT',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ broker_tools: next.brokerTools, allow_free_private: next.allowFree, always_use_model: next.alwaysUseModel }),
      });
      this.problem = r.ok ? '' : why(r.status, await json(r));
    } catch {
      this.problem = 'the server could not be reached';
    }
    await this.refresh(true);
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
    this.element.append(this.providersSection(s), this.picker.element, this.judgeSection(s), this.chatSection(s)); // the picker keeps its own state, so the same element is mounted on every paint
  }

  private providersSection(s: ModelsStatus): HTMLElement {
    const box = section('Providers', 'set-providers');
    box.append(el('div', 'note', 'The chat and the analyses try these in this order. Keys and coding agents are set up in the Connections tab.'));
    box.append(el('div', 'note set-warning-text', s.warning ?? SUBSCRIPTION_WARNING)); // the vendor-terms warning stays in view where the order is chosen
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

  private judgeSection(s: ModelsStatus): HTMLElement {
    const box = section('Judge', 'set-judge');
    box.append(checkbox(JUDGE_LABEL, s.judgeOtherFamily, false, (on) => void this.saveModels((f) => void (f.judgeOtherFamily = on)), 'set-judge-on'));
    if (s.judgeNote) box.append(el('div', 'note set-judge-note', s.judgeNote));
    return box;
  }

  private chatSection(s: ModelsStatus | null): HTMLElement {
    const box = section('Chat', 'set-chat');
    box.append(el('div', 'note set-broker-notice', BROKER_TOOLS_NOTICE)); // shown before the switch is on
    this.recipients = null;
    if (s) {
      this.recipients = el('div', 'note set-recipients');
      box.append(this.recipients);
      this.drawRecipients();
    }
    const c = this.chat;
    box.append(checkbox('Let the chat use broker tools', c?.brokerTools ?? false, c === null, (on) => void this.saveChat((n) => void (n.brokerTools = on)), 'set-broker-on'));
    box.append(checkbox(FREE_MODELS_NOTICE, c?.allowFree ?? false, c === null, (on) => void this.saveChat((n) => void (n.allowFree = on)), 'set-free-on'));
    // the server's word is the inverse: always_use_model. Ticked is the default, and it answers a plain price question from the stored close with no model.
    box.append(checkbox('Answer simple questions without a model', !(c?.alwaysUseModel ?? false), c === null, (on) => void this.saveChat((n) => void (n.alwaysUseModel = !on)), 'set-simple-on'));
    return box;
  }

  /** The note of who would receive broker data: the providers and agent that are on, and a custom connection on this computer when it is the chat pick. */
  private drawRecipients(): void {
    const note = this.recipients;
    const s = this.status;
    if (!note || !s || this.disposed) return;
    const to = brokerDataRecipients(s, this.chat?.allowFree === true, this.pickerView);
    note.textContent = to.length ? `With broker tools on, this would go to: ${to.join(', ')}.` : NO_PRIVATE_ROUTE;
    note.classList.toggle('pf-bad', to.length === 0);
  }

  dispose(): void {
    this.disposed = true;
    this.picker.dispose();
  }
}
