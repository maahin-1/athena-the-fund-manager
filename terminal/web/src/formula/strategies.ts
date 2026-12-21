import { blankForm, type StrategyForm, type StrategyTree } from './strategy';

/** Saved strategies: one document on the server (`/api/strategies`), each a name and the form as it was typed (the text of the entry and the exit and the risk
 *  options), so that opening one puts the text back and the tree is built again. */

export const MAX_STRATEGIES = 50;
export const MAX_NAME = 60;
const MAX_FORMULA = 500;
const MAX_NUMBER = 12;
export const MAX_STRATEGY_BYTES = 20_000; // the backtest route's limit for one strategy tree
const MAX_DESCRIPTION = 2000;

export interface SavedStrategy {
  name: string;
  form: StrategyForm;
  /** The tree the engine reads: written by the builder with each save, and by agents (whose entries have an empty form). */
  tree?: StrategyTree;
  description?: string;
  source?: 'panel' | 'agent';
}

export interface StrategiesDoc {
  version: 1;
  strategies: SavedStrategy[];
}

export class StrategiesError extends Error {}

/** The one rule for a name that is saved now, the same in Python and in the terminal's route (`strategy-names.json` is tested in all three): letters, digits,
 *  spaces, `_` and `-`. An entry already in a document stays readable whatever its name. */
export const isSaveableName = (name: string): boolean => name.length >= 1 && name.length <= MAX_NAME && name === name.trim() && /^[\p{L}\p{N} _-]+$/u.test(name);

function validOne(raw: unknown): SavedStrategy {
  if (!raw || typeof raw !== 'object') throw new StrategiesError('a saved strategy is not an object');
  const s = raw as Record<string, unknown>;
  const name = typeof s.name === 'string' ? s.name.trim() : '';
  if (name.length < 1 || name.length > MAX_NAME) throw new StrategiesError(`a strategy's name must be 1 to ${MAX_NAME} characters`);
  const source = s.form && typeof s.form === 'object' ? (s.form as Record<string, unknown>) : {};
  const form = blankForm();
  for (const field of Object.keys(form) as (keyof StrategyForm)[]) {
    const value = source[field];
    if (value === undefined) continue;
    if (typeof value !== 'string') throw new StrategiesError(`the ${field} of "${name}" must be text`);
    const limit = field === 'entry' || field === 'exit' ? MAX_FORMULA : field === 'name' ? MAX_NAME : MAX_NUMBER;
    if (value.length > limit) throw new StrategiesError(`the ${field} of "${name}" is at most ${limit} characters`);
    form[field] = value;
  }
  form.name = name;
  const out: SavedStrategy = { name, form };
  if (s.tree !== undefined) {
    if (!s.tree || typeof s.tree !== 'object' || Array.isArray(s.tree) || JSON.stringify(s.tree).length > MAX_STRATEGY_BYTES) throw new StrategiesError(`the tree of "${name}" must be an object of at most ${MAX_STRATEGY_BYTES} characters`);
    out.tree = s.tree as StrategyTree;
  }
  if (s.description !== undefined) {
    if (typeof s.description !== 'string' || s.description.length > MAX_DESCRIPTION) throw new StrategiesError(`the description of "${name}" must be text of at most ${MAX_DESCRIPTION} characters`);
    out.description = s.description;
  }
  if (s.source !== undefined) {
    if (s.source !== 'panel' && s.source !== 'agent') throw new StrategiesError(`the source of "${name}" is not known`);
    out.source = s.source;
  }
  return out;
}

export function validateStrategies(raw: unknown): StrategiesDoc {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new StrategiesError('the saved strategies are not a document');
  const d = raw as Record<string, unknown>;
  if (d.version !== 1) throw new StrategiesError('the saved strategies have an unknown version');
  const list = Array.isArray(d.strategies) ? d.strategies : [];
  if (list.length > MAX_STRATEGIES) throw new StrategiesError(`at most ${MAX_STRATEGIES} strategies can be saved`);
  const strategies = list.map(validOne);
  const seen = new Set<string>();
  for (const s of strategies) {
    const key = s.name.toLowerCase();
    if (seen.has(key)) throw new StrategiesError(`the name "${s.name}" is used twice`);
    seen.add(key);
  }
  return { version: 1, strategies };
}

