# terminal/web - the terminal's web page

TypeScript and Vite page served by the Rust server: docked panels (dockview), charts (lightweight-charts), options, fundamentals, screens and strategies.

## Read for

| Task | Open |
|---|---|
| Start-up, layout, panel wiring | `terminal/web/src/main.ts`, `terminal/web/src/layout.ts` |
| Typed commands and suggestions | `terminal/web/src/command.ts`, `terminal/web/src/suggest.ts` |
| The launch token on `/api/` calls (the server injects it into the page it serves; the Vite dev server's page has none, so private routes refuse it) | `terminal/web/src/apitoken.ts`; checked in `terminal/src/server.rs` |
| Live quotes from the server | `terminal/web/src/feed.ts`, `terminal/web/src/live.ts` |
| Panels | `terminal/web/src/panels/` |
| Portfolio column (broker and paper tabs, live P&L, strip) | `terminal/web/src/panels/portfolio.ts`, `terminal/web/src/portfolio.ts`; served by `GET /api/portfolio` in `terminal/src/portfolio.rs` |
| Chart Lab, drawings, indicators | `terminal/web/src/chartlab/`, `terminal/web/src/indicators.ts` |
| Options chain and payoff | `terminal/web/src/options/` |
| Company fundamentals | `terminal/web/src/fundamentals/` |
| Strategy builder and backtest view | `terminal/web/src/strategybuilder.ts`, `terminal/web/src/backtestview.ts` |
| Unit tests | `terminal/web/test/` |
| Browser tests | `terminal/web/e2e/` |
| Build and scripts | `terminal/web/package.json`, `terminal/web/vite.config.ts` |

## Do not load

- The `node_modules` and `dist` folders under `terminal/web`: installed and built files.
- `terminal/web/package-lock.json`, and `terminal/web/test/fixtures/` (generated; regenerate with the scripts in `scripts/`, do not hand-edit).
- `terminal/src/` unless a route changes.
- Environment files (see `AGENTS.md`).

## Commands

From the repo root, in PowerShell or bash:

- `npm --prefix terminal/web ci` (first time)
- `npm --prefix terminal/web test`
- `npm --prefix terminal/web exec -- tsc --noEmit -p terminal/web`
- `npm --prefix terminal/web run build`
- `npm --prefix terminal/web run e2e` (Playwright; slow, run when the page changed)
- `python scripts/formula_golden.py --check` (formula fixtures match the Python engine)
