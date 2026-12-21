"""One backtest request and one report, for every path that runs a backtest (the panel's worker, the `athena` tool, the command).

A request names symbols, an optional start and end, and the rules to run. `run_request` takes it through a `BacktestWorld`, one symbol
at a time: resolve, fetch, plan the window, run the rules. With no dates this is exactly what `python -m athena.backtest` has always
done: the same fetch, the warm-up inside it, the same text. With dates the bars before the start only warm indicators, the bars after
the end are dropped before any signal is built, and the blinded run starts at the same bar, so no bar outside the window can decide
anything inside it.

Nothing here adds one symbol's equity to another's: each symbol has its own summary against its own buy and hold, and the comparison
is a table, not a curve."""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from athena.backtest.cli import (
    DISCLAIMER,
    BacktestWorld,
    RuleRun,
    assumptions_for,
    format_runs,
    run_rules,
)
from athena.backtest.rules import RULES, SeriesRule
from athena.backtest.summary import facts, format_summary, pct, table_rows
from athena.backtest.engine import WARMUP_BARS
from athena.backtest.window import Window, fetch_since, plan_window
from athena.clock import utc_now
from athena.contracts import AthenaError
from athena.resolver import CLI_SHOWN, Ambiguity, more_candidates_line
from athena.strategies.compile import strategy_rule
from athena.strategies.model import Strategy
from athena.strategies.parse import parse_strategy
from athena.strategies.presets import PRESETS
from athena.trading_calendar import ist_date

MAX_SYMBOLS = 10
MAX_RULES = 10  # strategies and presets together, so that one symbol cannot run for hundreds of rules
MIN_SYMBOL_SECONDS = 45  # the least time a symbol is expected to need: a symbol is not started with less than this (or the longest so far) left
RULE_CHOICES = (*RULES, "both")
EARLIEST_DATE = date(1990, 1, 1)  # a request's dates lie between this and a year ahead
LIMITATIONS = (
    "Prices are adjusted with every corporate action known today, including any after the end date, so a rule that compares the price with a fixed level can decide differently than it would have at the time.",
    "The symbols come from today's instrument list: a stock that has since been delisted cannot be found (it fails as unresolvable), so a basket of today's names flatters the past.",
    "A rule's decisions can depend on how far back the fetched history starts (a moving average is seeded from the first bar), so the same dates can give slightly different trades after a different fetch.",
)


@dataclass(frozen=True)
class BacktestRequest:
    symbols: tuple[str, ...]
    start: date | None = None
    end: date | None = None
    rule: str | None = None  # trend | persona | both
    presets: tuple[str, ...] = ()
    strategies: tuple[Strategy, ...] = ()  # the strategies given as trees, then those a saved name resolved to
    saved: tuple[str, ...] = ()  # the saved names asked for (their strategies are in `strategies`)


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _present(raw: Mapping[str, Any], name: str) -> Any:
    """An argument that was given: JSON null and an empty string both mean it was left out."""
    value = raw.get(name)
    return None if value is None or value == "" or value == [] else value


def _date(raw: Mapping[str, Any], name: str) -> date | None:
    value = _present(raw, name)
    if value is None:
        return None
    day = value if isinstance(value, date) else None
    if day is None and isinstance(value, str):
        try:
            day = datetime.strptime(value, "%Y-%m-%d").date() if len(value) == 10 else None  # year-month-day only, as the route and the page take it
        except ValueError:
            day = None
    if day is not None:
        return _bounded(name, day)
    raise ValueError(f"{name!r} must be a date written like 2024-01-31, got {str(value)[:40]!r}")


def _bounded(name: str, day: date) -> date:
    latest = ist_date(utc_now()) + timedelta(days=366)
    if not EARLIEST_DATE <= day <= latest:
        raise ValueError(f"{name!r} must be between {EARLIEST_DATE} and {latest}, got {day}")
    return day