export function saveStrategy(doc: StrategiesDoc, strategy: SavedStrategy): StrategiesDoc {
  const clean = validOne(strategy);
  if (!isSaveableName(clean.name)) throw new StrategiesError(`a strategy's name may use letters, digits, spaces, _ and - only (1 to ${MAX_NAME} characters)`);
  const at = doc.strategies.findIndex((s) => s.name.toLowerCase() === clean.name.toLowerCase());
  if (at < 0 && doc.strategies.length >= MAX_STRATEGIES) throw new StrategiesError(`at most ${MAX_STRATEGIES} strategies can be saved`);
  const strategies = [...doc.strategies];
  if (at < 0) strategies.push(clean);
  else strategies[at] = clean;
  return { version: 1, strategies };
}

export const deleteStrategy = (doc: StrategiesDoc, name: string): StrategiesDoc => ({ version: 1, strategies: doc.strategies.filter((s) => s.name.toLowerCase() !== name.toLowerCase()) });

export interface StrategiesIO {
  load(): Promise<unknown | null>;
  save(body: string): Promise<void>;
}

export function serverStrategiesIO(fetcher: typeof fetch = fetch): StrategiesIO {
  return {
    async load() {
      const r = await fetcher('/api/strategies');
      if (r.status === 204 || r.status === 404) return null;
      if (!r.ok) throw new Error(`strategies: HTTP ${r.status}`);
      return r.json();
    },
    async save(body) {
      const r = await fetcher('/api/strategies', { method: 'PUT', headers: { 'content-type': 'application/json' }, body });
      if (!r.ok) throw new Error(`strategies: HTTP ${r.status}`);
    },
  };
}

const UNREADABLE = 'The saved strategies on the server could not be read, so nothing was changed. Fix or remove the file, then try again.';

export class SavedStrategies {
  doc: StrategiesDoc = { version: 1, strategies: [] };
  problem: string | null = null;
  /** The server's document could not be read: nothing is written until it can be, so what is saved there is never replaced by what this page holds. */
  private unreadable = false;

  constructor(private io: StrategiesIO) {}

  async load(): Promise<void> {
    let raw: unknown;
    try {
      raw = await this.io.load();
    } catch {
      this.problem = 'Saved strategies could not be loaded: the server did not answer.';
      return;
    }
    if (raw === null) return;
    try {
      this.doc = validateStrategies(raw);
      this.problem = null;
      this.unreadable = false;
    } catch (e) {
      this.unreadable = true;
      this.problem = `Saved strategies could not be read (${e instanceof Error ? e.message : 'unknown'}); starting with none.`;
    }
  }

  names(): string[] {
    return this.doc.strategies.map((s) => s.name);
  }

  get(name: string): SavedStrategy | undefined {
    return this.doc.strategies.find((s) => s.name.toLowerCase() === name.toLowerCase());
  }

  /** The document as the server has it now (an agent may have saved since this page loaded); the one held here when the server cannot be read. */
  private async fresh(): Promise<StrategiesDoc> {
    let raw: unknown;
    try {
      raw = await this.io.load();
    } catch {
      if (this.unreadable) throw new StrategiesError(UNREADABLE); // the server cannot be asked and its document was damaged: not this page's to replace
      return this.doc;
    }
    if (raw === null) return { version: 1, strategies: [] };
    try {
      const fresh = validateStrategies(raw);
      this.unreadable = false;
      return fresh;
    } catch {
      this.unreadable = true;
      throw new StrategiesError(UNREADABLE);
    }
  }

  async save(strategy: SavedStrategy): Promise<void> {
    this.doc = saveStrategy(await this.fresh(), strategy);
    await this.io.save(JSON.stringify(this.doc));
  }

  async remove(name: string): Promise<void> {
    this.doc = deleteStrategy(await this.fresh(), name);
    await this.io.save(JSON.stringify(this.doc));
  }
}
