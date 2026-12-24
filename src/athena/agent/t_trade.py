"""The brokers status and paper trade tools.

They drive the same order desk as ``python -m athena.brokers`` (``athena.brokers.cli._desk``),
so every limit, the kill switch and the audit log apply unchanged. What a tool can do is
narrower than the console:

- In paper mode ``trade_preview`` gives the one-time token, so ``trade_confirm`` can follow. It needs the
  dashboard on port 8700, the only source of a live price, and says so, with the command that starts it,
  when the dashboard is not running.
- In live mode the token is never returned and ``trade_confirm`` and ``trade_cancel`` refuse without building a
  desk or logging in to a broker: a real order is typed back at a console by a person, and a person cancels it there.
  ``trade_kill`` only writes the kill switch and its audit line then, or when the limits cannot be read, and cancels
  no order: no tool reaches a real one.
- ``brokers_portfolio`` reads the configured broker with ``funds()`` and ``holdings()`` only, builds no desk and can place nothing.
- Nothing here resumes trading, pins the limits file, resolves an unknown send or settles.
  Those stay at the console.
"""
from __future__ import annotations

import dataclasses
import functools
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from athena.agent import t_research, t_status
from athena.agent.envelope import fail, ok
from athena.agent.tools import Param, Tool, clean_symbol, redact, register
from athena.brokers import audit, human, registry, safety
from athena.brokers.desk import BrokerError, Refused
from athena.brokers.lock import LockTimeout, exclusive
from athena.brokers.model import Funds, OrderError, OrderRequest, strip_series
from athena.contracts import AthenaError
from athena.llm.envfile import DEFAULT_ENV_FILE, PROJECT_ROOT

LIVE_MODE = "live_delivery"
PAPER_MODE = "paper"
# What a person really does: the desk shows the token only to the person who ran the preview, so the preview is run again at the console.
CONFIRM_AT_CONSOLE = "a person runs python -m athena.brokers preview SYMBOL SIDE QTY PRICE --reason ... at a console and confirms there"
REAL_ORDERS_AT_CONSOLE = "real orders are confirmed by a person at a console"
CANCEL_AT_CONSOLE_HINT = "a person runs python -m athena.brokers cancel ORDER_ID at a console, or python -m athena.brokers kill there switches trading off and cancels every open order"
REAL_ORDERS_AT_CONSOLE_CANCEL = "real orders are cancelled by a person at a console"
# What `trade_kill` says when it has written the switch and left the orders alone
ORDERS_LEFT_OPEN = "no open order was cancelled, and an order already being sent may still go through; a person runs python -m athena.brokers kill at a console to cancel them"
TOKEN_MAX = 200
ORDER_ID_MAX = 100
IST = timezone(timedelta(hours=5, minutes=30))
# What says a broker's answer is a refusal of the login (an expired or invalid token or session), as against any other failure. A login that itself failed is not one: logging in again at once would not mend it.
_AUTH_ERROR = re.compile(r"token|session|unauthori[sz]ed|authenticat|not logged in|AG800\d", re.IGNORECASE)
_LOGIN_FAILED = re.compile(r"login failed|login gave no token", re.IGNORECASE)
LOGIN_WAIT = timedelta(minutes=15)  # after a failed login: repeated wrong-PIN logins can lock the broker account
RECORD_DIR = PROJECT_ROOT / ".athena" / "broker"  # the record of a login, shared by the helper, the command and the MCP server
DEFAULT_EXCHANGE = "NSE"
DASHBOARD_PORT = t_status.DEFAULT_PORT  # the one port ``athena.brokers.quotes`` reads quotes from
NO_PRICE_TEXT = "no live price"  # how ``athena.brokers.safety.check`` words the finding when there is no quote


def _limits() -> safety.Limits:
    """The limits file as it is now. A seam the tests replace."""
    return safety.load_limits()


def _desk() -> tuple[Any, Any]:
    """The console's own desk and broker; never a second one. A seam the tests replace."""
    from athena.brokers.cli import _desk as console_desk  # slow to import, so only when a desk is needed

    return console_desk()


def _build_live(name: str) -> Any:
    """The adapter for a configured broker. It only logs in and reads. A seam the tests replace."""
    from athena.brokers import live  # the live package is slow to import

    return live.build(name)


