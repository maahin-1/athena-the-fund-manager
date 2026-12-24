from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from athena.backtest.cli import BacktestWorld, assumptions_for
from athena.backtest.request import BacktestReport, BacktestRequest, run_request
from athena.backtest.rules import Rule, SeriesRule
from athena.clock import utc_now
from athena.cli import build_orchestrator, live_sources
from athena.contracts import AthenaError
from athena.dashboard.risk import RiskWorld, risk_packet, risk_world_from_store
from athena.dashboard.backtest_view import BacktestView, build_backtest_view
from athena.dashboard.view import DashboardView, build_view
from athena.live.angel import AngelFeed
from athena.live.quotes import LiveQuotes
from athena.llm.budget import Meter
from athena.llm.cache import ReplyCache
from athena.llm.envfile import DEFAULT_ENV_FILE
from athena.llm.router import Router, build_router
from athena.orchestrator.builders import RequestCache
from athena.orchestrator.orchestrator import NEEDS_CLARIFICATION, Orchestrator
from athena.news.confirmer import EventConfirmer
from athena.resolver import Resolution
from athena.risk_overlay.model import Overlay
from athena.technicals.packet import build_technical_packet
from athena.verdicts.cli import live_runner
from athena.warehouse.warehouse import DEFAULT_PATH as DEFAULT_WAREHOUSE


FundamentalsSource = Callable[[Resolution], dict]


class DashboardService:
    """Turns a typed instrument into a `DashboardView`: the orchestrator's verdict plus the charts and metric
    panels that sit around it."""

    def __init__(
        self,
        orchestrator: Orchestrator,
        bars: RequestCache,
        risk_world: RiskWorld,
        clock: Callable[[], datetime] = utc_now,
        fundamentals: FundamentalsSource | None = None,
        backtest_world: BacktestWorld | None = None,
        price_notes: Callable[[str], Sequence[str]] | None = None,
        event_notes: Callable[[str, str], Sequence[str]] | None = None,
        market_db: Path | None = None,
        verdicts: Any = None,
        live: Any = None,
        models: Callable[[], tuple[Orchestrator, Any]] | None = None,
    ):
        self._orchestrator = orchestrator
        self._bars = bars
        self._risk_world = risk_world
        self._clock = clock
        self._fundamentals = fundamentals
        self._backtest_world = backtest_world  # where a backtest gets its bars and market series; None when backtests are off
        self._price_notes = price_notes  # what was adjusted in the bars, or could not be explained, for this symbol
        self._event_notes = event_notes  # what the exchange and the press said about those events: (symbol, company name)
        self.market_db = market_db  # the market warehouse the screen tab reads, or None when there is none
        self.verdicts = verdicts  # makes verdicts from the warehouse packets for the screen tab, or None
        self.live = live  # live quotes for the price panel, or None
        self._models = models  # the orchestrator and the verdict runner again, from the model settings as they are now

    def reload_models(self) -> None:
        """Take up the model settings as they are now; the market data stays loaded. Raises what building the models
        raises (a pick that cannot be used, no model at all); the caller must then not go on with the old ones."""
        if self._models is not None:
            self._orchestrator, self.verdicts = self._models()

    def view(self, query: str, overlay: Overlay | None = None, list_relatives: bool = False) -> DashboardView:
        self._bars.clear()
        if hasattr(self._fundamentals, "clear"):
            self._fundamentals.clear()
        extra = {"list_relatives": True} if list_relatives else {}
        result = self._orchestrator.analyze(query, **extra) if overlay is None else self._orchestrator.analyze(query, overlay, **extra)
        if result.status == NEEDS_CLARIFICATION:
            return build_view(result)
        assert result.resolution is not None
        bars = self._bars(result.resolution.identifier)
        now = self._clock()
        technical = build_technical_packet(result.resolution.identifier, now, bars)
        risk = risk_packet(result.resolution, bars, self._risk_world, now)
        fundamentals, note = None, None
        if self._fundamentals is not None and result.resolution.asset_class == "equity":
            try:
                fundamentals = self._fundamentals(result.resolution)
            except AthenaError as exc:
                note = f"fundamentals unavailable: {exc}"
        view = build_view(result, bars, technical, risk, fundamentals, note)
        extra: tuple[str, ...] = ()
        if self._price_notes is not None:
            extra += tuple(self._price_notes(result.resolution.identifier))
        if self._event_notes is not None:
            extra += tuple(self._event_notes(result.resolution.identifier, result.resolution.name))  # after the bars: it reads their events
        return replace(view, notes=view.notes + extra) if extra else view


    def backtest(self, request: BacktestRequest, deadline: float | None = None) -> BacktestReport:
        """The request through `run_request`, over this service's world: one summary per symbol against its own buy and hold, the blinding
        check, and a comparison. `deadline` is a `time.monotonic()` value; no symbol is started after it."""
        if self._backtest_world is None:
            raise AthenaError("backtests are not available in this session")
        return run_request(self._backtest_world, request, deadline=deadline)

    def backtest_view(self, identifier: str, rules: Sequence[str | Rule | SeriesRule] | None = None) -> BacktestView:
        """One instrument over the long history, for the Streamlit page that builds rule objects: the same run, as a `BacktestView`."""
        if self._backtest_world is None:
            raise AthenaError("backtests are not available in this session")
        report = run_request(self._backtest_world, BacktestRequest((identifier,)), rules=None if rules is None else list(rules))
        symbol = report.symbols[0]
        if not symbol.ok:
            raise AthenaError(symbol.error or f"the backtest of {identifier} did not run")
        return build_backtest_view(symbol.identifier or identifier, symbol.runs, assumptions_for(symbol.runs), symbol.notes)


def live_service(env_file: Path | str = DEFAULT_ENV_FILE) -> DashboardService:
    """The dashboard wired to real sources. The market series for the risk panel and the backtest, and the NIFTY 50
    valuation history, are loaded when the service is built; the backtest's market series are loaded again each India day."""
    from athena.backtest.world import build_world

    sources = live_sources(env_file, warehouse=DEFAULT_WAREHOUSE)
    risk_notes: list[str] = []  # what loading the market series said, shown with every price view
    world = build_world(sources.store, sources.resolver, sources.chain, sources.events, sources.actions, DEFAULT_WAREHOUSE, notes_sink=risk_notes)

    def models(router: Router) -> tuple[Orchestrator, Any]:
        built = build_orchestrator(
            sources.resolver, router, sources.chain, fetch_bars=sources.bars, fundamentals=sources.fundamentals,
            news=sources.news, events=sources.history.events_found, price_flags=sources.history.price_flags,
        )
        return built, live_runner(DEFAULT_WAREHOUSE, router=router)

    orchestrator, verdicts = models(sources.llm_router)
    return DashboardService(
        orchestrator, sources.bars, risk_world_from_store(sources.store), fundamentals=sources.fundamentals,
        backtest_world=world, price_notes=lambda symbol: sources.history.notes(symbol) + (sources.served.notes(symbol) if sources.served else ()) + sources.warnings + tuple(risk_notes),
        event_notes=EventConfirmer(sources.news, sources.history.events_found) if sources.news is not None else None,
        market_db=DEFAULT_WAREHOUSE, verdicts=verdicts, live=LiveQuotes(feed=AngelFeed.from_settings()),
        models=lambda: models(build_router(env_file=env_file, meter=Meter(), cache=ReplyCache())),  # as `live_sources` builds it
    )
