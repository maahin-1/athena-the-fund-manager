# Portfolio column: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a collapsible column to the dashboard that shows the connected broker's funds, holdings and profit or loss (read-only), with a second tab for the paper account.

**Architecture:**
- A new read-only `athena` tool, `brokers_portfolio`, reads funds and holdings from the configured broker and the paper account, plus each holding's last stored close.
- The Rust server serves it at `GET /api/portfolio` through the warm Python helper and caches it for 30 seconds.
- The page adds a `portfolio` panel. The panel watches its holding symbols on the existing quote feed and recomputes value and profit or loss live in the browser.

**Tech Stack:** Python 3.11+ (the `athena.agent` registry), Rust (axum, the existing helper pool), TypeScript (dockview panels, vitest).

**Spec:** `docs/superpowers/specs/2026-12-18-dashboard-chat-portfolio-design.md`. The relevant parts are section 3 (portfolio column), Decisions (the first bullet, "Portfolio shows the real broker's holdings"), and "Order change (owner, 2026-12-19)".

**Branch:** `feat/portfolio-column`, created from the head of `feat/agent-command` once that branch's pull request is open. One pull request.

## Global Constraints

- **Real holdings, read-only.** "When a broker is connected, the column reads its funds and holdings through a read-only session. Order mode stays paper unless a person sets live mode, so reading holdings never enables live orders."
- **Paper tab.** "A second tab shows the paper account."
- **Which broker.** "If several brokers are set up, the column shows the one marked active in `.athena/broker.json`." For this PR, that is the `broker` field. The picker is left out because only one broker is configured at a time.
- **Login failures.** "Login or TOTP failures show as a state in the column ("not connected: <reason>"), never as empty holdings."
- **Contents.** The column shows: broker name and mode (paper or live), cash and available funds, and a holdings table (symbol, quantity, average price, last price, value, profit or loss in rupees and percent), plus totals.
- **Last price.** It comes from the live feed when that is on, otherwise from the last stored close, labelled with its age.
- **Route and cache.** `GET /api/portfolio`, cached for 30 seconds. With no broker set up, the column shows how to connect one, and shows the paper account.
- **Collapsed state.** The column collapses to a strip showing the total profit or loss. The collapsed state is saved in the existing layout store and survives reloads.
- **Placement.** It is docked at the right edge by default.
- **Private data, existing guard.** `/api/portfolio` returns private data and must refuse other websites. Every `/api/*` route already goes through `guard()` in `terminal/src/server.rs` (`origin_ok`, `host_ok`, `fetch_site_ok`). A test proves the route is refused for a foreign Origin. No new token is added in this PR.
- **No key ever shown.** No key or broker credential appears in any reply or log. Error text goes through `athena.agent.tools.redact`.
- **No real calls in tests.** Tests and CI never call a broker, a model or the network; tests use fakes. Everything listens on 127.0.0.1.
- **Access policy.** Never read, search, edit, create, copy or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`). Every `rg` search uses `--glob '!**/.env*' --glob '!**/*.env' --glob '!**/.envrc'`.
- **Commits.** Author `maahin-1 <177068896+maahin-1@users.noreply.github.com>`, with no AI attribution.
- **Counts.** `ci/expected-counts.json` changes in this same PR (Python and Rust).

## Review Focus

1. **Broker login fails, or no credentials.** The broker tab shows "not connected: <reason>" (redacted), the paper tab still works, and nothing shows empty holdings as if they were real. Tests: Task 1 (`broker.error`) and Task 3 (render state).
2. **A holding with no live quote and no stored close.** Last price shows "—", that row's value and profit or loss are left blank, and the totals say "n of m holdings priced". Test: Task 3.
3. **Feed off or stale.** The last price is labelled "close <date>", or with its age when older than 60 s, never shown as live. Test: Task 3.
4. **A foreign web page asks for `/api/portfolio`.** Refused with 403 by the existing guard. Test: Task 2.
5. **The broker answers slowly, or the helper is busy.** The route answers within its time limit with a 503 JSON error. The page keeps the last good data and labels it with its age. Tests: Task 2 (route) and Task 3 (page keeps last data).

---

### Task 1: `brokers_portfolio` tool and the helper operation

**Files:**
- Modify: `src/athena/agent/t_trade.py` (new tool)
- Modify: `src/athena/terminal_helper.py` (new `portfolio` op)
- Modify: `docs/agents.md` (one row for the new tool; the docs test checks every tool is listed)
- Test: `tests/test_agent_trade.py`, `tests/test_terminal_helper_portfolio.py` (new)

**Interfaces:**
- Consumes:
  - `athena.brokers.safety.load_limits()`.
  - `athena.brokers.live.build(name)`, which returns an adapter with `funds() -> Funds` and `holdings() -> Sequence[Holding]`. It only logs in and reads.
  - `athena.brokers.paper.PaperBroker(terminal_quote)`, the paper book.
  - `tools.redact`, `tools.register`.
- Produces:
  - Tool `brokers_portfolio` (read_only=True, calls_model=False). Its data:
    ```
    {"mode": "paper"|"live_delivery",
     "broker": null | {"name": str, "funds": {"cash","reserved","available"}, "holdings": [{"symbol","exchange","quantity","average_price"}]}
               | {"name": str, "error": str},
     "paper": {"funds": {...}, "holdings": [...]},
     "closes": {SYMBOL: {"close": float, "date": "YYYY-MM-DD"}}}
    ```
    - `broker` is null when `limits.broker` is empty.
    - `closes` covers every symbol in either holdings list that has a stored daily close, read read-only from the warehouse daily bars. Use the same reader `athena.warehouse` uses for the latest close.
  - `athena.terminal_helper.operations()["portfolio"]` is a `main(argv) -> int` that prints `dumps(call("brokers_portfolio", {}))`.

- [ ] **Step 1: Write the failing tests** in `tests/test_agent_trade.py`. Fakes stand in for `load_limits`, `live.build`, the paper broker and the close reader.
  - `test_portfolio_without_a_configured_broker_has_null_broker_and_the_paper_book`
  - `test_portfolio_reads_the_configured_broker_read_only`: the fake adapter records calls, and only `funds` and `holdings` were called.
  - `test_portfolio_login_failure_is_a_state_not_empty_holdings`: `live.build` raises `BrokerApiError("token=abc12345 refused")`. `broker == {"name": "angelone", "error": ...}`, the error text has no `abc12345`, and `"holdings" not in broker`.
  - `test_portfolio_paper_mode_still_reads_the_real_broker_when_configured`: mode is `paper`, broker is `angelone`, and the broker holdings are returned.
  - `test_portfolio_closes_cover_both_books`
  - `test_portfolio_is_registered_read_only`
  - In `tests/test_terminal_helper_portfolio.py`: `test_helper_portfolio_op_prints_one_json_envelope`, with the tool faked.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** The live adapter is built in a read-only way: only `funds()` and `holdings()` are called, never `place`/`cancel`. `BrokerApiError`, `BrokerError`, `LimitsError` and `OSError` from the broker part become `{"name", "error": redact(str(exc))}`, and the paper part still returns. Add the `docs/agents.md` row.
- [ ] **Step 4: Run** `tests/test_agent_trade.py`, `tests/test_terminal_helper_portfolio.py`, `tests/test_agent_setup.py` and `tests/test_agent_core.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(agent): brokers_portfolio reads funds and holdings read-only, with stored closes`.

### Task 2: `GET /api/portfolio` in the Rust server

**Files:**
- Modify: `terminal/src/helper.rs` (`HelperOp::Portfolio`, kind `"portfolio"`, idempotent `true`)
- Modify: `terminal/src/server.rs` (the route, a 30 s cache in `AppState`, and tests in its test module)

**Interfaces:**
- Consumes: Task 1's helper op `portfolio` (no args), which prints one envelope.
- Produces:
  - `GET /api/portfolio`:
    - Ok: `200` with the envelope's `data` object plus `"fetched_at": <RFC 3339 UTC>`.
    - Envelope `ok:false`: `502 {"error": <error>, "hint": <hint>}`.
    - Helper refused, expired or failed: `503 {"error": "the portfolio could not be read now", "reason": <HelperOp kind or refusal>}`.
  - The cache holds the last good 200 body for 30 s; requests inside 30 s get it without calling the helper.
  - The helper time limit is 20 s.

- [ ] **Step 1: Write the failing tests** in the server test module (follow the existing route tests that start the app on a free port):
  - `portfolio_route_is_refused_for_a_foreign_origin`: `Origin: http://evil.example` gives 403.
  - `portfolio_route_serves_the_helper_data_with_fetched_at` (fake helper output)
  - `portfolio_route_caches_for_thirty_seconds`: two requests make one helper call. A paused or controlled clock is advanced 31 s, then a second call is made.
  - `portfolio_route_reports_a_failed_envelope_as_502`
  - `portfolio_route_reports_a_busy_helper_as_503_json`
  - Use the existing way the server tests fake the helper. If none exists, add a narrow trait or closure seam for this route only, and say which in the report.