@dataclasses.dataclass
class _Kept:
    """An adapter kept from one refresh to the next."""

    day: date  # the India-time day it was built
    adapter: Any
    stamp: int | None  # the settings file's modification time just before it was built
    logged_in: bool = False  # its first call that needed the token answered


class _LoginHeld(AthenaError):
    """No login is made now; the text says why."""


_LIVE: dict[str, _Kept] = {}  # by broker name: the helper process stays warm, so an adapter keeps its token from one refresh to the next


def _today() -> date:
    """The India-time day. A seam the tests replace."""
    return datetime.now(IST).date()


def _now() -> datetime:
    """The India time now. A seam the tests replace."""
    return datetime.now(IST)


def _settings_mtime() -> int | None:
    """The settings file's modification time, or None when it cannot be had. The file is only stat-ed, never read. A seam the tests replace."""
    try:
        return DEFAULT_ENV_FILE.stat().st_mtime_ns
    except OSError:
        return None


def _record_path(name: str) -> Any:
    return RECORD_DIR / f"login-{name}.json"


def _read_record(name: str) -> tuple[datetime, Any, str] | None:
    """(time, settings stamp, redacted error) of a login that did not succeed; None when there is no record or it cannot be read."""
    try:
        data = json.loads(_record_path(name).read_text(encoding="utf-8"))
        at = datetime.fromisoformat(data["at"])
        if at.tzinfo is None:
            return None
        return at.astimezone(IST), data["stamp"], str(data.get("error") or "")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_record(name: str, stamp: int | None, error: str = "") -> None:
    """Replace the record in one step, so another process never reads half of it. It holds no setting and no unredacted text."""
    path = _record_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    partial.write_text(json.dumps({"broker": name, "stamp": stamp, "at": _now().isoformat(), "error": error}), encoding="utf-8")
    os.replace(partial, path)


def _clear_record(name: str) -> None:
    try:
        _record_path(name).unlink(missing_ok=True)
    except OSError:  # it stays and, for a new adapter, is waited out: the safe side
        pass


def _claim_login(name: str, stamp: int | None) -> None:
    """Record the login about to be made, before it is made: a process killed during it leaves the record behind.

    Raises ``_LoginHeld`` when a login made with the same settings in the last ``LOGIN_WAIT`` did not succeed (or has not
    finished), and when the record cannot be written.
    """
    try:
        with exclusive(_record_path(name).with_suffix(".lock")):  # two processes must not both find no record
            record = _read_record(name)
            if record is not None:
                at, recorded_stamp, error = record
                if recorded_stamp == stamp and abs(_now() - at) < LOGIN_WAIT:
                    raise _LoginHeld(f"{error or 'a login was started and has not finished'}; not tried again before {at + LOGIN_WAIT:%H:%M} India time, or sooner if the settings file is changed")
            _write_record(name, stamp)
    except (OSError, LockTimeout) as exc:
        raise _LoginHeld(f"no login is made: its record cannot be written ({type(exc).__name__}) in .athena/broker") from None


def _error_text(exc: Exception) -> str:
    return redact(str(exc) or type(exc).__name__)


def _is_auth_error(exc: Exception) -> bool:
    """Did the broker refuse the token or the session (HTTP 401 or 403, or an answer that says so)? Only then is the login done again."""
    from athena.brokers.live.base import BrokerApiError  # the live package is slow to import

    if not isinstance(exc, BrokerApiError):
        return False
    text = str(exc)
    return not _LOGIN_FAILED.search(text) and (exc.status in (401, 403) or bool(_AUTH_ERROR.search(text)))


def _is_login_failure(exc: Exception) -> bool:
    """Did the login itself fail (a wrong PIN or code, or no answer to the login)?"""
    from athena.brokers.live.base import BrokerApiError  # the live package is slow to import

    return isinstance(exc, BrokerApiError) and bool(_LOGIN_FAILED.search(str(exc)))


def _paper_broker() -> Any:
    """The paper book, built the way the console's own desk builds it. A seam the tests replace."""
    from athena.brokers.paper import PaperBroker
    from athena.brokers.quotes import terminal_quote

    return PaperBroker(terminal_quote)


def _screen_rows() -> list[dict]:
    """The stored screen rows, which hold each stock's last daily close and the day it is from. A seam the tests replace."""
    with t_research._warehouse() as warehouse:
        return warehouse.screen_rows()


