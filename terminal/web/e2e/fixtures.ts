import { expect, test as base } from '@playwright/test';

export * from '@playwright/test';

/** What `/api/portfolio` answers with no broker and an empty paper book. */
const empty = () => ({
  mode: 'paper',
  broker: null,
  paper: { funds: { cash: 0, reserved: 0, available: 0 }, holdings: [] },
  closes: {},
  fetched_at: new Date().toISOString(),
});

/** Every spec starts from this `test`: the portfolio column is answered here, so no spec ever reaches a real broker through the server's helper, and a 502 or 503 from it cannot
 * show up as a console error in a spec that fails on any. */
export const test = base.extend<{ stubPortfolio: void; noPolicyViolations: void }>({
  // the served page has a strict Content-Security-Policy: anything it blocks in any spec fails that spec
  noPolicyViolations: [
    async ({ context }, use) => {
      const seen: string[] = [];
      await context.addInitScript(() =>
        document.addEventListener('securitypolicyviolation', (e) => console.error(`CSP violation: ${e.violatedDirective} ${e.blockedURI} ${e.sourceFile}:${e.lineNumber} ${e.sample}`)),
      );
      context.on('console', (m) => {
        if (/CSP violation|Content Security Policy/i.test(m.text())) seen.push(m.text());
      });
      await use();
      expect([...new Set(seen)], 'blocked by the page Content-Security-Policy').toEqual([]);
    },
    { auto: true },
  ],
  // a spec's own `request` stands for the page: it sends the launch token the served page carries, without which the private routes refuse it
  request: async ({ playwright, baseURL }, use) => {
    const plain = await playwright.request.newContext({ baseURL });
    const token = /<meta name="athena-token" content="([0-9a-f]+)">/.exec(await (await plain.get('/')).text())?.[1];
    await plain.dispose();
    if (!token) throw new Error('the served page carries no launch token');
    const context = await playwright.request.newContext({ baseURL, extraHTTPHeaders: { 'X-Athena-Token': token } });
    await use(context);
    await context.dispose();
  },
  stubPortfolio: [
    async ({ context }, use) => {
      await context.route('**/api/portfolio', (route) => route.fulfill({ status: 200, json: empty() }));
      await use();
    },
    { auto: true },
  ],
});
