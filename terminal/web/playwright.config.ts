import { randomBytes } from 'node:crypto';
import { defineConfig } from '@playwright/test';
import { writeDerivsFixture } from './e2e/derivs-fixture';

writeDerivsFixture(); // the instrument list the Options test reads, written before the server starts (expiries are relative to today)

// The server gives its page only to a browser that opened the launch link. One key per run: it is handed to the server, and the workers inherit it from this process's environment.
const openKey = (process.env.ATHENA_E2E_OPEN_KEY ??= randomBytes(32).toString('hex'));

// The smoke test runs the real server with its fake feed, against the built page and a throw-away layouts folder and a small fundamentals store built from the XBRL test fixtures.
export default defineConfig({
  testDir: 'e2e',
  globalSetup: './e2e/seed-fund.ts',
  timeout: 45_000,
  retries: 0,
  workers: 1,
  use: {
    baseURL: 'http://127.0.0.1:8701',
    channel: 'chrome',
    viewport: { width: 1600, height: 900 },
    // every browser context starts as one that has opened the launch link (the spec of the link itself starts without)
    storageState: { cookies: [{ name: 'athena_open_8701', value: openKey, domain: '127.0.0.1', path: '/', expires: -1, httpOnly: true, secure: false, sameSite: 'Strict' }], origins: [] },
  },
  webServer: {
    command: '..\\target\\debug\\athena-terminal.exe --fake-feed --port 8701 --web-dir dist --warehouse ..\\..\\.athena\\warehouse.duckdb --layouts-dir e2e-data\\layouts --fund-store e2e-fund\\f.duckdb --fund-python ..\\..\\.venv\\Scripts\\python.exe --indicators-dir e2e\\indicators --indicator-runner ..\\..\\src\\athena\\indicators_user\\runner.py --derivs-master e2e-derivs\\derivs_master.json --derivs-offline --derivs-store e2e-derivs\\derivs.duckdb',
    url: 'http://127.0.0.1:8701/api/status', // `/` itself answers 403 without the open key
    env: { ATHENA_EXPLAIN_MODEL: 'off', ATHENA_OPEN_KEY: openKey }, // the chart explanation test must not spend a model call
    reuseExistingServer: false,
    timeout: 30_000,
  },
});