def parse_request(raw: Mapping[str, Any], saved: Callable[[str], Strategy] | None = None) -> BacktestRequest:
    """A request from the keys the paths send: `symbols` (a list or one string) or the old single `symbol`, `from` and `to` (ISO dates),
    `rule` (trend, persona or both), `preset` (a name or a list), `strategy` (a tree or a list of trees) and `saved` (names, looked up with
    `saved`). Raises ValueError, in the engine's own words, for anything it cannot run; nothing has run by then."""
    from athena.agent.tools import clean_symbol

    given = _present(raw, "symbols")
    if given is None:
        given = _present(raw, "symbol")
    if given is None:
        raise ValueError("give at least one symbol, for example SBIN")
    items = _as_list(given)
    if len(items) > MAX_SYMBOLS:  # counted as asked, before any is cleaned
        raise ValueError(f"a backtest takes at most {MAX_SYMBOLS} symbols, got {len(items)}")
    symbols: list[str] = []
    for item in items:
        symbol = clean_symbol(item)
        if symbol not in symbols:
            symbols.append(symbol)
    start, end = _date(raw, "from"), _date(raw, "to")
    if start is not None and end is not None and start > end:
        raise ValueError(f"the start {start} is after the end {end}")
    rule = _present(raw, "rule")
    if rule is not None and rule not in RULE_CHOICES:
        raise ValueError(f"rule must be one of {', '.join(RULE_CHOICES)}, got {rule!r}")
    presets = tuple(_as_list(_present(raw, "preset") or []))
    for name in presets:
        if not isinstance(name, str):
            raise ValueError("a preset is given by its name, a string")
        if name not in PRESETS:
            raise ValueError(f"unknown preset {name[:40]!r}; choose from {sorted(PRESETS)}")
    trees = _present(raw, "strategy")
    strategies = [parse_strategy(tree) for tree in (_as_list(trees) if trees is not None else [])]
    names = tuple(_as_list(_present(raw, "saved") or []))
    for name in names:
        if not isinstance(name, str):
            raise ValueError("a saved strategy is given by its name, a string")
        if saved is None:
            raise ValueError("saved strategies are not available here")
        strategies.append(saved(name))
    if len(presets) + len(strategies) > MAX_RULES:
        raise ValueError(f"a backtest runs at most {MAX_RULES} strategies at once, got {len(presets) + len(strategies)}")
    request = BacktestRequest(tuple(symbols), start, end, rule, presets, tuple(strategies), names)
    titles = [strategy_rule(PRESETS[key]).name for key in presets] + [strategy_rule(s).name for s in strategies]
    repeated = [title for title in titles if titles.count(title) > 1]
    if repeated:
        raise ValueError(f"two rules are named {repeated[0]!r}; give each a different name")
    return request


def rules_for(request: BacktestRequest) -> list[str | SeriesRule]:
    """The rules to run: the built-in ones when no rule, preset, strategy or saved name is chosen (as the command does), else those chosen."""
    chosen: list[str | SeriesRule] = []
    if request.rule or not (request.presets or request.strategies):
        chosen += [request.rule] if request.rule in RULES else list(RULES)
    chosen += [strategy_rule(PRESETS[key]) for key in request.presets]
    chosen += [strategy_rule(strategy) for strategy in request.strategies]
    return chosen


@dataclass(frozen=True)
class SymbolReport:
    symbol: str  # as asked
    identifier: str | None  # as resolved; None when it did not resolve
    error: str | None
    window: Window | None
    runs: tuple[RuleRun, ...]
    notes: tuple[str, ...]
    assumptions: str

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.runs)


@dataclass(frozen=True)
class ComparisonRow:
    symbol: str
    rule: str
    start: date
    end: date
    total_return: float
    benchmark_total_return: float
    excess_return: float
    cagr: float | None
    max_drawdown: float | None
    sharpe: float | None
    trades: int
    win_rate: float | None
    window_differs: bool  # this row was measured over other days, or another number of bars, than most rows: not like for like


@dataclass(frozen=True)
class BacktestReport:
    request: BacktestRequest
    symbols: tuple[SymbolReport, ...]
    comparison: tuple[ComparisonRow, ...]
    not_run: tuple[str, ...]  # symbols the deadline came before

    @property
    def ok(self) -> bool:
        return any(symbol.ok for symbol in self.symbols)


