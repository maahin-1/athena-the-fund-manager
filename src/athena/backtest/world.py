"""The one world every backtest runs in, for `python -m athena.backtest` and the dashboard alike.

Both used to build their own: the command read NIFTY 50 and the overnight rate from the index site and fetched bars with no memory, the
dashboard read the warehouse first and remembered each symbol's bars for as long as it lived. The same request could then give two answers.
`build_world` is the one place that decides where bars and market series come from."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import RLock
from typing import Any

from athena.backtest.cli import BACKTEST_YEARS, BacktestWorld
from athena.clock import utc_now
from athena.contracts import Bar
from athena.dashboard.risk import refresh_risk_data_from, risk_world_from_store
from athena.orchestrator.builders import history_fetcher
from athena.price_integrity.actions import CorporateAction
from athena.price_integrity.events import PriceEvent
from athena.price_integrity.history import CheckedHistory
from athena.resolver import InstrumentResolver
from athena.store import DataStore
from athena.trading_calendar import ist_date

CACHE_ENTRIES = 16  # fetched histories kept, least recently used first out


def build_world(
    store: DataStore,
    resolver: InstrumentResolver,
    chain: Any,
    events: Callable[[str], Sequence[PriceEvent]],
    actions: Callable[[str], Sequence[CorporateAction]] | None,
    warehouse: Path | None,
    *,
    years: int = BACKTEST_YEARS,
    clock: Callable[[], datetime] = utc_now,
    notes_sink: list[str] | None = None,
) -> BacktestWorld:
    """A world over `chain` (an OHLCV fallback chain) and `store`.

    Bars come through `CheckedHistory(history_fetcher(...))`, so recorded splits and bonuses are applied and what could not be explained is a
    note. A fetch is remembered by (symbol, first day fetched, India date), at most `CACHE_ENTRIES` of them: the same request twice in a day
    downloads once, and a day later downloads again, so a long-lived dashboard never serves yesterday's last bar. The NIFTY 50 and overnight-rate
    series are read warehouse first (`refresh_risk_data_from`), then from the index site; when a request starts before what is loaded they are
    extended once to reach it. `notes_sink`, if given, receives the notes that loading the market series produced."""
    lock = RLock()
    cache: OrderedDict[tuple[str, date, date], tuple[list[Bar], tuple[str, ...]]] = OrderedDict()
    latest_notes: dict[str, tuple[str, ...]] = {}

    def india_day() -> date:
        return ist_date(clock())

    def load(symbol: str, since: date) -> list[Bar]:
        now = clock()
        day = ist_date(now)
        key = (symbol, since, day)
        with lock:
            hit = cache.get(key)
            if hit is not None:
                cache.move_to_end(key)
                latest_notes[symbol] = hit[1]
                return list(hit[0])
        checked = CheckedHistory(history_fetcher(chain, days=(day - since).days, clock=lambda: now), events, actions)
        bars = checked(symbol)
        notes = checked.notes(symbol)
        with lock:
            cache[key] = (bars, notes)
            cache.move_to_end(key)
            while len(cache) > CACHE_ENTRIES:
                cache.popitem(last=False)
            latest_notes[symbol] = notes
        return list(bars)

    loaded_since = india_day() - timedelta(days=365 * years)
    found = refresh_risk_data_from(store, loaded_since, warehouse, clock=clock)
    if notes_sink is not None:
        notes_sink.extend(found)
    market = risk_world_from_store(store)
    series = {"rate": market.rate, "index": market.price_index, "since": loaded_since}

    def market_since(since: date) -> tuple[Any, Any]:
        with lock:
            if since < series["since"]:
                refresh_risk_data_from(store, since, warehouse, clock=clock)  # reaches back once; a later request for the same start finds it loaded
                reloaded = risk_world_from_store(store)
                series.update(rate=reloaded.rate, index=reloaded.price_index, since=since)
            return series["rate"], series["index"]

    return BacktestWorld(
        resolver,
        lambda symbol: load(symbol, india_day() - timedelta(days=365 * years)),
        market.rate,
        market.price_index,
        lambda symbol: latest_notes.get(symbol, ()),
        load,
        market_since,
        india_day,
    )
