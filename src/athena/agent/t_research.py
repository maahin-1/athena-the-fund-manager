"""The research tools: fundamentals, valuation, verdict, research, analyse, screen and search.

Each one wraps an existing page or command, so the numbers are the ones the terminal and the
``python -m`` commands already give. Stores are opened read-only. Only ``analyse`` and
``verdict --fresh`` can spend model calls, and both say so in the registry.
"""
from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Iterator, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from athena.agent import tools
from athena.agent.capture import as_data, run_main
from athena.agent.envelope import fail, ok, rated
from athena.agent.tools import Param, Tool, clean_symbol, redact, register
from athena.contracts import UnknownInstrument
from athena.warehouse import warehouse as market
from athena.warehouse.screen import SCREEN_COLUMNS

BASES = ("consolidated", "standalone")
SEARCH_LIMIT = 10
SEARCH_TEXT_MAX = 80
EXCHANGE = "NSE"  # the universe is built from the NSE master lists and price files
QUOTE_MAX = 20
EXACT_PATHS = ("exact", "renamed")  # how ``resolve_symbol`` was settled: a ticker, an ISIN, a unique exact name or a listed rename
SCREEN_SYMBOLS_MAX = 50
SCREEN_LIMIT_MAX = 100
QUOTE_FIELDS = ("symbol", "name", "kind", "sector", "close", "data_as_of", "ret_1d", "ret_1m", "ret_1y", "from_52w_high", "from_52w_low")
PRICE_NOTE = "last stored daily close from the warehouse, not a live price"
SCREEN_SORT_COLUMNS = tuple(name for name, sql_type in SCREEN_COLUMNS.items() if sql_type in ("DOUBLE", "INTEGER"))  # the numeric screen columns

FUNDAMENTALS_FILL = "python -m athena.fundamentals.ingest"
REFERENCE_FILL = "python -m athena.reference load"
WAREHOUSE_FILL = "python -m athena.warehouse.build"


_LAZY = {"fundamentals_page": "athena.fundamentals.page", "fundamentals_store": "athena.fundamentals.store",
         "reference_store": "athena.reference.store", "valuation_page": "athena.valuation.page"}  # imported at the first use, not at import


def __getattr__(name: str) -> Any:
    """``t_research.valuation_page`` and the other three still name their module; it is imported when asked for."""
    if name in _LAZY:
        import importlib

        return importlib.import_module(_LAZY[name])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _NoData(Exception):
    """A store this tool reads has not been built yet."""

    def __init__(self, path: Any, hint: str):
        super().__init__(str(path))
        self.path = path
        self.hint = hint


def _guarded(run: Callable[[dict], dict]) -> Callable[[dict], dict]:
    """Turn a missing store into ``no data yet: <path>`` plus the command that fills it."""

    def guarded(args: dict) -> dict:
        try:
            return run(args)
        except _NoData as exc:
            return fail(f"no data yet: {exc.path}", exc.hint)
        except FileNotFoundError as exc:
            return fail(f"no data yet: {exc.filename or 'a data file'}", "run `athena status` to see which data is missing")

    return guarded


def _need(path: Any, hint: str) -> None:
    if not Path(path).exists():
        raise _NoData(path, hint)


@contextlib.contextmanager
def _warehouse() -> Iterator[Any]:
    """The market warehouse, opened read-only so a running job is never blocked."""
    path = market.DEFAULT_PATH
    _need(path, WAREHOUSE_FILL)
    try:
        with market.Warehouse(path, read_only=True) as warehouse:
            yield warehouse
    except duckdb.CatalogException as exc:  # a database built before this table existed
        raise _NoData(path, WAREHOUSE_FILL) from exc
    except duckdb.IOException as exc:  # held by a writer with no snapshot to fall back to
        raise ValueError(f"the market warehouse cannot be opened right now: {redact((str(exc).splitlines() or [''])[0])}") from exc


def _symbol(args: dict) -> str:
    return clean_symbol(args.get("symbol"))


def _search_hint(symbol: str) -> str:
    return f"athena search {symbol}"