def _failed(symbol: str, identifier: str | None, error: str) -> SymbolReport:
    return SymbolReport(symbol, identifier, error, None, (), (), "")


def _ambiguous(query: str, found: Ambiguity) -> str:
    shown = found.candidates[:CLI_SHOWN]
    lines = [f"{query!r} could be more than one instrument ({found.reason}): " + "; ".join(f"{c.identifier} {c.name} ({c.asset_class})" for c in shown)]
    more = more_candidates_line(len(found.candidates), len(shown))
    return lines[0] + (f" {more.strip()}" if more else "") + " Re-run with the exact symbol."


def _market(world: BacktestWorld, first_day: date | None) -> tuple[Any, Any]:
    """The overnight-rate and index series as of today (a world that reloads them each India day says so with `market`), reaching back to the
    fetch's first day when they do not."""
    rate, index = world.market() if world.market is not None else (world.riskfree, world.index)
    if first_day is not None and world.market_since is not None:
        if min(rate, default=first_day) > first_day or min(index, default=first_day) > first_day:
            return world.market_since(first_day)
    return rate, index


def _raised_by_athena(exc: BaseException) -> bool:
    """Whether the innermost Python frame of the error is the project's own code (its message is then written to be shown)."""
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    return tb is not None and str(tb.tb_frame.f_globals.get("__name__", "")).startswith("athena.")


def _run_symbol(world: BacktestWorld, request: BacktestRequest, query: str, rules: Sequence[str | SeriesRule]) -> SymbolReport:
    from athena.agent.tools import redact

    identifier: str | None = None
    try:
        resolved = world.resolver.resolve(query)
        if isinstance(resolved, Ambiguity):
            return _failed(query, None, redact(_ambiguous(query, resolved)))
        identifier = resolved.identifier
        if resolved.asset_class not in ("equity", "etf"):
            raise ValueError(f"backtests cover stocks and ETFs, not {resolved.asset_class}")
        dated = request.start is not None or request.end is not None
        if not dated:
            # exactly today's run: the long fetch, the warm-up inside it, the engine's own refusal of a history that is too short
            bars = world.fetch_bars(identifier)
            rate, index = _market(world, None)
            runs = run_rules(bars, rules, rate, index)
            notes = ([resolved.note] if resolved.note else []) + list(world.notes(identifier))  # after the fetch: that is what fills them
            ordered = sorted(bars, key=lambda bar: bar.timestamp)
            window = Window(None, None, ist_date(ordered[WARMUP_BARS].timestamp), ist_date(ordered[-1].timestamp), WARMUP_BARS, tuple(ordered), None, None)
        else:
            if world.fetch_since is None:
                raise AthenaError("this session cannot fetch history from a given date, so a request with dates cannot run here")
            since = fetch_since(request.start, request.end, world.today())
            fetched = world.fetch_since(identifier, since)
            notes = ([resolved.note] if resolved.note else []) + list(world.notes(identifier))
            window = plan_window(fetched, request.start, request.end)
            rate, index = _market(world, since)
            runs = run_rules(list(window.bars), rules, rate, index, start_index=window.start_index)
            notes += [note for note in (window.moved, window.clipped) if note]
        return SymbolReport(query, identifier, None, window, tuple(runs), tuple(notes), assumptions_for(runs))
    except AthenaError as exc:  # the project's own messages are written to be shown
        return _failed(query, identifier, redact(str(exc)))
    except ValueError as exc:  # the engine's and the strategy parser's sentences are shown; a ValueError a library raised may quote its input
        return _failed(query, identifier, redact(str(exc)) if _raised_by_athena(exc) else redact(f"the run failed ({type(exc).__name__})"))
    except Exception as exc:  # one symbol must not stop the others; a library's message is not forwarded (it may carry a URL or a key)
        return _failed(query, identifier, redact(f"the run failed ({type(exc).__name__})"))


