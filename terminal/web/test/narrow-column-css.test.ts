import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

/** The chat column can be squeezed to about 180 px (a live window resized down to 800 px). jsdom has no layout, so these tests check that the stylesheet carries the rules that keep
 * the model picker and the Connections "Other APIs" form inside the column. What the browser really does is checked by hand (see the QA report). */
// read from disk (not through the bundler): the CI web gate writes its own Vitest configuration, which does not process CSS imports
const styleSheet = readFileSync(fileURLToPath(new URL('../src/style.css', import.meta.url)), 'utf-8');
const css = styleSheet.replace(/\/\*[\s\S]*?\*\//g, '');

/** The declarations of every block whose selector list names `selector` exactly. */
function declarations(selector: string): string {
  const out: string[] = [];
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const names = m[1]!.split(',').map((name) => name.trim());
    if (names.includes(selector)) out.push(m[2]!);
  }
  return out.join(';');
}

describe('buttons', () => {
  it('a disabled button looks disabled: dimmer text and border, and no pointer', () => {
    const d = declarations('.btn:disabled');
    expect(d).toMatch(/color:\s*var\(--fg-dim\)/);
    expect(d).toMatch(/border-color:\s*var\(--grid\)/);
    expect(d).toMatch(/cursor:\s*default/);
    expect(css.indexOf('.btn:disabled')).toBeGreaterThan(css.indexOf('.btn:hover')); // the same weight: the later rule wins, so a hover does not light a disabled button
  });
});

describe('narrow chat column', () => {
  it('the picker\'s selects cut a long selected text with an ellipsis and never grow past the column', () => {
    const d = declarations('.picker-select');
    expect(d).toMatch(/text-overflow:\s*ellipsis/);
    expect(d).toMatch(/overflow:\s*hidden/);
    expect(d).toMatch(/max-width:\s*100%/);
  });

  it('the Other APIs form fields shrink: min-width 0, border-box, full width', () => {
    for (const selector of ['.conn-custom-field input', '.conn-custom-key-input']) {
      const d = declarations(selector);
      expect(d, selector).toMatch(/min-width:\s*0\b/);
      expect(d, selector).toMatch(/box-sizing:\s*border-box/);
      expect(d, selector).toMatch(/max-width:\s*100%/);
    }
    expect(declarations('.conn-custom-field input')).toMatch(/width:\s*100%/);
  });

  it('the Connections containers may shrink and long server text wraps', () => {
    expect(declarations('.conn')).toMatch(/min-width:\s*0\b/);
    expect(declarations('.conn-custom-form')).toMatch(/min-width:\s*0\b/);
    expect(declarations('.conn-custom-row')).toMatch(/min-width:\s*0\b/);
    expect(declarations('.conn-custom-url-text')).toMatch(/overflow-wrap:\s*anywhere/);
    expect(declarations('.conn-custom-models-text')).toMatch(/overflow-wrap:\s*anywhere/);
    expect(declarations('.conn-custom-problem')).toMatch(/overflow-wrap:\s*anywhere/);
  });
});
