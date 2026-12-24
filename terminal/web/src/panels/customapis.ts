import { customBody, customIdProblem, CUSTOM_LIMITS, OTHER_TOOLS_TITLE, readCustomConns, readOtherToolsNote, REFUSE, typedIdsUnreadable, type CustomConn } from '../connections';
import { el } from './base';
import { json, row, section, why } from './viewkit';

/** The two sections of the Connections view that come from the model picker's view: "Other APIs (OpenAI-compatible)" and the "Other coding tools" row.
 *
 * Every key field here is a password field that is never filled from anything the server sent, is read once when a button is pressed, and is empty again before the request leaves.
 * The page never learns a key: the server says "set" or "not set". Everything the server says is drawn with `textContent`.
 * The coding-tools row has no input, no button and no link: Athena does not run a program or flags that a person types, and the row only says why and what to do instead. */
export class CustomApis {
  readonly apis = section('Other APIs (OpenAI-compatible)', 'conn-custom');
  readonly tools = section(OTHER_TOOLS_TITLE, 'conn-tools');
  private conns: CustomConn[] = [];
  private note = readOtherToolsNote(null);
  private loadProblem = '';
  private actionProblem = '';
  private editing = '';
  private retype = false; // the connection being edited lists its own models, so the typed ids are not known to the page
  private disposed = false;
  private readonly rowKeys = new Map<string, HTMLInputElement>();
  private readonly idInput = field('conn-custom-id', 'Name', 'text');
  private readonly labelInput = field('conn-custom-label', 'Label', 'text');
  private readonly urlInput = field('conn-custom-url', 'Base URL', 'text');
  private readonly modelsInput = field('conn-custom-models', 'Model ids', 'text');
  private readonly keyInput = field('conn-custom-key', 'Key (optional)', 'password');

  /** `onChanged` gets the route whose models may now differ, or null. `onRead` gets each picker view that was read. */
  constructor(private readonly onChanged: (route: string | null) => void = () => undefined, private readonly onRead: (view: unknown) => void = () => undefined) {
    this.paint();
  }

  /** Read the picker's view again and redraw. */
  async load(): Promise<void> {
    try {
      const r = await fetch('/api/models/picker');
      const body = await json(r);
      if (this.disposed) return;
      if (r.ok && typedIdsUnreadable(body)) this.loadProblem = 'the server sent a model picker this page cannot read';
      else if (r.ok) {
        this.conns = readCustomConns(body);
        this.note = readOtherToolsNote(body);
        this.loadProblem = '';
        this.onRead(body);
      } else this.loadProblem = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.loadProblem = 'the server could not be reached';
    }
    this.paint();
  }

  dispose(): void {
    this.disposed = true;
    this.clearKeys();
  }

  private clearKeys(): void {
    this.keyInput.value = '';
    for (const input of this.rowKeys.values()) input.value = '';
  }

  // ---- changes -------------------------------------------------------------------------------------------------------------------------

