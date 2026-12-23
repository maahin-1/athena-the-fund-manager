import { checkCommand, type BrokerGuide } from '../connections';
import { el } from './base';

export interface BrokerGuideActions {
  /** Read the guide, and whatever shows it, again. No button when absent. */
  refresh?: () => void;
  /** Go to the Connections view. No button when absent. */
  openConnections?: () => void;
}

/** The broker guide: each broker, the names of the settings it needs and whether each is set, and the steps. Names and "set" or "not set" only: the guide the server sends holds no value, and this draws no input.
 * Everything in it is drawn with `textContent`. */
export function renderBrokerGuide(g: BrokerGuide, actions: BrokerGuideActions): HTMLElement {
  const box = el('div', 'broker-guide');
  box.append(el('div', 'note bg-mode', `Mode: ${g.mode} · broker in .athena/broker.json: ${g.configured ?? 'none'}`));
  for (const step of g.steps) box.append(el('div', 'note bg-step', step));
  const copied = el('div', 'note bg-copied');
  copied.hidden = true;
  for (const b of g.brokers) {
    const card = el('div', `bg-broker${b.key === g.configured ? ' bg-configured' : ''}`);
    card.dataset.broker = b.key;
    const head = el('div', 'bg-head');
    head.append(el('span', 'set-name', b.name), el('span', 'bg-pill', b.docsChecked ? 'docs checked' : 'docs not checked'), el('span', `bg-pill${b.liveTested ? '' : ' bg-warn'}`, b.liveTested ? 'tested with a real account' : 'not tested with a real account'));
    card.append(head);
    if (b.notes) card.append(el('div', 'note bg-notes', b.notes));
    for (const s of b.settings) {
      const line = el('div', 'bg-setting');
      line.append(el('span', 'bg-setting-name', s.name), el('span', `bg-pill ${s.set ? 'bg-set' : 'bg-unset'}`, s.set ? 'set' : 'not set'));
      card.append(line);
    }
    const command = checkCommand(b.key); // only a key from the fixed list gets a command
    if (command) {
      const copy = el('button', 'btn bg-copy', 'Copy check command');
      copy.type = 'button';
      copy.addEventListener('click', () => {
        copied.hidden = false;
        const write = navigator.clipboard?.writeText(command);
        if (!write) {
          copied.textContent = `Copy this by hand: ${command}`;
          return;
        }
        write.then(
          () => (copied.textContent = 'Copied. Paste it in a terminal opened in the Athena folder.'),
          () => (copied.textContent = `Could not copy. Copy this by hand: ${command}`),
        );
      });
      card.append(copy);
    }
    box.append(card);
  }
  box.append(copied);
  if (actions.refresh || actions.openConnections) {
    const bar = el('div', 'set-row bg-actions');
    if (actions.refresh) {
      const refresh = el('button', 'btn bg-refresh', 'Refresh');
      refresh.type = 'button';
      refresh.addEventListener('click', actions.refresh);
      bar.append(refresh);
    }
    if (actions.openConnections) {
      const go = el('button', 'btn bg-open', 'Open Connections');
      go.type = 'button';
      go.addEventListener('click', actions.openConnections);
      bar.append(go);
    }
    box.append(bar);
  }
  return box;
}
