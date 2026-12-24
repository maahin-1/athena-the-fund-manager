import { expect, test } from './fixtures';

// The one spec that starts as a browser that has never opened the launch link (every other context starts with its cookie, see playwright.config.ts).
test('the page opens from the launch link and not from the bare address', async ({ browser }) => {
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const page = await context.newPage();
  expect((await page.goto('/'))?.status()).toBe(403);
  await expect(page.locator('body')).toContainText("the launcher's link");
  await page.goto(`/?k=${process.env.ATHENA_E2E_OPEN_KEY}`);
  await expect(page).toHaveURL('http://127.0.0.1:8701/'); // the key has left the address bar
  await expect(page.locator('.wl-row[data-symbol="SBIN"]')).toBeVisible();
  const [cookie] = await context.cookies();
  expect({ name: cookie.name, httpOnly: cookie.httpOnly, sameSite: cookie.sameSite, path: cookie.path }).toEqual({ name: 'athena_open_8701', httpOnly: true, sameSite: 'Strict', path: '/' });
  expect((await page.goto('/'))?.status()).toBe(200); // the cookie stays: the bare address works from here on
  await context.close();
});
