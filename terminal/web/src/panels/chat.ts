import { badgeText, CHAT_FOOTER, DEFAULT_WIDE_PX, FIRST_POLL_MS, FIRST_POLL_WINDOW_MS, liveCardId, LOST_CONTACT, MAX_POLL_FAILURES, messageToSend, MESSAGE_MAX, noticeFor, POLL_MS, readHistory, RETRY_POLL_MS, readJob, stepText, STRIP_PX, type ChatCard, type ChatEntry, type JobStatus, type ModelBadge } from '../chat';
import { readConnections, type ConnectionsData } from '../connections';
import { HELP_TEXT, renderHelp } from '../helptext';
import { modelsUsedLine } from '../verdictview';
import { el, Panel, type AppContext } from './base';
import { ConnectionsView } from './connectionsview';
import { SettingsView } from './settingsview';

export { POLL_MS, STRIP_PX, DEFAULT_WIDE_PX };

type View = 'chat' | 'connections' | 'settings' | 'help';
const VIEWS: readonly View[] = ['chat', 'connections', 'settings', 'help'];
const TAB_LABELS: Record<View, string> = { chat: 'Chat', connections: 'Connections', settings: 'Settings', help: 'Help' };

/** What was read of the model the next turn would ask: not read yet, read, or could not be read (which is not the same as "no model set up"). */
type NextRead = 'pending' | 'ok' | 'failed';

/** What the page says when the server refused or could not answer: the server's own `error` text when it sent one (a fixed line it wrote, drawn as text), else the status. */
function failText(status: number, body: unknown): string {
  const error = typeof body === 'object' && body !== null ? (body as { error?: unknown }).error : null;
  return typeof error === 'string' && error ? error : `the server answered ${status}`;
}

async function readBody(r: Response): Promise<unknown> {
  try {
    return await r.json();
  } catch {
    return null; // a body that is not JSON is told by the status
  }
}

/** The chat column: the conversation, the input, cards with Run and Dismiss, and the strip it shrinks to. A turn is a job on the server: the page posts, then polls only while a turn runs.
 * Everything a model, a tool or a card says is untrusted: it is drawn with `textContent` only, so it can hold no markup, no image and no link. */
export class ChatPanel extends Panel {
  private entries: ChatEntry[] = [];
  private problem = ''; // why today's history could not be read or loaded; empty when it could
  private job: JobStatus | null = null;
  private running = false;
  private sending = false; // a POST is in flight
  private echo = ''; // the message just sent, shown until the history that holds it is loaded
  private notes: string[] = []; // what this page says about a refused click or a failed turn (not part of the stored chat)
  private confirmingClear = false;
  private settings: SettingsView | null = null; // made when the settings area is opened, dropped when it is closed
  private connections: ConnectionsView | null = null; // the same for the Connections area (a key field never outlives it)
  private mounted: View | null = null; // which of the side views is built
  private next: ModelBadge | null = null; // the model the next turn would ask, from /api/connections
  private nextRead: NextRead = 'pending';
  private nextNote: string | null = null; // why the next turn has no model although one is set up
  private answered: { route: 'model' | 'fast'; model: ModelBadge | null } | null = null; // how the last answer was made
  private timer: ReturnType<typeof setTimeout> | null = null;
  private pollFailures = 0; // polls of the running turn that failed or could not be read, in a row
  private lost = false; // too many failed polls in a row: the page stopped asking and says so
  private turnStart = 0; // when the running turn began (ms); polls are quicker in its first seconds
  private readonly head = el('div', 'chat-head');
  private readonly badgeButton = el('button', 'chat-badge');
  private readonly badgeDot = el('span', 'chat-badge-dot');
  private readonly badgeText = el('span', 'chat-badge-text');
  private readonly tabs = el('div', 'chat-tabs');
  private readonly tabButtons = new Map<View, HTMLButtonElement>();
  private readonly strip = el('div', 'chat-strip');
  private readonly main = el('div', 'chat-main');
  private readonly log = el('div', 'chat-log');
  private readonly working = el('div', 'note chat-working');
  private readonly status = el('div', 'note chat-status');
  private readonly clearAsk = el('div', 'chat-clear-ask');
  private readonly input = el('textarea', 'chat-input');
  private readonly send = el('button', 'btn chat-send', 'Send');
  private readonly collapse = el('button', 'gbtn chat-collapse');
  private readonly clearButton = el('button', 'btn chat-clear-btn', 'Clear');
  private readonly side = el('div', 'chat-side');
  private readonly foot = el('div', 'chat-foot');
  private readonly footer = el('div', 'note chat-footer', CHAT_FOOTER);
  /** `athena:open-connections` (the portfolio's "Open Connections"): open the strip if it is one, and show Connections. */
  private readonly onOpenConnections = (e: Event): void => {
    const section = (e as CustomEvent<{ section?: unknown } | null>).detail?.section;
    if (this.shrunk) this.expand();
    this.showView('connections');
    if (typeof section === 'string') this.connections?.showSection(section);
  };

