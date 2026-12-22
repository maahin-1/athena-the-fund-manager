import { describe, expect, it } from 'vitest';
import { hoursOk, lastText, nextText, readJobs, readRow, runNow, scheduleText, setEvery, setSwitch, UNREADABLE, type JobRow } from '../src/jobs';

const NOW = Date.parse('2026-12-22T12:00:00Z');
const ago = (ms: number): string => new Date(NOW - ms).toISOString();
const later = (ms: number): string => new Date(NOW + ms).toISOString();
const MIN = 60_000;
const HOUR = 60 * MIN;

const row = (over: Partial<JobRow> = {}): JobRow => ({
  name: 'prices', enabled: true, everyHours: 6, defaultEveryHours: 6, running: null, lastOk: null, lastEnd: null, lastExit: null, lastError: '', failStreak: 0, nextDue: null, dueNow: false, ...over,
});

const raw = (over: Record<string, unknown> = {}) => ({
  name: 'prices', enabled: true, every_hours: 6, default_every_hours: 6, running: null, last_start: 's', last_end: ago(40 * MIN), last_ok: ago(2 * HOUR), last_exit: 0, last_reason: null, last_error: '',
  fail_streak: 0, next_due: later(3 * HOUR + 10 * MIN), due_now: false, ...over,
});

const full = () => ({
  jobs: [],
  supervisor: [raw(), raw({ name: 'derivs', enabled: false, every_hours: 24, default_every_hours: 6, last_error: 'the exchange stalled' })],
  supervisor_process: { running: true, pid: 9, heartbeat: 'h' },
  schedule: { registered: true, times: ['08:00', '20:30'], problem: '' },
  checks: { verdict: 'warn', at: 'x', lines: [] },
  switches: { file: '.athena/jobs.json', present: true, config: {}, problem: '' },
});

describe('readJobs', () => {
  it('reads a full answer', () => {
    const v = readJobs(full());
    expect(v.rows.map((r) => r.name)).toEqual(['prices', 'derivs']);
    expect(v.rows[1]).toMatchObject({ enabled: false, everyHours: 24, defaultEveryHours: 6, lastError: 'the exchange stalled' });
    expect(v.supervisorRunning).toBe(true);
    expect(v.schedule).toEqual({ registered: true, times: ['08:00', '20:30'], problem: '', pending: false });
    expect(v.checks).toEqual({ verdict: 'warn', at: 'x' });
    expect(v.problem).toBeNull();
  });

  it('tolerates missing fields, a pending schedule and a problem with the jobs file', () => {
    const v = readJobs({ supervisor: [{ name: 'ipo' }, { nothing: 1 }, 5, null], schedule: { registered: null, problem: '', pending: true }, switches: { problem: '/x/jobs.json is not a jobs file' } });
    expect(v.rows).toHaveLength(1);
    expect(v.rows[0]).toMatchObject({ name: 'ipo', enabled: true, everyHours: 0, running: null, lastError: '', failStreak: 0, nextDue: null });
    expect(v.schedule).toMatchObject({ registered: null, pending: true });
    expect(v.problem).toBe('/x/jobs.json is not a jobs file');
    expect(v.supervisorRunning).toBe(false);
  });

  it('says it cannot read an answer that is not a jobs view', () => {
    for (const garbage of [{}, null, 5, 'x', [], { supervisor: 'no' }]) {
      const v = readJobs(garbage);
      expect(v.rows).toEqual([]);
      expect(v.problem).toBe(UNREADABLE);
    }
  });

  it('reads a running row and ignores a row with no usable pid', () => {
    expect(readRow(raw({ running: { pid: 7, since: 't', by: 'run now' } }))?.running).toEqual({ pid: 7, since: 't', by: 'run now' });
    expect(readRow(raw({ running: { pid: 'x' } }))?.running).toBeNull();
  });
});

describe('nextText', () => {
  it('says off, running, due and how long to wait', () => {
    expect(nextText(row({ enabled: false }), NOW, true, true)).toBe('off');
    const since = new Date(2026, 11, 22, 14, 2).toISOString();
    expect(nextText(row({ running: { pid: 1, since, by: 'supervisor' } }), NOW, true, false)).toBe('running since 14:02');
    expect(nextText(row({ dueNow: true }), NOW, true, false)).toBe('due now');
    expect(nextText(row({ dueNow: true }), NOW, false, true)).toBe('due now');
    expect(nextText(row({ nextDue: later(3 * HOUR + 10 * MIN) }), NOW, true, false)).toBe('in 3 h 10 min');
    expect(nextText(row({ nextDue: later(25 * MIN) }), NOW, true, false)).toBe('in 25 min');
    expect(nextText(row({ nextDue: later(50 * HOUR) }), NOW, true, false)).toBe('in 2 d 2 h');
  });

  it('says plainly that a due job runs only while something runs the jobs', () => {
    expect(nextText(row({ dueNow: true }), NOW, false, false)).toBe("due; runs when the dashboard's jobs or the schedule run");
    expect(nextText(row({ nextDue: ago(HOUR) }), NOW, false, false)).toContain('runs when');
    expect(nextText(row({ nextDue: null }), NOW, true, false)).toBe('due now');
  });
});