def _page(main: Callable[[Sequence[str]], int | None], argv: list[str], symbol: str, what: str, fill: str) -> dict:
    """Run a page ``main`` with its output captured and turn its JSON into an envelope.

    The pages exit 0 even when they have nothing, and put the reason in an ``error`` key,
    so an ``error`` key is where an unknown or unloaded symbol shows up.
    """
    got = run_main(main, argv)
    try:
        doc = json.loads(got.out)
    except ValueError:
        doc = None
    if got.code != 0 or not isinstance(doc, dict):
        return fail(f"the {what} page gave no usable answer for {symbol} (exit code {got.code})", f"run `python -m athena.{what}.page {symbol}` to see why")
    error = doc.get("error")
    if error:
        text = redact(str(error))
        if doc.get("busy"):  # a missing or locked store; the page reports it the same way
            return fail(text, f"if the store is missing, run `{fill}`; if it is busy, try again shortly")
        return fail(f"no {what} data for {symbol}: {text}", f"check the symbol with `{_search_hint(symbol)}`; statements are loaded by `{fill}`")
    return ok(doc)


def _basis(args: dict) -> str:
    basis = args.get("basis") or BASES[0]
    if basis not in BASES:
        raise ValueError(f"basis must be one of {', '.join(BASES)}, got {basis!r}")
    return basis