  constructor(id: string, ctx: AppContext) {
    super(id, ctx);
    this.element.classList.add('chat');
    this.setTitle('Chat');
    this.start();
  }

  protected wantsLinkedSymbol(): boolean {
    return false;
  }

  private get shrunk(): boolean {
    return this.state.shrunk === true;
  }

  private get view(): View {
    const view = this.state.view;
    return view !== undefined && VIEWS.includes(view) ? view : 'chat';
  }

  protected build(): void {
    this.collapse.type = 'button';
    this.collapse.addEventListener('click', () => (this.shrunk ? this.expand() : this.shrink()));
    for (const b of [this.clearButton, this.send, this.badgeButton]) b.type = 'button';
    this.badgeButton.title = 'Open Connections: which models Athena can use';
    this.badgeButton.append(this.badgeDot, this.badgeText);
    this.badgeButton.addEventListener('click', () => this.showView('connections'));
    this.tabs.setAttribute('role', 'tablist');
    this.tabs.setAttribute('aria-label', 'chat views');
    for (const view of VIEWS) {
      const tab = el('button', `chat-tab chat-tab-${view}`, TAB_LABELS[view]);
      tab.type = 'button';
      tab.setAttribute('role', 'tab');
      tab.dataset.view = view;
      tab.addEventListener('click', () => this.showView(view));
      this.tabButtons.set(view, tab);
      this.tabs.append(tab);
    }
    this.clearButton.addEventListener('click', () => {
      this.confirmingClear = true;
      this.paint();
    });
    this.head.append(el('span', 'chat-title', 'Chat'), this.collapse);
    this.foot.append(this.footer, this.clearButton);
    document.addEventListener('athena:open-connections', this.onOpenConnections);
    this.input.rows = 2;
    this.input.maxLength = MESSAGE_MAX;
    this.input.placeholder = 'Ask about a stock or ask Athena to run something';
    this.input.setAttribute('aria-label', 'message to the chat');
    this.input.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return; // Shift+Enter is a new line
      e.preventDefault();
      void this.submit();
    });
    this.send.addEventListener('click', () => void this.submit());
    const form = el('div', 'chat-form');
    form.append(this.input, this.send);
    this.main.append(this.log, this.working, this.status, this.clearAsk, form);
    this.body.append(this.head, this.badgeButton, this.tabs, this.strip, this.main, this.side, this.foot);
    this.paint();
    void this.open();
  }

  private shrink(): void {
    const now = this.ctx.columnWidth(this.id);
    if (now > STRIP_PX) this.state.wide = Math.round(now); // what opening it again gives back
    this.ctx.sizeColumn(this.id, STRIP_PX);
    this.state.shrunk = true;
    this.ctx.changed();
    this.paint();
  }

  private expand(): void {
    this.ctx.sizeColumn(this.id, this.state.wide ?? DEFAULT_WIDE_PX);
    this.state.shrunk = false;
    this.ctx.changed();
    this.paint();
  }

  /** On open: today's history, the job and the model the next turn would ask. A turn still running after a reload is polled again. */
  private async open(): Promise<void> {
    await Promise.all([this.loadHistory(), this.loadJob(), this.loadNext()]);
  }

  // ---- talking to the server -----------------------------------------------------------------------------------------------------------

  private async loadHistory(): Promise<void> {
    try {
      const r = await fetch('/api/chat/history');
      const body = await readBody(r);
      if (this.disposed) return;
      if (r.ok) {
        const h = readHistory(body);
        if (h) {
          this.entries = h.entries;
          this.problem = h.problem;
          this.echo = '';
        } else this.problem = 'the server sent a chat history this page cannot read';
      } else this.problem = failText(r.status, body);
    } catch {
      if (this.disposed) return;
      this.problem = 'the server could not be reached';
    }
    this.paint();
  }

  /** The model the next turn would ask, from the Connections status (no model call). A failed read is not "no model set up". */
  private async loadNext(): Promise<void> {
    let read: NextRead = 'failed';
    let data: ConnectionsData | null = null;
    try {
      const r = await fetch('/api/connections');
      if (r.ok) data = readConnections(await readBody(r));
    } catch {
      /* shown as not read */
    }
    if (this.disposed) return;
    if (data) read = 'ok';
    this.takeNext(data?.chatModel ?? null, data?.chatNote ?? null, read);
  }

  /** A newer word on the next model. When it is another model than the one read before, the last answer's badge gives way to it. */
  private takeNext(model: ModelBadge | null, note: string | null, read: NextRead): void {
    if (read === 'ok' && this.nextRead === 'ok' && this.next?.source !== model?.source) this.answered = null;
    this.next = read === 'ok' ? model : this.next;
    this.nextNote = read === 'ok' ? note : this.nextNote;
    this.nextRead = read === 'ok' || this.nextRead === 'pending' ? read : this.nextRead;
    this.paint();
  }

  private async loadJob(): Promise<void> {
    let status: JobStatus | null = null;
    try {
      const r = await fetch('/api/chat/job');
      if (r.ok) status = readJob(await readBody(r));
    } catch {
      /* counted below */
    }
    if (this.disposed) return;
    if (status) this.takeJob(status);
    else this.pollFailed();
  }

  /** A poll failed or its answer could not be read. While a turn is known to run, ask again after a growing wait; after MAX_POLL_FAILURES in a row stop and say so. */
  private pollFailed(): void {
    if (!this.running) return; // no turn known to run: there is nothing to keep asking about
    this.pollFailures += 1;
    if (this.pollFailures >= MAX_POLL_FAILURES) {
      this.lost = true;
      this.paint();
      return;
    }
    this.schedule(RETRY_POLL_MS[Math.min(this.pollFailures, RETRY_POLL_MS.length) - 1]);
  }

  /** The newest word on the running turn. A turn that is running is polled again; one that has ended reloads the history that holds its reply. */
  private takeJob(status: JobStatus): void {
    const was = this.running;
    this.pollFailures = 0;
    this.lost = false;
    this.job = status;
    if (status.state === 'done') {
      if (status.route === 'fast') this.answered = { route: 'fast', model: null };
      else if (status.model) this.answered = { route: 'model', model: status.model }; // a badge that was not readable says nothing: the line before stays
    }
    this.running = status.state === 'running';
    if (this.running && !was) this.turnStart = Date.now() - Math.max(0, status.seconds) * 1000; // a turn found already running (after a reload) counts from when it began
    if (this.running) this.schedule();
    else if (was) void this.finish(status);
    this.paint();
  }

  private async finish(status: JobStatus): Promise<void> {
    if (status.state === 'failed') this.notes.push(status.error ?? 'the turn failed');
    this.echo = '';
    await this.loadHistory();
  }

  /** The next poll, after `wait` ms (the usual wait when none is given). Only one timer ever waits. */
  private schedule(wait?: number): void {
    if (this.disposed || this.lost || this.timer) return;
    const early = Date.now() - this.turnStart < FIRST_POLL_WINDOW_MS;
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.loadJob();
    }, wait ?? (early ? FIRST_POLL_MS : POLL_MS));
  }

  /** Post one message. Enter sends; an empty or too long message is not sent. */
  private async submit(): Promise<void> {
    if (this.running || this.sending) return;
    const text = messageToSend(this.input.value);
    if (!text) return;
    this.notes = [];
    await this.post('/api/chat', { text }, text);
  }

  private async decide(card: ChatCard, decision: 'run' | 'dismiss'): Promise<void> {
    if (this.running || this.sending) return;
    this.notes = [];
    await this.post('/api/chat/confirm', { action: card.id, decision }, '');
  }

  private async post(path: string, payload: object, echo: string): Promise<void> {
    this.sending = true;
    this.paint();
    try {
      const r = await fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(payload) });
      const body = await readBody(r);
      if (this.disposed) return;
      if (r.status === 202) {
        if (echo) {
          this.echo = echo;
          this.input.value = '';
        }
        this.running = true;
        this.job = null;
        this.turnStart = Date.now();
        this.schedule();
        void this.loadJob();
      } else if (r.status === 409) {
        this.notes.push('a turn is already running; wait for it to finish');
        this.running = true;
        this.schedule();
      } else this.notes.push(failText(r.status, body));
    } catch {
      if (this.disposed) return;
      this.notes.push('the server could not be reached');
    } finally {
      this.sending = false;
    }
    this.paint();
  }

  private async clearHistory(): Promise<void> {
    this.confirmingClear = false;
    try {
      const r = await fetch('/api/chat/history', { method: 'DELETE' });
      if (!r.ok) this.notes.push(failText(r.status, await readBody(r)));
      else this.answered = null; // the server forgot the last answer with the history
    } catch {
      this.notes.push('the server could not be reached');
    }
    if (this.disposed) return;
    await this.loadHistory();
  }

  private showView(view: View): void {
    const was = this.view;
    this.state.view = view;
    this.ctx.changed();
    this.paint();
    if (view === 'chat' && was !== 'chat') void this.loadNext(); // an order or a key changed elsewhere shows in the badge
  }

  /** What the badge says: the model that answered, else the model the next turn would ask. */
  private badgeLabel(): string {
    if (this.answered) return badgeText(this.answered.model, { route: this.answered.route });
    if (this.nextRead === 'ok') return badgeText(this.next, { next: true, note: this.nextNote });
    return this.nextRead === 'failed' ? 'the model could not be read' : 'reading the model…';
  }

  /** The short name in the strip: the model line, or what stands in for one. */
  private lineLabel(): string {
    const none = this.nextNote ?? 'no model';
    if (this.running) return this.nextRead === 'ok' ? this.next?.line ?? none : ''; // the model that will answer, never how the last answer was made; unknown, the strip says just "working"
    if (this.answered) return this.answered.route === 'fast' ? 'answered directly' : this.answered.model?.line ?? 'no model';
    if (this.nextRead === 'ok') return this.next?.line ?? none;
    return 'model unknown';
  }

  /** Green when a model or the direct path can answer. */
  private badgeOk(): boolean {
    if (this.answered) return this.answered.route === 'fast' || this.answered.model !== null;
    return this.nextRead === 'ok' && this.next !== null;
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------------------------

  private paint(): void {
    if (this.disposed) return;
    const shrunk = this.shrunk;
    const view = this.view;
    this.element.classList.toggle('chat-collapsed', shrunk);
    this.element.dataset.view = view;
    this.collapse.textContent = shrunk ? '▾' : '▴';
    this.collapse.title = shrunk ? 'Show the chat' : 'Shrink to a strip';
    this.collapse.setAttribute('aria-label', shrunk ? 'expand chat' : 'collapse chat');
    this.collapse.setAttribute('aria-expanded', String(!shrunk));
    for (const [name, tab] of this.tabButtons) {
      tab.setAttribute('aria-selected', String(name === view));
      tab.classList.toggle('active', name === view);
    }
    this.badgeText.textContent = this.badgeLabel();
    this.badgeDot.classList.toggle('ok', this.badgeOk());
    this.clearButton.title = 'Delete all saved chat history and any waiting card';
    this.clearButton.disabled = this.running;
    this.clearButton.hidden = view !== 'chat';
    this.main.hidden = view !== 'chat';
    this.side.hidden = view === 'chat';
    this.mountSide(view);
    this.input.disabled = this.running || this.sending;
    this.send.disabled = this.running || this.sending;
    const model = el('span', 'chat-strip-model');
    const stripDot = el('span', `chat-badge-dot${this.badgeOk() ? ' ok' : ''}`);
    stripDot.setAttribute('aria-hidden', 'true');
    const line = this.lineLabel();
    model.append(stripDot);
    if (line) model.append(el('span', 'chat-strip-line', line));
    this.strip.replaceChildren(model); // the model line and the working state, nothing else
    if (this.running) this.strip.append(el('span', 'chat-strip-v chat-strip-working', 'working'));
    this.working.hidden = !this.running;
    this.working.textContent = this.running ? (this.job ? stepText(this.job) : 'working') : '';
    this.status.classList.toggle('pf-bad', this.problem !== '' || this.notes.length > 0 || this.lost);
    this.status.textContent = [this.problem, ...this.notes, this.lost ? LOST_CONTACT : ''].filter(Boolean).join(' · ');
    this.paintClearAsk();
    this.paintLog();
  }

  /** Build the side view that is asked for and drop the others: the settings and the Connections view hold fields, and a field never outlives its view. */
  private mountSide(view: View): void {
    const want = view === 'chat' ? null : view;
    if (this.mounted === want) return;
    this.mounted = want;
    this.settings?.dispose();
    this.connections?.dispose();
    this.settings = null;
    this.connections = null;
    this.side.replaceChildren();
    if (want === 'help') this.side.append(renderHelp(HELP_TEXT)); // the same text as docs/help.md; built here, so a panel that opens on the help view (after a reload) has it too
    else if (want === 'settings') {
      this.settings = new SettingsView({ openConnections: () => this.showView('connections') });
      this.side.append(this.settings.element);
    } else if (want === 'connections') {
      this.connections = new ConnectionsView({ onData: (data) => this.takeNext(data.chatModel, data.chatNote, 'ok') });
      this.side.append(this.connections.element);
    }
  }

  private paintClearAsk(): void {
    this.clearAsk.replaceChildren();
    this.clearAsk.hidden = !this.confirmingClear;
    if (!this.confirmingClear) return;
    const yes = el('button', 'btn chat-clear-yes', 'Delete all saved chat history');
    const no = el('button', 'btn chat-clear-no', 'Keep it');
    yes.type = no.type = 'button';
    yes.addEventListener('click', () => void this.clearHistory());
    no.addEventListener('click', () => {
      this.confirmingClear = false;
      this.paint();
    });
    this.clearAsk.append(el('span', '', 'Delete all saved chat history, every day, and any waiting card? This cannot be undone.'), yes, no);
  }

  private paintLog(): void {
    const stick = this.log.scrollHeight - this.log.scrollTop - this.log.clientHeight < 40;
    this.log.replaceChildren();
    const live = this.running ? null : liveCardId(this.entries);
    if (this.entries.length === 0 && !this.echo) this.log.append(el('div', 'note chat-empty', 'No messages yet today.'));
    for (const e of this.entries) this.log.append(this.entryNode(e, live));
    if (this.echo) this.log.append(this.line('user', this.echo));
    if (!this.running && this.job?.state === 'done' && this.job.reply && this.problem) this.log.append(this.line('assistant', this.job.reply, noticeFor(this.job)));
    if (stick) this.log.scrollTop = this.log.scrollHeight;
  }

  private line(role: string, text: string, notice: string | null = null): HTMLElement {
    const box = el('div', `chat-msg chat-${role}`);
    box.append(el('div', 'chat-text', text));
    if (notice) box.append(el('div', 'note chat-notice', notice)); // shown with the rating, never collapsed
    return box;
  }

  private entryNode(e: ChatEntry, live: string | null): HTMLElement {
    if (e.role === 'tool') {
      const box = el('details', `chat-msg chat-tool${e.ok === false ? ' chat-tool-bad' : ''}`);
      box.append(el('summary', '', `tool: ${e.tool ?? 'unknown'}${e.ok === false ? ' (failed)' : ''}`), el('div', 'chat-text', e.text));
      const models = modelsUsedLine(e.modelsUsed);
      if (models) box.append(models);
      return box;
    }
    if (e.role === 'card' && e.card) return this.cardNode(e.card, live === e.card.id);
    return this.line(e.role, e.text, noticeFor(e));
  }

  private cardNode(card: ChatCard, live: boolean): HTMLElement {
    const box = el('div', 'chat-msg chat-card');
    box.dataset.card = card.id;
    box.append(el('div', 'chat-card-title', card.title));
    if (card.lines.length > 0) {
      const list = el('ul', 'chat-card-lines');
      for (const line of card.lines) list.append(el('li', '', line));
      box.append(list);
    }
    const models = modelsUsedLine(card.modelsUsed);
    if (models) box.append(models);
    if (live) {
      const run = el('button', 'btn chat-card-run', 'Run');
      const dismiss = el('button', 'btn chat-card-dismiss', 'Dismiss');
      run.type = dismiss.type = 'button';
      run.addEventListener('click', () => void this.decide(card, 'run'));
      dismiss.addEventListener('click', () => void this.decide(card, 'dismiss'));
      const row = el('div', 'chat-card-actions');
      row.append(run, dismiss);
      box.append(row);
    }
    return box;
  }

  dispose(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    document.removeEventListener('athena:open-connections', this.onOpenConnections);
    this.settings?.dispose();
    this.connections?.dispose();
    super.dispose();
  }
}
