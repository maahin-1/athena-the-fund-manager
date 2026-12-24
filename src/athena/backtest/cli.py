from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from athena.adapters.prices import JugaadPriceAdapter, YahooPriceAdapter, ohlcv_chain
from athena.backtest.blinding import blind_bars
from athena.backtest.engine import BacktestResult, Config, run_backtest, same_decisions
from athena.backtest.rules import RULES, Rule, SeriesRule
from athena.backtest.summary import Summary, format_summary, summarize
from athena.clock import utc_now
from athena.contracts import AthenaError, Bar
from athena.loaders.nse_holidays import DATASET as HOLIDAY_DATASET
from athena.loaders.nse_holidays import NseHolidayLoader, load_calendar
from athena.loaders.nse_masters import EQUITY_DATASET, ETF_DATASET, NseMasterLoader
from athena.metrics.series import Series
from athena.price_integrity.live import live_price_checks
from athena.resolver import CLI_SHOWN, Ambiguity, InstrumentIndex, InstrumentResolver, more_candidates_line
from athena.store import DataStore
from athena.symbol_changes import SymbolChanges
from athena.strategies.compile import strategy_rule
from athena.strategies.parse import parse_strategy
from athena.strategies.presets import PRESETS
from athena.trading_calendar import TradingCalendar, ist_date

BACKTEST_YEARS = 8
DISCLAIMER = "A stylized analytical framework, not financial advice; not a registered investment adviser."


@dataclass(frozen=True)
class BacktestWorld:
    resolver: InstrumentResolver
    fetch_bars: Callable[[str], list[Bar]]  # symbol -> a long daily history
    riskfree: Series  # Nifty 1D Rate Index levels, for the Sharpe ratio
    index: Series  # NIFTY 50 closes, for the market comparison
    notes: Callable[[str], Sequence[str]] = lambda symbol: ()  # what was adjusted in a symbol's bars, or could not be explained
    fetch_since: Callable[[str, date], list[Bar]] | None = None  # checked bars from a date to the latest, for a dated request
    market_since: Callable[[date], tuple[Series, Series]] | None = None  # (rate, NIFTY 50) covering a date, when it is earlier than `riskfree`
    today: Callable[[], date] = lambda: ist_date(utc_now())  # the India date, which a dated request counts its fetch back from
    market: Callable[[], tuple[Series, Series]] | None = None  # (rate, NIFTY 50) as of today, reloaded when the India day changes; None: `riskfree` and `index` stand


def live_world(years: int = BACKTEST_YEARS) -> BacktestWorld:
    """Real sources: NSE master lists and holidays, jugaad-data then Yahoo prices, NIFTY 50 and overnight-rate series. No language model and no
    API key is involved. The world is built by `athena.backtest.world.build_world`, the same function the dashboard uses."""
    from athena.backtest.world import build_world
    from athena.warehouse.warehouse import DEFAULT_PATH as DEFAULT_WAREHOUSE

    store = DataStore()
    loader = NseMasterLoader(store)
    loader.refresh(EQUITY_DATASET)
    loader.refresh(ETF_DATASET)
    NseHolidayLoader(store).refresh()
    holiday_years = [int(record.key) for record in store.latest_records(HOLIDAY_DATASET)]
    calendar = load_calendar(store, holiday_years) if holiday_years else TradingCalendar(frozenset())
    resolver = InstrumentResolver(InstrumentIndex.from_store(store, calendar=calendar), confirm_related=True, symbol_changes=SymbolChanges())
    chain = ohlcv_chain([JugaadPriceAdapter(), YahooPriceAdapter()], calendar)
    events, actions = live_price_checks()
    return build_world(store, resolver, chain, events, actions, DEFAULT_WAREHOUSE, years=years)


@dataclass(frozen=True)
class RuleRun:
    summary: Summary
    blinded_identical: bool
    result: BacktestResult
    description: str = ""  # what the rule does, in words


