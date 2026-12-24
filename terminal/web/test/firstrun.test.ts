// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import { afterDismiss, FIRST_RUN_KEY, FIRST_RUN_TEXT, FIRST_RUN_TITLE, firstRunScreen, maybeShowFirstRun, readSeen, readSetup, shouldShow, type Seen } from '../src/firstrun';
import { HELP_TEXT, renderHelp } from '../src/helptext';

const none = { modelReady: false, broker: false };
const memory = (initial: string | null = null) => {
  let value = initial;
  return { getItem: () => value, setItem: (_k: string, v: string) => void (value = v), get value() { return value; } };
};

afterEach(() => document.body.replaceChildren());

describe('the first-run screen', () => {
  it('shows on first start, not after dismissal, and again when a model or a broker is first set up', () => {
    expect(shouldShow(null, none)).toBe(true);
    const seen: Seen = afterDismiss(none);
    expect(seen).toEqual({ dismissed: true, model: false, broker: false });
    expect(shouldShow(seen, none)).toBe(false);
    expect(shouldShow(seen, { modelReady: true, broker: false })).toBe(true); // a model is first set up
    expect(shouldShow(seen, { modelReady: false, broker: true })).toBe(true); // a broker is first set up
    const later = afterDismiss({ modelReady: true, broker: false });
    expect(shouldShow(later, { modelReady: true, broker: false })).toBe(false); // once seen with it, not again
    expect(shouldShow(later, { modelReady: true, broker: true })).toBe(true);
    expect(shouldShow({ dismissed: false, model: false, broker: false }, none)).toBe(true);
  });

  it('storage that cannot be read shows the screen', async () => {
    const broken = { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } };
    expect(readSeen(broken)).toBeNull();
    expect(readSeen(memory('not json'))).toBeNull();
    const screen = await maybeShowFirstRun(document, broken, async () => ({ model_ready: false, broker: null }));
    expect(screen).not.toBeNull();
    expect(document.querySelector('.firstrun')).not.toBeNull();
    screen!.querySelector<HTMLButtonElement>('.firstrun-understand')!.click(); // writing fails too: no crash
    expect(document.querySelector('.firstrun')).toBeNull();
  });

  it('reads /api/setup, and shows nothing once dismissed', async () => {
    expect(readSetup({ model_ready: true, broker: 'angel', mode: 'paper' })).toEqual({ modelReady: true, broker: true });
    expect(readSetup({ model_ready: true, broker: null })).toEqual({ modelReady: true, broker: false });
    expect(readSetup('nonsense')).toEqual(none);
    const store = memory();
    const first = await maybeShowFirstRun(document, store, async () => ({ model_ready: false, broker: null }));
    first!.querySelector<HTMLButtonElement>('.firstrun-understand')!.click();
    expect(JSON.parse(store.value!)).toEqual({ dismissed: true, model: false, broker: false });
    expect(await maybeShowFirstRun(document, store, async () => ({ model_ready: false, broker: null }))).toBeNull();
    expect(await maybeShowFirstRun(document, store, async () => { throw new Error('down'); })).toBeNull(); // nothing set up is known, and it was dismissed
    expect(await maybeShowFirstRun(document, store, async () => ({ model_ready: true, broker: null }))).not.toBeNull();
    expect(FIRST_RUN_KEY).toBe('athena.terminal.firstRun');
  });

  it('has the title, the body and the two buttons', () => {
    const screen = firstRunScreen(document, none, memory());
    document.body.append(screen);
    expect(screen.textContent).toContain(FIRST_RUN_TITLE);
    expect(FIRST_RUN_TITLE).toBe('Before you start');
    expect(screen.querySelector('strong')?.textContent).toBe('not investment advice');
    expect(screen.querySelectorAll('li')).toHaveLength(4);
    expect([...screen.querySelectorAll('button')].map((b) => b.textContent)).toEqual(['I understand', 'Read the help page']);
  });

  it('the help button opens the help text', () => {
    const screen = firstRunScreen(document, none, memory());
    document.body.append(screen);
    screen.querySelector<HTMLButtonElement>('.firstrun-help')!.click();
    expect(screen.querySelector('h2:not([hidden]):not(.firstrun-title)')?.textContent).toBe('Using Athena safely');
    expect(screen.textContent).toContain('Nothing is sent to the Athena authors. There is no telemetry.');
    screen.querySelector<HTMLButtonElement>('.firstrun-help')!.click(); // Back
    expect(screen.textContent).toContain('Trading is paper by default.');
    expect(screen.textContent).not.toContain('Using Athena safely');
  });
});

describe('the help text', () => {
  it('is drawn as text: headings, paragraphs, a list and bold, and no markup is parsed', () => {
    const root = renderHelp(HELP_TEXT);
    expect(root.querySelector('h2')?.textContent).toBe('Using Athena safely');
    expect(root.querySelectorAll('p')).toHaveLength(11);
    expect(root.querySelectorAll('li')).toHaveLength(28);
    expect(root.querySelector('strong')?.textContent).toBe('What Athena is.');
    expect(root.querySelector('code')?.textContent).toBe('.athena/keys.json');
    const hostile = renderHelp('# <img src=x>\n\n**<b>x</b>** and <script>alert(1)</script>');
    expect(hostile.querySelector('img, script, b')).toBeNull();
    expect(hostile.textContent).toContain('<script>alert(1)</script>');
    expect(FIRST_RUN_TEXT).not.toContain('<');
  });
});