describe('lastText', () => {
  it('says ok, failed in a row, an exit code and never', () => {
    expect(lastText(row({ lastOk: ago(2 * HOUR), lastExit: 0 }), NOW)).toBe('ok 2 h ago');
    expect(lastText(row({ failStreak: 21, lastEnd: ago(40 * MIN), lastExit: 1 }), NOW)).toBe('failed 21 times in a row, last 40 min ago');
    expect(lastText(row({ failStreak: 1, lastEnd: ago(5 * MIN) }), NOW)).toBe('failed, last 5 min ago');
    expect(lastText(row({ lastExit: 3, lastEnd: ago(2 * HOUR) }), NOW)).toBe('exit 3, 2 h ago');
    expect(lastText(row(), NOW)).toBe('never');
    expect(lastText(row({ lastOk: ago(3 * 24 * HOUR), lastExit: 0 }), NOW)).toBe('ok 3 d ago');
  });
});

describe('hoursOk', () => {
  it('takes plain numbers from 0.25 to 744 and nothing else', () => {
    expect(hoursOk('24')).toBe(24);
    expect(hoursOk(' 0.25 ')).toBe(0.25);
    expect(hoursOk('744')).toBe(744);
    for (const bad of ['0', '0.1', '745', 'x', '', '-5', '1e2', '2_4', '6 h']) expect(hoursOk(bad), bad).toBeNull();
  });
});

describe('scheduleText', () => {
  it('says pending, on with the times, off and not known', () => {
    expect(scheduleText({ registered: null, times: [], problem: '', pending: true })).toBe('schedule: reading…');
    expect(scheduleText({ registered: true, times: ['08:00', '20:30'], problem: '', pending: false })).toBe('schedule: on at 08:00 and 20:30');
    expect(scheduleText({ registered: false, times: [], problem: '', pending: false })).toBe('schedule: off');
    expect(scheduleText({ registered: null, times: [], problem: 'slow', pending: false })).toBe('schedule: not known (slow)');
  });
});

const reply = (status: number, body: unknown): typeof fetch => (async () => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })) as typeof fetch;

describe('the three requests', () => {
  it('a switch sends PUT with the one word and reads the row back', async () => {
    const calls: Array<[string, RequestInit]> = [];
    const f = (async (url: string, init: RequestInit) => {
      calls.push([url, init]);
      return new Response(JSON.stringify({ job: raw({ enabled: false }) }), { status: 200 });
    }) as unknown as typeof fetch;
    const r = await setSwitch('prices', false, f);
    expect(r.kind === 'ok' && r.row?.enabled).toBe(false);
    expect(calls[0]![0]).toBe('/api/jobs/prices');
    expect(calls[0]![1].method).toBe('PUT');
    expect(JSON.parse(calls[0]![1].body as string)).toEqual({ enabled: false });
    await setEvery('derivs', 12, f);
    expect(JSON.parse(calls[1]![1].body as string)).toEqual({ every_hours: 12 });
  });

  it('a refusal is the server text; a lost answer says it may have changed or started and never retries', async () => {
    expect(await setSwitch('prices', true, reply(400, { error: 'unknown job', hint: 'x' }))).toEqual({ kind: 'refused', text: 'unknown job' });
    const lost = await setSwitch('prices', true, reply(503, { error: 'the jobs could not be reached now', reason: 'deadline', may_have_run: true }));
    expect(lost).toMatchObject({ kind: 'error', mayHaveRun: true });
    expect(lost.kind === 'error' && lost.text).toContain('may have changed');
    const notSent = await setSwitch('prices', true, reply(503, { error: 'the jobs could not be reached now', reason: 'queue_full', may_have_run: false }));
    expect(notSent).toMatchObject({ kind: 'error', mayHaveRun: false });
    let n = 0;
    const counting = (async () => {
      n += 1;
      return new Response('{}', { status: 503 });
    }) as unknown as typeof fetch;
    await runNow('prices', counting);
    expect(n).toBe(1);
  });

  it('run now: 202 started, 409 names the holder, a lost answer may have started it', async () => {
    expect(await runNow('prices', reply(202, { started: true, pid: 77 }))).toEqual({ kind: 'ok', row: null, pid: 77 });
    expect(await runNow('prices', reply(409, { error: 'nse is held by pid 5 (derivs)', lock: 'nse', holder_pid: 5, holder_job: 'derivs' }))).toEqual({ kind: 'refused', text: 'nse is held by pid 5 (derivs)' });
    const lost = await runNow('prices', reply(503, { error: 'x', reason: 'deadline', may_have_run: true }));
    expect(lost.kind === 'error' && lost.mayHaveRun && lost.text).toContain('may have started');
  });

  it('a network failure and a body that is not a row are errors', async () => {
    const down = (async () => {
      throw new TypeError('failed');
    }) as unknown as typeof fetch;
    expect(await runNow('prices', down)).toEqual({ kind: 'error', text: 'the server could not be reached', mayHaveRun: false });
    expect(await setSwitch('prices', true, reply(200, { job: 5 }))).toMatchObject({ kind: 'error', text: UNREADABLE });
  });

  it('a job name is put into the path as text, not as a path', async () => {
    const seen: string[] = [];
    const f = (async (url: string) => {
      seen.push(url);
      return new Response('{}', { status: 400 });
    }) as unknown as typeof fetch;
    await setSwitch('../x', true, f);
    expect(seen[0]).toBe('/api/jobs/..%2Fx');
  });
});
