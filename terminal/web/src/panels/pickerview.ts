import {
  AUTOMATIC_VALUE, analystFamily, findModel, judgeConflict, listStatus, MODEL_ID, MODEL_ID_TEXT, optionGroups, optionValue, OTHER_VALUE,otherCount, parseOptionValue, pickFamily, picksBody,
  readPicker, readRefresh, sameFamilyNote, staleRoutes,
  type Pick, type PickerRoute, type PickerView,
} from '../modelpicker';
import { POLL_MS } from '../chat';
import { CONTAINED_AGENTS } from '../settings';
import { el } from './base';
import { checkbox, json, postRefresh, section, why } from './viewkit';

const ROLE_LABEL: Record<string, string> = { specialist: 'Analysts', judge: 'Judge', chat: 'Chat' };
export const PICKER_INTRO = 'Pick a model for each role, or leave Automatic (the provider order above).';
export const NOTHING_CONNECTED = 'Connect a provider or coding agent first';
const CONNECT_HINT = 'Connect it in the Connections tab.';
const UNREADABLE = 'the server sent a model picker this page cannot read';
const UNREACHABLE = 'the server could not be reached';
export const FAMILY_UNKNOWN = 'Family not known for this id: the "Judge from another family" rule cannot check it.';
export const CONTAINED_ROUTE_NOTE = 'its own tools cannot be switched off: an answer in which it used one is refused, and broker data is never sent to it';
const SHOW_OTHER_LABEL = 'Show other models (embeddings, image, audio…)';
/** How many times in a row the job's state may fail to be read before the page stops asking. */
const POLL_TRIES = 5;
const KNOWN_FAMILY = (family: string): boolean => family !== '' && family !== 'unknown';

/** The "Models for the analysis" section of the Settings view: one select per role (analysts, judge, chat), the badge of what is picked,
 * and Save. Everything the server says is drawn with `textContent` (or an attribute); the page never receives or shows a key. */
export class PickerPanel {
  readonly element = section('Models for the analysis', 'picker');
  private readonly body = el('div', 'picker-body');
  private readonly openConnections: (() => void) | undefined;
  private readonly onView: ((v: PickerView) => void) | undefined;
  private view: PickerView | null = null;
  private problem = '';
  private saving = false;
  private disposed = false;
  // the page's own, unsaved choice for each role
  private sel: Record<string, string> = {};
  private otherRoute: Record<string, string> = {};
  private otherModel: Record<string, string> = {};
  private fallback: Record<string, boolean> = {};
  private saveBtn: HTMLButtonElement | null = null;
  private conflictEl: HTMLElement | null = null;
  private idNotes = new Map<string, HTMLElement>();
  private familyNotes = new Map<string, HTMLElement>();
  private sameFamilyEl: HTMLElement | null = null;
  // the detected model lists
  private showOther = false;
  private refreshing = false;
  private refreshNote = '';
  private again: readonly string[] | 'all' | null = null; // asked while another refresh ran: ask once more when it ends
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;
  private misses = 0;
  private askedOnOpen = false;
  private saveRefused = false;

  constructor(opts: { openConnections?: () => void; onView?: (v: PickerView) => void } = {}) {
    this.openConnections = opts.openConnections;
    this.onView = opts.onView;
    this.element.append(this.body);
    this.paint();
    void this.refresh();
  }

  /** Read the view again. An unsaved choice is kept; a view with nothing unsaved is drawn as the server has it. */
  async refresh(): Promise<void> {
    await this.load(false);
  }

  dispose(): void {
    this.disposed = true;
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = null;
  }

  private async load(reset: boolean, keepProblem = false): Promise<void> {
    try {
      const r = await fetch('/api/models/picker');
      const body = await json(r);
      if (this.disposed) return;
      if (r.ok) {
        const next = readPicker(body);
        if (next) {
          const keep = !reset && this.view !== null && this.dirty();
          this.view = next;
          this.onView?.(next); // the Settings note names who receives broker data from the saved chat pick
          if (!keep) this.reset(next);
          if (!keepProblem) this.problem = '';
          if (!this.askedOnOpen) {
            this.askedOnOpen = true; // once per view: the list shown now stays until the new one is read
            const stale = staleRoutes(next);
            if (stale.length) void this.startRefresh(stale);
          }
        } else this.problem = UNREADABLE;
      } else this.problem = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.problem = UNREACHABLE;
    }
    this.paint();
  }