def run_rules(
    bars: list[Bar],
    rules: Sequence[str | Rule | SeriesRule],
    riskfree: Series,
    index: Series,
    config: Config = Config(),
    start_index: int | None = None,
) -> list[RuleRun]:
    """Each rule (a built-in name, a packet rule or a strategy rule) on the real bars and again on blinded bars (ticker
    removed, dates shifted, prices rescaled). The bars are used as given: adjusting them for corporate actions is done before
    they get here, and only against a recorded event. `start_index` (default: the warm-up) is the bar where the evaluation
    window starts; the blinded run starts at the same bar."""
    unknown = [rule for rule in rules if isinstance(rule, str) and rule not in RULES]
    if unknown:
        raise ValueError(f"unknown rule {unknown[0]!r}; choose from {sorted(RULES)}")
    resolved = [RULES[rule] if isinstance(rule, str) else rule for rule in rules]
    names = [rule.name for rule in resolved]
    repeated = [name for name in names if names.count(name) > 1]
    if repeated:
        raise ValueError(f"two rules are named {repeated[0]!r}; give each a different name")
    adjusted = sorted(bars, key=lambda bar: bar.timestamp)
    blinded = blind_bars(adjusted)
    runs = []
    for rule in resolved:
        real = run_backtest(adjusted, rule, config, start_index)
        runs.append(
            RuleRun(
                summarize(real, riskfree, index),
                same_decisions(real, run_backtest(blinded, rule, config, start_index)),
                real,
                rule.description,
            )
        )
    return runs


def stop_phrase(config: Config) -> str:
    """The run's risk setup in words: the fixed stop, then any trailing stop, profit target, time limit and position size."""
    parts = [
        f"a stop {config.stop_atr_multiple:g} x ATR below the entry fill" if config.stop_atr_multiple is not None
        else "no protective stop"
    ]
    if config.trailing_stop_atr is not None:
        parts.append(f"a trailing stop {config.trailing_stop_atr:g} x ATR below the highest high")
    if config.take_profit_pct is not None:
        parts.append(f"a profit target {config.take_profit_pct:g}% above the entry fill")
    if config.max_hold_bars is not None:
        parts.append(f"a sale after {config.max_hold_bars} bars held")
    if config.position_pct != 100.0:
        parts.append(f"{config.position_pct:g}% of cash per entry")
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def assumptions(config: Config = Config(), stop: str | None = None) -> str:
    stop = stop or stop_phrase(config)
    return (
        f"Assumed costs {config.cost_bps_per_side:g} bps per side and {stop}; decisions at the close, fills at the next "
        "open; cash earns nothing, while the Sharpe ratio still subtracts the overnight rate, which penalises time in "
        "cash. Prices are adjusted only for corporate actions on record (splits, bonuses and demergers confirmed by the "
        "price gap), never for dividends, and a large overnight break no record explains is left as it is; the NIFTY 50 comparison is a price index; and a position still open at the end is sold at the last close "
        "with the exit cost and counts as a trade."
    )


def assumptions_for(runs: Sequence[RuleRun], config: Config = Config()) -> str:
    """The assumptions of a set of runs. Strategies choose their own stop, so when the stops differ each one is named."""
    if not runs:
        return assumptions(config)
    phrases = {run.summary.rule: stop_phrase(run.result.config) for run in runs}
    if len(set(phrases.values())) == 1:
        return assumptions(runs[0].result.config)
    each = "; ".join(f"{rule}: {phrase}" for rule, phrase in phrases.items())
    return assumptions(runs[0].result.config, f"a stop that depends on the rule ({each})")


def format_runs(symbol: str, runs: list[RuleRun], config: Config = Config(), notes: Sequence[str] = ()) -> str:
    blocks = [format_summary(run.summary, symbol, run.description) for run in runs]
    checks = ", ".join(f"{run.summary.rule}: {'same trades' if run.blinded_identical else 'DIFFERENT'}" for run in runs)
    return "\n\n".join(blocks) + "\n\n" + "".join(f"{note}\n" for note in notes) + (
        f"Blinding check (ticker removed, dates shifted 28 years, prices rescaled to 100): {checks}."
        f"\n{assumptions_for(runs, config)}\n{DISCLAIMER}"
    )


