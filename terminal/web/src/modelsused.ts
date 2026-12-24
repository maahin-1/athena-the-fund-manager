/** Which models answered an analysis: the `models_used` list of a stored verdict and of the chat's analyse result, with no DOM.
 * Anything not in the shape is skipped, never thrown on; a verdict made before this field existed gives an empty list. */

export interface ModelUsed {
  role: string;
  asked: string;
  answered: string[];
  fallback: boolean;
  fromCache: number;
  badge: Record<string, string>;
  /** Set only when a coding agent whose tools cannot be switched off gave an answer. */
  contained?: boolean;
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

const BADGE_FIELDS = ['source', 'provider', 'model', 'family', 'family_name', 'line', 'route'] as const;

function readRow(v: unknown): ModelUsed | null {
  if (!isObject(v)) return null;
  const { role, asked, answered, fallback, from_cache: fromCache, badge } = v;
  if (typeof role !== 'string' || !role || typeof asked !== 'string' || !asked) return null;
  if (!Array.isArray(answered) || !answered.every((a) => typeof a === 'string')) return null;
  if (typeof fallback !== 'boolean') return null;
  if (!isObject(badge)) return null;
  const shown: Record<string, string> = {};
  for (const k of BADGE_FIELDS) if (typeof badge[k] === 'string') shown[k] = badge[k] as string; // only these text fields are kept
  return {
    role,
    asked,
    answered: answered as string[],
    fallback,
    fromCache: typeof fromCache === 'number' && Number.isFinite(fromCache) && fromCache > 0 ? Math.floor(fromCache) : 0,
    badge: shown,
    ...(v.contained === true ? { contained: true } : {}),
  };
}

/** The rows of a `models_used` value. Not a list, or an entry that is not a row: nothing for it. */
export function readModelsUsed(v: unknown): ModelUsed[] {
  if (!Array.isArray(v)) return [];
  const rows: ModelUsed[] = [];
  for (const one of v) {
    const row = readRow(one);
    if (row) rows.push(row);
  }
  return rows;
}

const ROLE_WORDS: Record<string, string> = { specialist: 'analysts', judge: 'judge', chat: 'chat' };
const CACHE = /^cache \((.*)\)$/;
const unwrap = (source: string): string => CACHE.exec(source)?.[1] ?? source;

/** One piece per role: "analysts Claude · Anthropic · agent (sonnet)", or, when another model answered, "judge asked X, answered Y (fallback)" with `warn` set. A cache hit adds "· from cache". */
export function modelsUsedText(rows: ModelUsed[]): { text: string; warn: boolean }[] {
  return rows.map((r) => {
    const who = ROLE_WORDS[r.role] ?? r.role;
    const cache = r.fromCache > 0 ? ' · from cache' : '';
    if (r.fallback) {
      const got = r.answered.map(unwrap).join(', ') || 'no model';
      return { text: `${who} asked ${r.asked}, answered ${got} (fallback)${cache}`, warn: true };
    }
    const { line, family_name: familyName, route, model } = r.badge;
    const way = route === 'agent' || route === 'api' ? route : '';
    const parts = [line, familyName, way && model ? `${way} (${model})` : way || (model ? `(${model})` : '')].filter(Boolean);
    const named = parts.length > 0 ? parts.join(' · ') : unwrap(r.answered[0] ?? r.asked);
    return { text: `${who} ${named}${cache}`, warn: false };
  });
}

const CONTAINED_LABELS: Record<string, string> = { codex: 'Codex', 'gemini-cli': 'Gemini CLI' };

/** What the line adds after the roles (more-agents design 4.7): one note for each contained agent that answered. An answer in which such an agent used a tool is refused, so none were used. */
export function containedNotes(rows: ModelUsed[]): string[] {
  const names = new Set<string>();
  for (const r of rows) {
    if (!r.contained) continue;
    for (const source of r.answered) {
      const label = CONTAINED_LABELS[unwrap(source).split(':', 1)[0]!];
      if (label) names.add(label);
    }
  }
  return [...names].map((name) => `(${name}: tools could not be switched off; none were used)`);
}

const WS = new Set([' ', '\t', '\n', '\r']);

/** Skip white space; the index of the next character. */
function skip(text: string, at: number): number {
  let i = at;
  while (i < text.length && WS.has(text[i]!)) i++;
  return i;
}

/** The index just past the JSON string that starts at `at` (a quote), honouring escapes; -1 when it does not end. */
function stringEnd(text: string, at: number): number {
  if (text[at] !== '"') return -1;
  for (let i = at + 1; i < text.length; i++) {
    const c = text[i];
    if (c === '\\') i++; // the escaped character, a quote among them, never ends the string
    else if (c === '"') return i + 1;
  }
  return -1;
}

/** The index just past the balanced array that starts at `at` (a bracket); -1 when it is not closed. Brackets inside strings do not count. */
function arrayEnd(text: string, at: number): number {
  if (text[at] !== '[') return -1;
  let depth = 0;
  for (let i = at; i < text.length; i++) {
    const c = text[i];
    if (c === '"') {
      const end = stringEnd(text, i);
      if (end < 0) return -1;
      i = end - 1;
    } else if (c === '[' || c === '{') depth++;
    else if (c === ']' || c === '}') {
      depth--;
      if (depth < 0) return -1;
      if (depth === 0) return c === ']' ? i + 1 : -1;
    }
  }
  return -1;
}

const SCALAR = /^(?:-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)/;

/** The members of the object that starts at `at`, one by one, as far as `models_used` or `data` is the next key: it returns the `models_used` array text
 * when that key comes first (after scalar members only, at the top), or goes into `data` once. Anything else gives null: no guessing where the list is. */
function listSlice(text: string, at: number, top: boolean): string | null {
  let i = skip(text, at);
  if (text[i] !== '{') return null;
  i = skip(text, i + 1);
  for (;;) {
    const keyEnd = stringEnd(text, i);
    if (keyEnd < 0) return null;
    let key: unknown;
    try {
      key = JSON.parse(text.slice(i, keyEnd));
    } catch {
      return null;
    }
    i = skip(text, keyEnd);
    if (text[i] !== ':') return null;
    i = skip(text, i + 1);
    if (key === 'models_used') {
      const end = arrayEnd(text, i);
      return end < 0 ? null : text.slice(i, end);
    }
    if (!top) return null; // inside `data` the list is the first key, by the server's rule
    if (key === 'data') return listSlice(text, i, false);
    // a scalar member before `data` (the `ok` of the result); a long string is not skipped, since a cut one has no end
    const num = SCALAR.exec(text.slice(i, i + 40));
    const after = text[i] === '"' ? stringEnd(text, i) : num ? i + num[0].length : -1;
    if (after < 0) return null;
    i = skip(text, after);
    if (text[i] !== ',') return null;
    i = skip(text, i + 1);
  }
}

/** `models_used` out of a chat tool result: the result text is JSON, the list at the top or under `data`. The page gets the text cut (with a marker after
 * it) when the result is long, so a text that does not parse is read from its start: the list is the first key (the server's rule), and only that one
 * balanced array is parsed. Text that is not in that shape gives nothing, and nothing here throws. */
export function modelsUsedOfText(text: string): ModelUsed[] {
  if (!text.includes('models_used')) return [];
  try {
    const body: unknown = JSON.parse(text);
    if (!isObject(body)) return [];
    const top = readModelsUsed(body.models_used);
    return top.length > 0 || !isObject(body.data) ? top : readModelsUsed(body.data.models_used);
  } catch {
    /* cut or not JSON: try the start of it */
  }
  try {
    const slice = listSlice(text, 0, true);
    return slice === null ? [] : readModelsUsed(JSON.parse(slice));
  } catch {
    return [];
  }
}
