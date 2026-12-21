import { describe, expect, it } from 'vitest';
import library from '../node_modules/lightweight-charts/dist/lightweight-charts.production.mjs?raw';
import server from '../../src/server.rs?raw';

/** The served page's Content-Security-Policy (terminal/src/server.rs) allows one inline style by its hash: the chart library's. An upgrade that changes it fails here. */
describe('the page policy', () => {
  it('names the hash of the style element the chart library makes', async () => {
    const styles = [...library.matchAll(/\.innerText="(a#tv-attr-logo\{[^"]*)"/g)].map((m) => m[1]);
    expect(styles).toHaveLength(1);
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(styles[0]));
    expect(server).toContain(`'sha256-${btoa(String.fromCharCode(...new Uint8Array(digest)))}'`);
  });
});
