import { hoursOk, lastText, nextText, readJobs, runNow, scheduleText, setEvery, setSwitch, UNREADABLE, type JobRow, type JobsView, type Result } from '../jobs';
import { el, Panel, type AppContext } from './base';

/** How often the server is asked while the page is on screen, no sooner than this after the last answer ended. A hidden tab asks nothing. */
export const POLL_MS = 30_000;
/** The last error is cut to this many characters in the table; the whole of it is the cell's title. */
const ERROR_SHOWN = 80;

/** The background data jobs: whether each is on, how often it runs, how its last run went, when the next one is and what its last error was, with a switch, a gap box and Run now. All the work is
 * the server's (one writer of the jobs file, one starter of a job); this panel asks, shows the answer and never repeats a request on its own. Every text goes in as text. */
export class JobsPanel extends Panel {
  private view: JobsView | null = null;
  private problem = ''; // why the last fetch failed; the last good table stays on screen
  private endedAt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private inFlight = false;
  private refreshAfter = false; // a refresh was asked for while a poll was running: the answer of that poll may be older than the change, so one more follows it
  private deferred = false; // the table was not rebuilt because a gap box has the focus; it is, when the box loses it
  private readonly busy = new Set<string>(); // jobs with a request going
  private readonly notes = new Map<string, { text: string; bad: boolean }>(); // the last thing said about a job's request
  private confirming: string | null = null; // a switched-off job whose Run now waits for a second click
  private readonly head = el('div', 'jobs-head');
  private readonly status = el('div', 'note jobs-status');
  private readonly content = el('div', 'jobs-content');

  constructor(id: string, ctx: AppContext) {
    super(id, ctx);
    this.element.classList.add('jobs');
    this.setTitle('Jobs');
    document.addEventListener('visibilitychange', this.onVisibility);
    this.start();
  }

  private readonly onVisibility = (): void => {
    if (this.disposed) return;
    if (document.hidden) {
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      return;
    }
    this.schedule();
  };

  protected wantsLinkedSymbol(): boolean {
    return false;
  }

  protected build(): void {
    this.body.append(this.head, this.status, this.content);
    this.paint();
    this.schedule();
  }

  // ---- fetching ------------------------------------------------------------------------------------------------------------------------

