// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { link as ipoLink } from '../src/ipo';
import { link as newsLink } from '../src/sentiment';

/** What a renderer makes of an address that reached it without the reader's check. */
const hostile = ['javascript:alert(1)', 'JAVASCRIPT:alert(1)', ' javascript:alert(1)', 'data:text/html,<script>1</script>', 'vbscript:x', '//evil.test/x', '/api/portfolio', ''];

describe('the link renderers open web addresses only', () => {
  it.each(hostile)('the sentiment page shows %j as text', (href) => {
    const out = newsLink('a title', href);
    expect(out.tagName).toBe('SPAN');
    expect(out.getAttribute('href')).toBeNull();
    expect(out.textContent).toBe('a title');
  });

  it.each([...hostile, 'http://www.sebi.gov.in/a.pdf'])('the IPO page shows %j as text', (href) => {
    const out = ipoLink('document', href);
    expect(out.tagName).toBe('SPAN');
    expect(out.getAttribute('href')).toBeNull();
    expect(out.textContent).toBe('document');
  });

  it('keeps a publisher and a filing link, opened in a new tab with no opener', () => {
    for (const out of [newsLink('t', 'http://news.example/a?b=1'), ipoLink('t', 'https://www.sebi.gov.in/a.pdf')]) {
      expect(out.tagName).toBe('A');
      expect(out.getAttribute('target')).toBe('_blank');
      expect(out.getAttribute('rel')).toBe('noopener noreferrer');
      expect(out.getAttribute('href')).toMatch(/^https?:\/\//);
    }
  });
});
