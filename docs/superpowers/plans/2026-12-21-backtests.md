# Backtests with dates and several symbols Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** A backtest takes a start and end date and several symbols, from the panel, the `athena` command, the MCP tool and the chat, through one request parser and one runner, so every path gives the same numbers for the same request; saved strategies are shared by the panel and the agents.

**Architecture:** One plotly-free module, `athena.backtest.request`, parses a request (symbols, `from`, `to`, rule, presets, strategy trees, saved names), plans each symbol's window (`athena.backtest.window`), runs the existing `run_rules` with a start index, and writes one JSON report (`report_json`) and one text report (`format_report`). The dashboard worker, the `backtest` tool and `python -m athena.backtest` all call it, over a `BacktestWorld` built by one function (`athena.backtest.world.build_world`) for both the command and the dashboard. The engine gains only a start index; with no dates, every path runs exactly what it runs today. The Rust route validates and forwards; the page adds a date range, a "compare with" box and a comparison table. Saved strategies stay one document (`.athena/terminal/lists/strategies.json`) with an optional tree per entry.

**Tech Stack:** Python 3.11+ (`athena.backtest`, `athena.strategies`, `athena.agent` registry), Rust (axum, `analyse_worker.rs`, `bounded.rs` deadlines), TypeScript (research page, vitest with jsdom, Playwright).

**Spec:** `docs/superpowers/specs/2026-12-18-agent-control-design.md`: Goal 4, anti-goal "the agent path and the dashboard give different numbers", Design section 2 (the `backtest` and `strategies` rows of the table), section 3 (MCP), section 4 (Backtests), decision 4 of the builder check (backtest range), decision 5 (the command works on its own), Order of work step 3. Chat policy: `docs/superpowers/plans/2026-12-20-chat.md` decision D9 (dated multi-symbol backtests join the policy table when they exist).

**Branch:** `feat/backtests`, from the head of `feat/chat` (or of the settings-fix branch if it has been merged into `feat/chat` by then). One pull request. The jobs plan (`2026-12-21-jobs.md`, step 4) is written by someone else; this plan touches none of its files except `ci/expected-counts.json`, `docs/agents.md` and `src/athena/chat/policy.py`, where the second branch to land rebases.

## Global Constraints

- **Access policy.** Never read, search, edit, create, copy or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`) at any depth, nor credential values; never open `logs/**` or `.athena/**` (tests use `tmp_path` and the autouse guards in `tests/conftest.py`). Every `rg` search carries `--glob '!**/.env*' --glob '!**/*.env' --glob '!**/.envrc'`. If a hook blocks a command, do not work around it (no wrapper scripts); use the Read and Grep tools on named files.
- **No live calls.** Tests and CI never call a model, a broker or the network. Worlds, price chains, resolvers and market series are fakes built from `tests/bar_factory.py`. No new market-data fixture is committed (compliance finding 10): golden numbers come from synthetic bars.
- **Today's numbers hold.** A request with no dates runs exactly what runs today: the same eight-year fetch, the warm-up of `WARMUP_BARS` inside it, the same rules, the same text. Task 1 pins this before any code changes, and the pin is never edited afterwards. If it fails, the change is wrong, not the pin.
- **One path.** The panel, the `athena` command, the MCP tool, the chat and `python -m athena.backtest` reach the engine only through `athena.backtest.request.run_request`. No path builds its own rule list, window or summary.
- **No portfolio curve** (spec non-goal): one summary per symbol, each against buy and hold, plus a comparison table. Nothing adds equity across symbols.
- **No look-ahead.** Bars after `to` are dropped before any signal is built; bars before `from` only warm indicators; no fill, no benchmark and no equity point falls before the start. Blinding and point-in-time rules are unchanged; the blinded run uses the same start index.
- **Bounded work.** At most `MAX_SYMBOLS = 10` symbols per request. The runner starts no new symbol after its deadline and lists the rest as not run.
- **Redaction.** Error text from a symbol's run passes `tools.redact` before it reaches the tool's answer, the worker's reply or the page. A strategy file's content is never echoed (the existing `_QUOTED` rule stays).
- **Commits.** Author `maahin-1 <177068896+maahin-1@users.noreply.github.com>`, no AI attribution, conventional messages as given per task. Do not push.
- **Counts.** `ci/expected-counts.json` changes in this PR (Python and Rust), with the reason per module, counting only modules not listed in `docs/audit-2026-11-12/git-prep/verify/python-exclusions.json`. Put every new Python test in a module that is not on that list.
- **Commands.**
  - Python: `.venv/Scripts/python.exe -m pytest <files> -q`; whole suite `.venv/Scripts/python.exe -m pytest -q`
  - Rust: `cargo test --locked --manifest-path terminal/Cargo.toml`
  - Web: `npm --prefix terminal/web test` and `npm --prefix terminal/web exec -- tsc --noEmit -p terminal/web`; end to end `npm --prefix terminal/web run e2e -- strategies.spec.ts`
  - Gates before the PR: `.venv/Scripts/python.exe scripts/check_all.py`

