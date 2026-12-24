/** Which models answered an analysis: the `models_used` list of a stored verdict and of the chat's analyse result, with no DOM.
 * Anything not in the shape is skipped, never thrown on; a verdict made before this field existed gives an empty list. */

export interface ModelUsed {
  role: string;
  asked: string;
  answered: string[];
  fallback: boolean;
  fromCache: number;
  badge: Record<string, string>;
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

/** `models_used` out of a chat tool result: the result text is JSON, the list at the top or under `data`. Text that is not JSON (or was cut) gives nothing. */
export function modelsUsedOfText(text: string): ModelUsed[] {
  if (!text.includes('models_used')) return [];
  try {
    const body: unknown = JSON.parse(text);
    if (!isObject(body)) return [];
    const top = readModelsUsed(body.models_used);
    return top.length > 0 || !isObject(body.data) ? top : readModelsUsed(body.data.models_used);
  } catch {
    return [];
  }
}
