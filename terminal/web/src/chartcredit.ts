import { el } from './panels/base';

const URL_TRADINGVIEW = 'https://www.tradingview.com/';

/** The chart library's attribution notice and link, which its licence requires on the page itself. The year is the one in the installed bundle's header. */
export function chartCredit(): HTMLElement {
  const link = el('a', '', URL_TRADINGVIEW);
  link.href = URL_TRADINGVIEW;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  const line = el('footer', 'app-foot', 'Charts: TradingView Lightweight Charts™, Copyright (c) 2026 TradingView, Inc. ');
  line.append(link);
  return line;
}