- [ ] **Step 2: Run** `cargo test --manifest-path terminal/Cargo.toml portfolio`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `cargo test --manifest-path terminal/Cargo.toml`. Expected: PASS, with the total passed count reported.
- [ ] **Step 5: Commit** `feat(terminal): /api/portfolio through the warm helper, cached 30 s`.

### Task 3: The portfolio panel

**Files:**
- Create: `terminal/web/src/panels/portfolio.ts`, `terminal/web/src/portfolio.ts` (the numbers, no DOM)
- Modify:
  - `terminal/web/src/layout.ts`: add `'portfolio'` to `PANEL_TYPES`, and to the default presets docked at the right edge. For each preset, decide placement from the preset's shape, and keep any narrow layout (`NARROW_PX`) without it.
  - `terminal/web/src/panels/base.ts`: `TITLES.portfolio = 'Portfolio'`.
  - `terminal/web/src/main.ts`: register the component the way the other panels are.
  - `terminal/web/src/style.css`
- Test: `terminal/web/test/portfolio.test.ts`, `terminal/web/test/portfolio-panel.test.ts` (follow the existing test folder's patterns)

**Interfaces:**
- Consumes: `GET /api/portfolio` (Task 2), the `Feed` quotes (follow how `WatchlistPanel` watches several symbols), `PanelState` for the saved collapsed flag and chosen tab.
- Produces:
  - `portfolio.ts`: `type Row = {symbol, exchange, quantity, average, last: number|null, lastSource: 'live'|'close'|null, lastLabel: string, value: number|null, pnl: number|null, pnlPct: number|null}`.
  - `rows(holdings, closes, quotes, now) -> Row[]`, using the live quote if its age is at most `AGE_LIVE_MS`, else the stored close (label `close <date>`), else null.
  - `totals(rows) -> {invested, value: number|null, pnl: number|null, pnlPct: number|null, priced: number, count: number}`. Value and profit or loss sum only the priced rows; `priced` and `count` say how many.
  - The panel:
    - It fetches `/api/portfolio` on open and every 30 s.
    - It keeps the last good data on a failed fetch and shows "last updated <age> ago: <error>".
    - It has two tabs, "Broker" and "Paper", and remembers the chosen tab.
    - The broker tab shows one of: "No broker connected: set `broker` in .athena/broker.json and run `python -m athena.brokers check --broker NAME`" when `broker` is null; "not connected: <error>" on an error; or the holdings.
    - The header shows mode, cash and available funds.
    - A collapse button shrinks it to a strip with the total profit or loss (rupees and percent, coloured by sign). The `collapsed` flag is saved in `PanelState` and restored on reload.

- [ ] **Step 1: Write the failing tests:**
  - `rows uses a live quote within AGE_LIVE_MS, else the stored close, else null`
  - `rows computes value and P&L per holding` (for example, qty 10, avg 100, last 110 gives value 1100, pnl 100, pnlPct 10)
  - `totals sums only priced rows and reports priced of count`
  - `panel shows not connected with the reason and no holdings table on a broker error`
  - `panel shows how to connect a broker when broker is null, and the paper tab still works`
  - `panel keeps the last good data and its age when a fetch fails`
  - `collapsed state is saved and restored from PanelState`
  - `a stale quote is labelled with its age, not as live`
  - `layout presets include the portfolio panel and old saved layouts without it still load`
- [ ] **Step 2: Run** `npm --prefix terminal/web test`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Keep `portfolio.ts` free of DOM, so the numbers are tested directly.
- [ ] **Step 4: Run** `npm --prefix terminal/web test` and `npm --prefix terminal/web exec -- tsc --noEmit -p terminal/web`. Expected: PASS, with the total test count reported.
- [ ] **Step 5: Commit** `feat(web): portfolio column with broker and paper tabs, live P&L, collapsible`.

### Task 4: Docs and counts

**Files:**
- Modify: `ci/expected-counts.json` (Python and Rust passed counts, with the `note` sentence in the existing style), `terminal/web/CONTEXT.md` (one row for the panel), `docs/agents.md` (the portfolio route and panel in a short section)
- Test: `tests/test_agent_layout.py` keeps passing

- [ ] **Step 1:** Count the tests this branch adds: Python modules with `--collect-only -q`, Rust from Task 2's passed total against the old 419. Save the collected test IDs as `task-4-test-ids.txt` in the SDD workspace.
- [ ] **Step 2:** Update `ci/expected-counts.json`, the CONTEXT row and the docs section.
- [ ] **Step 3:** Run `tests/test_agent_layout.py` and `tests/test_agent_setup.py`. Expected: PASS.
- [ ] **Step 4: Commit** `docs(portfolio): route and panel documented; ci counts`.