def _price_text(value: float) -> str:
    """A price the way the terminal writes it (Rust's ``f64::to_string``): the shortest text that reads back, no exponent, no ``.0``."""
    text = format(Decimal(repr(value)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _warehouse_price(symbol: str) -> list[str]:
    """``--price <close> --price-note "warehouse close <day>"`` for the symbol, as the terminal passes them; empty when there is no usable close.

    The terminal reads each stock's last close and the day it is from out of the warehouse ``screen`` table and hands both to the fundamentals and
    valuation pages; without them the pages have no Current Price, Market Cap, P/E or P/B, and the valuation has no company price. A missing or
    unreadable warehouse, an index, an unknown symbol and a close that is not a positive number all give no flags, which is what the terminal does.
    """
    try:
        with _warehouse() as warehouse:
            rows = warehouse.screen_rows()
    except Exception:  # noqa: BLE001 - the price is an addition to the page: whatever stops it from being read, the page is still asked for
        return []
    for row in rows:
        if row.get("symbol") != symbol:
            continue
        close = row.get("close")
        if isinstance(close, bool) or not isinstance(close, (int, float)) or not 0 < close < float("inf"):
            return []
        day = row.get("data_as_of")
        return ["--price", _price_text(float(close)), "--price-note", f"warehouse close {'' if day is None else day}"]
    return []


def _fundamentals(args: dict) -> dict:
    from athena.fundamentals import page as fundamentals_page  # heavy imports, only a fundamentals call needs them: a quote does not
    from athena.fundamentals import store as fundamentals_store

    symbol = _symbol(args)
    basis = _basis(args)
    store = fundamentals_store.DEFAULT_PATH
    _need(store, FUNDAMENTALS_FILL)
    argv = [symbol, "--basis", basis, "--store", str(store), *_warehouse_price(symbol)]
    return _page(fundamentals_page.main, argv, symbol, "fundamentals", FUNDAMENTALS_FILL)


def _valuation(args: dict) -> dict:
    from athena.fundamentals import store as fundamentals_store
    from athena.reference import store as reference_store
    from athena.valuation import page as valuation_page

    symbol = _symbol(args)
    basis = _basis(args)
    store, reference = fundamentals_store.DEFAULT_PATH, reference_store.DEFAULT_PATH
    missing = [(path, fill) for path, fill in ((store, FUNDAMENTALS_FILL), (reference, REFERENCE_FILL)) if not Path(path).exists()]
    if missing:  # name every store that is absent, so one fix is not followed by a second surprise
        raise _NoData(" and ".join(str(path) for path, _ in missing), "; ".join(fill for _, fill in missing))
    argv = [symbol, "--basis", basis, "--store", str(store), "--reference", str(reference), *_warehouse_price(symbol)]
    return _page(valuation_page.main, argv, symbol, "valuation", FUNDAMENTALS_FILL)


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _verdict_view(row: dict) -> dict:
    view = {**row, "made_at": _iso(row.get("made_at")), "data_as_of": _iso(row.get("data_as_of"))}
    payload = row.get("payload")
    used = payload.get("models_used") if isinstance(payload, dict) else None
    if isinstance(used, list):  # a verdict stored before models were recorded has none: no key is invented
        view = {"models_used": used, **view}  # first, so that a long verdict cut for the page keeps the list
    return view


def _known(warehouse: Any, symbol: str) -> bool:
    """False only when the warehouse holds a universe and the symbol is not in it."""
    rows = warehouse.universe()
    return not rows or any(row["symbol"] == symbol for row in rows)


def symbol_is_unknown(symbol: str) -> bool:
    """True only when the warehouse holds a universe and the symbol is not in it. Any doubt (no warehouse, one that cannot be read) is False."""
    try:
        with _warehouse() as warehouse:
            return not _known(warehouse, symbol)
    except Exception:  # noqa: BLE001 - the caller uses this to word a refusal; it must not turn into another failure
        return False


def _stored_verdict(symbol: str) -> dict:
    with _warehouse() as warehouse:
        row = warehouse.latest_verdict(symbol)
        if row is not None:
            return ok(_verdict_view(row))
        if not _known(warehouse, symbol):
            return fail(f"unknown symbol: {symbol}", _search_hint(symbol))
    return fail(f"no verdict stored for {symbol}", f"athena verdict {symbol} --fresh")


def _verdict(args: dict) -> dict:
    symbol = _symbol(args)
    fresh = args.get("fresh")
    if fresh is None:  # an MCP client may send null for an option it leaves out
        fresh = False
    if not isinstance(fresh, bool):
        raise ValueError(f"fresh must be true or false, got {fresh!r}")
    if not fresh:
        return _stored_verdict(symbol)
    with _warehouse() as warehouse:  # refuse a made-up symbol before any model call is spent
        if not _known(warehouse, symbol):
            return fail(f"unknown symbol: {symbol}", _search_hint(symbol))
    from athena.verdicts import cli as verdicts_cli  # heavy imports, only needed to make a verdict

    got = run_main(verdicts_cli.main, ["--symbol", symbol])
    if got.code != 0:
        return fail(f"the verdict run for {symbol} failed (exit code {got.code})", "run `python -m athena.verdicts.cli --symbol " + symbol + "` to see why")
    stored = _stored_verdict(symbol)
    if stored["ok"]:
        stored["data"]["fresh"] = True
    return stored


def _research(args: dict) -> dict:
    symbol = _symbol(args)
    parts: dict[str, Any] = {}
    errors: list[str] = []
    hints: list[str] = []
    for name in ("fundamentals", "valuation", "verdict"):
        got = tools.call(name, {"symbol": symbol})  # never raises; one broken store does not hide the rest
        if got.get("ok"):
            parts[name] = got["data"]
        else:
            parts[name] = {"error": got.get("error", ""), **({"hint": got["hint"]} if got.get("hint") else {})}
            errors.append(f"{name}: {got.get('error', '')}")
            for piece in (got.get("hint") or "").split("; "):  # a part's hint can itself hold several commands
                if piece and piece not in hints:
                    hints.append(piece)
    if len(errors) == len(parts):
        # the parts' own hints carry the fill commands, which is what a fresh clone needs
        return fail(f"nothing found for {symbol} ({'; '.join(errors)})", "; ".join(hints) or _search_hint(symbol))
    return ok(parts)


def _analyse(args: dict) -> dict:
    symbol = _symbol(args)
    with _warehouse() as warehouse:  # refuse a made-up symbol before any model call is spent, as `verdict --fresh` does
        if not _known(warehouse, symbol):
            return fail(f"unknown symbol: {symbol}", _search_hint(symbol))
    from athena import cli as athena_cli  # heavy imports, only needed for a fresh analysis

    from athena.llm import envelope, picks

    with envelope.record_run() as run:  # the models that answer are noted here, as in a stored verdict
        got = run_main(athena_cli.main, [symbol])
    if got.code == 0:
        data = as_data(redact(got.out))  # the report is model output: a key that slipped into it is hidden, as for a failure
        used = picks.models_used(run.calls)
        if used and isinstance(data, dict):
            data = {"models_used": used, **data}  # first, so that a long report cut for the page still leaves the whole list before the cut
        return ok(data)
    text = redact(" ".join(got.out.split())[:300])
    if got.code == 2:  # the analysis could not settle which instrument was meant
        return fail(f"{symbol} is not a known symbol, or is ambiguous: {text}", _search_hint(symbol))
    return fail(f"the analysis of {symbol} failed: {text}", f"check the symbol with `{_search_hint(symbol)}`")


def _kinds(args: dict) -> list[str] | None:
    kinds = args.get("kinds")
    if kinds is None:
        return None
    if isinstance(kinds, str):
        kinds = [kinds]
    if not isinstance(kinds, (list, tuple)) or not all(isinstance(k, str) and 0 < len(k) <= 20 for k in kinds):
        raise ValueError(f"kinds must be a list of short names such as stock or etf, got {kinds!r}")
    return list(kinds)


def _symbol_list(args: dict, maximum: int, what: str, required: bool) -> list[str]:
    """The ``symbols`` argument as clean, distinct tickers in the order given; at most ``maximum`` of them."""
    raw = args.get("symbols")
    if raw is None:
        raw = []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"symbols must be a list of tickers, got {raw!r}")
    symbols = list(dict.fromkeys(clean_symbol(item) for item in raw))
    if required and not symbols:
        raise ValueError(f"give at least one symbol to {what}")
    if len(symbols) > maximum:
        raise ValueError(f"{what} takes at most {maximum} symbols, got {len(symbols)}")
    return symbols


def _screen(args: dict) -> dict:
    kinds = _kinds(args)
    symbols = _symbol_list(args, SCREEN_SYMBOLS_MAX, "screen", required=False)
    sort = args.get("sort")
    if sort is not None and sort not in SCREEN_SORT_COLUMNS:
        raise ValueError(f"sort must be one of {', '.join(SCREEN_SORT_COLUMNS)}, got {sort!r}")
    descending = args.get("descending")
    if descending is None:
        descending = True
    if not isinstance(descending, bool):
        raise ValueError(f"descending must be true or false, got {descending!r}")
    limit = args.get("limit")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SCREEN_LIMIT_MAX):
        raise ValueError(f"limit must be a whole number from 1 to {SCREEN_LIMIT_MAX}, got {limit!r}")
    with _warehouse() as warehouse:
        rows = warehouse.screen_rows(kinds)
    missing: list[str] = []
    if symbols:
        wanted = set(symbols)
        known = {row.get("symbol") for row in rows}
        missing = [symbol for symbol in symbols if symbol not in known]  # said, as ``quote`` does, not dropped
        rows = [row for row in rows if row.get("symbol") in wanted]
    if sort is not None:
        def number(row: dict) -> float | None:
            value = row.get(sort)
            return None if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value else float(value)

        have = [row for row in rows if number(row) is not None]
        unfigured = [row for row in rows if number(row) is None]  # a row with no figure goes last whichever way it is sorted
        have.sort(key=number, reverse=descending)
        rows = have + unfigured
    if limit is not None:
        rows = rows[:limit]
    return ok({"rows": rows, "not_found": missing} if symbols else rows)  # a filter by ticker also says which tickers are unknown