## Review Focus

1. **The default window.** With no `from` and no `to`, the summaries, trades, curves and the CLI text are identical to the Task 1 pin, on every path.
2. **Warm-up and look-ahead.** A dated run: the first fill is on or after the first bar at or after `from`; no bar after `to` is visible to any signal (a run on bars cut at `to` equals a run on longer bars with `to` given); the blinded run starts at the same index.
3. **A moved start** (too little history before `from`, or a stock listed later): the start moves to the first bar with `WARMUP_BARS` bars before it, the symbol's notes and the text say from what to what, and the comparison table flags windows that differ, so a short-history symbol is not compared as if it had the same window.
4. **Agent equals dashboard.** For the same request on the same data, the worker's report and the tool's report are equal apart from `as_of` and the curves. Today they can differ: the command loads NIFTY 50 and the overnight rate from the network, the dashboard from the warehouse first, and the dashboard caches bars per symbol for its whole life.
5. **Partial failure.** An unknown, ambiguous or non-equity symbol, or one with too little data, is a per-symbol failure with a reason; the other symbols still run; only all failing is a failed call.
6. **Time.** Ten symbols on the dashboard's single analysis worker: the route's deadline scales and is capped, the worker stops starting symbols before it, and the page says the analysis queue is busy rather than hanging. The chat's turn limit (900 s) is never passed by a backtest it runs.
7. **Saved strategies.** The page and an agent saving at nearly the same time: neither loses the other's entry (the page reloads before it writes; Python writes atomically). An agent-saved entry with no formula text is shown in the panel as run-only and survives a page save untouched.
8. **Argument names.** Old MCP calls with `symbol` or `years` get the "unknown argument(s)" answer that names the new arguments, never a silent default run.

## Decisions this plan assumes (recommended; the owner can overrule)

