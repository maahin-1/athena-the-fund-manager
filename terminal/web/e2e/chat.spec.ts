import { expect, test, type Page, type TestInfo } from './fixtures';

/** The chat column, its settings area, the help text and the first-run screen, in the real page with the fake feed. The chat's own routes are answered here (no model, no helper). A console error or a
 * blocked resource fails the spec, so the strict page policy is checked by every step. Screenshots go to the test's own output folder. */
const CARD = '0123456789abcdef';
const entry = (over: Record<string, unknown>) => ({ at: '2026-12-21T10:00:00Z', disclaimer: false, text: '', ...over });
const idle = { id: 0, state: 'idle', seconds: 0, step: null, reply: null, card: null, disclaimer: false, steps: 0, error: null };
const models = {
  providers: [{ name: 'openrouter', key: 'set', enabled: true }, { name: 'nvidia', key: 'not set', enabled: true }, { name: 'openai', key: 'not set', enabled: false }],
  order: ['openrouter', 'nvidia', 'openai'],
  agents: [
    { name: 'claude-code', found: true, supported: true, reason: '', enabled: false, chosen: false, check: 'not checked' },
    { name: 'codex', found: true, supported: false, reason: 'codex cannot be locked down: its apply_patch tool is added from the model description', enabled: false, chosen: false, check: 'not checked' },
  ],
  warning: "Using a subscription this way may breach the vendor's terms and can get your account limited.",
  judge_other_family: true,
  judge_note: 'no judge model of another family than the analysts is set up; the judge runs in the normal order',
  last_answer: null,
  settings_problem: null,
};

const NEMO = { source: 'openrouter:nvidia/nemotron-3-ultra-550b-a55b:free', provider: 'openrouter', model: 'nvidia/nemotron-3-ultra-550b-a55b:free', family: 'nvidia', family_name: 'NVIDIA', line: 'Nemotron', route: 'api' };
const connections = {
  providers: [
    { name: 'openrouter', label: 'OpenRouter', state: 'connected', connect: ['oauth', 'key'], key_hint: 'Press Connect to sign in at openrouter.ai.', models: [{ model: NEMO.model, line: 'Nemotron', family: 'nvidia', family_name: 'NVIDIA' }] },
    { name: 'nvidia', label: 'NVIDIA', state: 'needs_key', connect: ['key'], key_hint: 'Create a key at build.nvidia.com.', models: [] },
  ],
  agents: [
    { name: 'claude-code', label: 'Claude Code', state: 'needs_check', reason: '', install: '', found: true, supported: true, enabled: false, chosen: false, can_sign_in: true, models: [] },
    { name: 'codex', label: 'Codex', state: 'not_supported', reason: 'codex cannot be locked down: its apply_patch tool is added from the model description', install: '', found: true, supported: false, enabled: false, chosen: false, can_sign_in: false, models: [] },
  ],
  others: [{ name: 'antigravity', label: 'Google Antigravity', state: 'not_supported', reason: 'an IDE, not a command-line agent Athena can run as a model' }],
  notes: ['Signing in with a Gmail or Google account connects OpenRouter only.'],
  warning: "Using a subscription this way may breach the vendor's terms and can get your account limited.",
  chat_model: NEMO,
  settings_problem: null,
};
const guide = { configured: null, mode: 'paper', brokers: [{ key: 'zerodha', name: 'Zerodha (Kite Connect)', settings: [{ name: 'KITE_API_KEY', set: false }], docs_checked: true, live_tested: false, notes: '' }], steps: ['1. Put the settings named below in your local settings file (this page never asks for them).'] };

test.beforeEach(async ({ page }) => {
  const errors: string[] = [];
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()));
  page.on('pageerror', (e) => errors.push(String(e)));
  (page as unknown as { errors: string[] }).errors = errors;
  await page.addInitScript(() => {
    if (!window.sessionStorage.getItem('cleared')) {
      window.localStorage.clear(); // once per tab, so a reload keeps what the page saved
      window.sessionStorage.setItem('cleared', '1');
    }
  });
});
test.afterEach(async ({ page }) => {
  expect((page as unknown as { errors: string[] }).errors).toEqual([]);
});