def resolve_symbol(text: str) -> str | None:
    """The one ticker a ticker, ISIN or name stands for in the stored universe, or None when it is unknown or could be several.

    No model is asked and nothing is guessed. A warehouse that is missing raises, as every tool that reads it does.
    """
    from athena.resolver import Ambiguity

    if not isinstance(text, str) or not text.strip():
        return None
    with _warehouse() as warehouse:
        universe = warehouse.universe()
    try:
        found = _resolver(universe, confirm_related=False).resolve(text.strip())  # relatives do not make an exact name unsure
    except UnknownInstrument:
        return None
    if isinstance(found, Ambiguity) or found.resolution_path not in EXACT_PATHS:  # a fuzzy match is never a settled one
        return None
    return found.identifier


def _resolver(universe: list[dict], confirm_related: bool = True) -> Any:
    from athena.resolver import InstrumentIndex, InstrumentResolver, _Entry, normalize_name

    entries = [
        _Entry("etf" if row["kind"] == "etf" else "equity", row["symbol"], row["name"] or "", row["isin"] or "", normalize_name(row["name"] or "") or row["symbol"].lower())
        for row in universe
    ]
    return InstrumentResolver(InstrumentIndex(entries), confirm_related=confirm_related)


def _quote(args: dict) -> dict:
    symbols = _symbol_list(args, QUOTE_MAX, "quote", required=True)
    with _warehouse() as warehouse:
        rows = {row.get("symbol"): row for row in warehouse.screen_rows_for(symbols, QUOTE_FIELDS)}  # the asked rows only, not the whole market
    found = [{field: _iso(rows[symbol].get(field)) for field in QUOTE_FIELDS} for symbol in symbols if symbol in rows]
    missing = [symbol for symbol in symbols if symbol not in rows]
    if not found:
        return fail(f"unknown symbol: {', '.join(missing)}", _search_hint(missing[0]))
    return ok({"rows": found, "not_found": missing, "price_note": PRICE_NOTE})


def _search_text(args: dict) -> str:
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("search text must be a non-empty string")
    text = text.strip()
    if len(text) > SEARCH_TEXT_MAX:
        raise ValueError(f"search text is longer than {SEARCH_TEXT_MAX} characters")
    return text


