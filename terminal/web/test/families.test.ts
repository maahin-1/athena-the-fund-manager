import { describe, expect, it } from 'vitest';
import python from '../../../src/athena/llm/families.py?raw';
import { FAMILY_AGENTS, FAMILY_MODEL_NAMES, FAMILY_NAMES, FAMILY_VENDORS, familyOfPick } from '../src/families';
import { judgeConflict, readPicker, type Pick } from '../src/modelpicker';

const PY = python.replace(/\r/g, '');

/** The text of a Python literal that starts at `NAME = <open>` and ends at the matching close, with comments cut. */
function literalIn(text: string, name: string, open: '{' | '('): string {
  const close = open === '{' ? '}' : ')';
  const at = text.indexOf(`\n${name} = ${open}`);
  if (at < 0) throw new Error(`${name} not found in families.py`);
  const start = at + `\n${name} = `.length;
  let depth = 0;
  for (let i = start; i < text.length; i++) {
    if (text[i] === open) depth++;
    else if (text[i] === close && --depth === 0) return text.slice(start, i + 1).replace(/#[^\n]*/g, '');
  }
  throw new Error(`${name} is not closed`);
}
/** Entries are `"a": "b"` or `'a': 'b'` (or an UPPER_CASE constant key); a literal with an entry that cannot be read fails loudly. */
const dictIn = (text: string, name: string): Record<string, string> => {
  const body = literalIn(text, name, '{');
  const out: Record<string, string> = {};
  for (const m of body.matchAll(/(?:(["'])(.+?)\1|([A-Z_]+))\s*:\s*(["'])(.+?)\4/g)) out[m[2] ?? (m[3] === 'UNKNOWN' ? 'unknown' : m[3]!)] = m[5]!;
  if (Object.keys(out).length !== (body.match(/:/g) ?? []).length) throw new Error(`${name} has an entry the test cannot read`);
  return out;
};
const pairsIn = (text: string, name: string): [string, string][] => {
  const body = literalIn(text, name, '(');
  const found = [...body.matchAll(/\(\s*(["'])(.+?)\1\s*,\s*(["'])(.+?)\3\s*\)/g)].map((m): [string, string] => [m[2]!, m[4]!]);
  if (found.length !== (body.match(/\(/g) ?? []).length - 1) throw new Error(`${name} has an entry the test cannot read`);
  return found;
};
const dict = (name: string): Record<string, string> => dictIn(PY, name);
const pairs = (name: string): [string, string][] => pairsIn(PY, name);

describe('the test reads a Python table whichever quotes it uses', () => {
  it('sees single-quoted entries, and fails loudly on one it cannot read', () => {
    const sample = "\nT = {\n    'a': 'one',\n    \"b\": \"two\",\n    UNKNOWN: 'u',\n}\nP = (\n    ('x', 'y'),\n    (\"z\", \"w\"),\n)\n";
    expect(dictIn(sample, 'T')).toEqual({ a: 'one', b: 'two', unknown: 'u' });
    expect(pairsIn(sample, 'P')).toEqual([['x', 'y'], ['z', 'w']]);
    expect(() => dictIn("\nT = {\n    'a': 'one',\n    b: f'two',\n}\n", 'T')).toThrow('cannot read');
  });
});

describe('the family rules are the Python rules', () => {
  it('the tables equal src/athena/llm/families.py', () => {
    expect(FAMILY_AGENTS).toEqual(dict('_AGENTS'));
    expect(FAMILY_VENDORS).toEqual(dict('_VENDORS'));
    expect(FAMILY_NAMES).toEqual(dict('FAMILY_NAMES'));
    expect(FAMILY_MODEL_NAMES.map(([a, b]) => [a, b])).toEqual(pairs('_MODEL_NAMES'));
    expect(Object.keys(FAMILY_VENDORS).length).toBeGreaterThan(10); // the parse found the tables
    expect(FAMILY_MODEL_NAMES.length).toBeGreaterThan(15);
  });

  it('familyOfPick follows family_of: the model id, not the route', () => {
    const f = (route: string, model: string): string => familyOfPick(route, model).family;
    expect(f('claude-code', 'sonnet')).toBe('anthropic');
    expect(f('claude-code', 'anything-typed')).toBe('anthropic'); // an agent decides the family
    expect(f('openrouter', 'anthropic/claude-opus-9')).toBe('anthropic');
    expect(f('openrouter', 'openai/gpt-oss-20b')).toBe('openai');
    expect(f('nvidia', 'nvidia/nemotron-x')).toBe('nvidia');
    expect(f('openai', 'GPT-9')).toBe('openai'); // lower-cased
    expect(f('openai', 'claude-9')).toBe('anthropic');
    expect(f('custom:ollama', 'llama3.1:8b')).toBe('meta');
    expect(f('custom:ollama', 'qwen2.5:14b')).toBe('qwen');
    expect(f('openrouter', 'someone/gemini-9')).toBe('google'); // an unlisted vendor: the name decides
    expect(f('openai', 'some-free-text-id')).toBe('unknown');
    expect(f('openai', 'foo/bar')).toBe('unknown');
    expect(familyOfPick('openai', 'gpt-9').name).toBe('OpenAI');
    expect(familyOfPick('openai', 'zzz').name).toBe('');
  });
});

const m = (model: string, family: string, familyName: string) => ({ model, label: model, cost: 'paid', family, family_name: familyName, line: '' });
const route = (name: string, models: unknown[], kind = 'api') => ({ route: name, label: name, kind, usable: true, state: 'connected', reason: '', models });
const view = (over: Record<string, unknown> = {}) =>
  readPicker({
    roles: ['specialist', 'judge', 'chat'],
    routes: [route('claude-code', [m('opus', 'anthropic', 'Anthropic'), m('sonnet', 'anthropic', 'Anthropic')], 'agent'), route('openai', [m('gpt-5.4', 'openai', 'OpenAI')]), route('openrouter', [])],
    picks: { specialist: null, judge: null, chat: null }, judge_other_family: true, analyst_family: 'anthropic', conflict: null, custom_tools_note: '', problem: null, ...over,
  })!;
const pick = (r: string, model: string): Pick => ({ route: r, model, fallback: true });

describe('a typed id takes part in the judge rule when its family can be derived', () => {
  it('a typed judge of the analysts family is refused on the page', () => {
    const text = judgeConflict(view(), { specialist: pick('claude-code', 'opus'), judge: pick('openrouter', 'anthropic/claude-new-9'), chat: null });
    expect(text).toContain('both are Anthropic');
  });

  it('a typed specialist counts as the analysts family', () => {
    expect(judgeConflict(view(), { specialist: pick('openrouter', 'anthropic/claude-new-9'), judge: pick('claude-code', 'sonnet'), chat: null })).toContain('both are Anthropic');
    expect(judgeConflict(view(), { specialist: pick('openrouter', 'anthropic/claude-new-9'), judge: pick('openai', 'gpt-5.4'), chat: null })).toBeNull();
  });

  it('an unknown typed family never conflicts, and the rule off never does', () => {
    expect(judgeConflict(view(), { specialist: pick('claude-code', 'opus'), judge: pick('openai', 'some-free-text-id'), chat: null })).toBeNull();
    expect(judgeConflict(view(), { specialist: pick('openai', 'some-free-text-id'), judge: pick('claude-code', 'sonnet'), chat: null })).toBeNull();
    expect(judgeConflict(view({ judge_other_family: false }), { specialist: pick('claude-code', 'opus'), judge: pick('openrouter', 'anthropic/claude-new-9'), chat: null })).toBeNull();
  });
});