- **BT1 Price source.** Backtest bars keep today's source (jugaad-data then Yahoo through `CheckedHistory`), not the warehouse. Decision 4 of the spec mentions the warehouse's 2010 floor, but the backtest has never read the warehouse; switching would change today's live numbers. "The earliest bar" is the earliest bar the chain returns. Moving backtests to the warehouse is a separate owner decision.
- **BT2 Default window is today's, as it is.** Today's "eight years" is an eight-year fetch whose first `WARMUP_BARS` (330, about 15 months) only warm indicators, so the evaluated window is about 6.7 years. With no dates this stays exactly so (the golden numbers hold), and the report states the real first and last day. With `from`, the warm-up comes from before `from`. With only `to`, the eight-year fetch ends at `to`, warm-up inside, as with no dates.
- **BT3 One world.** `build_world` serves the command and the dashboard: same chain, same `CheckedHistory`, market series warehouse-first (`refresh_risk_data_from`, the dashboard's way), bars cached by (symbol, fetch start, India day). The command's default numbers may move to the dashboard's (the dashboard is the reference); this is the fix for Review Focus 4.
- **BT4 Tickers only.** Every path takes tickers (`tools.clean_symbol`); the route no longer runs a backtest on a free-text name. `python -m athena.backtest` keeps one instrument per run, typed as a name if wanted (names have spaces), and gains `--from` and `--to`; several symbols are the `athena` command's.
- **BT5 New argument names.** The `backtest` tool takes `symbols` (one or more), `from`, `to`, `rule`, `preset`, `strategy`, `saved`, `curves`; `symbol` and `years` go (the spec's table has no `--years`). `python -m athena.backtest --years` stays.
- **BT6 Limits.** `MAX_SYMBOLS = 10` everywhere. The route's deadline is `min(300 + 60 × (n − 1), 900)` seconds; the worker's own deadline is 30 s less. The tool starts no new symbol after `TOOL_DEADLINE_SECONDS = 480`, which keeps a chat turn under 900 s.
- **BT7 Saved strategies, one document.** Entries keep `name` and `form` (the formula text), and gain an optional `tree` (the engine's form, `athena.strategies.parse.to_dict`), `description` and `source` (`"panel"` or `"agent"`). The page writes `tree` on every save. An agent saves a tree only (Python has no formula-text compiler), so its entry is run-only in the panel. A tree-to-formula printer is later work.
- **BT8 Chat.** `backtest` stays a confirm card; its card says how many symbols, the dates, and that it may take minutes. `strategies_save` is a confirm card. `strategies_list` and `strategies_show` stay RUN.
- **BT9 Failure shape.** The tool and the route answer `ok` when at least one symbol ran; the per-symbol failures are inside the report. All failing is `ok: false` (tool) or 422 (route) with each symbol's reason.

---

### Task 1: Pin today's numbers before anything changes

**Files:** Create `tests/test_backtest_window.py` (this task adds only the pin), `tests/golden/backtest_default.json` (synthetic bars only), `scripts/backtest_golden.py` (writes or `--check`s the pin)

**Interfaces:** `scripts/backtest_golden.py [--check]` builds a fixed synthetic world from `tests/bar_factory.py` (two symbols of about 2,100 daily bars, one with a recorded split, flat rate and index series), runs `athena.backtest.cli.run_rules` with `["trend", "persona", strategy_rule(PRESETS["golden_cross"])]` on the eight-year fetch, and writes every `Summary` field, every trade (day, prices, return, reason), the first and last ten curve points and `format_runs` text. `--check` compares and exits 1 on any difference.

- [ ] Run the script on the base commit to record `tests/golden/backtest_default.json`, before any other task.
- [ ] Tests: `test_the_recorded_default_runs_are_what_the_engine_gives_now` (runs `--check`); `test_the_recorded_text_is_the_report_python_m_athena_backtest_prints` (`main([...])` with the fake world, stdout equals the pinned text); `test_the_pin_holds_no_market_data` (every symbol is a made-up name, sources are `synthetic`).
- [ ] Run; commit `test(backtest): pin today's default-window numbers`.

### Task 2: A start index in the engine

**Files:** Modify `src/athena/backtest/engine.py`, `src/athena/backtest/cli.py` (`run_rules` only); Test `tests/test_backtest_engine.py`, `tests/test_backtest_strategies.py`

**Interfaces:** `run_backtest(bars, rule, config=Config(), start_index: int | None = None) -> BacktestResult`. `None` is `config.warmup_bars` (today). The loop, the first fill, the benchmark's first open and the result's `days` start at `start_index`; bars before it feed `decide` and `SeriesRule.prepare` only. `start_index < config.warmup_bars` or `start_index > len(bars) - 2` raises `InsufficientData` with the numbers. `run_rules(bars, rules, riskfree, index, config=Config(), start_index: int | None = None)` passes it to the real and the blinded run.

- [ ] Failing tests: `test_no_fill_no_benchmark_and_no_equity_point_before_the_start_index`; `test_a_start_index_equals_a_run_whose_warm_up_is_that_long` (start index k with `warmup_bars=20` equals `warmup_bars=k`, field by field); `test_bars_before_the_start_warm_the_indicators` (a 200-day average entry can fire on the first day of the window); `test_a_start_index_inside_the_warm_up_or_past_the_last_bar_but_one_is_refused`; `test_the_blinded_run_uses_the_same_start_index` (`blinded_identical` holds for a ratio rule with a start index).
- [ ] Implement; run these and `tests/test_backtest_window.py` (the pin); commit `feat(backtest): the engine starts at a given bar`.

### Task 3: The window

**Files:** Create `src/athena/backtest/window.py`; Test `tests/test_backtest_window.py`

**Interfaces:** Produces
`DEFAULT_YEARS = 8`; `MIN_WINDOW_BARS = 20`; `WARMUP_CALENDAR_DAYS` (enough calendar days for `WARMUP_BARS` trading days through Indian holidays; derive it, and pin the reason in a comment)
`fetch_since(start: date | None, end: date | None, today: date, years: int = DEFAULT_YEARS) -> date` (no `start`: `(end or today) - 365 × years`, today's rule; with `start`: `start - WARMUP_CALENDAR_DAYS`)
`@dataclass(frozen=True) class Window: requested_start: date | None; requested_end: date | None; start: date; end: date; start_index: int; bars: tuple[Bar, ...]; moved: str | None; clipped: str | None` (`bars` are those up to `end`; `moved` and `clipped` are sentences for the notes)
`plan_window(bars: Sequence[Bar], start: date | None, end: date | None, warmup_bars: int = WARMUP_BARS) -> Window`: drop bars after `end`; no `start` gives `start_index = warmup_bars`; a `start` with fewer than `warmup_bars` bars before it moves to the first bar that has them, with `moved` set; a `start` on a non-trading day goes to the next bar with no note; an `end` after the last bar is the last bar, with `clipped` set; raises `ValueError` (words, numbers) for a start after the end, a start after the last bar, or fewer than `MIN_WINDOW_BARS` bars in the window.

- [ ] Failing tests: `test_without_dates_the_window_is_todays_with_the_warm_up_inside`; `test_a_start_with_enough_history_keeps_its_date_and_warms_on_earlier_bars`; `test_a_start_before_the_earliest_possible_bar_is_moved_and_the_note_says_from_what_to_what`; `test_a_start_on_a_holiday_goes_to_the_next_trading_day_without_a_note`; `test_an_end_after_the_last_bar_is_the_last_bar_and_says_so`; `test_bars_after_the_end_are_dropped` (a run on the window equals a run on bars cut at `to` by hand); `test_a_start_after_the_end_or_after_the_last_bar_is_refused`; `test_a_window_shorter_than_twenty_trading_days_is_refused`; `test_fetch_since_without_a_start_is_todays_eight_years`; `test_fetch_since_reaches_back_far_enough_for_the_warm_up` (a synthetic NSE calendar with every holiday of a heavy year still gives `WARMUP_BARS` bars).
- [ ] Implement; run; commit `feat(backtest): a dated window with the warm-up before it`.

### Task 4: The request and the report

**Files:** Create `src/athena/backtest/request.py`; Modify `src/athena/backtest/summary.py` (move the table rows and facts out of the plotly module), `src/athena/dashboard/backtest_view.py` (use them; output unchanged); Test `tests/test_backtest_request.py`, `tests/test_dashboard_backtest_view.py` (unchanged count, must stay green)

**Interfaces:** Produces
`MAX_SYMBOLS = 10`
`summary.table_rows(s: Summary) -> tuple[tuple[str, str, str], ...]` and `summary.facts(s: Summary) -> tuple[str, ...]` (the exact strings `build_backtest_view` makes today)
`@dataclass(frozen=True) class BacktestRequest: symbols: tuple[str, ...]; start: date | None = None; end: date | None = None; rule: str | None = None; presets: tuple[str, ...] = (); strategies: tuple[Strategy, ...] = (); saved: tuple[str, ...] = ()`
`parse_request(raw: Mapping[str, Any], saved: Callable[[str], Strategy] | None = None) -> BacktestRequest`: keys `symbols` (list or one string), `symbol` (the old single form, for the worker only), `from`, `to` (ISO dates), `rule` (`trend | persona | both`), `preset` (name or list), `strategy` (tree or list of trees, parsed with `parse_strategy`), `saved` (names, resolved through `saved`). Symbols through `tools.clean_symbol`, repeats dropped in order, 1 to `MAX_SYMBOLS`. `ValueError` with the engine's own words otherwise.
`rules_for(request) -> list[str | SeriesRule]` (no rule, preset, strategy or saved name gives both built-in rules, as today)
`@dataclass(frozen=True) class SymbolReport: symbol: str; identifier: str | None; error: str | None; window: Window | None; runs: tuple[RuleRun, ...]; notes: tuple[str, ...]; assumptions: str` (property `ok`)
`@dataclass(frozen=True) class ComparisonRow: symbol: str; rule: str; start: date; end: date; total_return: float; benchmark_total_return: float; excess_return: float; cagr: float | None; max_drawdown: float | None; sharpe: float | None; trades: int; win_rate: float | None; window_differs: bool`
`@dataclass(frozen=True) class BacktestReport: request: BacktestRequest; symbols: tuple[SymbolReport, ...]; comparison: tuple[ComparisonRow, ...]; not_run: tuple[str, ...]` (property `ok`: at least one symbol ran)
`run_request(world: BacktestWorld, request: BacktestRequest, *, deadline: float | None = None, now: Callable[[], float] = time.monotonic) -> BacktestReport`: per symbol, in order: resolve (stocks and ETFs only), fetch (`world.fetch_bars` with no dates, else `world.fetch_since`), `plan_window`, `run_rules(..., start_index=window.start_index)` with the market series covering the fetch (`world.market_since` when the start is earlier than the world's series), notes = resolver note + `world.notes` + `window.moved` + `window.clipped`. A failing symbol keeps its redacted reason; symbols not started by `deadline` go to `not_run`.
`report_json(report: BacktestReport, curves: bool = True) -> dict`: `version: 1`, `request` (as given, ISO dates), `symbols` (each: `symbol`, `identifier`, `ok`, `error`, `window` {`requested_from`, `requested_to`, `from`, `to`, `bars`, `moved`, `clipped`}, `notes`, `assumptions`, `panels` in today's worker shape plus `summary` with every `Summary` field as raw numbers; `curve` only with `curves`), `comparison`, `not_run`, `disclaimer` (`cli.DISCLAIMER`). JSON-safe through `envelope.dumps`.
`format_report(report: BacktestReport) -> str`: for one symbol and no dates, exactly `format_runs` today; otherwise each symbol's block with its window line, the comparison table, the not-run list, the blinding line, the assumptions and the disclaimer.

- [ ] Failing tests: `test_parse_takes_one_symbol_or_several_and_drops_repeats`; `test_parse_refuses_more_than_ten_symbols_and_names_the_limit`; `test_parse_refuses_bad_dates_and_a_start_after_the_end`; `test_parse_reads_the_rule_presets_strategy_trees_and_saved_names`; `test_nothing_chosen_means_both_built_in_rules`; `test_a_bad_strategy_is_refused_with_the_engines_words_and_nothing_runs`; `test_a_request_without_dates_gives_exactly_todays_runs` (equal to `run_rules` on the same fake world, and to the Task 1 pin); `test_each_symbol_has_its_own_summary_against_buy_and_hold`; `test_the_comparison_has_one_row_per_symbol_and_rule_and_flags_different_windows`; `test_a_failing_or_ambiguous_symbol_is_reported_and_the_others_run`; `test_all_symbols_failing_is_not_ok`; `test_symbols_not_started_by_the_deadline_are_listed_as_not_run` (fake clock); `test_a_moved_start_is_in_the_notes_and_the_text`; `test_report_json_without_curves_has_the_same_numbers`; `test_report_json_is_strict_json` (`allow_nan=False` after `envelope.dumps`); `test_no_combined_curve_is_ever_reported` (no key holds a sum or mean of equity across symbols); `test_error_text_is_redacted` (a fake resolver raising with a key-shaped value).
- [ ] Implement; run with `tests/test_backtest_window.py` and `tests/test_dashboard_backtest_view.py`; commit `feat(backtest): one request and one report for every path`.

### Task 5: One world for the command and the dashboard

**Files:** Create `src/athena/backtest/world.py`; Modify `src/athena/backtest/cli.py` (`BacktestWorld` fields, `live_world`), `src/athena/dashboard/service.py` (`live_service`, `DashboardService.backtest`); Test `tests/test_backtest_world.py`, `tests/test_dashboard_service.py`

**Interfaces:** `BacktestWorld` gains `fetch_since: Callable[[str, date], list[Bar]] | None = None` (checked bars from a date to the latest), `market_since: Callable[[date], tuple[Series, Series]] | None = None` (rate and NIFTY 50 covering a date), `today: Callable[[], date]` (India date). Existing fakes that leave them out keep working for requests without dates; a dated request on such a world fails that symbol with a clear reason.
`build_world(store: DataStore, resolver: InstrumentResolver, chain: FallbackChain, events, actions, warehouse: Path | None, *, years: int = 8, clock=utc_now) -> BacktestWorld`: bars through `CheckedHistory(history_fetcher(chain, ...))`, cached by (symbol, fetch start, India day), at most 16 entries; market series through `refresh_risk_data_from(store, since, warehouse)` then `risk_world_from_store`, extended once when a request starts earlier than what is loaded.
`live_world(years=8)` loads the masters and holidays as today, then `build_world(..., warehouse=DEFAULT_WAREHOUSE)`. `live_service` builds its world with the same call from its `sources` and keeps it. `DashboardService.backtest(request: BacktestRequest, deadline: float | None = None) -> BacktestReport`; the old `backtest(identifier, rules)` form is removed and its callers (the worker) updated.

- [ ] Failing tests: `test_the_command_and_the_dashboard_build_their_world_with_the_same_function` (both `live_world` and `live_service` call a patched `build_world` with the same chain kind and the warehouse path); `test_market_series_are_read_warehouse_first_on_every_path`; `test_an_earlier_start_extends_the_market_series_once`; `test_bars_are_cached_by_symbol_start_and_india_day` (a fake clock past midnight IST fetches again); `test_a_dated_request_on_a_world_without_fetch_since_fails_that_symbol_with_a_reason`; in `tests/test_dashboard_service.py` replace the three backtest tests with `test_a_backtest_needs_a_world`, `test_a_backtest_request_runs_through_run_request`, `test_a_strategy_request_runs_that_strategy_alone`.
- [ ] Implement; run these, `tests/test_backtest_cli.py` and the pin; commit `fix(backtest): one world for the command and the dashboard`.

### Task 6: The worker and the route

**Files:** Modify `src/athena/dashboard/worker.py`, `terminal/src/analyse_worker.rs`, `terminal/src/server.rs`; Test `tests/test_dashboard_worker.py`, Rust tests in both files

**Interfaces:** Worker op `backtest` reads `symbols`, `symbol`, `from`, `to`, `rule`, `preset`, `strategy`, `saved`, `deadline_seconds` through `parse_request` (saved names through Task 9's lookup), runs `service.backtest`, answers `report_json(report, curves=True)`; all symbols failing is `ok: false` with each reason.
Rust: `pub struct BacktestRequest { symbols: Vec<String>, from: Option<NaiveDate>, to: Option<NaiveDate>, rule: Option<String>, preset: Option<String>, strategy: Option<Value>, saved: Option<String> }`; `pub fn backtest_request(body: BacktestBody) -> Result<BacktestRequest, AnalyseError>` (`symbol` or `symbols`, 1 to 10, each `query_ok` and ticker-shaped; dates `YYYY-MM-DD`, `from <= to`; rule one of three; preset and saved names 1 to 60 characters of letters, digits, space, `_`, `-`; strategy an object under `MAX_STRATEGY_BYTES`); `pub fn backtest_deadline(symbols: usize) -> Duration` (decision BT6); `AnalyseWorker::backtest(&self, request: BacktestRequest)` enqueues with that deadline and puts `deadline_seconds` (30 s less) in the payload. New `AnalyseError::BadRequest(&'static str)` answered as 400 with `{"error": reason}`. The route stays `Private` behind the launch token.

- [ ] Failing Python tests: `test_a_backtest_request_with_symbols_and_dates_returns_one_report`; `test_the_old_single_symbol_request_still_works`; `test_a_strategy_request_runs_that_strategy_alone` (existing, adapted); `test_all_symbols_failing_is_a_failed_reply_with_each_reason`; `test_the_worker_passes_its_deadline_to_the_runner`.
- [ ] Failing Rust tests: `a_backtest_body_takes_symbols_dates_and_inputs_and_passes_them_whole`; `a_single_symbol_body_is_still_accepted`; `bad_dates_a_start_after_the_end_too_many_or_bad_symbols_are_400_with_a_reason_before_the_worker`; `the_backtest_deadline_grows_with_the_symbols_and_is_capped_at_fifteen_minutes`; `the_backtest_route_still_needs_the_launch_token` (existing access tests extended, not duplicated).
- [ ] Implement; run Python and `cargo test --locked --manifest-path terminal/Cargo.toml`; commit `feat(terminal): /api/backtest takes symbols, from and to`.

### Task 7: The `athena` tool and the MCP schema

**Files:** Modify `src/athena/agent/t_backtest.py`, `src/athena/agent/mcp.py` (only if the schema needs a date format hint); Test `tests/test_agent_ops.py`, `tests/test_agent_cli.py`, `tests/test_agent_mcp.py`

**Interfaces:** Tool `backtest` params: `symbols` (str, `many=True`, required; positional on the command line), `from`, `to` (ISO date strings), `rule` (choices), `preset`, `strategy` (path inside the root or JSON text: the existing `_strategy_file` and `_own_file` rules), `saved` (a saved strategy's name), `curves` (bool, default off). `_world() -> BacktestWorld` is the seam (`live_world` by default; tests replace it). Answer: `rated(ok({**report_json(report, curves), "text": format_report(report)}))`; not `report.ok` is `fail` with each symbol's reason. Starts no new symbol after `TOOL_DEADLINE_SECONDS = 480`. `backtest_card_line(args: dict) -> str` for the chat (symbols, dates, "about a minute per symbol"). The run no longer goes through `run_main(backtest_cli.main, ...)`; library output is still kept off stdout (`contextlib.redirect_stdout` to a buffer).

- [ ] Replace the argv-shaped tests (`test_backtest_passes_flags_through`, `test_backtest_with_only_a_symbol_adds_no_flags`, `test_backtest_treats_null_options_as_absent`) with failing tests: `test_backtest_takes_several_symbols_and_a_date_range`; `test_backtest_null_options_are_absent`; `test_old_symbol_and_years_arguments_are_named_as_unknown_with_the_new_names` (through `schema.unknown_arguments`); `test_backtest_strategy_text_and_file_rules_are_unchanged`; `test_backtest_does_not_echo_the_contents_of_a_bad_strategy` (kept); `test_backtest_error_text_hides_every_secret_shape` (kept); `test_backtest_answer_carries_the_disclaimer_and_the_text`; `test_backtest_partial_failure_is_ok_and_names_the_failed_symbol`; `test_backtest_stops_starting_symbols_after_its_deadline`; `test_the_card_line_names_the_symbols_the_dates_and_the_time`.
- [ ] Failing tests: `test_cli_backtest_takes_positional_symbols_and_from_to_flags` (`athena backtest SBIN TCS --from 2019-01-01 --to 2023-12-31`); `test_mcp_backtest_schema_has_a_symbols_array_and_date_strings`.
- [ ] Implement; run the three agent modules; commit `feat(agent): backtest several symbols over a date range`.

### Task 8: Agent and dashboard give the same numbers

**Files:** Create `tests/test_backtest_parity.py`

**Interfaces:** Consumes Tasks 4 to 7. One fake world is given to a `DashboardService` (driven through `worker.handle`), to the `backtest` tool (through `_world`) and to `python -m athena.backtest` (through its `factory`).

- [ ] Failing tests: `test_the_worker_and_the_tool_give_identical_numbers_for_the_same_request` (two symbols, `from`/`to`, both built-in rules and one preset: `report_json(curves=False)` equal apart from `as_of`); `test_the_python_command_and_the_tool_print_the_same_text_for_one_symbol`; `test_a_preset_by_name_and_the_panels_tree_for_it_give_the_same_numbers` (the tree from `PRESET_DATA`, as the page's `PRESET_FORMS` builds it); `test_no_dates_on_every_path_gives_the_pinned_numbers`.
- [ ] Run; commit `test(backtest): the agent and the dashboard give the same numbers`.

### Task 9: Saved strategies shared by the panel and the agents

**Files:** Create `src/athena/strategies/saved.py`; Modify `src/athena/agent/t_backtest.py` (tools), `tests/conftest.py` (the autouse guard also makes the owner's `.athena/terminal/lists/` unreadable and unwritable to tests), `terminal/web/src/formula/strategies.ts`, `terminal/web/src/strategybuilder.ts`; Create `terminal/web/test/fixtures/strategies-doc.json`; Test `tests/test_strategies_saved.py`, `tests/test_agent_ops.py`, `terminal/web/test/strategies-store.test.ts`, `terminal/web/test/strategybuilder.test.ts`

**Interfaces:** Python: `SAVED_PATH = paths.ROOT / ".athena" / "terminal" / "lists" / "strategies.json"` (the Rust lists store's default); `MAX_STRATEGIES = 50`; `MAX_NAME = 60`; `@dataclass(frozen=True) class Saved: name: str; tree: dict | None; description: str; source: str; form: dict`; `load_saved(path=SAVED_PATH) -> tuple[list[Saved], str]` (a problem text for a corrupt file, never its content); `saved_strategy(name: str, path=SAVED_PATH) -> Strategy` (case-insensitive; an entry without a tree is a `ValueError` saying to open and save it once in the panel); `save_saved(name: str, strategy: Strategy, replace: bool = False, path=SAVED_PATH) -> Saved` (atomic temporary file and rename; keeps every other entry and unknown field as read; refuses a taken name unless `replace`, more than 50, a bad name). Tools: `strategies_list` (presets and saved, each with `kind: "preset" | "saved"` and `runnable`), `strategies_show` (a preset or a saved name), new `strategies_save` (`name`, `strategy` as path or JSON text, `replace` bool; `read_only=False`).
TypeScript: `SavedStrategy` gains optional `tree?: StrategyTree`, `description?: string`, `source?: 'panel' | 'agent'`; `validOne` keeps them (a `tree` must be an object of at most `MAX_STRATEGY_BYTES`); `SavedStrategies.save` and `remove` reload the document before writing and merge by name; the builder writes `tree` and `source: 'panel'`, shows an agent entry with an empty form as "Saved by an agent: run it as saved; its formulas cannot be shown as text", and runs its tree.

- [ ] Failing Python tests: `test_a_saved_strategy_round_trips_and_other_entries_are_kept`; `test_a_corrupt_document_reads_as_empty_with_a_problem_and_no_content`; `test_a_taken_name_is_refused_unless_replace`; `test_fifty_is_the_limit_as_in_the_panel`; `test_a_panel_entry_without_a_tree_cannot_run_and_says_why`; `test_the_cross_language_fixture_loads` (the TS fixture); `test_tests_never_touch_the_owners_lists_folder` (the conftest guard covers `SAVED_PATH`); in `tests/test_agent_ops.py`: `test_strategies_list_shows_presets_and_saved_with_their_kind`, `test_strategies_show_finds_a_saved_strategy`, `test_strategies_save_validates_with_the_engine_and_refuses_a_file_outside_the_root`, `test_backtest_runs_a_saved_strategy_by_name`.
- [ ] Failing web tests: `keeps the tree, description and source of an entry`; `reloads before saving so an entry saved elsewhere is kept`; `writes the tree it built with every save`; `shows an agent-saved entry as run-only and runs its tree`; `the fixture written for Python validates`.
- [ ] Implement; run Python and web tests; commit `feat(strategies): saved strategies shared by the panel and the agents`.

### Task 10: `python -m athena.backtest` with dates

**Files:** Modify `src/athena/backtest/cli.py`; Test `tests/test_backtest_cli.py`

**Interfaces:** `--from DATE`, `--to DATE` (ISO); `analyze` builds a one-symbol `BacktestRequest` and calls `run_request`; prints `format_report`. Exit codes as today (0 ok, 1 error, 2 ambiguous). `--years` stays and is refused together with `--from`.

- [ ] Failing tests: `test_main_with_from_and_to_prints_the_window_and_the_moved_start`; `test_years_and_from_together_are_refused`; the existing 19 tests pass unchanged (they are the default window).
- [ ] Implement; run with the pin; commit `feat(backtest): python -m athena.backtest takes --from and --to`.

### Task 11: The chat

**Files:** Modify `src/athena/chat/policy.py`, `src/athena/chat/loop.py`; Test `tests/test_chat_policy.py`, `tests/test_chat_loop.py`

**Interfaces:** `RULES["strategies_save"] = _CONFIRM`; `_TITLES["strategies_save"] = "Save this strategy?"`. A `backtest` card adds `t_backtest.backtest_card_line(args)` after the tool description. Nothing else changes: `backtest` was already a confirm card.

- [ ] Failing tests: `test_every_registry_tool_has_a_rule` (fails until `strategies_save` is listed: existing test, no new count); `test_a_backtest_card_names_the_symbols_and_dates_and_says_it_may_take_minutes`; `test_strategies_save_waits_for_a_click`; `test_a_confirmed_backtest_finishes_inside_the_turn_limit` (a fake world that takes 60 fake seconds per symbol, ten symbols: the tool stops at its deadline and the turn ends with the not-run list).
- [ ] Implement; run the chat modules; commit `feat(chat): dated multi-symbol backtests and saving strategies need a click`.

### Task 12: The panel

**Files:** Modify `terminal/web/src/backtestview.ts`, `terminal/web/src/research.ts`, `terminal/web/src/style.css`; Create `terminal/web/test/backtestview.test.ts`; Modify `terminal/web/e2e/strategies.spec.ts`

**Interfaces:** `interface BacktestRequest { symbols: string[]; from?: string; to?: string; rule?: 'trend' | 'persona' | 'both'; preset?: string; strategy?: StrategyTree; saved?: string }`; `interface BacktestReport` mirrors `report_json` version 1; `runBacktest(request: BacktestRequest): Promise<{ ok: true; data: BacktestReport } | { ok: false; error: string }>` (a 400 shows the server's reason); `renderBacktestReport(report: BacktestReport): { element: HTMLElement; dispose: () => void }` (a comparison table when there is more than one symbol, flagging rows whose window differs; then one card per symbol as `renderBacktest` draws it today, with its window line and notes; failed and not-run symbols listed). Research page: two `input[type=date]` labelled `backtest from` and `backtest to` (empty means today's default), a `compare with` box (tickers separated by commas or spaces, up to nine besides the symbol on show), checked before sending (dates in order, at most ten symbols, ticker shape), used by the Backtest button and the builder's Run; the status line says how many symbols and that each takes up to about a minute.

- [ ] Failing vitest tests: `sends symbols, from and to and leaves out empty dates`; `refuses a start after the end and more than ten symbols before sending`; `shows the server's reason for a 400`; `draws a comparison table only for several symbols and flags a different window`; `draws one card per symbol with its window line and moved-start note`; `lists failed and not-run symbols`.
- [ ] Failing e2e test in `strategies.spec.ts`: `a dated backtest on two symbols sends one request and draws the comparison and both cards` (the route is mocked, as the file's other tests do).
- [ ] Implement; run vitest, tsc and the e2e file; commit `feat(web): a date range and several symbols in the backtest panel`.

### Task 13: Docs and the backtest skill

**Files:** Modify `docs/agents.md` (the `backtest` row and text, `strategies_save`, the saved-strategies file), `.agents/skills/athena-operate/SKILL.md` (the backtest row: `athena backtest SBIN TCS --from 2019-01-01 --to 2023-12-31 --preset golden_cross`), `terminal/web/CONTEXT.md` and `src/athena/CONTEXT.md` (the new modules, one line each); Create `.agents/skills/athena-backtest/SKILL.md`; Test `tests/test_agent_layout.py`

**Interfaces:** The skill (Agent Skills format): when to use it; turning a request in plain words into the strategy form (version 1, `name`, `entry`, `exit`, the risk options; the node kinds read from `athena.strategies.model` and `parse.py`, with two worked examples: a golden cross and an RSI rule with a stop); dates and the moved start; the preset names (read from `PRESETS`, not guessed); several symbols and the comparison table; that Athena calls no model for this; pass the `disclaimer` on.

- [ ] Failing tests: `test_athena_backtest_skill_follows_the_format_and_says_when_to_use_it`; `test_every_strategy_example_in_the_backtest_skill_parses` (`parse_strategy` on each fenced JSON block); `test_the_backtest_skill_names_every_preset_and_the_date_flags`; the existing `test_named_python_modules_exist` still passes.
- [ ] Implement; run `tests/test_agent_layout.py`; commit `docs(agents): dated multi-symbol backtests and the athena-backtest skill`.

### Task 14: Counts and the whole run

**Files:** Modify `ci/expected-counts.json`

- [ ] Run the whole Python suite, the Rust tests, vitest, tsc, the e2e file and `scripts/check_all.py`. Save the collected pytest IDs beside the run (`--collect-only -q` output) so every count change can be traced.
- [ ] Update `python.passed` and `rust.passed` with one sentence per module: new modules (`tests/test_backtest_window.py`, `tests/test_backtest_request.py`, `tests/test_backtest_world.py`, `tests/test_backtest_parity.py`, `tests/test_strategies_saved.py`) and changed ones (`tests/test_agent_ops.py` replaced tests counted as removed and added, `tests/test_backtest_engine.py`, `tests/test_dashboard_worker.py`, `tests/test_dashboard_service.py`, `tests/test_chat_loop.py`, `tests/test_agent_layout.py`, `tests/test_agent_cli.py`, `tests/test_agent_mcp.py`, `tests/test_backtest_cli.py`); Rust per file.
- [ ] Commit `ci: counts for dated multi-symbol backtests`. Do not push; report the branch head to the owner.