def _comparison(symbols: Sequence[SymbolReport]) -> tuple[ComparisonRow, ...]:
    ran = [symbol for symbol in symbols if symbol.ok]
    keys = [(run.summary.start, run.summary.end, run.summary.bars) for symbol in ran for run in symbol.runs]
    # a window that most rows share is the usual one, and only the rows measured over other days or another number of bars are marked; when no window
    # has most of the rows, every row is marked as soon as two differ
    top = max(dict.fromkeys(keys), key=keys.count) if keys else None
    usual = top if keys and keys.count(top) * 2 > len(keys) else None
    spread = len(set(keys)) > 1
    rows = []
    for symbol in ran:
        for run in symbol.runs:
            s = run.summary
            differs = (s.start, s.end, s.bars) != usual if usual is not None else spread
            rows.append(
                ComparisonRow(
                    symbol.identifier or symbol.symbol, s.rule, s.start, s.end, s.total_return, s.benchmark_total_return, s.excess_return,
                    s.cagr, s.max_drawdown, s.sharpe, s.trades, s.win_rate, differs,
                )
            )
    return tuple(rows)


def run_request(
    world: BacktestWorld,
    request: BacktestRequest,
    *,
    deadline: float | None = None,
    now: Callable[[], float] = time.monotonic,
    rules: Sequence[str | SeriesRule] | None = None,
    min_seconds: float = MIN_SYMBOL_SECONDS,
) -> BacktestReport:
    """Run the request symbol by symbol, in order. A symbol that fails keeps its (redacted) reason and the others still run. No new symbol is
    started when it is not expected to finish before `deadline`: when `now()` plus the longest time a symbol has taken so far (at least `min_seconds`, for the first)
    would reach it. A symbol cut off in the middle would lose every symbol already done, so those left are listed as not run instead. `rules`, when given, replaces the request's own choice (the
    old Streamlit page builds rule objects, not trees)."""
    rules = rules_for(request) if rules is None else list(rules)
    reports: list[SymbolReport] = []
    not_run: list[str] = []
    longest = 0.0
    for query in request.symbols:
        began = now()
        if deadline is not None and began + max(longest, min_seconds) >= deadline:
            not_run.append(query)
            continue
        reports.append(_run_symbol(world, request, query, rules))
        longest = max(longest, now() - began)
    return BacktestReport(request, tuple(reports), _comparison(reports), tuple(not_run))


# ---- the JSON report ----

def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None


def _summary_json(run: RuleRun) -> dict[str, Any]:
    from dataclasses import asdict

    return {key: _iso(value) if isinstance(value, date) else value for key, value in asdict(run.summary).items()}


def _panel_json(run: RuleRun, curves: bool) -> dict[str, Any]:
    panel: dict[str, Any] = {
        "rule": run.summary.rule,
        "description": run.description,
        "rows": [list(row) for row in table_rows(run.summary)],
        "facts": list(facts(run.summary)),
        "blinded_identical": run.blinded_identical,
        "summary": _summary_json(run),
        "trades": [
            {"entry_day": _iso(t.entry_day), "exit_day": _iso(t.exit_day), "entry_price": t.entry_price, "exit_price": t.exit_price,
             "net_return": t.net_return, "reason": t.reason}
            for t in run.result.trades
        ],
    }
    if curves:
        result = run.result
        panel["curve"] = {
            "days": [d.isoformat() for d in result.days],
            "strategy": list(result.equity),
            "buy_and_hold": list(result.benchmark),
            "entries": [t.entry_day.isoformat() for t in result.trades],
            "exits": [t.exit_day.isoformat() for t in result.trades],
        }
    return panel


def _window_json(window: Window | None) -> dict[str, Any] | None:
    if window is None:
        return None
    return {
        "requested_from": _iso(window.requested_start), "requested_to": _iso(window.requested_end),
        "from": _iso(window.start), "to": _iso(window.end),
        "bars": len(window.bars) - window.start_index, "warmup_bars": window.start_index,
        "moved": window.moved, "clipped": window.clipped,
    }


