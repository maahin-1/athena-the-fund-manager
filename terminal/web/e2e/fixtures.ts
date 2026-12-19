import { test as base } from '@playwright/test';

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
export const test = base.extend<{ stubPortfolio: void }>({
  stubPortfolio: [
    async ({ context }, use) => {
      await context.route('**/api/portfolio', (route) => route.fulfill({ status: 200, json: empty() }));
      await use();
    },
    { auto: true },
  ],
});