def _known_failure(exc: Exception) -> dict | None:
    """The failure for an error the desk or a broker raises on purpose, or None for anything else."""
    from athena.brokers.live.base import BrokerApiError  # the live package is slow to import

    text = redact(str(exc))
    if isinstance(exc, Refused):
        return fail(text, "the desk will not send this; the limits are changed by a person in .athena/broker.json, not by a tool")
    if isinstance(exc, (BrokerError, BrokerApiError)):
        return fail(text, "the broker failed; look at `athena trade orders` before trying again")
    if isinstance(exc, OrderError):
        return fail(text, "check the symbol, side, quantity and price")
    if isinstance(exc, safety.LimitsError):
        return fail(text, "the limits file .athena/broker.json is missing or not valid; a person fixes it")
    return None


def _guarded(run: Callable[[dict], dict]) -> Callable[[dict], dict]:
    """Turn the errors the desk and brokers raise on purpose into failures with redacted text."""

    @functools.wraps(run)
    def wrapped(args: dict) -> dict:
        try:
            return run(args)
        except Exception as exc:  # noqa: BLE001 - anything unexpected goes on to ``call``, which hides its text
            failure = _known_failure(exc)
            if failure is None:
                raise
            return failure

    return wrapped


def _text(args: dict, name: str, longest: int) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > longest:
        raise ValueError(f"{name} must be a short piece of text")
    return value.strip()


def _status(args: dict) -> dict:
    limits = _limits()
    live = limits.mode == LIVE_MODE
    # `broker` is the one orders go to: the configured one only in live mode, paper otherwise
    return ok({"mode": limits.mode, "broker": (limits.broker or "paper") if live else "paper", "configured_broker": limits.broker or "", "known": registry.describe()})


def _has_no_price_finding(view: Any) -> bool:
    """Did the desk say it found no live price (the ``price check`` rule, with the words ``safety.check`` uses for that)?"""
    items = getattr(getattr(view, "findings", None), "items", None) or []
    return any(rule == "price check" and not passed and str(text).startswith(NO_PRICE_TEXT) for rule, passed, text in items)


def _preview(args: dict) -> dict:
    reason, side = args.get("reason"), args.get("side")
    exchange = DEFAULT_EXCHANGE if args.get("exchange") is None else args.get("exchange")
    if not all(isinstance(value, str) for value in (reason, side, exchange)):
        raise ValueError("side, exchange and reason must be text")
    request = OrderRequest(  # checked before any desk is built
        clean_symbol(args.get("symbol")), side, args.get("quantity"), args.get("price"), exchange, reason=reason,
    )
    # The desk checks the limit price against a live quote, and a quote comes only from the dashboard's stream: say so now, not after a desk exists
    if not t_status._probe_dashboard(DASHBOARD_PORT):
        return fail(f"no live price: the dashboard on port {DASHBOARD_PORT} is not running", "athena dashboard start")
    limits = _limits()
    desk, _broker = _desk()
    view = desk.preview(request)
    if _has_no_price_finding(view):  # the dashboard answers, yet it holds no price for this symbol
        if t_research.symbol_is_unknown(request.symbol):
            return fail(f"unknown symbol: {request.symbol}", f"athena search {request.symbol}")
        return fail(
            f"no live price: the dashboard on port {DASHBOARD_PORT} has no live price for {request.symbol} (its feed is not live, or the market is closed)",
            "athena dashboard status; `athena dashboard start` starts it if it is not running",
        )
    live = LIVE_MODE in (limits.mode, getattr(view, "mode", None))  # either one saying live is enough
    token = getattr(view, "token", "") or ""
    lines = [str(line) for line in view.lines()]
    if live:
        if token:  # a line that carries the token says what a person does instead
            lines = [CONFIRM_AT_CONSOLE if token in line else line for line in lines]
        data = {"ok_to_send": bool(view.ok), "lines": lines, "token": None, "mode": LIVE_MODE, "confirm": CONFIRM_AT_CONSOLE}
    else:
        data = {"ok_to_send": bool(view.ok), "lines": lines, "token": token or None, "mode": limits.mode}
    return ok(data)


def _confirm(args: dict) -> dict:
    token = _text(args, "token", TOKEN_MAX)
    if _limits().mode == LIVE_MODE:  # decided before a desk exists, so no broker is built or logged in to
        return fail(REAL_ORDERS_AT_CONSOLE, CONFIRM_AT_CONSOLE)
    desk, broker = _desk()
    # `_desk` reads the limits again: a switch to live between the two reads must not reach `confirm`.
    if not _is_paper(desk, broker):
        return fail(REAL_ORDERS_AT_CONSOLE, CONFIRM_AT_CONSOLE)
    return ok(desk.confirm(token).to_dict())


