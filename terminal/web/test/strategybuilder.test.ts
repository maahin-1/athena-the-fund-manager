// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';
import { StrategyBuilder } from '../src/strategybuilder';
import type { StrategiesIO } from '../src/formula/strategies';

function make(initial: unknown | null = null) {
  const saved: string[] = [];
  let held = initial;
  const io: StrategiesIO = { async load() { return held; }, async save(body) { saved.push(body); held = JSON.parse(body); } };
  const run = vi.fn();
  const b = new StrategyBuilder(io, run);
  document.body.replaceChildren(b.element);
  b.element.open = true;
  const q = (label: string) => b.element.querySelector(`[aria-label="${label}"]`) as HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
  const type = (label: string, value: string) => {
    const f = q(label);
    f.value = value;
    f.dispatchEvent(new Event('input', { bubbles: true }));
  };
  const click = (text: string) => ([...b.element.querySelectorAll('button')].find((x) => x.textContent?.startsWith(text)) as HTMLButtonElement).click();
  return { b, run, saved, q, type, click };
}

describe('the strategy builder', () => {
  it('starts from a built-in strategy: its name, its formulas and its stop fill the form', () => {
    const { q, click } = make();
    click('Golden cross');
    expect(q('strategy name').value).toBe('Golden cross');
    expect(q('entry formula').value).toBe('sma(50) crosses above sma(200)');
    expect(q('exit formula').value).toBe('sma(50) crosses below sma(200)');
    click('RSI mean reversion');
    expect(q('protective stop').value).toBe('2');
  });

  it('shows what each formula is as it is typed, and where a mistake is', () => {
    const { b, type } = make();
    type('entry formula', 'close > smaa(50)');
    expect(b.element.querySelector('.sb-entry-verdict')?.textContent).toContain('unknown function "smaa"; did you mean "sma"?');
    expect(b.element.querySelector('.sb-entry-verdict')?.textContent).toContain('character 9');
    type('entry formula', 'sma(50)');
    expect(b.element.querySelector('.sb-entry-verdict')?.textContent).toContain('number');
    type('entry formula', 'close > sma(50)');
    expect(b.element.querySelector('.sb-entry-verdict')?.textContent).toContain('yes/no');
  });

  it('runs the tree the form describes, for the symbol it was given', () => {
    const { b, run, q, type, click } = make();
    b.setSymbol('TCS');
    expect([...b.element.querySelectorAll('button')].some((x) => x.textContent === 'Run on TCS')).toBe(true);
    type('strategy name', 'Mine');
    type('entry formula', 'close > sma(50)');
    type('exit formula', 'close < sma(50)');
    type('protective stop', '2');
    click('Run on');
    expect(run).toHaveBeenCalledTimes(1);
    expect(run.mock.calls[0][0]).toMatchObject({ version: 1, name: 'Mine', stop_atr: 2, entry: { op: 'gt' }, exit: { op: 'lt' } });
    expect(q('strategy name').value).toBe('Mine');
  });

  it('does not run a form that is wrong, and says which field and why', () => {
    const { b, run, type, click } = make();
    b.setSymbol('SBIN');
    type('strategy name', 'Mine');
    type('entry formula', 'sma(50)');
    type('exit formula', 'close < 1');
    click('Run on');
    expect(run).not.toHaveBeenCalled();
    expect(b.element.querySelector('.sb-message')?.textContent).toMatch(/entry must be a yes\/no condition/);
    type('entry formula', 'close > 1');
    type('protective stop', '99');
    click('Run on');
    expect(b.element.querySelector('.sb-message')?.textContent).toMatch(/protective stop must be above 0 and at most 10/);
    expect(run).not.toHaveBeenCalled();
  });

  it('saves a strategy under its name, lists it, opens it again and deletes it', async () => {
    const { b, saved, q, type, click } = make();
    type('strategy name', 'Keep me');
    type('entry formula', 'close > 1');
    type('exit formula', 'close < 1');
    click('Save');
    await vi.waitFor(() => expect(saved).toHaveLength(1));
    expect(JSON.parse(saved[0]).strategies[0]).toMatchObject({ name: 'Keep me', form: { entry: 'close > 1' } });
    await vi.waitFor(() => expect([...q('saved strategies').querySelectorAll('option')].map((o) => o.textContent)).toContain('Keep me'));
    type('entry formula', 'changed');
    q('saved strategies').value = 'Keep me';
    q('saved strategies').dispatchEvent(new Event('change'));
    expect(q('entry formula').value).toBe('close > 1');
    click('Delete');
    await vi.waitFor(() => expect(saved).toHaveLength(2));
    expect(JSON.parse(saved[1]).strategies).toEqual([]);
    await vi.waitFor(() => expect(b.element.querySelector('.sb-message')?.textContent).toContain('Deleted'));
  });

  it('opens with the strategies the server has', async () => {
    const { q } = make({ version: 1, strategies: [{ name: 'Server one', form: { entry: 'close > 1', exit: 'close < 1' } }] });
    await vi.waitFor(() => expect([...q('saved strategies').querySelectorAll('option')].map((o) => o.textContent)).toContain('Server one'));
  });

  it('writes the tree it built with every save', async () => {
    const { saved, type, click } = make();
    type('strategy name', 'With tree');
    type('entry formula', 'close > sma(50)');
    type('exit formula', 'close < sma(50)');
    type('protective stop', '2');
    click('Save');
    await vi.waitFor(() => expect(saved).toHaveLength(1));
    const entry = JSON.parse(saved[0]).strategies[0];
    expect(entry).toMatchObject({ name: 'With tree', source: 'panel', form: { entry: 'close > sma(50)' }, tree: { version: 1, name: 'With tree', stop_atr: 2, entry: { op: 'gt' } } });
    type('entry formula', 'smaa(');  // work in progress is still kept, without a tree that would be stale
    click('Save');
    await vi.waitFor(() => expect(saved).toHaveLength(2));
    expect(JSON.parse(saved[1]).strategies[0].tree).toBeUndefined();
  });

  it('shows an agent-saved entry as run-only and runs its tree', async () => {
    const tree = { version: 1, name: 'Agent rsi', entry: { op: 'lt', left: { ind: 'rsi', params: { length: 14 } }, right: { const: 30 } }, exit: { op: 'gt', left: { ind: 'rsi', params: { length: 14 } }, right: { const: 55 } } };
    const { b, run, q, type, click } = make({ version: 1, strategies: [{ name: 'Agent rsi', form: {}, tree, description: 'Buy when RSI is low.', source: 'agent' }] });
    b.setSymbol('TCS');
    await vi.waitFor(() => expect([...q('saved strategies').querySelectorAll('option')].map((o) => o.textContent)).toContain('Agent rsi'));
    q('saved strategies').value = 'Agent rsi';
    q('saved strategies').dispatchEvent(new Event('change'));
    expect(b.element.querySelector('.sb-message')?.textContent).toContain('Saved by an agent: run it as saved; its formulas cannot be shown as text');
    expect(q('strategy name').value).toBe('Agent rsi');
    expect(q('entry formula').value).toBe('');
    click('Run on');
    expect(run).toHaveBeenCalledTimes(1);
    expect(run.mock.calls[0][0]).toEqual(tree);
    type('entry formula', 'close > 1');  // typing a formula makes it an ordinary form again
    type('exit formula', 'close < 1');
    click('Run on');
    expect(run.mock.calls[1][0]).toMatchObject({ entry: { op: 'gt' } });
  });
});

