// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Feed, type SocketLike } from '../src/feed';
import type { PanelState } from '../src/layout';
import { LinkBus } from '../src/links';
import type { AppContext } from '../src/panels/base';
import { JobsPanel, POLL_MS } from '../src/panels/jobs';

class FakeSocket implements SocketLike {
  onopen: ((ev: unknown) => void) | null = null;
  onclose: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  send(): void {}
  close(): void {}
}

const NOW = Date.UTC(2026, 11, 22, 12, 0, 0);
const MIN = 60_000;
const HOUR = 60 * MIN;
const iso = (ms: number): string => new Date(ms).toISOString();

const job = (name: string, over: Record<string, unknown> = {}) => ({
  name, enabled: true, every_hours: 6, default_every_hours: 6, running: null, last_start: 's', last_end: iso(NOW - 40 * MIN), last_ok: iso(NOW - 2 * HOUR), last_exit: 0, last_reason: null, last_error: '',
  fail_streak: 0, next_due: iso(NOW + 3 * HOUR), due_now: false, ...over,
});

const table = (over: Record<string, unknown> = {}) => ({
  jobs: [],
  supervisor: [job('prices'), job('derivs', { enabled: false }), job('ipo', { last_error: '<b>bold</b> failed' + ' x'.repeat(80), fail_streak: 3, last_exit: 1 })],
  supervisor_process: { running: true, pid: 9, heartbeat: 'h' },
  schedule: { registered: false, times: [], problem: '', pending: false },
  checks: null,
  switches: { file: '.athena/jobs.json', present: false, config: {}, problem: '' },
  ...over,
});

const respond = (status: number, body: unknown): Response => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

function rig() {
  const socket = new FakeSocket();
  const feed = new Feed('ws://test', () => socket, () => 0);
  feed.connect();
  socket.onopen?.({});
  const states: Record<string, PanelState> = { 'jobs-1': { type: 'jobs', group: 'none' } };
  return { feed, bus: new LinkBus(), state: (id: string) => states[id]!, changed: vi.fn(), retitle: () => {}, linkChanged: () => {}, sizeColumn: vi.fn(), columnWidth: () => 0 } as unknown as AppContext;
}

const settle = async (): Promise<void> => {
  await vi.advanceTimersByTimeAsync(0);
};

let fetchMock: ReturnType<typeof vi.fn>;
let calls: Array<{ url: string; method: string; body: string }>;
const opened: JobsPanel[] = [];

/** `routes` answers by "METHOD path" and defaults to the table for the view. */
function serve(routes: Record<string, () => Response> = {}): void {
  calls = [];
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : '' });
    const handler = routes[`${method} ${url}`];
    if (handler) return handler();
    if (url === '/api/jobs/table') return respond(200, table());
    return respond(404, {});
  });
  vi.stubGlobal('fetch', fetchMock);
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  serve();
});

afterEach(() => {
  for (const p of opened.splice(0)) p.dispose();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  Object.defineProperty(document, 'hidden', { configurable: true, value: false });
  document.body.replaceChildren();
});

const open = async (): Promise<JobsPanel> => {
  const p = new JobsPanel('jobs-1', rig());
  opened.push(p);
  document.body.append(p.element);
  await settle();
  return p;
};
const rows = (p: JobsPanel): HTMLElement[] => [...p.element.querySelectorAll<HTMLElement>('tr.jobs-row')];
const rowOf = (p: JobsPanel, name: string): HTMLElement => rows(p).find((r) => r.dataset.job === name)!;
const click = (el: Element | null): void => (el as HTMLElement).click();