const shot = async (page: Page, info: TestInfo, name: string): Promise<void> => {
  await page.screenshot({ path: info.outputPath(`${name}.png`) });
};

test('the chat starts as a strip at the right edge and opens to a conversation with a card and the verdict notice', async ({ page }, info) => {
  await page.route('**/api/chat/history', (route) =>
    route.fulfill({
      json: {
        entries: [
          entry({ role: 'user', text: 'What is the rating for SBIN?' }),
          entry({ role: 'assistant', text: 'The stored verdict is Hold.\n<img src=x onerror=alert(1)> [x](http://example.com)', disclaimer: true }),
          entry({ role: 'card', text: 'Run an analysis?', card: { id: CARD, kind: 'tool', title: 'Run a fresh analysis of SBIN?', lines: ['This calls the model several times.'], open: true } }),
        ],
        problem: '',
      },
    }),
  );
  await page.route('**/api/connections', (route) => route.fulfill({ json: connections }));
  await page.goto('/');
  await expect(page.locator('.wl-row').first()).toBeVisible();
  const strip = page.locator('.chat.chat-collapsed');
  await expect(strip).toBeVisible();
  await expect(strip.locator('.chat-strip')).toContainText('Nemotron'); // the model line, and nothing else
  const stripBox = (await strip.boundingBox())!;
  expect(stripBox.width).toBeLessThan(200);
  expect(Math.round(stripBox.x + stripBox.width)).toBe(1600); // the right-most column
  await shot(page, info, 'chat-strip');
  await strip.locator('.chat-collapse').click();
  await expect(page.locator('.chat:not(.chat-collapsed) .chat-input')).toBeVisible();
  const openBox = (await page.locator('.chat').boundingBox())!;
  expect(openBox.width).toBeGreaterThan(300);
  await expect(page.locator('.chat-badge-text')).toHaveText('next: Nemotron · NVIDIA · API key (openrouter)');
  await expect(page.locator('.chat-tabs button[role="tab"]')).toHaveText(['Chat', 'Connections', 'Settings', 'Help']);
  await expect(page.locator('.chat-foot .chat-footer')).toHaveText('Answers are written by a language model and can be wrong. Not investment advice.');
  await expect(page.locator('.chat-foot .chat-clear-btn')).toBeVisible();
  await expect(page.locator('.chat-notice')).toHaveText(/not investment advice or a recommendation/);
  await expect(page.locator('.chat-card-run')).toBeVisible();
  await expect(page.locator('.chat-log img, .chat-log a')).toHaveCount(0); // text only
  await expect(page.locator('.chat-log')).toContainText('<img src=x onerror=alert(1)>');
  await shot(page, info, 'chat-open');
});

test('a message is sent, the turn is polled and the reply appears', async ({ page }) => {
  let polls = 0;
  let sent = false;
  await page.route('**/api/chat', (route) => {
    sent = true;
    return route.fulfill({ status: 202, json: { job: 1 } });
  });
  await page.route('**/api/chat/job', (route) => {
    polls += 1;
    return route.fulfill({ json: sent ? (polls < 3 ? { ...idle, id: 1, state: 'running', step: { n: 1, tool: 'research', say: '' } } : { ...idle, id: 1, state: 'done', reply: 'Hello.' }) : idle });
  });
  await page.route('**/api/chat/history', (route) => route.fulfill({ json: { entries: sent && polls >= 3 ? [entry({ role: 'user', text: 'hi' }), entry({ role: 'assistant', text: 'Hello.' })] : [], problem: '' } }));
  await page.goto('/');
  await page.locator('.chat-collapse').click();
  await page.locator('.chat-input').fill('hi');
  await page.locator('.chat-input').press('Enter');
  await expect(page.locator('.chat-working')).toContainText('working: step 1 of 8, research');
  await expect(page.locator('.chat-log')).toContainText('Hello.', { timeout: 10_000 });
});