describe('an entry saved by an agent, with its risk options', () => {
  const tree = { version: 1, name: 'Agent risk', entry: { op: 'lt', left: { ind: 'rsi', params: { length: 14 } }, right: { const: 30 } }, exit: { op: 'gt', left: { ind: 'rsi', params: { length: 14 } }, right: { const: 55 } }, stop_atr: 2.5, take_profit_pct: 40, max_hold_bars: 90 };
  const open = async () => {
    const made = make({ version: 1, strategies: [{ name: 'Agent risk', form: {}, tree, description: 'Buy when RSI is low.', source: 'agent' }] });
    made.b.setSymbol('TCS');
    await vi.waitFor(() => expect([...made.q('saved strategies').querySelectorAll('option')].map((o) => o.textContent)).toContain('Agent risk'));
    made.q('saved strategies').value = 'Agent risk';
    made.q('saved strategies').dispatchEvent(new Event('change'));
    return made;
  };

  it('shows the risk options of its tree', async () => {
    const { q } = await open();
    expect([q('protective stop').value, q('profit target').value, q('longest hold').value, q('trailing stop').value, q('cash per entry').value]).toEqual(['2.5', '40', '90', '', '']);
  });

  it('runs what the page shows: an edited risk option is in the tree that runs', async () => {
    const { b, run, q, type, click } = await open();
    click('Run on');
    expect(run.mock.calls[0][0]).toEqual(tree);
    type('protective stop', '3');
    type('profit target', '');
    click('Run on');
    const edited = run.mock.calls[1][0];
    expect(edited).toMatchObject({ stop_atr: 3, max_hold_bars: 90, entry: tree.entry });
    expect('take_profit_pct' in edited).toBe(false);
    type('protective stop', '99');
    click('Run on');
    expect(run).toHaveBeenCalledTimes(2);
    expect(b.element.querySelector('.sb-message')?.textContent).toMatch(/protective stop must be above 0 and at most 10/);
    expect(q('entry formula').value).toBe('');
  });

  it('saves what the page shows, as an agent entry', async () => {
    const { saved, type, click } = await open();
    type('longest hold', '120');
    click('Save');
    await vi.waitFor(() => expect(saved).toHaveLength(1));
    expect(JSON.parse(saved[0]).strategies[0]).toMatchObject({ name: 'Agent risk', source: 'agent', form: {}, tree: { stop_atr: 2.5, max_hold_bars: 120 } });
  });

  it('says so, and writes nothing, when the saved strategies on the server cannot be read', async () => {
    const damaged = { version: 1, strategies: [{ name: 'Big', form: {}, description: 'x'.repeat(2001) }] };
    const { b, saved, type, click } = make(damaged);
    await vi.waitFor(() => expect(b.element.querySelector('.sb-message')?.textContent).toMatch(/could not be read/));
    type('strategy name', 'Mine');
    type('entry formula', 'close > 1');
    type('exit formula', 'close < 1');
    click('Save');
    await vi.waitFor(() => expect(b.element.querySelector('.sb-message')?.textContent).toMatch(/nothing was changed/));
    expect(saved).toEqual([]);
  });
});