def _is_paper(desk: Any, broker: Any) -> bool:
    """Closed unless both say paper outright: a desk with no limits, or a broker that does not say ``live`` is False, is not paper."""
    paper_desk = getattr(getattr(desk, "limits", None), "mode", None) == PAPER_MODE
    return paper_desk and getattr(broker, "live", None) is False


def _book(args: dict) -> dict:
    _desk_, broker = _desk()
    return ok(_book_view(broker))


def _funds_view(funds: Funds) -> dict:
    return {"cash": funds.cash, "reserved": funds.reserved, "available": funds.available}


def _book_view(broker: Any) -> dict:
    """Funds and holdings of a broker, read with ``funds()`` and ``holdings()`` only."""
    return _view(broker.funds(), broker.holdings())


def _view(funds: Funds, holdings: list) -> dict:
    return {"funds": _funds_view(funds), "holdings": [dataclasses.asdict(holding) for holding in holdings]}


def _start_wait(name: str, stamp: int | None, exc: Exception) -> None:
    """Drop the adapter, which holds the settings it was built with, and record the failure so no process tries again for ``LOGIN_WAIT``."""
    from athena.brokers.live.base import BrokerApiError  # the live package is slow to import

    _LIVE.pop(name, None)
    known = (BrokerApiError, BrokerError, safety.LimitsError, AthenaError, OSError)
    # the text of anything unexpected is not shown anywhere, so it is not kept either
    text = _error_text(exc) if isinstance(exc, known) else type(exc).__name__
    try:
        _write_record(name, stamp, text)
    except OSError:  # the record written before the attempt stands; without one, the next login cannot write its own and is not made
        pass


def _read_kept(name: str, fresh: bool = False) -> dict:
    """One read through the kept adapter, or through a new one when there is none, its day is over, or ``fresh`` asks for it. A failed login starts the wait."""
    stamp, today = _settings_mtime(), _today()  # the stamp is taken before the login, so a change made while it runs is seen
    kept = None if fresh else _LIVE.get(name)
    if kept is not None and kept.day != today:
        kept = None
    new = kept is None
    if new:
        _LIVE.pop(name, None)
        _claim_login(name, stamp)
    try:
        if kept is None:
            kept = _LIVE[name] = _Kept(today, _build_live(name), stamp)
        funds = kept.adapter.funds()
        if not kept.logged_in:  # the token was asked for and accepted: the login is done, whatever happens next
            kept.logged_in = True
            _clear_record(name)
        view = _view(funds, kept.adapter.holdings())
    except Exception as exc:  # noqa: BLE001 - only looked at here, always raised again
        refused = _is_auth_error(exc)
        if refused and not fresh:
            if new:
                _clear_record(name)  # this call's own record: one new login is allowed
            raise
        if refused or kept is None or not kept.logged_in or _is_login_failure(exc):
            _start_wait(name, kept.stamp if kept else stamp, exc)
        raise
    return view


def _read_live(name: str) -> dict:
    """The kept adapter's book. When the broker refuses the token, one new adapter (one new login) reads it again; any other failure is raised as it is."""
    try:
        return _read_kept(name)
    except Exception as exc:  # noqa: BLE001 - anything but a refused token goes on as it is
        if not _is_auth_error(exc):
            raise
    return _read_kept(name, fresh=True)


def _real_book(name: str) -> dict:
    """The configured broker's book, or ``{"name", "error"}`` when it cannot be read: a failed login is a state, never an empty book."""
    from athena.brokers.live.base import BrokerApiError  # the live package is slow to import

    try:
        return {"name": name, **_read_live(name)}
    except (BrokerApiError, BrokerError, safety.LimitsError, AthenaError, OSError) as exc:
        return {"name": name, "error": _error_text(exc)}


def _close_of(row: dict) -> dict | None:
    close, day = row.get("close"), row.get("data_as_of")
    if isinstance(close, bool) or not isinstance(close, (int, float)) or not 0 < close < float("inf") or day is None:
        return None
    return {"close": float(close), "date": (day.isoformat() if hasattr(day, "isoformat") else str(day))[:10]}


