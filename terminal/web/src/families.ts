/** Which company's model family a (route, model id) belongs to, by the same rules as Python's `athena.llm.families.family_of`, so the picker can check the
 * judge-family rule on a typed ("Other model id") pick before Save. The tables are copies; `test/families.test.ts` reads `src/athena/llm/families.py`
 * and fails when they differ. Python still decides at save. */

export const UNKNOWN_FAMILY = 'unknown';

/** `_AGENTS`: the coding agent decides the family, whatever model it is asked for. */
export const FAMILY_AGENTS: Readonly<Record<string, string>> = { 'claude-code': 'anthropic', codex: 'openai', 'gemini-cli': 'google' };

/** `_VENDORS`: the part of a model id before the first `/`. */
export const FAMILY_VENDORS: Readonly<Record<string, string>> = {
  anthropic: 'anthropic', openai: 'openai', google: 'google', nvidia: 'nvidia', meta: 'meta', 'meta-llama': 'meta',
  mistralai: 'mistral', qwen: 'qwen', deepseek: 'deepseek', 'x-ai': 'xai', moonshotai: 'moonshot',
  'z-ai': 'zhipu', thudm: 'zhipu', microsoft: 'microsoft',
};

/** `_MODEL_NAMES`: for a bare model id, or one under a vendor not listed above; the first prefix that matches wins. */
export const FAMILY_MODEL_NAMES: readonly (readonly [string, string])[] = [
  ['claude', 'anthropic'],
  ['gpt-', 'openai'],
  ['codex', 'openai'],
  ['gemini', 'google'],
  ['gemma', 'google'],
  ['nemotron', 'nvidia'],
  ['llama', 'meta'],
  ['mistral', 'mistral'], ['mixtral', 'mistral'], ['ministral', 'mistral'],
  ['codestral', 'mistral'], ['magistral', 'mistral'], ['devstral', 'mistral'],
  ['qwen', 'qwen'], ['qwq', 'qwen'],
  ['deepseek', 'deepseek'],
  ['grok', 'xai'],
  ['kimi', 'moonshot'],
  ['glm', 'zhipu'],
  ['phi-', 'microsoft'],
];

/** `FAMILY_NAMES`. */
export const FAMILY_NAMES: Readonly<Record<string, string>> = {
  anthropic: 'Anthropic', openai: 'OpenAI', google: 'Google', nvidia: 'NVIDIA', meta: 'Meta',
  mistral: 'Mistral AI', qwen: 'Alibaba', deepseek: 'DeepSeek', xai: 'xAI', moonshot: 'Moonshot AI',
  zhipu: 'Zhipu AI', microsoft: 'Microsoft', unknown: 'Unknown',
};

/** The family of a pick, and its company name (empty when the family is not known). The route is a provider, `claude-code` or `custom:<id>`; the model id is the one typed. */
export function familyOfPick(route: string, model: string): { family: string; name: string } {
  const own = Object.hasOwn(FAMILY_AGENTS, route) ? FAMILY_AGENTS[route] : undefined;
  let family = own;
  if (!family) {
    const id = model.trim().toLowerCase();
    const slash = id.indexOf('/');
    const vendor = slash >= 0 ? id.slice(0, slash) : '';
    const byVendor = vendor && Object.hasOwn(FAMILY_VENDORS, vendor) ? FAMILY_VENDORS[vendor] : undefined;
    const name = slash >= 0 ? id.slice(slash + 1) : id; // Python's `_name_of`: what follows the first `/`, whatever the vendor
    family = byVendor ?? FAMILY_MODEL_NAMES.find(([prefix]) => name.startsWith(prefix))?.[1];
  }
  return family ? { family, name: FAMILY_NAMES[family] ?? family } : { family: UNKNOWN_FAMILY, name: '' };
}
