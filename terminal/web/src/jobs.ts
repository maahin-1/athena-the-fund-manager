/** The data behind the Jobs panel: what `GET /api/jobs/table` says, in the words the panel shows, and the three requests it makes. No DOM here, so every sentence is tested directly.
 * The switches are written by the server through one writer (`athena.ops.switches`); this page only asks. Nothing here retries: a request whose answer was lost may have changed a switch or
 * started a job, and the page says so (`mayHaveRun`) and leaves the next step to the person. */

export const MIN_HOURS = 0.25;
export const MAX_HOURS = 744;

export interface RunningRow {
  pid: number;
  since: string;
  by: string;
}

export interface JobRow {
  name: string;
  enabled: boolean;
  everyHours: number;
  defaultEveryHours: number;
  running: RunningRow | null;
  lastOk: string | null;
  lastEnd: string | null;
  lastExit: number | null;
  lastError: string;
  failStreak: number;
  nextDue: string | null;
  dueNow: boolean;
}

export interface ScheduleView {
  /** True: the operating system's task is registered. False: it is not. Null: not known (not read yet, or the scheduler could not be asked). */
  registered: boolean | null;
  times: string[];
  problem: string;
  /** The server has not read the scheduler yet (its first answer is on the way). */
  pending: boolean;
}

export interface JobsView {
  rows: JobRow[];
  supervisorRunning: boolean;
  schedule: ScheduleView;
  checks: { verdict: string; at: string } | null;
  /** Why the view cannot be used, or the jobs file's own problem; null when there is none. */
  problem: string | null;
}

export const UNREADABLE = 'the server sent a jobs view this page cannot read';

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const text = (v: unknown): string => (typeof v === 'string' ? v : '');
const textOrNull = (v: unknown): string | null => (typeof v === 'string' && v !== '' ? v : null);
const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** One job's row as the server sends it (snake_case); null when it has no name. Missing fields take quiet defaults. */
export function readRow(raw: unknown): JobRow | null {
  if (!isObject(raw) || typeof raw.name !== 'string' || raw.name === '') return null;
  const running = isObject(raw.running) && finite(raw.running.pid) ? { pid: raw.running.pid, since: text(raw.running.since), by: text(raw.running.by) } : null;
  const every = finite(raw.every_hours) ? raw.every_hours : 0;
  return {
    name: raw.name,
    enabled: raw.enabled !== false,
    everyHours: every,
    defaultEveryHours: finite(raw.default_every_hours) ? raw.default_every_hours : every,
    running,
    lastOk: textOrNull(raw.last_ok),
    lastEnd: textOrNull(raw.last_end),
    lastExit: finite(raw.last_exit) ? raw.last_exit : null,
    lastError: text(raw.last_error),
    failStreak: finite(raw.fail_streak) && raw.fail_streak > 0 ? Math.floor(raw.fail_streak) : 0,
    nextDue: textOrNull(raw.next_due),
    dueNow: raw.due_now === true,
  };
}

export function readJobs(raw: unknown): JobsView {
  const empty: JobsView = { rows: [], supervisorRunning: false, schedule: { registered: null, times: [], problem: '', pending: false }, checks: null, problem: UNREADABLE };
  if (!isObject(raw) || !Array.isArray(raw.supervisor)) return empty;
  const sched = isObject(raw.schedule) ? raw.schedule : {};
  const checks = isObject(raw.checks) && typeof raw.checks.verdict === 'string' ? { verdict: raw.checks.verdict, at: text(raw.checks.at) } : null;
  const switches = isObject(raw.switches) ? text(raw.switches.problem) : '';
  return {
    rows: raw.supervisor.map(readRow).filter((r): r is JobRow => r !== null),
    supervisorRunning: isObject(raw.supervisor_process) && raw.supervisor_process.running === true,
    schedule: {
      registered: typeof sched.registered === 'boolean' ? sched.registered : null,
      times: Array.isArray(sched.times) ? sched.times.filter((t): t is string => typeof t === 'string') : [],
      problem: text(sched.problem),
      pending: sched.pending === true,
    },
    checks,
    problem: switches === '' ? null : switches,
  };
}

const MINUTE = 60_000;