  private schedule(): void {
    if (this.disposed || document.hidden || this.inFlight || this.timer) return;
    const delay = Math.max(0, this.endedAt + POLL_MS - Date.now());
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.poll();
    }, delay);
  }

  private async poll(): Promise<void> {
    if (this.inFlight || this.disposed || document.hidden) return;
    this.inFlight = true;
    try {
      await this.load();
    } finally {
      this.inFlight = false;
      this.endedAt = Date.now();
      if (this.refreshAfter) {
        this.refreshAfter = false;
        void this.poll();
      } else this.schedule();
    }
  }

  /** After a change or a run: ask at once (the page is on screen, the person just clicked), not at the next 30 seconds. */
  private async refreshNow(): Promise<void> {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    if (this.inFlight) {
      this.refreshAfter = true; // the one that is going may have been asked before the change; another follows it
      return;
    }
    await this.poll();
  }

  private async load(): Promise<void> {
    let fresh: JobsView | null = null;
    let problem = '';
    try {
      const r = await fetch('/api/jobs/table');
      let body: unknown = null;
      try {
        body = await r.json();
      } catch {
        /* told by the status */
      }
      if (r.ok) {
        const v = readJobs(body);
        if (v.rows.length === 0 && v.problem === UNREADABLE) problem = UNREADABLE;
        else fresh = v;
      } else problem = `the server answered ${r.status}`;
    } catch {
      problem = 'the server could not be reached';
    }
    if (this.disposed) return;
    if (fresh) this.view = fresh;
    this.problem = fresh ? '' : problem;
    this.paint();
  }

  // ---- actions -------------------------------------------------------------------------------------------------------------------------

  private async act(name: string, send: () => Promise<Result>, done: (r: Result) => string): Promise<void> {
    if (this.busy.has(name)) return;
    this.busy.add(name);
    this.paint();
    const result = await send();
    this.busy.delete(name);
    if (this.disposed) return;
    this.notes.set(name, { text: done(result), bad: result.kind !== 'ok' });
    if (result.kind === 'ok' && result.row && this.view) {
      const fresh = result.row;
      this.view = { ...this.view, rows: this.view.rows.map((r) => (r.name === fresh.name ? fresh : r)) }; // the row the server answered with, at once
    }
    this.paint();
    if (result.kind === 'ok' || (result.kind === 'error' && result.mayHaveRun)) void this.refreshNow(); // what the server holds now, not what this page guesses
  }

  private toggle(row: JobRow): void {
    void this.act(row.name, () => setSwitch(row.name, !row.enabled), (r) => (r.kind === 'ok' ? '' : r.text));
  }

  private commitHours(row: JobRow, input: HTMLInputElement): void {
    const typed = input.value;
    input.blur(); // leaving the box lets the table be rebuilt (see `paint`)
    const hours = hoursOk(typed);
    if (hours === null) {
      this.notes.set(row.name, { text: 'hours: a number from 0.25 to 744', bad: true });
      this.paint();
      return;
    }
    if (hours === row.everyHours) return;
    void this.act(row.name, () => setEvery(row.name, hours), (r) => (r.kind === 'ok' ? '' : r.text));
  }

  private run(row: JobRow): void {
    if (!row.enabled && this.confirming !== row.name) {
      this.confirming = row.name; // a switched-off job is run only after a second look
      this.paint();
      return;
    }
    this.confirming = null;
    void this.act(row.name, () => runNow(row.name), (r) => (r.kind === 'ok' ? 'started' : r.text));
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------------------------

  private paintHead(): void {
    this.head.replaceChildren();
    const v = this.view;
    if (!v) return;
    this.head.append(el('span', 'jobs-fact', `dashboard jobs: ${v.supervisorRunning ? 'running' : 'not running'}`));
    this.head.append(el('span', 'jobs-fact', scheduleText(v.schedule)));
    if (v.checks) this.head.append(el('span', `jobs-fact jobs-checks-${v.checks.verdict.replace(/[^a-z]/g, '')}`, `checks: ${v.checks.verdict}`));
  }

  private paint(): void {
    if (this.disposed) return;
    this.paintHead();
    this.status.classList.toggle('jobs-bad', this.problem !== '' || Boolean(this.view?.problem));
    this.status.textContent = this.problem ? (this.view ? `could not refresh: ${this.problem}` : this.problem) : (this.view?.problem ?? '');
    if (this.content.contains(document.activeElement) && document.activeElement instanceof HTMLInputElement) {
      this.deferred = true; // a gap is being typed: the table is left as it is until the box is left, so the typed text is not thrown away
      return;
    }
    this.deferred = false;
    this.content.replaceChildren();
    if (!this.view) {
      this.content.append(el('div', 'note', this.problem ? '' : 'loading…'));
      return;
    }
    const now = Date.now();
    const table = el('table', 'wl jobs-table');
    const head = el('tr', 'wl-head');
    for (const h of ['Job', 'On', 'Every (h)', 'Last run', 'Next', 'Last error', '']) head.append(el('th', '', h));
    table.append(head);
    for (const row of this.view.rows) {
      table.append(this.rowEl(row, now));
      if (this.confirming === row.name) table.append(this.confirmEl(row));
    }
    this.content.append(table);
  }

  private rowEl(row: JobRow, now: number): HTMLElement {
    const v = this.view as JobsView;
    const busy = this.busy.has(row.name);
    const tr = el('tr', `wl-row jobs-row${row.enabled ? '' : ' jobs-off'}`);
    tr.dataset.job = row.name;
    const sw = el('button', `btn jobs-switch${row.enabled ? ' on' : ''}`, row.enabled ? 'on' : 'off');
    sw.type = 'button';
    sw.disabled = busy;
    sw.setAttribute('role', 'switch');
    sw.setAttribute('aria-checked', String(row.enabled));
    sw.title = row.enabled ? 'Switch this job off (a run that is going is not stopped)' : 'Switch this job on';
    sw.addEventListener('click', () => this.toggle(row));
    const hours = el('input', 'jobs-hours');
    hours.type = 'text';
    hours.value = String(row.everyHours);
    hours.disabled = busy;
    hours.title = `Hours between runs after a good one (${row.defaultEveryHours} is the default; 0.25 to 744)`;
    hours.addEventListener('change', () => this.commitHours(row, hours));
    hours.addEventListener('blur', () => {
      if (this.deferred) {
        this.deferred = false;
        this.paint();
      }
    });
    hours.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') this.commitHours(row, hours);
    });
    const err = el('td', 'jobs-error');
    if (row.lastError) {
      err.textContent = row.lastError.length > ERROR_SHOWN ? `${row.lastError.slice(0, ERROR_SHOWN)}…` : row.lastError;
      err.title = row.lastError;
    }
    const act = el('td', 'jobs-act');
    const go = el('button', 'btn jobs-run', 'Run now');
    go.type = 'button';
    go.disabled = busy || row.running !== null;
    go.title = 'Start this job now, in the background (it uses the network; some jobs call a model)';
    go.addEventListener('click', () => this.run(row));
    act.append(go);
    const note = this.notes.get(row.name);
    if (busy) act.append(el('span', 'jobs-note', 'working…'));
    else if (note && note.text) act.append(el('span', `jobs-note${note.bad ? ' jobs-bad' : ''}`, note.text));
    const swCell = el('td');
    swCell.append(sw);
    const hoursCell = el('td', 'num');
    hoursCell.append(hours);
    tr.append(el('td', 'sym', row.name), swCell, hoursCell, el('td', 'jobs-last', lastText(row, now)), el('td', 'jobs-next', nextText(row, now, v.supervisorRunning, v.schedule.registered === true)), err, act);
    return tr;
  }

  private confirmEl(row: JobRow): HTMLElement {
    const tr = el('tr', 'jobs-confirm');
    const td = el('td');
    td.colSpan = 7;
    td.append(el('span', '', 'This job is switched off. Run it once now?'));
    const yes = el('button', 'btn jobs-yes', 'Run once');
    yes.type = 'button';
    yes.addEventListener('click', () => this.run(row));
    const no = el('button', 'btn jobs-no', 'Cancel');
    no.type = 'button';
    no.addEventListener('click', () => {
      this.confirming = null;
      this.paint();
    });
    td.append(yes, no);
    tr.append(td);
    return tr;
  }

  dispose(): void {
    document.removeEventListener('visibilitychange', this.onVisibility);
    if (this.timer) clearTimeout(this.timer);
    super.dispose();
  }
}