def _closes(symbols: set[str]) -> dict:
    """The stored daily close of each symbol that has a usable one, as the terminal reads it; empty when the warehouse cannot be read."""
    if not symbols:
        return {}
    try:
        rows = _screen_rows()
    except Exception:  # noqa: BLE001 - the closes are an addition to the books: whatever stops them from being read, the books are still returned
        return {}
    stored = {}
    for row in rows:
        symbol = row.get("symbol")
        if isinstance(symbol, str) and (close := _close_of(row)) is not None:
            stored[symbol] = close
    found = {}
    for symbol in symbols:
        if symbol in stored:
            found[symbol] = stored[symbol]
        elif (bare := strip_series(symbol)) != symbol and bare in stored:  # a broker may name a holding SBIN-EQ: the series list is the one the Angel One adapter uses
            found[symbol] = stored[bare]  # keyed by the holding's own symbol
    return found


def _portfolio(args: dict) -> dict:
    limits = _limits()
    try:  # first: a paper book that cannot be read costs no broker login, and no good broker read is thrown away after it
        paper = _book_view(_paper_broker())
    except Exception as exc:  # noqa: BLE001 - said in words here, because ``call`` hides the text of anything unexpected
        return fail(f"the paper book could not be read: {redact(str(exc) or type(exc).__name__)}", "the broker was not asked; look at .athena/broker/paper.json")
    broker = _real_book(limits.broker) if limits.broker else None  # read in paper mode too: the owner may hold real shares
    held = {h["symbol"] for book in (broker, paper) if book for h in book.get("holdings", [])}
    return ok({"mode": limits.mode, "broker": broker, "paper": paper, "closes": _closes(held)})


def _orders(args: dict) -> dict:
    _desk_, broker = _desk()
    return ok([order.to_dict() for order in broker.orders()])


def _cancel(args: dict) -> dict:
    order_id = _text(args, "order_id", ORDER_ID_MAX)
    if _limits().mode == LIVE_MODE:  # decided before a desk exists, so no broker is built or logged in to
        return fail(REAL_ORDERS_AT_CONSOLE_CANCEL, CANCEL_AT_CONSOLE_HINT)
    desk, broker = _desk()
    if not _is_paper(desk, broker):  # as in `_confirm`
        return fail(REAL_ORDERS_AT_CONSOLE_CANCEL, CANCEL_AT_CONSOLE_HINT)
    try:
        return ok(desk.cancel(order_id).to_dict())
    except LockTimeout:
        return fail("the order book is busy with another run, so nothing was cancelled", "try again in a moment")


def _switch_off_without_a_desk(cause: Exception) -> dict:
    """Write the kill file by hand: in live mode, when the limits cannot be read, or when the desk could not be built.

    The kill switch is only a file, and every order the desk would place is refused while it exists, so the switch can be
    set without a desk. No open order is cancelled this way, and the answer says so.
    """
    reason = redact(str(cause) or type(cause).__name__)
    try:
        safety.KILL_PATH.parent.mkdir(parents=True, exist_ok=True)
        safety.KILL_PATH.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")  # as `Desk.kill` writes it
    except Exception:  # noqa: BLE001 - not even the file could be written: nothing was switched off, and that must be said
        return fail(f"the kill switch was NOT set: {reason}", "run python -m athena.brokers kill at a console")
    return ok({"switched_off": True, "open_orders_cancelled": False, "reason": reason})


def _audit_unswept_kill(why: str) -> str | None:
    """Write the desk's ``kill`` line for a switch set without one: signed, saying no order was cancelled. Returns why it was not written, or None."""
    try:
        key = human.audit_key()
        if key is None:  # an unsigned line after signed ones makes the whole log fail to verify, so none is written
            return "the key that signs it cannot be read"
        audit.AuditLog(audit.AUDIT_PATH, key=key).append("kill", cancelled=[], orders_cancelled=False, why=why)
    except Exception as exc:  # noqa: BLE001 - whatever the reason: the switch is already set, and the answer says the line is missing
        return type(exc).__name__
    return None


def _switch_off_leaving_orders(cause: Exception) -> dict:
    """Live mode, or limits that cannot be read: the switch, then its audit line. Nothing here builds a desk or reaches a broker."""
    result = _switch_off_without_a_desk(cause)
    if result["ok"]:  # the switch is set first, so nothing about the log can stop it
        problem = _audit_unswept_kill(result["data"]["reason"])
        if problem:
            result["data"]["audit_warning"] = f"the switch is on, but this was NOT written to the audit log: {problem}"
    return result


