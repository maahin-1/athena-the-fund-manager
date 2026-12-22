"""The analysts' statements from the exchange filings.

The fundamentals packet (`athena.metrics.fundamentals`) is computed in code from a payload of statement lines by year and quarter. The payload used to be Yahoo's
only; this module builds the same shape from the filings held in the fundamentals store, with the share count chosen from every filing's own record, so the
valuation, quality and earnings analysts read the exchange's figures. A line the filings do not give is left out (the packet then lists the figure as missing
with its reason); nothing is filled in."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from athena.fundamentals import history, ratios
from athena.fundamentals.lines import BANK, FINANCE, INSURER
from athena.fundamentals.store import DEFAULT_PATH, FundamentalsStore, open_read

SOURCE = "computed from NSE XBRL results filings (INR)"
LENDER_LAYOUTS = (BANK, FINANCE, INSURER)
FINANCIAL_SECTOR = "Financial Services"

# packet line name <- the stored income line (a lender's revenue is its total income when the filing gives it)
INCOME_LINES = (("Net Income", "net_profit"), ("Diluted EPS", "eps"), ("Operating Income", "operating_profit"), ("Interest Expense", "interest"))


def _iso(day: date) -> str:
    return day.isoformat()


def _put(into: dict[str, dict[str, float]], name: str, day: date, value: float | None) -> None:
    if value is not None:
        into.setdefault(name, {})[_iso(day)] = float(value)


def _income(rows: Mapping[date, Mapping[str, float]], lender: bool) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for day, got in rows.items():
        _put(out, "Total Revenue", day, got.get("total_income") if lender and got.get("total_income") is not None else got.get("sales"))
        for name, key in INCOME_LINES:
            _put(out, name, day, got.get(key))
        if "pbt" in got and "interest" in got:
            _put(out, "EBIT", day, got["pbt"] + got["interest"])
    return out


def _balance(rows: Mapping[date, Mapping[str, float]], year_ends: set[date]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for day, got in rows.items():
        if day not in year_ends:  # half-year balance sheets are not fiscal-year ones
            continue
        if "equity_capital" in got and "reserves" in got:
            _put(out, "Stockholders Equity", day, got["equity_capital"] + got["reserves"])
        _put(out, "Total Debt", day, got.get("borrowings"))
        _put(out, "Current Assets", day, got.get("current_assets"))
        _put(out, "Current Liabilities", day, got.get("current_liabilities"))
        _put(out, "Total Assets", day, got.get("total_assets"))
    return out


def _cashflow(cash: Mapping[date, Mapping[str, float]], fy: Mapping[date, Mapping[str, float]]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for day, got in cash.items():
        _put(out, "Operating Cash Flow", day, got.get("cfo"))
        _put(out, "Capital Expenditure", day, got.get("capex"))
        _put(out, "Depreciation And Amortization", day, fy.get(day, {}).get("depreciation"))
    return out


def payload_from_store(
    store: FundamentalsStore, symbol: str, basis: str | None = None, table: Mapping[str, tuple[history.Predecessor, ...]] | None = None
) -> tuple[dict[str, Any], datetime] | None:
    """`(payload, when the store last read the exchange for the company)` for the packet builder, or None when the store holds no income statement for the symbol.

    The basis is consolidated when the company files one, else the first it has. A renamed company's earlier symbols are read through `history`. The share count
    is the one the store chose (`athena.fundamentals.shares`); `currentPrice` is left out, so the packet does not cross-check against a price it was not given."""
    held = store.bases(symbol)
    if not held:
        return None
    basis = basis if basis in held else "consolidated" if "consolidated" in held else held[0]
    table = history.PREDECESSORS if table is None else table
    income = history.lines(store, symbol, basis, "income", table)
    if not income:
        return None
    company = store.company(symbol) or {}
    layout = company.get("layout") or "indas"
    lender = layout in LENDER_LAYOUTS
    fy, quarters = ratios.annual(income), ratios.quarterly(income)
    balance = {end: got for (_, end), got in history.lines(store, symbol, basis, "balance", table).items()}
    cash = ratios.annual(history.lines(store, symbol, basis, "cashflow", table))
    info: dict[str, Any] = {"financialCurrency": "INR"}
    if lender:
        info["sector"] = FINANCIAL_SECTOR
    if company.get("shares"):
        info["sharesOutstanding"] = float(company["shares"])
    payload = {
        "info": info,
        "annual": {"income": _income(fy, lender), "balance": _balance(balance, set(fy)), "cashflow": _cashflow(cash, fy)},
        "quarterly": {"income": _income(quarters, lender)},
        "earnings_dates": [],
        "filing_dates": {end.isoformat(): filed.isoformat() for end, filed in store.filing_dates(symbol).items()},
        "source": SOURCE,
        "quality_flags": [] if company.get("shares") else ["no share count is held, so per-share figures and the market value are missing"],
    }
    read = company.get("updated") or store.last_filed(symbol, basis) or datetime.min
    return payload, read if read.tzinfo else read.replace(tzinfo=timezone.utc)


class PacketFilings:
    """The filings for the packet step: `with packet_filings() as find:` opens the fundamentals store once, read-only, for the whole step and gives `find(symbol)`, which reads the
    statements of one company from that connection. The store's waits (`open_read`: five tries, 0.4 s apart) are paid once, not once per symbol; a store that stays busy leaves
    `find` giving None for every symbol, so the packets use the warehouse's own statements for this run, and `note` says so. Calling the object itself reads one symbol on a
    connection of its own (the older use)."""

    def __init__(self, path: str | Path, sleep: Callable[[float], None] | None = None):
        self.path, self._sleep = path, sleep
        self.note = ""
        self._unread = 0
        self._cm: Any = None
        self._store: FundamentalsStore | None = None

    def _open(self) -> Any:
        return open_read(self.path) if self._sleep is None else open_read(self.path, sleep=self._sleep)

    def __call__(self, symbol: str) -> tuple[dict[str, Any], datetime] | None:
        try:
            with self._open() as store:
                return payload_from_store(store, symbol)
        except Exception:
            return None

    def _find(self, symbol: str) -> tuple[dict[str, Any], datetime] | None:
        if self._store is None:
            return None
        try:
            return payload_from_store(self._store, symbol)
        except Exception:  # one company's odd rows must not stop the market's packets
            self._unread += 1
            return None

    def __enter__(self) -> Callable[[str], tuple[dict[str, Any], datetime] | None]:
        self.note, self._unread = "", 0
        try:
            self._cm = self._open()
            self._store = self._cm.__enter__()
        except Exception as exc:  # busy or unreadable: this run reads no filings
            self._cm = self._store = None
            self.note = f"the fundamentals store could not be opened ({type(exc).__name__}); every stock uses the statements the warehouse holds this run"
        return self._find

    def __exit__(self, *exc: Any) -> None:
        if self._unread and not self.note:
            self.note = f"the filings of {self._unread} stocks could not be read; they used the statements the warehouse holds"
        if self._cm is not None:
            self._cm.__exit__(*exc)
        self._cm = self._store = None


def packet_filings(path: str | Path = DEFAULT_PATH, sleep: Callable[[float], None] | None = None) -> PacketFilings | None:
    """The filings for `build_packets` (see `PacketFilings`), or None when there is no store yet."""
    if not Path(path).exists():
        return None
    return PacketFilings(path, sleep)
