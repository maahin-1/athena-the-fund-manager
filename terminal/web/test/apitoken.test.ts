// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';
import { installApiToken, isOwnApi, readToken, TOKEN_HEADER, withToken } from '../src/apitoken';

const ORIGIN = 'http://127.0.0.1:8700';
const TOKEN = 'ab'.repeat(32);

/** A `fetch` that records what reached it and answers with `reply`. */
function stand(reply: () => Response = () => new Response('{}')) {
  const seen: { input: RequestInfo | URL; init?: RequestInit }[] = [];
  const base = (async (input: RequestInfo | URL, init?: RequestInit) => {
    seen.push({ input, init });
    return reply();
  }) as typeof fetch;
  return { base, seen };
}

/** The headers the server would get: the init's when given, else the Request's own (as `fetch` does). */
function sent(call: { input: RequestInfo | URL; init?: RequestInit }): Headers {
  return new Headers(call.init?.headers ?? (call.input instanceof Request ? call.input.headers : undefined));
}

const refusal = (code: string | null) => () => new Response(code === null ? '' : JSON.stringify({ error: 'x', code }), { status: 403 });

describe('the launch token', () => {
  it("adds the token to a relative /api call and keeps the caller's headers", async () => {
    const { base, seen } = stand();
    const f = withToken(base, TOKEN, ORIGIN, () => {});
    await f('/api/watchlists', { method: 'PUT', headers: { 'content-type': 'application/json' }, body: '{}' });
    await f('/api/portfolio');
    await f(`${ORIGIN}/api/jobs`);
    await f(new URL('/api/work', ORIGIN));
    expect(seen.map((c) => sent(c).get(TOKEN_HEADER))).toEqual([TOKEN, TOKEN, TOKEN, TOKEN]);
    expect(sent(seen[0]).get('content-type')).toBe('application/json');
    expect([seen[0].init?.method, seen[0].init?.body]).toEqual(['PUT', '{}']);
  });

  it('adds the token to a Request object for an own /api path', async () => {
    const { base, seen } = stand();
    const f = withToken(base, TOKEN, ORIGIN, () => {});
    await f(new Request(`${ORIGIN}/api/layouts`, { headers: { 'x-mine': '1' } }));
    await f(new Request(`${ORIGIN}/api/layouts`, { headers: { 'x-mine': '1' } }), { headers: { 'x-other': '2' } });
    expect([sent(seen[0]).get(TOKEN_HEADER), sent(seen[0]).get('x-mine')]).toEqual([TOKEN, '1']);
    // headers in the init replace the Request's own, as they do for fetch itself
    expect([sent(seen[1]).get(TOKEN_HEADER), sent(seen[1]).get('x-other'), sent(seen[1]).get('x-mine')]).toEqual([TOKEN, '2', null]);
  });

  it('never adds the token to another origin, a protocol-relative URL or a path outside /api', async () => {
    const others: (RequestInfo | URL)[] = [
      'https://hooks.example/api/x', // the shape alerts/notify.ts sends
      'http://localhost:8700/api/status', 'http://127.0.0.1:8701/api/status', 'https://127.0.0.1:8700/api/status',
      '//evil.test/api/portfolio', '//127.0.0.1:8700/api/portfolio', '/\\evil.test/api/portfolio', '/\t/evil.test/api/portfolio', ' //evil.test/api/portfolio',
      '/assets/x.js', '/apix', '/api', '/api/../secret', 'api/portfolio', `${ORIGIN}/`, `${ORIGIN}@evil.test/api/x`,
      new URL('https://hooks.example/api/x'), new Request('https://hooks.example/api/x'),
    ];
    const { base, seen } = stand();
    const f = withToken(base, TOKEN, ORIGIN, () => {});
    for (const input of others) {
      expect(isOwnApi(input, ORIGIN), String(input)).toBe(false);
      await f(input, { headers: { 'x-mine': '1' } });
    }
    expect(seen.length).toBe(others.length);
    for (const call of seen) expect(sent(call).has(TOKEN_HEADER)).toBe(false);
    expect(seen.map((c) => c.input)).toEqual(others); // passed on untouched
  });

  it('reads the token from the meta tag and gives empty when there is none', () => {
    const doc = document.implementation.createHTMLDocument('t');
    expect(readToken(doc)).toBe('');
    doc.head.innerHTML = `<meta name="athena-token" content="${TOKEN}">`;
    expect(readToken(doc)).toBe(TOKEN);
  });

  it('calls onRefused once for a 403 with code token and not for another 403', async () => {
    for (const [code, want] of [[null, 0], ['other', 0], ['token', 1]] as const) {
      const refused = vi.fn();
      const f = withToken(stand(refusal(code)).base, TOKEN, ORIGIN, refused);
      const first = await f('/api/jobs');
      await f('/api/jobs');
      expect(refused, String(code)).toHaveBeenCalledTimes(want);
      expect(await first.text(), 'the caller can still read the body').toBe(code === null ? '' : JSON.stringify({ error: 'x', code }));
    }
    const refused = vi.fn();
    await withToken(stand(refusal('token')).base, TOKEN, ORIGIN, refused)('https://hooks.example/api/x');
    expect(refused, "another origin's 403 says nothing about this page").not.toHaveBeenCalled();
  });

  it('a fetcher that calls the global fetch late picks up the wrapper', async () => {
    const { base, seen } = stand();
    const doc = document.implementation.createHTMLDocument('t');
    doc.head.innerHTML = `<meta name="athena-token" content="${TOKEN}">`;
    const win = { fetch: base, document: doc, location: { origin: ORIGIN } } as unknown as Window;
    const late = (...a: Parameters<typeof fetch>) => (win as unknown as { fetch: typeof fetch }).fetch(...a); // as `(...a) => fetch(...a)` does in the page
    installApiToken(win, () => {});
    await late('/api/portfolio');
    expect(sent(seen[0]).get(TOKEN_HEADER)).toBe(TOKEN);
  });

  it('installs nothing when the page carries no token', () => {
    const { base } = stand();
    const win = { fetch: base, document: document.implementation.createHTMLDocument('t'), location: { origin: ORIGIN } } as unknown as Window;
    installApiToken(win, () => {});
    expect((win as unknown as { fetch: typeof fetch }).fetch).toBe(base);
  });
});