/** "40 min", "2 h", "3 d": how long ago, or how long to wait, in one unit. */
function span(ms: number): string {
  const m = Math.max(0, Math.round(ms / MINUTE));
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h`;
  return `${Math.floor(h / 24)} d`;
}

/** "3 h 10 min" for a wait up to a day, so a person can plan by it; longer waits in days. */
function wait(ms: number): string {
  const m = Math.max(1, Math.round(ms / MINUTE));
  if (m < 60) return `${m} min`;
  if (m < 24 * 60) return `${Math.floor(m / 60)} h ${m % 60} min`;
  return `${Math.floor(m / (24 * 60))} d ${Math.floor((m % (24 * 60)) / 60)} h`;
}

const clock = (iso: string): string => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
};

/** When the job runs next, in words: off, running, due, or how long to wait. A job that is due runs only while something runs the jobs: the dashboard's own supervisor, or the schedule. */
export function nextText(row: JobRow, now: number, supervisorRunning: boolean, scheduleOn: boolean): string {
  if (!row.enabled) return 'off';
  if (row.running) {
    const at = clock(row.running.since);
    return at ? `running since ${at}` : 'running';
  }
  const due = row.nextDue === null ? null : Date.parse(row.nextDue);
  const overdue = row.dueNow || due === null || Number.isNaN(due) || due <= now;
  if (overdue) return supervisorRunning || scheduleOn ? 'due now' : "due; runs when the dashboard's jobs or the schedule run";
  return `in ${wait((due as number) - now)}`;
}

/** How the last run went: "ok 2 h ago", "failed 21 times in a row, last 40 min ago", "exit 3, 2 h ago" (the exchange stalled, the model was down, a lock was held), or "never". */
export function lastText(row: JobRow, now: number): string {
  const ago = (iso: string | null): string => {
    const t = iso === null ? NaN : Date.parse(iso);
    return Number.isNaN(t) ? '' : `${span(now - t)} ago`;
  };
  if (row.failStreak > 0) {
    const when = ago(row.lastEnd);
    const times = row.failStreak === 1 ? 'failed' : `failed ${row.failStreak} times in a row`;
    return when ? `${times}, last ${when}` : times;
  }
  if (row.lastOk !== null && (row.lastExit === 0 || row.lastExit === null)) return `ok ${ago(row.lastOk)}`.trim();
  if (row.lastExit !== null && row.lastExit !== 0) {
    const when = ago(row.lastEnd);
    return when ? `exit ${row.lastExit}, ${when}` : `exit ${row.lastExit}`;
  }
  return row.lastOk !== null ? `ok ${ago(row.lastOk)}`.trim() : 'never';
}

/** The hours in a text box, as a number, or null: plain digits (with a decimal part), from 0.25 to 744. The server checks again. */
export function hoursOk(input: string): number | null {
  if (!/^[0-9]+(\.[0-9]+)?$/.test(input.trim())) return null;
  const n = Number(input.trim());
  return n >= MIN_HOURS && n <= MAX_HOURS ? n : null;
}

/** The schedule line: whether the operating system's task is on, and when it runs. */
export function scheduleText(s: ScheduleView): string {
  if (s.pending) return 'schedule: reading…';
  if (s.registered === true) return `schedule: on${s.times.length ? ` at ${s.times.join(' and ')}` : ''}`;
  if (s.registered === false) return 'schedule: off';
  return s.problem ? `schedule: not known (${s.problem})` : 'schedule: not known';
}

export type Result = { kind: 'ok'; row: JobRow | null; pid?: number } | { kind: 'refused'; text: string } | { kind: 'error'; text: string; mayHaveRun: boolean };

type Fetch = typeof fetch;

async function answer(r: Response, accept: (body: Record<string, unknown>) => Result, changes: string): Promise<Result> {
  let body: unknown = null;
  try {
    body = await r.json();
  } catch {
    /* a body that is not JSON is told by the status */
  }
  const b = isObject(body) ? body : {};
  if (r.status === 200 || r.status === 202) return accept(b);
  const said = typeof b.error === 'string' ? b.error : '';
  if (r.status === 400 || r.status === 409) return { kind: 'refused', text: said || `refused (${r.status})` };
  const may = b.may_have_run === true;
  return { kind: 'error', mayHaveRun: may, text: may ? `no answer came back: it ${changes}; look at the table before trying again` : said || `the server answered ${r.status}` };
}

const unreadable: Result = { kind: 'error', text: UNREADABLE, mayHaveRun: false };

async function request(url: string, init: RequestInit, accept: (body: Record<string, unknown>) => Result, changes: string, f: Fetch): Promise<Result> {
  try {
    return await answer(await f(url, init), accept, changes);
  } catch {
    return { kind: 'error', text: 'the server could not be reached', mayHaveRun: false };
  }
}

const put = (name: string, body: Record<string, unknown>, f: Fetch): Promise<Result> =>
  request(`/api/jobs/${encodeURIComponent(name)}`, { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) }, (b) => {
    const row = readRow(isObject(b.job) ? b.job : null);
    return row ? { kind: 'ok', row } : unreadable;
  }, 'may have changed', f);

export const setSwitch = (name: string, enabled: boolean, f: Fetch = fetch): Promise<Result> => put(name, { enabled }, f);
export const setEvery = (name: string, hours: number, f: Fetch = fetch): Promise<Result> => put(name, { every_hours: hours }, f);

/** Start the job now, in the background, also when it is switched off. 202: started. 409: a lock is held, and the text says by whom. */
export const runNow = (name: string, f: Fetch = fetch): Promise<Result> =>
  request(`/api/jobs/${encodeURIComponent(name)}/run`, { method: 'POST' }, (b) => (b.started === true ? { kind: 'ok', row: null, pid: finite(b.pid) ? b.pid : undefined } : unreadable), 'may have started', f);