test('the Connections tab names the providers, the agents, what is not supported and the broker; Settings keeps the order and the options; Help opens', async ({ page }, info) => {
  await page.route('**/api/connections', (route) => route.fulfill({ json: connections }));
  await page.route('**/api/brokers/guide', (route) => route.fulfill({ json: guide }));
  await page.route('**/api/models/status', (route) => route.fulfill({ json: models }));
  await page.route('**/api/chat/settings', (route) => route.fulfill({ json: { broker_tools: false, allow_free_private: false, always_use_model: false, problem: '' } }));
  await page.goto('/');
  await page.locator('.chat-collapse').click();
  await page.locator('.chat-badge').click(); // the badge opens Connections
  await expect(page.locator('.chat-tab[data-view="connections"]')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('.conn-provider[data-provider="openrouter"]')).toContainText('connected');
  await expect(page.locator('.conn-provider[data-provider="openrouter"] .conn-models')).toContainText('Nemotron · NVIDIA');
  await expect(page.locator('.conn-key-input').first()).toHaveValue('');
  await expect(page.locator('.conn-key-input').first()).toHaveAttribute('type', 'password');
  await expect(page.locator('.conn-warning')).toContainText('may breach the vendor');
  await expect(page.locator('.conn-agent[data-agent="claude-code"] .conn-signin')).toBeVisible();
  await expect(page.locator('.conn-agent[data-agent="claude-code"] .conn-agent-on input')).toBeDisabled();
  await expect(page.locator('.conn-agent[data-agent="claude-code"] .conn-agent-check')).toBeDisabled(); // the warning is accepted first
  await expect(page.locator('.conn-check-note')).toContainText('one prompt');
  await expect(page.locator('.conn-unsupported')).toContainText('cannot be locked down');
  await expect(page.locator('.conn-unsupported')).toContainText('Google Antigravity');
  await expect(page.locator('.conn-unsupported button')).toHaveCount(0);
  await expect(page.locator('.conn-broker .bg-setting').first()).toContainText('KITE_API_KEYnot set');
  await shot(page, info, 'chat-connections');
  await page.locator('.chat-tab[data-view="settings"]').click();
  await expect(page.locator('.settings')).toContainText('Providers');
  await expect(page.locator('.settings input[type="password"]')).toHaveCount(0);
  await expect(page.locator('.set-warning-text')).toContainText('may breach the vendor');
  await expect(page.locator('.set-broker-notice')).toContainText('funds, holdings and orders');
  await expect(page.locator('.set-recipients')).toContainText('no model is set up to receive broker data'); // only OpenRouter has a key and free models are left out
  await expect(page.locator('.set-free-on')).toContainText("NVIDIA's free catalogue");
  await expect(page.locator('.set-simple-on')).toContainText('Answer simple questions without a model');
  await expect(page.locator('.set-judge-note')).toBeVisible();
  await expect(page.locator('.chat-clear-btn')).toBeHidden(); // Clear belongs to the Chat tab
  await shot(page, info, 'chat-settings');
  await page.locator('.chat-tab[data-view="help"]').click();
  await expect(page.locator('.chat-side')).toContainText('Using Athena safely');
  await expect(page.locator('.chat-side')).toContainText('There is no telemetry');
});

test.describe('the first-run screen', () => {
  test.use({ keepFirstRun: true });

  test('covers the page until it is understood, then stays away, and shows the help text on request', async ({ page }, info) => {
    await page.goto('/');
    const screen = page.locator('.firstrun');
    await expect(screen).toBeVisible();
    await expect(screen).toContainText('Before you start');
    await expect(screen).toContainText('Trading is paper by default.');
    await shot(page, info, 'first-run');
    await screen.locator('.firstrun-help').click();
    await expect(screen).toContainText('Using Athena safely');
    await screen.locator('.firstrun-help').click();
    await screen.locator('.firstrun-understand').click();
    await expect(screen).toHaveCount(0);
    await page.reload();
    await expect(page.locator('.wl-row').first()).toBeVisible();
    await expect(page.locator('.firstrun')).toHaveCount(0);
  });
});