  // ---- state ---------------------------------------------------------------------------------------------------------------------------

  private reset(v: PickerView): void {
    const first = v.routes.find((r) => r.usable)?.route ?? '';
    this.sel = {};
    this.otherRoute = {};
    this.otherModel = {};
    this.fallback = {};
    for (const role of v.roles) {
      const p = v.picks[role] ?? null;
      this.sel[role] = p ? optionValue(p.route, p.model) : AUTOMATIC_VALUE;
      this.fallback[role] = p ? p.fallback : true;
      this.otherRoute[role] = first;
      this.otherModel[role] = '';
    }
  }

  private invalid(role: string): boolean {
    return this.sel[role] === OTHER_VALUE && !MODEL_ID.test(this.otherModel[role] ?? '');
  }

  private effectivePick(role: string): Pick | null {
    const value = this.sel[role] ?? AUTOMATIC_VALUE;
    const fallback = this.fallback[role] !== false;
    if (value === AUTOMATIC_VALUE) return null;
    if (value === OTHER_VALUE) {
      const route = this.otherRoute[role] ?? '';
      const model = this.otherModel[role] ?? '';
      return route && MODEL_ID.test(model) ? { route, model, fallback } : null;
    }
    const parsed = parseOptionValue(value);
    return parsed ? { ...parsed, fallback } : null;
  }

  private effective(v: PickerView): Record<string, Pick | null> {
    return Object.fromEntries(v.roles.map((role) => [role, this.effectivePick(role)]));
  }

  private dirty(): boolean {
    const v = this.view;
    if (!v) return false;
    const saved = picksBody(v.picks);
    const now = picksBody(this.effective(v));
    return JSON.stringify(saved) !== JSON.stringify(now) || v.roles.some((role) => this.invalid(role));
  }

  private usable(): boolean {
    return this.view?.routes.some((r) => r.usable) === true;
  }

  private conflictText(v: PickerView): string | null {
    const local = judgeConflict(v, this.effective(v));
    if (local) return local;
    return this.dirty() ? null : v.conflict;
  }

  private canSave(v: PickerView): boolean {
    return !this.saving && this.usable() && this.dirty() && !v.roles.some((r) => this.invalid(r)) && judgeConflict(v, this.effective(v)) === null;
  }

  // ---- the save ------------------------------------------------------------------------------------------------------------------------

  private async save(): Promise<void> {
    const v = this.view;
    if (!v || !this.canSave(v)) return;
    this.saving = true;
    this.paint();
    try {
      const r = await fetch('/api/models/picks', { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify(picksBody(this.effective(v))) });
      const body = await json(r);
      if (this.disposed) return;
      this.problem = r.ok ? '' : why(r.status, body);
      this.saveRefused = !r.ok;
      this.saving = false;
      await this.load(r.ok, !r.ok); // a saved pick is drawn as the server now has it; a refused one stays editable
      return;
    } catch {
      if (this.disposed) return;
      this.problem = UNREACHABLE;
    }
    this.saving = false;
    this.paint();
  }

  // ---- the model lists ------------------------------------------------------------------------------------------------------------------

  private async startRefresh(routes: readonly string[] | 'all'): Promise<void> {
    if (this.refreshing) return;
    this.refreshing = true;
    this.refreshNote = '';
    this.paint();
    try {
      const r = await postRefresh(routes);
      const body = await json(r);
      if (this.disposed) return;
      if (r.status === 202 || r.status === 409) {
        this.again = r.status === 409 ? routes : null;
        this.misses = 0;
        this.pollRefresh();
        return;
      }
      this.refreshNote = why(r.status, body);
    } catch {
      if (this.disposed) return;
      this.refreshNote = UNREACHABLE;
    }
    this.refreshing = false;
    this.paint();
  }