def _search(args: dict) -> dict:
    """Look a name, ticker or ISIN up in the instrument index.

    ``python -m athena.cli`` builds its index from freshly downloaded NSE master lists and a
    model router, which needs the network and keys. This builds the same ``InstrumentIndex``
    and ``InstrumentResolver`` from the universe table the nightly build saved from those
    same lists, and gives the resolver no model, so a vague query lists candidates and is
    never settled by a guess.
    """
    from athena.resolver import Ambiguity

    text = _search_text(args)
    with _warehouse() as warehouse:
        universe = warehouse.universe()
    try:
        found = _resolver(universe).resolve(text, list_relatives=True)
    except UnknownInstrument:
        return ok([])
    candidates = found.candidates if isinstance(found, Ambiguity) else [found]  # an Ambiguity lists them; a Resolution is one
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for candidate in candidates:
        symbol = candidate.identifier
        if symbol in seen:
            continue
        seen.add(symbol)
        out.append({"symbol": symbol, "name": candidate.name, "exchange": EXCHANGE})
        if len(out) == SEARCH_LIMIT:
            break
    return ok(out)


_SYMBOL = Param("symbol", str, "ticker, for example SBIN")
_BASIS = Param("basis", str, "consolidated or standalone statements", required=False, default=BASES[0], choices=BASES)

register(
    Tool(
        name="fundamentals",
        summary="Key figures, quarters, annual statements, ratios and growth for one company, from the stored filings",
        params=(_SYMBOL, _BASIS),
        run=_guarded(_fundamentals),
        read_only=True,
        cache_sources=("fundamentals", "warehouse"),
    )
)
register(
    Tool(
        name="valuation",
        summary="Low, base and high value per share for one company, with the assumptions behind them",
        params=(_SYMBOL, _BASIS),
        run=_guarded(_valuation),
        read_only=True,
        cache_sources=("fundamentals", "reference", "warehouse"),
    )
)
register(
    Tool(
        name="verdict",
        summary="The stored verdict for one company; --fresh makes a new one with the models and spends model calls",
        params=(_SYMBOL, Param("fresh", bool, "make a new verdict now (spends model calls)", required=False)),
        run=_guarded(lambda args: rated(_verdict(args))),
        read_only=False,  # --fresh writes the new verdict and spends model calls
        calls_model=True,
    )
)
register(
    Tool(
        name="research",
        summary="Fundamentals, valuation and the stored verdict for one company in one answer; a part that fails is reported, not hidden",
        params=(_SYMBOL,),
        run=_guarded(lambda args: rated(_research(args))),
        read_only=True,
        cache_sources=("fundamentals", "reference", "warehouse"),
    )
)
register(
    Tool(
        name="analyse",
        summary="A fresh analysis with the models; spends model calls",
        params=(_SYMBOL,),
        run=_guarded(lambda args: rated(_analyse(args))),
        read_only=False,  # it writes run logs
        calls_model=True,
    )
)
register(
    Tool(
        name="screen",
        summary="The stored screen rows for every stock, or only the given kinds (stock, etf, ...) or symbols, optionally sorted by a column and limited",
        params=(
            Param("kinds", str, "only these kinds, for example stock etf", required=False, many=True),
            Param("symbols", str, f"only these tickers (at most {SCREEN_SYMBOLS_MAX})", required=False, many=True),
            Param("sort", str, "order the rows by this numeric column; rows without a figure come last", required=False, choices=SCREEN_SORT_COLUMNS),
            Param("descending", bool, "largest first when sorting (the default)", required=False, default=True),
            Param("limit", int, f"keep only the first rows, 1 to {SCREEN_LIMIT_MAX}", required=False),
        ),
        run=_guarded(_screen),
        read_only=True,
        cache_sources=("warehouse",),
    )
)
register(
    Tool(
        name="quote",
        summary=f"The last stored daily close, its day and recent returns for 1 to {QUOTE_MAX} tickers; not a live price",
        params=(Param("symbols", str, f"tickers, for example SBIN TCS (1 to {QUOTE_MAX})", many=True),),
        run=_guarded(_quote),
        read_only=True,
        cache_sources=("warehouse",),
    )
)
register(
    Tool(
        name="search",
        summary="Find a ticker from part of a name, a ticker or an ISIN (up to 10 candidates)",
        params=(Param("text", str, f"what to look for, at most {SEARCH_TEXT_MAX} characters"),),
        run=_guarded(_search),
        read_only=True,
        cache_sources=("warehouse",),
    )
)
