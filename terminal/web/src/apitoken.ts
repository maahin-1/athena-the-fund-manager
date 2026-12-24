/** The launch token: the server writes it into the page it serves, and private `/api/*` routes refuse a request without it. The page wraps `fetch` once, so no call
 * site handles it. It goes to this server's own `/api/` and nowhere else. */

export const TOKEN_HEADER = 'X-Athena-Token';
export const RELOAD_TEXT = "The terminal was restarted. Reload the page; if it does not open, use the launcher's new link.";

export function readToken(doc: Document): string {
  return doc.querySelector('meta[name="athena-token"]')?.getAttribute('content') ?? '';
}

/** True for a `/api/` path on this page's own origin: relative (`/api/...`, not `//host/...`) or absolute. Decided on the URL as the browser will resolve it,
 * so a spelling that resolves to another host (`/\host`) is not own. */
export function isOwnApi(input: RequestInfo | URL, origin: string): boolean {
  const text = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
  let url: URL;
  try {
    if (text.startsWith('/')) {
      if (text.startsWith('//')) return false;
      url = new URL(text, origin);
    } else {
      url = new URL(text); // a path with no leading slash throws here: not one the page uses
    }
  } catch {
    return false;
  }
  return url.origin === origin && url.pathname.startsWith('/api/');
}

/** `base` with the token added to own `/api/` calls. `onRefused` runs once, on the first answer that says the token is wrong (the server was restarted). */
export function withToken(base: typeof fetch, token: string, origin: string, onRefused: () => void): typeof fetch {
  let told = false;
  return async (input, init) => {
    if (!isOwnApi(input, origin)) return base(input, init);
    const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
    headers.set(TOKEN_HEADER, token);
    const response = await base(input, { ...init, headers });
    if (response.status === 403 && !told) {
      const body = (await response.clone().json().catch(() => null)) as { code?: unknown } | null;
      if (body?.code === 'token' && !told) {
        told = true;
        onRefused();
      }
    }
    return response;
  };
}

/** Replaces `win.fetch`. A page with no token (the Vite dev server's) is left as it is: its private calls are refused. */
export function installApiToken(win: Window, onRefused: () => void): void {
  const token = readToken(win.document);
  if (!token) return;
  win.fetch = withToken(win.fetch.bind(win), token, win.location.origin, onRefused);
}