  private pollRefresh(): void {
    if (this.disposed) return;
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.pollRefreshOnce();
    }, POLL_MS);
  }

  private async pollRefreshOnce(): Promise<void> {
    let job: ReturnType<typeof readRefresh> = null;
    try {
      const r = await fetch('/api/models/refresh');
      job = r.ok ? readRefresh(await json(r)) : null;
    } catch {
      /* counted below */
    }
    if (this.disposed) return;
    this.misses = job ? 0 : this.misses + 1;
    if (job?.state === 'running' || (!job && this.misses < POLL_TRIES)) {
      this.pollRefresh();
      return;
    }
    this.refreshing = false;
    const again = job ? this.again : null;
    this.again = null;
    this.refreshNote = job ? job.problem : 'the state of the refresh could not be read';
    await this.load(false, this.saveRefused); // after a failed job too: it may have saved some lists before it was stopped
    if (again && !this.disposed) await this.startRefresh(again);
  }

  /** One line per route that can be used, the button that reads the lists again, and the switch for the folded group. */
  private listsBox(v: PickerView): HTMLElement {
    const box = el('div', 'picker-lists');
    const others = otherCount(v);
    if (others > 0) {
      box.append(checkbox(`${SHOW_OTHER_LABEL}: ${others}`, this.showOther, false, (on) => {
        this.showOther = on;
        this.paint();
      }, 'picker-other-models'));
    }
    for (const r of v.routes.filter((x) => x.usable)) {
      const line = this.listLine(r);
      if (line) box.append(line);
    }
    if (this.usable()) {
      const refresh = el('button', 'btn picker-refresh', this.refreshing ? 'Refreshing models…' : 'Refresh models');
      refresh.type = 'button';
      refresh.disabled = this.refreshing;
      refresh.addEventListener('click', () => void this.startRefresh('all'));
      box.append(refresh);
    }
    const note = el('div', 'note pf-bad picker-refresh-note', this.refreshNote);
    note.hidden = !this.refreshNote;
    box.append(note);
    return box;
  }

  private listLine(r: PickerRoute): HTMLElement | null {
    const parts: HTMLElement[] = [];
    const status = listStatus(r);
    if (status) parts.push(el('span', 'picker-list-status', status));
    if (CONTAINED_AGENTS.includes(r.route)) parts.push(el('span', 'picker-contained', CONTAINED_ROUTE_NOTE));
    if (!parts.length) return null;
    const line = el('div', 'note picker-list');
    line.dataset.route = r.route;
    line.append(el('span', 'picker-list-route', r.kind === 'custom' ? `Other API "${r.label}"` : r.label));
    for (const part of parts) line.append(' · ', part);
    return line;
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------------------------

  private paint(): void {
    if (this.disposed) return;
    const active = this.element.querySelector<HTMLElement>(':focus');
    const focused = active?.dataset.role;
    const focusedClass = active?.classList[0];
    this.body.replaceChildren();
    this.saveBtn = null;
    this.conflictEl = null;
    this.idNotes.clear();
    this.familyNotes.clear();
    this.sameFamilyEl = null;
    this.body.append(el('div', 'note picker-intro', PICKER_INTRO));
    const problem = el('div', 'note pf-bad picker-problem');
    problem.textContent = this.problem;
    problem.hidden = !this.problem;
    this.body.append(problem);
    const v = this.view;
    if (!v) {
      if (!this.problem) this.body.append(el('div', 'note', 'loading…'));
      return;
    }
    if (v.problem) this.body.append(el('div', 'note pf-bad picker-view-problem', v.problem));
    const usable = this.usable();
    if (!usable) this.body.append(this.emptyState());
    for (const role of v.roles) this.body.append(this.roleRow(v, role, usable));
    this.conflictEl = el('div', 'note pf-bad picker-conflict');
    const save = el('button', 'btn picker-save', this.saving ? 'Saving…' : 'Save');
    save.type = 'button';
    save.addEventListener('click', () => void this.save());
    this.saveBtn = save;
    this.body.append(this.conflictEl, save);
    this.body.append(this.listsBox(v));
    for (const r of v.routes.filter((x) => !x.usable && x.state !== 'not_supported')) {
      // a route that offers no group: say why, with the reason the server's view carries for it
      const off = el('div', 'note picker-route-off', r.reason ? `${r.label} is not connected: ${r.reason}. ${CONNECT_HINT}` : `${r.label} is not connected. ${CONNECT_HINT}`);
      off.dataset.route = r.route;
      this.body.append(off);
    }
    const missing = v.routes.filter((r) => !r.usable && r.state === 'not_supported');
    if (missing.length) this.body.append(el('div', 'note picker-unsupported', `Not available here: ${missing.map((r) => (r.reason ? `${r.label} (${r.reason})` : r.label)).join(' · ')}`));
    if (v.customToolsNote) this.body.append(el('div', 'note picker-tools-note', v.customToolsNote));
    this.syncStatus();
    // a repaint (a finished refresh) must not move the cursor out of the field it was in
    if (focused && focusedClass) this.body.querySelector<HTMLElement>(`.${CSS.escape(focusedClass)}[data-role="${CSS.escape(focused)}"]`)?.focus();
  }

  /** Redraw only what depends on the text being typed: Save, the conflict and the id notes. The fields keep their focus. */
  private syncStatus(): void {
    const v = this.view;
    if (!v) return;
    if (this.saveBtn) this.saveBtn.disabled = !this.canSave(v);
    if (this.conflictEl) {
      const text = this.conflictText(v);
      this.conflictEl.textContent = text ?? '';
      this.conflictEl.hidden = !text;
    }
    for (const [role, note] of this.idNotes) {
      const bad = this.invalid(role) && (this.otherModel[role] ?? '') !== '';
      note.textContent = bad ? MODEL_ID_TEXT : '';
      note.hidden = !bad;
    }
    for (const [role, hint] of this.familyNotes) {
      const pick = this.effectivePick(role);
      const unknown = v.judgeOtherFamily && pick !== null && findModel(v, pick) === null && !KNOWN_FAMILY(pickFamily(v, pick).family);
      hint.textContent = unknown ? FAMILY_UNKNOWN : '';
      hint.hidden = !unknown;
    }
    if (this.sameFamilyEl) {
      const same = sameFamilyNote(v, this.effective(v));
      this.sameFamilyEl.textContent = same ?? '';
      this.sameFamilyEl.hidden = !same;
    }
  }

  private emptyState(): HTMLElement {
    const box = el('div', 'picker-empty');
    box.append(el('div', 'note picker-empty-text', NOTHING_CONNECTED));
    if (this.openConnections) {
      const open = el('button', 'btn picker-open', 'Open Connections');
      open.type = 'button';
      open.addEventListener('click', () => this.openConnections?.());
      box.append(open);
    }
    return box;
  }

  private roleRow(v: PickerView, role: string, usable: boolean): HTMLElement {
    const box = el('div', 'picker-role');
    box.dataset.role = role;
    const line = el('div', 'set-row picker-line');
    line.append(el('span', 'set-name picker-name', ROLE_LABEL[role] ?? role), this.roleSelect(v, role, usable));
    if (usable && this.sel[role] === OTHER_VALUE) line.append(...this.otherFields(v, role));
    if (usable && role !== 'chat') {
      const box = checkbox('fall back if it fails', this.fallback[role] !== false, false, (on) => {
        this.fallback[role] = on;
        this.syncStatus();
      }, 'picker-fallback');
      box.dataset.role = role;
      line.append(box);
    }
    box.append(line);
    const pick = this.effectivePick(role);
    if (usable && pick) box.append(this.badgeRow(v, role, pick));
    const saved = v.picks[role] ?? null;
    if (saved?.issue && pick && pick.route === saved.route && pick.model === saved.model) {
      const issue = el('div', 'note pf-bad picker-issue');
      issue.dataset.role = role;
      issue.textContent = saved.issue;
      box.append(issue);
    }
    const note = el('div', 'note pf-bad picker-id-note');
    note.dataset.role = role;
    note.hidden = true;
    this.idNotes.set(role, note);
    box.append(note);
    if (role !== 'chat') {
      const hint = el('div', 'note picker-family-hint');
      hint.dataset.role = role;
      hint.hidden = true;
      this.familyNotes.set(role, hint);
      box.append(hint);
    }
    if (role === 'judge') {
      const same = el('div', 'note picker-same-family'); // spec 3.2: the rule is off and judge and analysts share a family
      same.dataset.role = role;
      same.hidden = true;
      this.sameFamilyEl = same;
      box.append(same);
    }
    return box;
  }

  private roleSelect(v: PickerView, role: string, usable: boolean): HTMLSelectElement {
    const select = el('select', 'picker-select');
    select.dataset.role = role;
    select.setAttribute('aria-label', `${ROLE_LABEL[role] ?? role} model`);
    select.disabled = !usable;
    select.append(new Option('Automatic', AUTOMATIC_VALUE));
    if (usable) {
      // the judge options follow the family the analysts would use with the page's own, unsaved choice
      const family = analystFamily(v, this.effective(v)).family;
      const groups = optionGroups({ ...v, analystFamily: family }, role, { showOther: this.showOther, keep: this.sel[role] });
      const values = new Set<string>([AUTOMATIC_VALUE, OTHER_VALUE]);
      for (const g of groups) {
        const group = document.createElement('optgroup');
        group.label = g.label;
        for (const o of g.options) {
          const option = new Option(o.text, o.value);
          option.disabled = o.disabled;
          group.append(option);
          values.add(o.value);
        }
        select.append(group);
      }
      const current = this.sel[role] ?? AUTOMATIC_VALUE;
      if (!values.has(current)) select.append(this.keptOption(v, current)); // a saved pick the list does not offer (a typed id, or a route that is off now)
      select.append(new Option('Other model id…', OTHER_VALUE));
    }
    select.value = usable ? (this.sel[role] ?? AUTOMATIC_VALUE) : AUTOMATIC_VALUE;
    select.title = select.options[select.selectedIndex]?.text ?? ''; // the column is narrow: the select may cut the text, the tooltip keeps all of it
    select.addEventListener('change', () => {
      this.sel[role] = select.value;
      if (role === 'chat') this.fallback[role] = true;
      this.paint();
    });
    return select;
  }

  private keptOption(v: PickerView, value: string): HTMLOptionElement {
    const parsed = parseOptionValue(value);
    const route = parsed ? v.routes.find((r) => r.route === parsed.route) : undefined;
    const text = parsed ? `${parsed.model} · via ${route?.label ?? parsed.route}${route?.usable ? '' : ' (not available now)'}` : value;
    return new Option(text, value);
  }

  private otherFields(v: PickerView, role: string): HTMLElement[] {
    const where = el('select', 'picker-other-route');
    where.dataset.role = role;
    where.setAttribute('aria-label', `${ROLE_LABEL[role] ?? role} route`);
    for (const r of v.routes) if (r.usable) where.append(new Option(r.label, r.route));
    where.value = this.otherRoute[role] ?? '';
    where.addEventListener('change', () => {
      this.otherRoute[role] = where.value;
      this.syncStatus();
    });
    const id = el('input', 'picker-other-id');
    id.type = 'text';
    id.dataset.role = role;
    id.placeholder = 'model id';
    id.maxLength = 100;
    id.autocomplete = 'off';
    id.spellcheck = false;
    id.value = this.otherModel[role] ?? '';
    id.setAttribute('aria-label', `${ROLE_LABEL[role] ?? role} model id`);
    id.addEventListener('input', () => {
      this.otherModel[role] = id.value;
      this.syncStatus();
    });
    return [where, id];
  }

  private badgeRow(v: PickerView, role: string, pick: Pick): HTMLElement {
    const row = el('div', 'note picker-badge');
    row.dataset.role = role;
    const found = findModel(v, pick);
    const saved = v.picks[role] ?? null;
    const same = saved !== null && saved.route === pick.route && saved.model === pick.model;
    const line = found?.model.line ?? (same ? saved.badge.line : '') ?? '';
    const family = found?.model.familyName ?? (same ? saved.badge.family_name : '') ?? '';
    const kind = found?.route.kind ?? (same ? saved.badge.route : '') ?? '';
    const cost = found?.model.cost ?? (same ? saved.cost : '') ?? '';
    const parts = [[line, family, kind].filter(Boolean).join(' · '), `${pick.route}:${pick.model}`, cost].filter(Boolean);
    for (const [i, part] of parts.entries()) row.append(el('span', i === 0 ? 'picker-badge-family' : i === 1 ? 'picker-badge-id' : 'picker-badge-cost', part));
    return row;
  }
}
