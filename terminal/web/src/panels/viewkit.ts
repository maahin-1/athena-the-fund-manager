import { el } from './base';

/** Small pieces the chat column's Settings and Connections views share. */

export async function json(r: Response): Promise<unknown> {
  try {
    return await r.json();
  } catch {
    return null;
  }
}

/** The server's own `error` text when it sent one (a fixed line it wrote), else the status. Drawn as text. */
export function why(status: number, body: unknown): string {
  const error = typeof body === 'object' && body !== null ? (body as { error?: unknown }).error : null;
  return typeof error === 'string' && error ? error : `the server answered ${status}`;
}

/** Ask the server to fetch some routes' model lists again. It sends no prompt. */
export const postRefresh = (routes: readonly string[] | 'all'): Promise<Response> =>
  fetch('/api/models/refresh', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ routes }) });

export const row = (cls = ''): HTMLElement => el('div', `set-row ${cls}`.trim());

export function checkbox(label: string, on: boolean, disabled: boolean, onChange: (on: boolean) => void, cls: string): HTMLElement {
  const box = el('label', `set-check ${cls}`);
  const input = el('input');
  input.type = 'checkbox';
  input.checked = on;
  input.disabled = disabled;
  input.addEventListener('change', () => onChange(input.checked));
  box.append(input, el('span', '', label));
  return box;
}

export function section(title: string, cls: string): HTMLElement {
  const box = el('section', `set-section ${cls}`);
  box.append(el('h3', 'set-title', title));
  return box;
}