describe('the jobs panel', () => {
  it('shows one row per job with the switch, the gap, the last run and the next one', async () => {
    const p = await open();
    expect(rows(p).map((r) => r.dataset.job)).toEqual(['prices', 'derivs', 'ipo']);
    const prices = rowOf(p, 'prices');
    expect(prices.querySelector('.jobs-switch')?.textContent).toBe('on');
    expect((prices.querySelector('.jobs-hours') as HTMLInputElement).value).toBe('6');
    expect(prices.querySelector('.jobs-last')?.textContent).toBe('ok 2 h ago');
    expect(prices.querySelector('.jobs-next')?.textContent).toBe('in 3 h 0 min');
    expect(rowOf(p, 'derivs').querySelector('.jobs-next')?.textContent).toBe('off');
    expect(p.element.textContent).toContain('dashboard jobs: running');
    expect(p.element.textContent).toContain('schedule: off');
  });

  it('the switch sends PUT /api/jobs/prices with enabled false and shows the row the server returns, whatever an older view says', async () => {
    let serverOn = true;
    const view = () => table({ supervisor: [job('prices', { enabled: serverOn }), job('derivs', { enabled: false })] });
    const pending: Array<(r: Response) => void> = [];
    let tableCalls = 0;
    calls = [];
    fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : '' });
      if (method === 'PUT') {
        serverOn = false;
        return respond(200, { job: job('prices', { enabled: false }) });
      }
      tableCalls += 1;
      if (tableCalls === 2) {
        const stale = respond(200, view()); // asked while the switch was still on ...
        return new Promise<Response>((resolve) => pending.push(() => resolve(stale))); // ... and answered after the change
      }
      return respond(200, view());
    });
    vi.stubGlobal('fetch', fetchMock);
    const p = await open();
    expect(rowOf(p, 'prices').querySelector('.jobs-switch')?.textContent).toBe('on');
    await vi.advanceTimersByTimeAsync(POLL_MS); // a poll is now running and waiting for its answer
    click(rowOf(p, 'prices').querySelector('.jobs-switch'));
    await settle();
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.url).toBe('/api/jobs/prices');
    expect(JSON.parse(put.body)).toEqual({ enabled: false });
    expect(rowOf(p, 'prices').querySelector('.jobs-switch')?.textContent).toBe('off'); // from the row the PUT returned, before any new view
    pending[0]!(respond(200, {})); // the older view arrives (it says on) ...
    await settle();
    await settle();
    expect(tableCalls).toBe(3); // ... and one more view was asked for after it, so it is not what stays
    expect(rowOf(p, 'prices').querySelector('.jobs-switch')?.textContent).toBe('off');
  });

  it('a gap being typed is not thrown away when the table is asked for again', async () => {
    const p = await open();
    const box = rowOf(p, 'prices').querySelector('.jobs-hours') as HTMLInputElement;
    box.focus();
    box.value = '24';
    await vi.advanceTimersByTimeAsync(POLL_MS + 10);
    expect(calls.filter((c) => c.url === '/api/jobs/table').length).toBeGreaterThanOrEqual(2);
    const same = rowOf(p, 'prices').querySelector('.jobs-hours') as HTMLInputElement;
    expect(same).toBe(box);
    expect(same.value).toBe('24');
    expect(document.activeElement).toBe(box);
    box.blur(); // leaving the box lets the table be rebuilt
    await settle();
    expect(rowOf(p, 'prices').querySelector('.jobs-hours')).not.toBe(box);
  });

  it('a gap typed in the box is sent when it is valid and refused on the page when it is not', async () => {
    serve({ 'PUT /api/jobs/derivs': () => respond(200, { job: job('derivs', { every_hours: 24 }) }) });
    const p = await open();
    const box = rowOf(p, 'derivs').querySelector('.jobs-hours') as HTMLInputElement;
    box.value = '0.1';
    box.dispatchEvent(new Event('change'));
    await settle();
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
    expect(p.element.textContent).toContain('hours: a number from 0.25 to 744');
    const again = rowOf(p, 'derivs').querySelector('.jobs-hours') as HTMLInputElement;
    again.value = '24';
    again.dispatchEvent(new Event('change'));
    await settle();
    expect(JSON.parse(calls.find((c) => c.method === 'PUT')!.body)).toEqual({ every_hours: 24 });
  });

  it('Run now posts the run and shows the holder text on a 409', async () => {
    serve({ 'POST /api/jobs/prices/run': () => respond(409, { error: 'nse is held by pid 5 (derivs)', lock: 'nse', holder_pid: 5, holder_job: 'derivs' }) });
    const p = await open();
    click(rowOf(p, 'prices').querySelector('.jobs-run'));
    await settle();
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/jobs/prices/run')).toBe(true);
    expect(rowOf(p, 'prices').textContent).toContain('nse is held by pid 5 (derivs)');
  });

  it('Run now on a switched-off job asks first and runs only after the second click', async () => {
    serve({ 'POST /api/jobs/derivs/run': () => respond(202, { started: true, pid: 4 }) });
    const p = await open();
    click(rowOf(p, 'derivs').querySelector('.jobs-run'));
    await settle();
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    expect(p.element.querySelector('.jobs-confirm')?.textContent).toContain('This job is switched off. Run it once now?');
    click(p.element.querySelector('.jobs-no'));
    expect(p.element.querySelector('.jobs-confirm')).toBeNull();
    click(rowOf(p, 'derivs').querySelector('.jobs-run'));
    click(p.element.querySelector('.jobs-yes'));
    await settle();
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1);
    expect(rowOf(p, 'derivs').textContent).toContain('started');
  });

  it('a lost answer says it may have started and the page never repeats the request', async () => {
    serve({ 'POST /api/jobs/prices/run': () => respond(503, { error: 'the jobs could not be reached now', reason: 'deadline', may_have_run: true }) });
    const p = await open();
    click(rowOf(p, 'prices').querySelector('.jobs-run'));
    await settle();
    expect(rowOf(p, 'prices').textContent).toContain('may have started');
    await vi.advanceTimersByTimeAsync(5 * POLL_MS);
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1);
  });

  it('a last error with markup in it shows as text, cut, with the whole of it as the title', async () => {
    const p = await open();
    const cell = rowOf(p, 'ipo').querySelector('.jobs-error') as HTMLElement;
    expect(cell.querySelector('b')).toBeNull();
    expect(cell.textContent?.startsWith('<b>bold</b> failed')).toBe(true);
    expect(cell.textContent!.length).toBeLessThan(90);
    expect(cell.title.startsWith('<b>bold</b> failed') && cell.title.length > 100).toBe(true);
    expect(p.element.querySelector('b')).toBeNull();
  });

  it('asks every 30 seconds while the page is on screen and nothing while it is hidden', async () => {
    const p = await open();
    expect(calls.filter((c) => c.url === '/api/jobs/table')).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(calls.filter((c) => c.url === '/api/jobs/table')).toHaveLength(2);
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(5 * POLL_MS);
    expect(calls.filter((c) => c.url === '/api/jobs/table')).toHaveLength(2);
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(calls.filter((c) => c.url === '/api/jobs/table').length).toBeGreaterThanOrEqual(3);
    p.dispose();
  });

  it('nothing is fetched when the page is hidden from the start', async () => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    await open();
    await vi.advanceTimersByTimeAsync(3 * POLL_MS);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('keeps the last good table and says so when a fetch fails', async () => {
    const p = await open();
    serve({ 'GET /api/jobs/table': () => respond(502, {}) });
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(rows(p)).toHaveLength(3);
    expect(p.element.textContent).toContain('could not refresh: the server answered 502');
  });

  it('says the jobs file has a problem and a schedule that is still being read', async () => {
    serve({ 'GET /api/jobs/table': () => respond(200, table({ switches: { problem: '/x/jobs.json is not a jobs file the dashboard can change' }, schedule: { registered: null, problem: '', pending: true } })) });
    const p = await open();
    expect(p.element.textContent).toContain('is not a jobs file');
    expect(p.element.textContent).toContain('schedule: reading…');
  });
});