def report_json(report: BacktestReport, curves: bool = True) -> dict[str, Any]:
    """The report as plain data, safe for `envelope.dumps`. `curves` False leaves the equity curves out and changes no number."""
    request = report.request
    return {
        "version": 1,
        "request": {
            "symbols": list(request.symbols), "from": _iso(request.start), "to": _iso(request.end), "rule": request.rule,
            "presets": list(request.presets), "strategies": [s.name for s in request.strategies], "saved": list(request.saved),
        },
        "symbols": [
            {
                "symbol": symbol.symbol, "identifier": symbol.identifier, "ok": symbol.ok, "error": symbol.error,
                "window": _window_json(symbol.window), "notes": list(symbol.notes), "assumptions": symbol.assumptions,
                "panels": [_panel_json(run, curves) for run in symbol.runs],
            }
            for symbol in report.symbols
        ],
        "comparison": [
            {
                "symbol": row.symbol, "rule": row.rule, "from": _iso(row.start), "to": _iso(row.end), "total_return": row.total_return,
                "benchmark_total_return": row.benchmark_total_return, "excess_return": row.excess_return, "cagr": row.cagr,
                "max_drawdown": row.max_drawdown, "sharpe": row.sharpe, "trades": row.trades, "win_rate": row.win_rate,
                "window_differs": row.window_differs,
            }
            for row in report.comparison
        ],
        "not_run": list(report.not_run),
        "limitations": list(LIMITATIONS),
        "disclaimer": DISCLAIMER,
    }


# ---- the text report ----

def _blinding_line(runs: Sequence[RuleRun]) -> str:
    checks = ", ".join(f"{run.summary.rule}: {'same trades' if run.blinded_identical else 'DIFFERENT'}" for run in runs)
    return f"Blinding check (ticker removed, dates shifted 28 years, prices rescaled to 100): {checks}."


def _comparison_text(rows: Sequence[ComparisonRow]) -> str:
    head = f"{'symbol':<12}{'rule':<22}{'from':<12}{'to':<12}{'return':>9}{'hold':>9}{'excess':>9}{'yearly':>9}{'drawdown':>10}{'trades':>8}"
    lines = ["Comparison (each symbol against its own buy and hold; no combined curve)", head]
    for row in rows:
        mark = "*" if row.window_differs else " "
        lines.append(
            f"{row.symbol:<12}{row.rule[:21]:<22}{str(row.start):<12}{str(row.end):<12}{pct(row.total_return):>9}"
            f"{pct(row.benchmark_total_return):>9}{pct(row.excess_return):>9}{pct(row.cagr):>9}{pct(row.max_drawdown):>10}{row.trades:>8}{mark}"
        )
    if any(row.window_differs for row in rows):
        lines.append("* measured over other days, or another number of bars, than the other rows, so not like for like.")
    return "\n".join(lines)


def format_report(report: BacktestReport) -> str:
    """For one symbol and no dates, exactly the text `python -m athena.backtest` has always printed. Otherwise each symbol's block with its
    window, the comparison table, the symbols not run, the blinding check, the assumptions and the disclaimer."""
    request = report.request
    if len(report.symbols) == 1 and request.start is None and request.end is None and not report.not_run:
        only = report.symbols[0]
        if only.ok:
            return format_runs(only.identifier or only.symbol, list(only.runs), notes=only.notes)
        return f"error: {only.error}"
    blocks: list[str] = []
    for symbol in report.symbols:
        name = symbol.identifier or symbol.symbol
        if not symbol.ok:
            blocks.append(f"{name}: not run - {symbol.error}")
            continue
        window = symbol.window
        lines = [f"== {name} =="]
        if window is not None:
            lines.append(
                f"Window {window.start} to {window.end} ({len(window.bars) - window.start_index} trading days; "
                f"{window.start_index} earlier bars only warm the indicators)"
            )
        lines += [note for note in symbol.notes]
        lines += ["", "\n\n".join(format_summary(run.summary, name, run.description) for run in symbol.runs), "", _blinding_line(symbol.runs)]
        blocks.append("\n".join(lines))
    parts = blocks
    if report.comparison:
        parts.append(_comparison_text(report.comparison))
    if report.not_run:
        parts.append("Not run (the time limit came first): " + ", ".join(report.not_run))
    ran = [run for symbol in report.symbols if symbol.ok for run in symbol.runs]
    if ran:
        parts.append(assumptions_for(ran))
    parts.append("Limits: " + " ".join(LIMITATIONS))
    parts.append(DISCLAIMER)
    return "\n\n".join(parts)
