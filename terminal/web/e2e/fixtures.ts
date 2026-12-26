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
export const test = base.extend<{ stubPortfolio: void; stubChat: void; dismissFirstRun: void; keepFirstRun: boolean; noPolicyViolations: void }>({
  keepFirstRun: [false, { option: true }], // a spec that looks at the first-run screen asks for it to be left alone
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
    // as the launch link does: `?k=` answers with the cookie and a redirect to `/`, which this context follows and then gets the page
    const token = /<meta name="athena-token" content="([0-9a-f]+)">/.exec(await (await plain.get(`/?k=${process.env.ATHENA_E2E_OPEN_KEY}`)).text())?.[1];
    await plain.dispose();
    if (!token) throw new Error('the served page carries no launch token');
    const context = await playwright.request.newContext({ baseURL, extraHTTPHeaders: { 'X-Athena-Token': token } });
    await use(context);
    await context.dispose();
  },
  // the chat column asks for its history and job, and the page for the set-up status, when it opens: answered here, so no spec reaches the settings helper and a 502 or 503 from it cannot show up as a console error
  stubChat: [
    async ({ context }, use) => {
      await context.route('**/api/chat/history', (route) => route.fulfill({ status: 200, json: { entries: [], problem: '' } }));
      await context.route('**/api/chat/job', (route) => route.fulfill({ status: 200, json: { id: 0, state: 'idle', seconds: 0, step: null, reply: null, card: null, disclaimer: false, steps: 0, error: null } }));
      await context.route('**/api/setup', (route) => route.fulfill({ status: 200, json: { model_ready: false, broker: null, mode: 'paper' } }));
      await use();
    },
    { auto: true },
  ],
  // the first-run screen covers the page until it is dismissed: when it blocks an action, the click that dismisses it is made first (the specs that look at it use `page.locator('.firstrun')`)
  dismissFirstRun: [
    async ({ page, keepFirstRun }, use) => {
      if (!keepFirstRun) {
        await page.addLocatorHandler(page.locator('.firstrun'), async (screen) => {
          await screen.locator('.firstrun-understand').dispatchEvent('click'); // no actionability wait: the page may be laying itself out as the screen appears
        });
      }
      await use();
    },
    { auto: true },
  ],
  stubPortfolio: [
    async ({ context }, use) => {
      await context.route('**/api/portfolio', (route) => route.fulfill({ status: 200, json: empty() }));
      await use();
    },
    { auto: true },
  ],
});