def analyze(
    world: BacktestWorld, query: str, rules: Sequence[str | Rule | SeriesRule], start: date | None = None, end: date | None = None
) -> tuple[str, int]:
    """The report text and an exit code: 0 ok, 2 when the name is ambiguous. With a start or an end the run is the dated one
    (`athena.backtest.request.run_request`, the runner the dashboard and the agents use); without, it is the long fetch as always."""
    resolved = world.resolver.resolve(query)
    if isinstance(resolved, Ambiguity):
        lines = [f"{query!r} could be more than one instrument ({resolved.reason}):"]
        shown = resolved.candidates[:CLI_SHOWN]
        lines += [f"  {c.identifier}  {c.name}  ({c.asset_class})" for c in shown]
        more = more_candidates_line(len(resolved.candidates), len(shown))
        if more:
            lines.append(more)
        return "\n".join(lines + ["Re-run with the exact symbol."]), 2
    if resolved.asset_class not in ("equity", "etf"):
        raise ValueError(f"backtests cover stocks and ETFs, not {resolved.asset_class}")
    if start is not None or end is not None:
        from athena.backtest.request import BacktestRequest, format_report, run_request  # request.py imports this module

        if start is not None and end is not None and start > end:
            raise ValueError(f"the start {start} is after the end {end}")
        report = run_request(world, BacktestRequest((resolved.identifier,), start, end), rules=rules)
        only = report.symbols[0]
        if not only.ok:
            raise ValueError(only.error or "the run produced no result")
        return format_report(report), 0
    runs = run_rules(world.fetch_bars(resolved.identifier), rules, world.riskfree, world.index)
    notes = ([resolved.note] if resolved.note else []) + list(world.notes(resolved.identifier))
    return format_runs(resolved.identifier, runs, notes=notes), 0


def load_strategy_rule(path: str) -> SeriesRule:
    """A strategy file (JSON) as a rule, or a ValueError that says what is wrong with it."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc.strerror}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    except RecursionError as exc:
        raise ValueError(f"{path} is not valid JSON: it is nested too deeply") from exc
    except ValueError as exc:  # for example an integer with more than 4300 digits
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    return strategy_rule(parse_strategy(data))


def _day(text: str) -> date:
    from datetime import datetime, timedelta

    try:
        day = datetime.strptime(text, "%Y-%m-%d").date() if len(text) == 10 else None  # year-month-day only, as the route and the page take it
    except ValueError:
        day = None
    if day is None:
        raise argparse.ArgumentTypeError(f"{text[:40]!r} is not a date written like 2024-01-31")
    latest = ist_date(utc_now()) + timedelta(days=366)
    if not date(1990, 1, 1) <= day <= latest:
        raise argparse.ArgumentTypeError(f"a date must be between 1990-01-01 and {latest}, got {day}")
    return day


def main(argv: list[str] | None = None, factory: Callable[..., BacktestWorld] = live_world) -> int:
    parser = argparse.ArgumentParser(prog="python -m athena.backtest", description="Backtest rules and strategies on one instrument.")
    parser.add_argument("query", nargs="+", help="ticker, ISIN or name, for example SBIN")
    parser.add_argument("--rule", choices=[*RULES, "both"], default=None, help="the built-in rules (the default when no strategy is given)")
    parser.add_argument("--preset", action="append", default=[], choices=list(PRESETS), help="a ready-made strategy; may be repeated")
    parser.add_argument("--strategy", action="append", default=[], metavar="FILE", help="a strategy in a JSON file; may be repeated")
    parser.add_argument("--years", type=int, default=None, help=f"years of history to fetch (default {BACKTEST_YEARS}); not with --from or --to")
    parser.add_argument("--from", dest="start", type=_day, metavar="DATE", help="first day of the window, for example 2024-01-31")
    parser.add_argument("--to", dest="end", type=_day, metavar="DATE", help="last day of the window, for example 2024-12-31")
    args = parser.parse_args(argv)
    if args.years is not None and args.years < 1:
        parser.error("--years must be 1 or more")
    if args.years is not None and (args.start is not None or args.end is not None):
        parser.error("--years cannot be used with --from or --to: the dates choose where the history starts and ends")
    try:
        rules: list[str | SeriesRule] = []
        if args.rule or not (args.preset or args.strategy):
            rules += [args.rule] if args.rule in RULES else list(RULES)
        rules += [strategy_rule(PRESETS[key]) for key in args.preset]
        rules += [load_strategy_rule(path) for path in args.strategy]
        text, code = analyze(factory(years=BACKTEST_YEARS if args.years is None else args.years), " ".join(args.query), rules, args.start, args.end)
    except (AthenaError, ValueError) as exc:
        print(f"error: {exc}")
        return 1
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