  /** Send one request. Returns true when the server took it; otherwise the problem is set to its own text. */
  private async send(url: string, method: string, body?: unknown): Promise<boolean> {
    try {
      const r = await fetch(url, body === undefined ? { method } : { method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
      if (r.ok) return true;
      this.actionProblem = why(r.status, await json(r));
    } catch {
      this.actionProblem = 'the server could not be reached';
    }
    return false;
  }

  private async save(): Promise<void> {
    const id = this.idInput.value.trim();
    const key = this.keyInput.value;
    this.keyInput.value = ''; // empty before anything is sent, and whatever the answer is
    this.actionProblem = '';
    const refusal = this.refusal(id);
    if (refusal) {
      this.actionProblem = refusal;
      this.paint();
      return;
    }
    const body = customBody(this.labelInput.value, this.urlInput.value, this.modelsInput.value);
    if (typeof body === 'string') {
      this.actionProblem = body;
      this.paint();
      return;
    }
    const url = `/api/models/custom/${encodeURIComponent(id)}`;
    let ok = await this.send(url, 'PUT', body);
    if (ok && key) ok = await this.send(`${url}/key`, 'PUT', { value: key });
    if (this.disposed) return;
    if (ok) this.resetForm();
    await this.load();
    this.onChanged(ok ? `custom:${id}` : null);
  }

  private refusal(id: string): string | null {
    const bad = customIdProblem(id);
    if (bad) return bad;
    if (!this.conns.some((c) => c.id === id) && this.conns.length >= CUSTOM_LIMITS.connectionsMax) return REFUSE.tooMany;
    return null;
  }

  private async setKey(id: string): Promise<void> {
    const input = this.rowKeys.get(id);
    const value = input?.value ?? '';
    if (input) input.value = '';
    if (!value) return;
    this.actionProblem = '';
    const ok = await this.send(`/api/models/custom/${encodeURIComponent(id)}/key`, 'PUT', { value });
    if (this.disposed) return;
    await this.load();
    this.onChanged(ok ? `custom:${id}` : null);
  }

  private async deleteKey(id: string): Promise<void> {
    const input = this.rowKeys.get(id);
    if (input) input.value = '';
    this.actionProblem = '';
    const ok = await this.send(`/api/models/custom/${encodeURIComponent(id)}/key`, 'DELETE');
    if (this.disposed) return;
    await this.load();
    this.onChanged(ok ? `custom:${id}` : null);
  }

  private async remove(id: string): Promise<void> {
    this.actionProblem = '';
    const input = this.rowKeys.get(id);
    if (input) input.value = '';
    await this.send(`/api/models/custom/${encodeURIComponent(id)}`, 'DELETE');
    if (this.disposed) return;
    this.rowKeys.delete(id);
    if (this.editing === id) this.resetForm();
    await this.load();
    this.onChanged(null);
  }

  private edit(c: CustomConn): void {
    this.editing = c.id;
    this.idInput.value = c.id;
    this.labelInput.value = c.label;
    this.urlInput.value = c.baseUrl;
    this.retype = c.listed !== undefined && !c.typedIds; // a listed connection shows the server's ids: without the typed ones they must be typed again
    this.modelsInput.value = (c.typedIds ?? c.models).join(', ');
    this.keyInput.value = ''; // a key is never shown, so there is nothing to edit
    this.actionProblem = '';
    this.paint();
  }

  private resetForm(): void {
    this.editing = '';
    this.retype = false;
    for (const input of [this.idInput, this.labelInput, this.urlInput, this.modelsInput, this.keyInput]) input.value = '';
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------------------------

  private paint(): void {
    if (this.disposed) return;
    const focused = document.activeElement;
    this.apis.replaceChildren(el('h3', 'set-title', 'Other APIs (OpenAI-compatible)'));
    this.apis.append(el('div', 'note', 'For another vendor’s API, or a model server on this computer (Ollama, LM Studio, llama.cpp). A key is kept in this computer’s .athena folder and sent only to its own address.'));
    const problem = [this.loadProblem, this.actionProblem].filter(Boolean).join(' · ');
    const problemBox = el('div', 'note pf-bad conn-custom-problem');
    problemBox.textContent = problem;
    problemBox.hidden = problem === '';
    this.apis.append(problemBox);
    if (this.conns.length === 0 && !this.loadProblem) this.apis.append(el('div', 'note conn-custom-none', 'No other API has been added.'));
    for (const c of this.conns) this.apis.append(this.connRow(c));
    this.apis.append(this.form());
    this.tools.replaceChildren(el('h3', 'set-title', OTHER_TOOLS_TITLE), el('div', 'note conn-tools-note', this.note));
    if (focused instanceof HTMLElement && this.apis.contains(focused)) focused.focus();
  }

  private connRow(c: CustomConn): HTMLElement {
    const line = el('div', 'conn-custom-row');
    line.dataset.custom = c.id;
    const head = row('conn-head');
    head.append(el('span', 'set-name', c.label), el('span', 'conn-custom-url-text note', c.baseUrl), el('span', `conn-state ${c.key === 'set' ? 'up' : 'flat'}`, `key ${c.key}`));
    line.append(head, el('div', 'note conn-custom-models-text', c.listed === undefined ? c.models.join(', ') : `${c.listed} models listed by the server`));
    const actions = row('conn-actions');
    actions.append(this.button('Edit', 'conn-custom-edit', () => this.edit(c)));
    let input = this.rowKeys.get(c.id);
    if (!input) {
      input = field('conn-custom-key-input', `${c.label} key`, 'password');
      this.rowKeys.set(c.id, input);
    }
    actions.append(input, this.button('Set key', 'conn-custom-key-set', () => void this.setKey(c.id)));
    if (c.key === 'set') actions.append(this.button('Delete key', 'conn-custom-key-delete', () => void this.deleteKey(c.id)));
    actions.append(this.button('Delete', 'conn-custom-delete', () => void this.remove(c.id)));
    line.append(actions);
    return line;
  }

  private form(): HTMLElement {
    const box = el('div', 'conn-custom-form');
    this.idInput.disabled = this.editing !== '';
    const fields: [string, HTMLInputElement, string][] = [
      ['Name', this.idInput, '(a-z, 0-9, -, up to 24)'],
      ['Label', this.labelInput, ''],
      ['Base URL', this.urlInput, ''],
      ['Model ids', this.modelsInput, '(comma separated, 1 to 8)'],
      ['Key', this.keyInput, '(optional; sent only to this address)'],
    ];
    box.append(el('div', 'set-name', this.editing ? `Edit ${this.editing}` : 'Add'));
    for (const [name, input, hint] of fields) {
      const line = row('conn-custom-field');
      line.append(el('span', 'conn-custom-field-name', name), input);
      if (hint) line.append(el('span', 'note', hint));
      box.append(line);
    }
    if (this.retype) box.append(el('div', 'note conn-custom-retype', 'This server lists its own models, so the ids typed before are not shown: type the model ids again to save a change.'));
    const actions = row('conn-actions');
    actions.append(this.button('Save', 'conn-custom-save', () => void this.save()));
    if (this.editing) actions.append(this.button('Cancel', 'conn-custom-cancel', () => { this.resetForm(); this.actionProblem = ''; this.paint(); }));
    box.append(actions);
    return box;
  }

  private button(text: string, cls: string, onClick: () => void): HTMLButtonElement {
    const b = el('button', `btn ${cls}`, text);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
  }
}

function field(cls: string, label: string, type: 'text' | 'password'): HTMLInputElement {
  const input = el('input', cls);
  input.type = type;
  input.autocomplete = 'off';
  input.spellcheck = false;
  input.setAttribute('aria-label', label);
  if (type === 'text') input.maxLength = 400;
  return input;
}
