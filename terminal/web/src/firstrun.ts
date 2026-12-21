import { HELP_TEXT, renderHelp } from './helptext';

/** The first-run screen: the compliance review's section 6.2, word for word. Shown until it is dismissed, and again when a model or a broker is first set up (decision D13). */
export const FIRST_RUN_KEY = 'athena.terminal.firstRun';
export const FIRST_RUN_TITLE = 'Before you start';
export const UNDERSTAND_LABEL = 'I understand';
export const HELP_LABEL = 'Read the help page';

/** One JSON string per line, as in `helptext.ts`: a test reads them. */
export const FIRST_RUN_LINES = [
  "Athena is research software running on this computer. It is **not investment advice** and not a recommendation to buy or sell anything. Its verdicts are written by language models from public data that can be late or wrong, and in our tests they have not beaten simple baselines.",
  "",
  "- **Trading is paper by default.** Real orders need a limits file you write, a broker you connect, and an order you type back at a console. Nothing here can send a real order by itself.",
  "- **What leaves this computer:** the figures, filings and headlines an analysis uses go to the model provider you choose. If you turn on broker tools in the chat, your holdings and orders go there too. Free model tiers may keep or learn from what you send.",
  "- **Your keys** stay in this computer's `.athena` folder and go only to their own provider.",
  "- **Your responsibility:** your trades, your broker's API rules (static IP, order limits), and the terms of each data and model provider.",
];
export const FIRST_RUN_TEXT = FIRST_RUN_LINES.join('\n');

/** What the screen was last dismissed with: whether a model and a broker were set up then. */
export type Seen = { dismissed: boolean; model: boolean; broker: boolean };
export type Setup = { modelReady: boolean; broker: boolean };
type Store = Pick<Storage, 'getItem' | 'setItem'>;

/** Show it when it was never dismissed, or when a model or a broker is set up that was not when it was dismissed. `seen` is null when nothing was stored or storage could not be read. */
export function shouldShow(seen: Seen | null, setup: Setup): boolean {
  if (!seen || !seen.dismissed) return true;
  return (setup.modelReady && !seen.model) || (setup.broker && !seen.broker);
}

export function afterDismiss(setup: Setup): Seen {
  return { dismissed: true, model: setup.modelReady, broker: setup.broker };
}

/** What the page stored; null when there is nothing, it cannot be read, or it is not the shape written here (the screen is then shown). */
export function readSeen(storage: Store): Seen | null {
  try {
    const v = JSON.parse(storage.getItem(FIRST_RUN_KEY) ?? 'null') as Partial<Seen> | null;
    if (!v || typeof v !== 'object') return null;
    return { dismissed: v.dismissed === true, model: v.model === true, broker: v.broker === true };
  } catch {
    return null;
  }
}

export function saveSeen(storage: Store, seen: Seen): void {
  try {
    storage.setItem(FIRST_RUN_KEY, JSON.stringify(seen));
  } catch {
    /* storage that cannot be written: the screen comes again next time */
  }
}

/** What `/api/setup` answers (`model_ready`, `broker`, `mode`), read as a `Setup`. An answer that cannot be read counts as nothing set up. */
export function readSetup(body: unknown): Setup {
  const b = typeof body === 'object' && body !== null ? (body as Record<string, unknown>) : {};
  return { modelReady: b.model_ready === true, broker: typeof b.broker === 'string' && b.broker !== '' };
}

/** The screen, as a dialog over the page. "I understand" stores the dismissal and removes it; "Read the help page" shows the help text in its place, with the same button to close. All text goes in with `textContent`. */
export function firstRunScreen(doc: Document, setup: Setup, storage: Store): HTMLElement {
  const overlay = doc.createElement('div');
  overlay.className = 'firstrun';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-label', FIRST_RUN_TITLE);
  const card = doc.createElement('div');
  card.className = 'firstrun-card';
  const title = doc.createElement('h2');
  title.className = 'firstrun-title';
  title.textContent = FIRST_RUN_TITLE;
  const body = doc.createElement('div');
  body.className = 'firstrun-body';
  const buttons = doc.createElement('div');
  buttons.className = 'firstrun-buttons';
  const understand = doc.createElement('button');
  understand.type = 'button';
  understand.className = 'btn firstrun-understand';
  understand.textContent = UNDERSTAND_LABEL;
  const help = doc.createElement('button');
  help.type = 'button';
  help.className = 'btn firstrun-help';
  help.textContent = HELP_LABEL;
  let showingHelp = false;
  const paint = (): void => {
    body.replaceChildren(renderHelp(showingHelp ? HELP_TEXT : FIRST_RUN_TEXT, doc));
    title.hidden = showingHelp;
    help.textContent = showingHelp ? 'Back' : HELP_LABEL;
  };
  understand.addEventListener('click', () => {
    saveSeen(storage, afterDismiss(setup));
    overlay.remove();
  });
  help.addEventListener('click', () => {
    showingHelp = !showingHelp;
    paint();
  });
  paint();
  buttons.append(understand, help);
  card.append(title, body, buttons);
  overlay.append(card);
  return overlay;
}

/** At start: read `/api/setup`, and put the screen on the page when `shouldShow` says so. A setup that cannot be read counts as nothing set up. */
export async function maybeShowFirstRun(doc: Document, storage: Store, load: () => Promise<unknown>): Promise<HTMLElement | null> {
  let body: unknown = null;
  try {
    body = await load();
  } catch {
    /* nothing set up is known */
  }
  const setup = readSetup(body);
  if (!shouldShow(readSeen(storage), setup)) return null;
  const screen = firstRunScreen(doc, setup, storage);
  doc.body.append(screen);
  screen.querySelector<HTMLButtonElement>('.firstrun-understand')?.focus();
  return screen;
}
