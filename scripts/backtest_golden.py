"""Record, or check, the pin of today's default-window backtest numbers.

    python scripts/backtest_golden.py            # rewrite tests/golden/backtest_default.json
    python scripts/backtest_golden.py --check    # exit 1 if a fresh run differs from the recorded file

The world is made up: two invented symbols of 2,100 daily bars each (about the eight-year fetch), one of them with a recorded
split, a flat overnight-rate series and a rising index series. No market data is read and nothing touches the network. The run
is `athena.backtest.cli.run_rules` with the two built-in rules and the golden-cross preset on the whole fetch, the way
`python -m athena.backtest` runs it with no dates. The file holds every Summary field, every trade, the first and last ten
curve points of each run and the report text.

The pin is written once, on the commit before the dated-window work, and is never edited afterwards: if `--check` fails, the
change is wrong, not the pin. One deliberate exception: it was written again when a position still open at the end became a listed
trade ("end_of_window"), which added that trade and moved the trade statistics but no equity point. Numbers are kept to 12
significant digits, so that a last-bit difference between two math libraries cannot fail it while any change of logic still does."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, replace
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "src", ROOT / "tests"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from bar_factory import NOW, make_bars  # noqa: E402

from athena.backtest.cli import BacktestWorld, format_runs, run_rules  # noqa: E402
from athena.backtest.rules import RULES  # noqa: E402
from athena.contracts import Record  # noqa: E402
from athena.loaders.nse_masters import EQUITY_DATASET, ETF_DATASET  # noqa: E402
from athena.price_integrity.events import PriceEvent  # noqa: E402
from athena.price_integrity.history import CheckedHistory  # noqa: E402
from athena.resolver import InstrumentIndex, InstrumentResolver  # noqa: E402
from athena.store import DataStore  # noqa: E402
from athena.strategies.compile import strategy_rule  # noqa: E402
from athena.strategies.presets import PRESETS  # noqa: E402
from athena.trading_calendar import ist_date  # noqa: E402

GOLDEN = ROOT / "tests" / "golden" / "backtest_default.json"
BARS = 2100
SOURCE = "synthetic"
SYMBOLS = {"ZZTESTA": "Zz Test Alpha Limited", "ZZTESTB": "Zz Test Beta Limited"}
SPLIT_AT = 1500  # the second symbol splits 2-for-1 on this bar; its earlier raw prices are twice as high
CURVE_EDGE = 10
DIGITS = 12


def _triangle(i: int, period: int) -> float:
    return abs((i % period) - period / 2) / (period / 2)


def closes(kind: int) -> list[float]:
    """A made-up price path from integer arithmetic only (a slow trend, two cycles and a little jitter), so that it is the same
    on every machine."""
    slow, fast, tilt = (260, 47, 0.05) if kind == 0 else (310, 61, 0.03)
    return [100.0 + tilt * i + 12.0 * _triangle(i, slow) + 5.0 * _triangle(i, fast) + ((i * 7919 + kind * 13) % 13) * 0.2 for i in range(BARS)]


def fake_world() -> tuple[BacktestWorld, dict[str, str]]:
    """The made-up world, and the raw bars' sources by symbol."""
    store = DataStore()
    for symbol, name in SYMBOLS.items():
        store.put(Record(EQUITY_DATASET, symbol, NOW, SOURCE, {"name": name, "isin": "INE000000000"}))
    store.put(Record(ETF_DATASET, "ZZTESTETF", NOW, SOURCE, {"name": "Zz Test Fund", "isin": "INF000000000"}))  # the index needs both lists
    resolver = InstrumentResolver(InstrumentIndex.from_store(store, now=NOW))
    raw: dict[str, list] = {}
    events: dict[str, list[PriceEvent]] = {}
    for kind, symbol in enumerate(SYMBOLS):
        bars = [replace(bar, source=SOURCE) for bar in make_bars(closes(kind), symbol=symbol)]
        if kind == 1:  # unadjusted exchange prices: everything before the split is twice as high, with half the volume
            bars = [
                replace(bar, open=bar.open * 2, high=bar.high * 2, low=bar.low * 2, close=bar.close * 2, volume=bar.volume / 2)
                if i < SPLIT_AT else bar
                for i, bar in enumerate(bars)
            ]
            events[symbol] = [PriceEvent(ist_date(bars[SPLIT_AT].timestamp), 2.0, SOURCE)]
        raw[symbol] = bars
    history = CheckedHistory(lambda symbol: list(raw[symbol]), lambda symbol: events.get(symbol, []))
    days = [ist_date(bar.timestamp) for bar in raw["ZZTESTA"]]
    rate = {day: 100.0 * 1.0002 ** i for i, day in enumerate(days)}
    index = {day: 1000.0 + i for i, day in enumerate(days)}
    world = BacktestWorld(resolver, history, rate, index, history.notes)
    return world, {symbol: SOURCE for symbol in raw}


def rules() -> list:
    return [*RULES, strategy_rule(PRESETS["golden_cross"])]


def _clean(value):
    if isinstance(value, float):
        return float(f"{value:.{DIGITS}g}")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    return value


def _point(result, i: int) -> list:
    return [_clean(result.days[i]), _clean(result.equity[i]), _clean(result.benchmark[i]), result.in_market[i]]


def record() -> dict:
    world, sources = fake_world()
    symbols = {}
    for symbol in SYMBOLS:
        runs = run_rules(world.fetch_bars(symbol), rules(), world.riskfree, world.index)
        notes = list(world.notes(symbol))
        text = format_runs(symbol, runs, notes=notes)  # what analyze() prints for a symbol with no resolver note
        symbols[symbol] = {
            "bars_fetched": BARS,
            "source": sources[symbol],
            "exit_code": 0,
            "notes": notes,
            "runs": [
                {
                    "summary": _clean(asdict(run.summary)),
                    "blinded_identical": run.blinded_identical,
                    "description": run.description,
                    "trades": [_clean(asdict(trade)) for trade in run.result.trades],
                    "days": len(run.result.days),
                    "curve_first": [_point(run.result, i) for i in range(CURVE_EDGE)],
                    "curve_last": [_point(run.result, i) for i in range(len(run.result.days) - CURVE_EDGE, len(run.result.days))],
                }
                for run in runs
            ],
            "text": text,
        }
    return {"version": 1, "rules": [rule if isinstance(rule, str) else rule.name for rule in rules()], "symbols": symbols}


def dumps(data: dict) -> str:
    return json.dumps(data, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write or check the pin of today's default-window backtest numbers.")
    parser.add_argument("--check", action="store_true", help="compare a fresh run with the recorded file and exit 1 on any difference")
    args = parser.parse_args(argv)
    fresh = dumps(record())
    if not args.check:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(fresh, encoding="utf-8", newline="\n")
        print(f"wrote {GOLDEN}")
        return 0
    if not GOLDEN.exists():
        print(f"missing {GOLDEN}")
        return 1
    recorded = GOLDEN.read_text(encoding="utf-8")
    if recorded == fresh:
        print("the default-window numbers match the pin")
        return 0
    old, new = recorded.splitlines(), fresh.splitlines()
    first = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    print(f"the default-window numbers differ from the pin at line {first + 1}:")
    print(f"  recorded: {old[first] if first < len(old) else '<end>'}")
    print(f"  now:      {new[first] if first < len(new) else '<end>'}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
