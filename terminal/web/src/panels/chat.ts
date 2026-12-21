import { CHAT_FOOTER, DEFAULT_WIDE_PX, liveCardId, messageToSend, MESSAGE_MAX, noticeFor, POLL_MS, readHistory, readJob, stepText, STRIP_PX, type ChatCard, type ChatEntry, type JobStatus } from '../chat';
import { HELP_TEXT, renderHelp } from '../helptext';
import { el, Panel, type AppContext } from './base';
import { SettingsView } from './settingsview';

export { POLL_MS, STRIP_PX, DEFAULT_WIDE_PX };

type View = 'chat' | 'settings' | 'help';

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
  private settings: SettingsView | null = null; // made when the settings area is opened, dropped when it is closed (a key field never outlives it)
  private timer: ReturnType<typeof setTimeout> | null = null;
  private readonly head = el('div', 'chat-head');
  private readonly strip = el('div', 'chat-strip');
  private readonly main = el('div', 'chat-main');
  private readonly log = el('div', 'chat-log');
  private readonly working = el('div', 'note chat-working');
  private readonly status = el('div', 'note chat-status');
  private readonly clearAsk = el('div', 'chat-clear-ask');
  private readonly input = el('textarea', 'chat-input');
  private readonly send = el('button', 'btn chat-send', 'Send');
  private readonly collapse = el('button', 'gbtn chat-collapse');
  private readonly settingsButton = el('button', 'btn chat-settings-btn', 'Settings');
  private readonly helpButton = el('button', 'btn chat-help-btn', 'Help');
  private readonly clearButton = el('button', 'btn chat-clear-btn', 'Clear');
  private readonly side = el('div', 'chat-side');
  private readonly footer = el('div', 'note chat-footer', CHAT_FOOTER);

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
    return this.state.view === 'settings' || this.state.view === 'help' ? this.state.view : 'chat';
  }

  protected build(): void {
    this.collapse.type = 'button';
    this.collapse.addEventListener('click', () => {
      const shrinking = !this.shrunk;
      if (shrinking) {
        const now = this.ctx.columnWidth(this.id);
        if (now > STRIP_PX) this.state.wide = Math.round(now); // what opening it again gives back
        this.ctx.sizeColumn(this.id, STRIP_PX);
      } else this.ctx.sizeColumn(this.id, this.state.wide ?? DEFAULT_WIDE_PX);
      this.state.shrunk = shrinking;
      this.ctx.changed();
      this.paint();
    });
    for (const b of [this.settingsButton, this.helpButton, this.clearButton, this.send]) b.type = 'button';
    this.helpButton.addEventListener('click', () => this.showView(this.view === 'help' ? 'chat' : 'help'));
    this.settingsButton.addEventListener('click', () => this.showView(this.view === 'settings' ? 'chat' : 'settings'));
    this.clearButton.addEventListener('click', () => {
      this.confirmingClear = true;
      this.paint();
    });
    this.head.append(el('span', 'chat-title', 'Chat'), this.settingsButton, this.helpButton, this.clearButton, this.collapse);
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
    this.body.append(this.head, this.strip, this.main, this.side, this.footer);
    this.paint();
    void this.open();
  }

  /** On open: today's history and the job, and a turn still running after a reload is polled again. */
  private async open(): Promise<void> {
    await Promise.all([this.loadHistory(), this.loadJob()]);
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

  private async loadJob(): Promise<void> {
    let status: JobStatus | null = null;
    try {
      const r = await fetch('/api/chat/job');
      if (r.ok) status = readJob(await readBody(r));
    } catch {
      /* the next poll, or the next message, tells */
    }
    if (this.disposed) return;
    if (status) this.takeJob(status);
  }

  /** The newest word on the running turn. A turn that is running is polled again; one that has ended reloads the history that holds its reply. */
  private takeJob(status: JobStatus): void {
    const was = this.running;
    this.job = status;
    this.running = status.state === 'running';
    if (this.running) this.schedule();
    else if (was) void this.finish(status);
    this.paint();
  }

  private async finish(status: JobStatus): Promise<void> {
    if (status.state === 'failed') this.notes.push(status.error ?? 'the turn failed');
    this.echo = '';
    await this.loadHistory();
  }

  private schedule(): void {
    if (this.disposed || this.timer) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.loadJob();
    }, POLL_MS);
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
    } catch {
      this.notes.push('the server could not be reached');
    }
    if (this.disposed) return;
    await this.loadHistory();
  }

  private showView(view: View): void {
    if (view !== 'settings' && this.settings) {
      this.settings.dispose();
      this.settings = null;
      this.side.replaceChildren();
    }
    this.state.view = view;
    this.ctx.changed();
    this.paint();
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
    this.settingsButton.textContent = view === 'settings' ? 'Back' : 'Settings';
    this.settingsButton.hidden = view === 'help';
    this.helpButton.textContent = view === 'help' ? 'Back' : 'Help';
    this.helpButton.hidden = view === 'settings';
    this.clearButton.title = 'Delete all saved chat history and any waiting card';
    this.clearButton.disabled = this.running;
    this.clearButton.hidden = view !== 'chat';
    this.main.hidden = view !== 'chat';
    this.side.hidden = view === 'chat';
    if (view === 'help' && !this.side.querySelector('.help-text')) this.side.replaceChildren(renderHelp(HELP_TEXT)); // the same text as docs/help.md; built here, so a panel that opens on the help view (after a reload) has it too
    if (view === 'settings' && !this.settings) {
      this.settings = new SettingsView();
      this.side.replaceChildren(this.settings.element);
    }
    this.input.disabled = this.running || this.sending;
    this.send.disabled = this.running || this.sending;
    this.strip.replaceChildren(el('span', 'chat-strip-k', 'Chat'));
    if (this.running) this.strip.append(el('span', 'chat-strip-v chat-strip-working', 'working'));
    this.working.hidden = !this.running;
    this.working.textContent = this.running ? (this.job ? stepText(this.job) : 'working') : '';
    this.status.classList.toggle('pf-bad', this.problem !== '' || this.notes.length > 0);
    this.status.textContent = [this.problem, ...this.notes].filter(Boolean).join(' · ');
    this.paintClearAsk();
    this.paintLog();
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
    this.settings?.dispose();
    super.dispose();
  }
}
