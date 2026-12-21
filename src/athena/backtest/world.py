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
from athena.contracts import AthenaError, Bar
from athena.dashboard.risk import refresh_risk_data_from, risk_world_from_store
from athena.orchestrator.builders import history_fetcher
from athena.price_integrity.actions import CorporateAction
from athena.price_integrity.events import PriceEvent
from athena.price_integrity.history import CheckedHistory
from athena.resolver import InstrumentResolver
from athena.store import DataStore
from athena.trading_calendar import ist_date

CACHE_ENTRIES = 16  # fetched histories kept, least recently used first out
RETRY_AFTER = timedelta(minutes=12)  # a failed market load is not tried again sooner than this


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
    series are read warehouse first (`refresh_risk_data_from`), then from the index site, and live as long as an India day, as the bars do: the
    first request on a new day reloads them, so a dashboard left running gives the numbers a fresh command gives. When a request starts before what is
    loaded they are extended once to reach it. A load that fails is not tried again for the same start or a later one for twelve minutes (the request fails at
    once with a sentence that hides the library's own message); the downloads run with no lock held. `notes_sink`, if given, receives the notes that
    loading the market series produced."""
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

    def base_since(day: date) -> date:
        return day - timedelta(days=365 * years)

    first_day = india_day()
    found = refresh_risk_data_from(store, base_since(first_day), warehouse, clock=clock)
    if notes_sink is not None:
        notes_sink.extend(found)
    market = risk_world_from_store(store)
    state: dict[str, Any] = {"day": first_day, "since": base_since(first_day), "rate": market.rate, "index": market.price_index, "failed": None}

    def series(first: date | None) -> tuple[Any, Any]:
        """The rate and NIFTY 50 for today, reloaded when the India day has changed and reaching back to `first` when it is earlier than what is loaded."""
        today = india_day()
        with lock:
            if state["day"] == today and (first is None or first >= state["since"]):
                return state["rate"], state["index"]
            target = base_since(today) if state["day"] != today else state["since"]
            if first is not None and first < target:
                target = first
            failed = state["failed"]
            if failed is not None and target >= failed[0] and clock() - failed[1] < RETRY_AFTER:
                raise AthenaError("the market series could not be loaded a few minutes ago, so this request is refused for now; try again in about 12 minutes")
        try:  # the downloads, with no lock held: another request may read what is loaded meanwhile
            # (a reload reads the NIFTY 50 and the rate only: the total-return index is for the dashboard's risk panel, which loaded it at the start)
            refresh_risk_data_from(store, target, warehouse, clock=clock, tri_fetch=lambda *_: [])
            reloaded = risk_world_from_store(store)
        except Exception as exc:  # a library's message may carry a URL or a key: it is not forwarded
            with lock:
                earlier = state["failed"][0] if state["failed"] is not None else target
                state["failed"] = (min(target, earlier), clock())
            raise AthenaError(f"the market series could not be loaded ({type(exc).__name__}); not retried for about 12 minutes") from None
        with lock:
            state.update(day=today, since=target, rate=reloaded.rate, index=reloaded.price_index, failed=None)
            return state["rate"], state["index"]

    return BacktestWorld(
        resolver,
        lambda symbol: load(symbol, india_day() - timedelta(days=365 * years)),
        market.rate,
        market.price_index,
        lambda symbol: latest_notes.get(symbol, ()),
        load,
        series,
        india_day,
        lambda: series(None),
    )