def _kill(args: dict) -> dict:
    """Switch trading off. Only the paper desk also cancels: a real order is cancelled by a person at a console."""
    left_live = AthenaError(f"{REAL_ORDERS_AT_CONSOLE_CANCEL}: {ORDERS_LEFT_OPEN}")
    try:
        mode = _limits().mode
    except Exception as exc:  # noqa: BLE001 - a mode that cannot be read is not taken for paper
        unread = redact(str(exc) or type(exc).__name__)
        return _switch_off_leaving_orders(AthenaError(f"the limits cannot be read, so {ORDERS_LEFT_OPEN}, or in the broker's own app if that command refuses too ({unread})"))
    if mode != PAPER_MODE:  # decided before a desk exists, so no broker is built or logged in to
        return _switch_off_leaving_orders(left_live)
    try:
        desk, broker = _desk()
    except Exception as exc:  # noqa: BLE001 - whatever the reason, the switch is set by hand; if that fails too it is said not to be set
        return _switch_off_without_a_desk(exc)
    if not _is_paper(desk, broker):  # `_desk` reads the limits again: a switch to live between the two reads must not reach `kill`
        return _switch_off_leaving_orders(left_live)
    try:
        report = desk.kill()  # the same call as `python -m athena.brokers kill`
    except BrokerError as exc:  # the switch is written first, so trading is off even when the sweep could not finish
        return fail(redact(str(exc)), "trading is switched off; look at the broker's own order list, then a person clears any unknown send at a console")
    return ok(
        {
            "message": report.message(),
            "cancelled": list(report),
            "filled_in_transit": list(report.filled_in_transit),
            "filled_during_cancel": list(report.filled_during_cancel),
            "partial": list(report.partial),
            "unresolved": list(report.unresolved),
            "failed": list(report.failed),
            "in_transit": bool(report.in_transit),
        }
    )


register(
    Tool(
        name="brokers_status",
        summary="The trading mode (paper or live), the broker in use and the brokers Athena knows",
        params=(),
        run=_guarded(_status),
        read_only=True,
    )
)
register(
    Tool(
        name="brokers_portfolio",
        summary="Funds and holdings of the configured broker (read only) and of the paper book, with each holding's stored daily close",
        params=(),
        run=_guarded(_portfolio),
        read_only=True,
    )
)
register(
    Tool(
        name="trade_preview",
        summary=(
            "Check an order against every limit and, in paper mode, get the one-time token that trade_confirm needs. "
            "It needs the dashboard running, for the live price. In live mode no token is returned: a person confirms at a console"
        ),
        params=(
            Param("symbol", str, "ticker, for example SBIN"),
            Param("side", str, "BUY or SELL", choices=("BUY", "SELL")),
            Param("quantity", int, "number of shares, a whole number above zero"),
            Param("price", float, "limit price in rupees (market orders are not allowed)"),
            Param("reason", str, "why, in your own words; kept in the audit log"),
            Param("exchange", str, "NSE or BSE", required=False, default=DEFAULT_EXCHANGE),
        ),
        run=_guarded(_preview),
        read_only=False,  # it writes a one-time token and an audit line
    )
)
register(
    Tool(
        name="trade_confirm",
        summary="Send the previewed order with its token (paper only; a real order is confirmed by a person at a console)",
        params=(Param("token", str, "the token trade_preview returned"),),
        run=_guarded(_confirm),
        read_only=False,
    )
)
register(
    Tool(
        name="trade_book",
        summary="Funds and holdings at the broker in use",
        params=(),
        run=_guarded(_book),
        read_only=True,
    )
)
register(
    Tool(
        name="trade_orders",
        summary="The orders the broker in use knows",
        params=(),
        run=_guarded(_orders),
        read_only=True,
    )
)
register(
    Tool(
        name="trade_cancel",
        summary="Cancel one open paper order (in live mode a person cancels at a console)",
        params=(Param("order_id", str, "the order id, from `athena trade orders`"),),
        run=_guarded(_cancel),
        read_only=False,
    )
)
register(
    Tool(
        name="trade_kill",
        summary="Kill switch: switch trading off. Paper mode also cancels open paper orders; in live mode it cancels no order at the broker (a person runs python -m athena.brokers kill at a console)",
        params=(),
        run=_guarded(_kill),
        read_only=False,
    )
)
