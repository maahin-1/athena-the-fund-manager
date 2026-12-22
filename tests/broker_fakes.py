"""Scripted fake transports for the five live broker adapters, each answering in its broker's documented shape.

Nothing here touches the network, a settings file, a real login or a real account. Every credential is a made-up string; the contract
suite (`tests/test_broker_contract.py`) searches the text of every error for them. The shapes are the ones the adapters' own sources
cite (and `tests/test_broker_*.py` already use), with the documentation page of each in a comment; where a shape could not be
confirmed from a page, the comment says so. They were NOT re-read from the broker's pages for this file: that is the later
documentation check, and a difference found there is a finding, not coverage.

    script = Script(funds=profile.funds_reply(9000.0), place=[profile.refusal_reply("no"), profile.place_reply("ID1")])
    broker = fake_broker("zerodha", script, tmp_path)

A `Script` entry is a reply `(status, body)`, an exception (raised by the transport), a callable `(Call) -> entry`, or a list of
those (consumed in order, the last one repeating).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from importlib import import_module
from pathlib import Path
from typing import Any

from athena.brokers.live import ADAPTERS
from athena.brokers.live.base import LiveBroker

ORDER_ID = "2610260001"
SYMBOL = "SBIN"
NOW = datetime(2026, 10, 26, 4, 30, tzinfo=timezone.utc)  # Monday 10:00 in India
KINDS = ("funds", "holdings", "orders", "place", "cancel")
SENSITIVE_HEADERS = ("authorization", "x-checksum", "x-sessiontoken", "x-privatekey", "x-appkey")


@dataclass
class Script:
    """What the broker answers to each of the five calls."""

    funds: Any = None
    holdings: Any = None
    orders: Any = None
    place: Any = None
    cancel: Any = None


@dataclass
class Call:
    kind: str
    method: str
    url: str
    headers: dict[str, str]
    params: Any
    json: Any
    data: Any
    transport: "FakeTransport"

    def sent(self) -> dict[str, Any]:
        """The body the adapter sent, as a dict (JSON body, signed JSON string or form fields)."""
        if isinstance(self.json, dict):
            return self.json
        if isinstance(self.data, str):
            return json.loads(self.data)
        if isinstance(self.data, dict):
            return self.data
        return {}


class FakeTransport:
    """transport(method, url, headers=, params=, json=, data=) -> (HTTP status, body); records every call."""

    def __init__(self, profile: "Profile", script: Script):
        self.profile, self.script, self.calls = profile, script, []
        self._used: dict[str, int] = {}

    def of(self, kind: str) -> list[Call]:
        return [c for c in self.calls if c.kind == kind]

    def count(self, kind: str) -> int:
        return len(self.of(kind))

    def __call__(self, method, url, headers=None, params=None, json=None, data=None):  # noqa: A002
        kind = self.profile.classify(method, url, data)
        call = Call(kind, method, url, dict(headers or {}), params, json, data, self)
        self.calls.append(call)
        fixed = self.profile.fixed(call)
        entry = fixed if fixed is not None else getattr(self.script, kind, None)
        if entry is None:
            raise AssertionError(f"the test scripted no reply for {kind}")
        return self._answer(kind, entry, call)

    def _answer(self, kind: str, entry: Any, call: Call) -> Any:
        if isinstance(entry, list):
            index = self._used.get(kind, 0)
            self._used[kind] = index + 1
            return self._answer(kind, entry[min(index, len(entry) - 1)], call)
        if isinstance(entry, BaseException):
            raise entry
        if callable(entry):
            return self._answer(kind, entry(call), call)
        return entry

    def secrets_sent(self) -> list[str]:
        """The values of every credential-bearing header the adapter sent (whole, and their last word)."""
        found = []
        for call in self.calls:
            for name, value in call.headers.items():
                if name.lower() in SENSITIVE_HEADERS and value:
                    found += [value, value.split()[-1], value.split(":")[-1]]
        return found


class Profile:
    """One broker: how to build its adapter over a fake transport, and how it words each answer."""

    key = ""
    settings: dict[str, str] = {}
    secrets: tuple[str, ...] = ()
    PLACE_KEYS: frozenset[str] = frozenset()
    NEUTRAL: dict[str, Any] = {}
    TIME = ""  # the broker's text for 10:05 on 26 October 2026, with no time zone
    RAW = {"open": "", "filled": "", "cancelled": "", "rejected": ""}
    REFUSAL_SETTLED = True  # True only where a page read on 2026-12-22 says a failure is an HTTP 4xx answer (see each profile's evidence note); False: not stated, so the adapter keeps the answer an unknown outcome
    HELP = ""  # the text the adapter's expired-token help must carry unaltered
    MAPS_SYMBOLS = False  # the adapter looks the symbol up locally (instrument file, scrip master) before it sends
    FOREIGN: dict[str, Any] = {}  # fields that make a row somebody's own order (intraday, market ...)
    DROP: tuple[str, ...] = ()  # fields a foreign row may lack

    # --- wiring ------------------------------------------------------------------------------------------------------------------------
    def build(self, transport: FakeTransport, tmp_path: Path) -> LiveBroker:
        raise NotImplementedError

    def classify(self, method: str, url: str, data: Any) -> str:
        raise NotImplementedError

    def fixed(self, call: Call) -> Any:
        """A reply the broker gives to a call the script does not cover (None: use the script)."""
        return None

    # --- shapes ------------------------------------------------------------------------------------------------------------------------
    def funds_reply(self, available: float) -> Any: raise NotImplementedError
    def holdings_reply(self) -> Any: raise NotImplementedError
    def order_row(self, status: str = "open", quantity: int = 5, filled: int = 0, price: float = 101.0, average: float = 0.0, order_id: str = ORDER_ID, tag: str = "c1", raw: str | None = None) -> dict[str, Any]: raise NotImplementedError
    def orders_reply(self, rows: list[dict[str, Any]]) -> Any: raise NotImplementedError
    def place_reply(self, order_id: str = ORDER_ID) -> Any: raise NotImplementedError
    def place_reply_without_id(self) -> Any: raise NotImplementedError
    def cancel_reply(self, order_id: str = ORDER_ID) -> Any: raise NotImplementedError
    def refusal_reply(self, message: str = "refused") -> Any: raise NotImplementedError  # an HTTP 4xx in the broker's error shape
    def expired_reply(self, message: str | None = None) -> Any: raise NotImplementedError

    def server_error_reply(self, message: str = "bad gateway") -> Any:
        return 502, f"<html><body>{message}</body></html>"  # not JSON: the transport hands the text back

    def foreign_row(self) -> dict[str, Any]:
        row = self.order_row(order_id="9999", raw="SOMETHING NEW")
        row.update(self.FOREIGN)
        for name in self.DROP:
            row.pop(name, None)
        return row

    # --- what the adapter sent -------------------------------------------------------------------------------------------------------
    def placed(self, call: Call) -> dict[str, Any]:
        """The order the adapter sent, in shared words: symbol, exchange, side, quantity, price, product, order_type, validity."""
        raise NotImplementedError

    def tag(self, call: Call) -> str:
        raise NotImplementedError

    def tag_ok(self, tag: str) -> bool:
        raise NotImplementedError

    def neutral(self, call: Call) -> dict[str, Any]:
        sent = call.sent()
        return {name: sent.get(name) for name in self.NEUTRAL}


# ---------------------------------------------------------------------------------------------------------------------------------------
# Angel One. SmartAPI REST: https://smartapi.angelone.in/docs (a JavaScript page) and the SDK https://github.com/angel-one/smartapi-python
# (SmartApi/smartConnect.py): answers are HTTP 200 {"status": bool, "message", "errorcode", "data"}; order book times carry no zone.
class AngelOne(Profile):
    key = "angelone"
    REFUSAL_SETTLED = False
    MAPS_SYMBOLS = True
    HELP = "session token expired or is invalid (it lapses every day)"
    JWT = "jwt-angel-3f9a1c.payload.sig77"
    settings = {"ANGEL_API_KEY": "AKey8821xy", "ANGEL_CLIENT_CODE": "CC77021", "ANGEL_PIN": "7391", "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP", "ANGEL_PUBLIC_IP": "203.0.113.5", "ANGEL_MAC_ADDRESS": "aa:bb:cc:dd:ee:ff"}
    secrets = ("AKey8821xy", "7391", "JBSWY3DPEHPK3PXP", JWT, "CC77021")
    PLACE_KEYS = frozenset({"variety", "tradingsymbol", "symboltoken", "transactiontype", "exchange", "ordertype", "producttype", "duration", "price", "squareoff", "stoploss", "quantity", "ordertag"})
    NEUTRAL = {"variety": "NORMAL", "squareoff": "0", "stoploss": "0"}
    TIME = "26-Oct-2026 10:05:07"
    RAW = {"open": "open", "filled": "complete", "cancelled": "cancelled", "rejected": "rejected"}
    FOREIGN = {"producttype": "INTRADAY", "ordertype": "MARKET", "price": None}
    DROP = ("filledshares", "orderid")
    SCRIPS = [{"token": "3045", "symbol": "SBIN-EQ", "exch_seg": "NSE", "instrumenttype": ""}, {"token": "500112", "symbol": "SBIN", "exch_seg": "BSE", "instrumenttype": ""}]
    _PATHS = {"getRMS": "funds", "getAllHolding": "holdings", "getOrderBook": "orders", "placeOrder": "place", "cancelOrder": "cancel"}

    def build(self, transport, tmp_path):
        from athena.brokers.live.angelone import AngelOneBroker

        return AngelOneBroker(dict(self.settings), transport, tmp_path, jwt_token=self.JWT, scrip_loader=lambda: self.SCRIPS)

    def classify(self, method, url, data):
        return self._PATHS[url.rsplit("/", 1)[1]]

    @staticmethod
    def _ok(data: Any) -> tuple[int, dict]:
        return 200, {"status": True, "message": "SUCCESS", "errorcode": "", "data": data}

    def funds_reply(self, available):
        return self._ok({"net": str(available), "availablecash": str(available), "utilisedpayout": "0"})

    def holdings_reply(self):
        return self._ok({"holdings": [{"tradingsymbol": "SBIN-EQ", "exchange": "NSE", "quantity": 10, "averageprice": 600.5}], "totalholding": {}})

    def order_row(self, status="open", quantity=5, filled=0, price=101.0, average=0.0, order_id=ORDER_ID, tag="c1", raw=None):
        return {"variety": "NORMAL", "ordertype": "LIMIT", "producttype": "DELIVERY", "duration": "DAY", "price": price, "quantity": str(quantity), "tradingsymbol": "SBIN-EQ", "transactiontype": "BUY",
                "exchange": "NSE", "averageprice": average, "filledshares": str(filled), "orderid": order_id, "text": "RMS:Margin Exceeds" if status == "rejected" else "",
                "orderstatus": raw if raw is not None else self.RAW[status], "updatetime": self.TIME, "ordertag": tag}

    def orders_reply(self, rows):
        return self._ok(rows)

    def place_reply(self, order_id=ORDER_ID):
        return self._ok({"script": "SBIN-EQ", "orderid": order_id, "uniqueorderid": "u-1"})

    def place_reply_without_id(self):
        return self._ok({"script": "SBIN-EQ"})

    def cancel_reply(self, order_id=ORDER_ID):
        return self._ok({"orderid": order_id})

    # Evidence per shape (read 2026-12-22): paths, headers, place and cancel bodies and `data.orderid`: the SDK source https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py (documented, SDK not docs site).
    # Funds, holdings and order-book field names, the status strings, the order row and the error body: ASSUMED (the docs site https://smartapi.angelone.in/docs could not be read); `ordertag` of 20 characters: a forum post.
    def refusal_reply(self, message="refused"):
        # HTTP 200 with status false, as the adapter's header says SmartAPI answers (https://smartapi.angelone.in/docs could not be read on 2026-12-22; the SDK
        # https://github.com/angel-one/smartapi-python logs a status-false answer and names no HTTP code; a forum thread shows "success": false for AG8001). NOT settled by documentation.
        return 200, {"status": False, "message": message, "errorcode": "AB1010", "data": None}

    def expired_reply(self, message=None):
        return 200, {"status": False, "message": message or "Invalid Token", "errorcode": "AG8001", "data": None}  # AG8001: invalid token (the code the Athena agent also treats as a refused login)

    def placed(self, call):
        b = call.sent()
        return {"symbol": b["tradingsymbol"].removesuffix("-EQ"), "exchange": b["exchange"], "side": b["transactiontype"], "quantity": int(b["quantity"]), "price": float(b["price"]),
                "product": "delivery" if b["producttype"] == "DELIVERY" else b["producttype"], "order_type": "limit" if b["ordertype"] == "LIMIT" else b["ordertype"], "validity": "day" if b["duration"] == "DAY" else b["duration"]}

    def tag(self, call):
        return call.sent()["ordertag"]

    def tag_ok(self, tag):
        return 0 < len(tag) <= 20  # SmartAPI forum post 17334 (a forum post, not the documentation): the ordertag is limited to 20 characters


# ---------------------------------------------------------------------------------------------------------------------------------------
# Zerodha. Kite Connect v3: https://kite.trade/docs/connect/v3/orders/ (place, cancel, order list, statuses, `tag`: alphanumeric, max 20),
# /portfolio/ (holdings), /user/ (margins), /exceptions/ (error body {status, message, error_type}; TokenException is HTTP 403).
class Zerodha(Profile):
    key = "zerodha"
    settings = {"KITE_API_KEY": "kitekey_9f3a", "KITE_ACCESS_TOKEN": "kitetok_7c1d55e0"}
    secrets = ("kitekey_9f3a", "kitetok_7c1d55e0")
    PLACE_KEYS = frozenset({"tradingsymbol", "exchange", "transaction_type", "quantity", "product", "order_type", "price", "validity", "tag"})
    NEUTRAL: dict[str, Any] = {}
    TIME = "2026-10-26 10:05:07"
    RAW = {"open": "OPEN", "filled": "COMPLETE", "cancelled": "CANCELLED", "rejected": "REJECTED"}
    FOREIGN = {"product": "MIS", "order_type": "MARKET", "price": None}
    DROP = ("filled_quantity", "order_id")
    HELP = "access token expired or is invalid (it lapses every morning)"
    BASE = "https://api.kite.trade"

    def build(self, transport, tmp_path):
        from athena.brokers.live.zerodha import ZerodhaBroker

        return ZerodhaBroker(dict(self.settings), transport, tmp_path)

    def classify(self, method, url, data):
        path = url.removeprefix(self.BASE)
        if method == "DELETE" and path.startswith("/orders/"):
            return "cancel"
        if method == "POST" and path.startswith("/orders/"):
            return "place"
        return {"/user/margins/equity": "funds", "/portfolio/holdings": "holdings", "/orders": "orders"}[path]

    @staticmethod
    def _ok(data: Any) -> tuple[int, dict]:
        return 200, {"status": "success", "data": data}

    def funds_reply(self, available):
        return self._ok({"enabled": True, "net": available, "available": {"adhoc_margin": 0, "cash": available + 1000.0, "opening_balance": available + 1000.0, "live_balance": available, "collateral": 0, "intraday_payin": 0},
                         "utilised": {"debits": 1000.0, "exposure": 0, "m2m_realised": 0, "m2m_unrealised": 0, "option_premium": 0, "payout": 0, "span": 0, "holding_sales": 0, "turnover": 0, "liquid_collateral": 0, "stock_collateral": 0}})

    def holdings_reply(self):
        return self._ok([{"tradingsymbol": "SBIN", "exchange": "NSE", "isin": "INE062A01020", "quantity": 10, "t1_quantity": 0, "average_price": 600.5, "last_price": 610.0, "collateral_quantity": 0}])

    def order_row(self, status="open", quantity=5, filled=0, price=101.0, average=0.0, order_id=ORDER_ID, tag="c1", raw=None):
        return {"order_id": order_id, "status": raw if raw is not None else self.RAW[status], "status_message": "RMS:Margin Exceeds" if status == "rejected" else None, "order_timestamp": self.TIME, "exchange": "NSE",
                "tradingsymbol": "SBIN", "transaction_type": "BUY", "product": "CNC", "order_type": "LIMIT", "validity": "DAY", "quantity": quantity, "filled_quantity": filled, "pending_quantity": quantity - filled,
                "price": price, "average_price": average, "tag": tag, "variety": "regular"}

    def orders_reply(self, rows):
        return self._ok(rows)

    def place_reply(self, order_id=ORDER_ID):
        return self._ok({"order_id": order_id})

    def place_reply_without_id(self):
        return self._ok({})

    def cancel_reply(self, order_id=ORDER_ID):
        return self._ok({"order_id": order_id})

    # Evidence per shape (read 2026-12-22): every shape here, the error body {status, message, error_type} and TokenException with HTTP 403 are DOCUMENTED at
    # https://kite.trade/docs/connect/v3/orders/, /portfolio/, /user/ and /exceptions/; the order row's `tag` field is on the orders page.
    def refusal_reply(self, message="refused"):
        return 400, {"status": "error", "message": message, "data": None, "error_type": "InputException"}

    def expired_reply(self, message=None):
        return 403, {"status": "error", "message": message or "Incorrect `api_key` or `access_token`.", "data": None, "error_type": "TokenException"}

    def placed(self, call):
        b = call.sent()
        return {"symbol": b["tradingsymbol"], "exchange": b["exchange"], "side": b["transaction_type"], "quantity": int(b["quantity"]), "price": float(b["price"]),
                "product": "delivery" if b["product"] == "CNC" else b["product"], "order_type": "limit" if b["order_type"] == "LIMIT" else b["order_type"], "validity": "day" if b["validity"] == "DAY" else b["validity"]}

    def tag(self, call):
        return call.sent()["tag"]

    def tag_ok(self, tag):
        return bool(re.fullmatch(r"[A-Za-z0-9]{1,20}", tag))  # the orders page: `tag` alphanumeric, max 20 characters


# ---------------------------------------------------------------------------------------------------------------------------------------
# Groww. Trade API: https://groww.in/trade-api/docs/curl (headers, tokens), /orders (create, cancel, list; `order_reference_id`: 8 to 20
# alphanumeric characters, at most two hyphens), /portfolio, /margin, /annexures (statuses). Answers are {"status": "SUCCESS", "payload": ...}.
# The error body below, and the expired-token answer, are NOT read from a documentation page: only "HTTP 4xx with status FAILURE" is assumed.
class Groww(Profile):
    key = "groww"
    settings = {"GROWW_ACCESS_TOKEN": "groww-tok-4d2e91"}
    secrets = ("groww-tok-4d2e91",)
    PLACE_KEYS = frozenset({"trading_symbol", "quantity", "price", "validity", "exchange", "segment", "product", "order_type", "transaction_type", "order_reference_id"})
    NEUTRAL = {"segment": "CASH"}
    TIME = "2026-10-26T10:05:07"
    RAW = {"open": "OPEN", "filled": "EXECUTED", "cancelled": "CANCELLED", "rejected": "REJECTED"}
    FOREIGN = {"product": "MIS", "order_type": "MARKET", "price": None}
    DROP = ("filled_quantity", "groww_order_id")
    HELP = "access token expired or is invalid (it expires every day at 6:00 AM)"
    BASE = "https://api.groww.in"

    def build(self, transport, tmp_path):
        from athena.brokers.live.groww import GrowwBroker

        return GrowwBroker(dict(self.settings), transport, tmp_path)

    def classify(self, method, url, data):
        return {"/v1/margins/detail/user": "funds", "/v1/holdings/user": "holdings", "/v1/order/list": "orders", "/v1/order/create": "place", "/v1/order/cancel": "cancel"}[url.removeprefix(self.BASE)]

    @staticmethod
    def _ok(payload: Any) -> tuple[int, dict]:
        return 200, {"status": "SUCCESS", "payload": payload}

    def funds_reply(self, available):
        return self._ok({"clear_cash": available, "equity_margin_details": {"cnc_balance_available": available}})

    def holdings_reply(self):
        return self._ok({"holdings": [{"isin": "INE062A01020", "trading_symbol": "SBIN", "quantity": 10, "average_price": 600.5}]})

    def order_row(self, status="open", quantity=5, filled=0, price=101.0, average=0.0, order_id=ORDER_ID, tag="c1", raw=None):
        return {"groww_order_id": order_id, "trading_symbol": "SBIN", "order_status": raw if raw is not None else self.RAW[status], "remark": "Order placed successfully", "quantity": quantity, "price": price,
                "trigger_price": 0, "filled_quantity": filled, "remaining_quantity": quantity - filled, "average_fill_price": average, "validity": "DAY", "exchange": "NSE", "order_type": "LIMIT",
                "transaction_type": "BUY", "segment": "CASH", "product": "CNC", "created_at": self.TIME, "exchange_time": self.TIME, "order_reference_id": tag}

    def orders_reply(self, rows):
        return self._ok({"order_list": rows})

    def place_reply(self, order_id=ORDER_ID):
        return self._ok({"groww_order_id": order_id, "order_status": "OPEN", "order_reference_id": "x", "remark": "Order placed successfully"})

    def place_reply_without_id(self):
        return self._ok({"order_status": "OPEN"})

    def cancel_reply(self, order_id=ORDER_ID):
        return self._ok({"groww_order_id": order_id, "order_status": "CANCELLATION_REQUESTED"})

    # Evidence per shape (read 2026-12-22): funds, holdings, order rows, place and cancel answers and the SUCCESS envelope: DOCUMENTED (https://groww.in/trade-api/docs/curl/margin, /portfolio, /orders);
    # "a failure is an HTTP 40x or 50x with status FAILURE and an error object (code, message, metadata)": DOCUMENTED (https://groww.in/trade-api/docs/curl); the particular code GA001 and the
    # 401 body of an expired token are ASSUMED; which 4xx answers mean "nothing was placed" is not stated beyond that.
    def refusal_reply(self, message="refused"):
        return 400, {"status": "FAILURE", "error": {"code": "GA001", "message": message, "metadata": None}}

    def expired_reply(self, message=None):
        return 401, {"status": "FAILURE", "error": {"code": "GA003", "message": message or "Unauthorised access", "metadata": None}}

    def placed(self, call):
        b = call.sent()
        return {"symbol": b["trading_symbol"], "exchange": b["exchange"], "side": b["transaction_type"], "quantity": int(b["quantity"]), "price": float(b["price"]),
                "product": "delivery" if b["product"] == "CNC" else b["product"], "order_type": "limit" if b["order_type"] == "LIMIT" else b["order_type"], "validity": "day" if b["validity"] == "DAY" else b["validity"]}

    def tag(self, call):
        return call.sent()["order_reference_id"]

    def tag_ok(self, tag):
        return bool(re.fullmatch(r"[A-Za-z0-9-]{8,20}", tag)) and tag.count("-") <= 2


# ---------------------------------------------------------------------------------------------------------------------------------------
# ICICI Direct. Breeze API: https://api.icicidirect.com/breezeapi/documents/index.html and the SDK https://github.com/Idirect-Tech/Breeze-Python-SDK:
# answers are {"Success": ..., "Status": 200, "Error": null}; `user_remark` carries no spaces or special characters; order_datetime
# ("05-Feb-2025 09:26") carries no zone; the request body travels as raw data, also on GET and DELETE. The error and expired-session
# answers below are NOT read from a page: only the {Success, Status, Error} envelope is.
class Icici(Profile):
    key = "icici"
    REFUSAL_SETTLED = False
    MAPS_SYMBOLS = True
    settings = {"ICICI_APP_KEY": "icicikey_55aa", "ICICI_SECRET_KEY": "icicisecret_93bd", "ICICI_SESSION_TOKEN": "c2Vzc2lvbi14eXo="}
    secrets = ("icicikey_55aa", "icicisecret_93bd", "c2Vzc2lvbi14eXo=")
    PLACE_KEYS = frozenset({"stock_code", "exchange_code", "product", "action", "order_type", "quantity", "price", "validity", "user_remark"})
    NEUTRAL: dict[str, Any] = {}
    TIME = "26-Oct-2026 10:05"
    RAW = {"open": "Ordered", "filled": "Executed", "cancelled": "Cancelled", "rejected": "Rejected"}
    FOREIGN = {"product_type": "Margin", "order_type": "Market", "price": None}
    DROP = ("pending_quantity", "order_id")
    HELP = "session token expired or is invalid (it lapses every day)"
    MASTER = {"NSE": {"SBIN": "STABAN"}, "BSE": {"500112": "STABAN"}}

    def build(self, transport, tmp_path):
        from athena.brokers.live.icici import IciciBroker

        return IciciBroker(dict(self.settings), transport, ledger_dir=tmp_path, security_master=lambda: self.MASTER, clock=lambda: NOW)

    def classify(self, method, url, data):
        tail = url.rsplit("/", 1)[-1]
        if tail == "order":
            return {"GET": "orders", "POST": "place", "DELETE": "cancel"}[method]
        return {"funds": "funds", "dematholdings": "holdings", "portfolioholdings": "portfolio"}[tail]

    def fixed(self, call):
        if call.kind == "portfolio":
            return self._ok([{"stock_code": "STABAN", "quantity": "10", "average_price": "600.5"}])
        return None

    @staticmethod
    def _ok(success: Any) -> tuple[int, dict]:
        return 200, {"Success": success, "Status": 200, "Error": None}

    def funds_reply(self, available):
        return self._ok({"allocated_equity": str(available + 1000.0), "block_by_trade_equity": "1000"})

    def holdings_reply(self):
        return self._ok([{"stock_code": "STABAN", "quantity": "10"}])

    def order_row(self, status="open", quantity=5, filled=0, price=101.0, average=0.0, order_id=ORDER_ID, tag="c1", raw=None):
        if status == "cancelled":
            pending, cancelled = 0, quantity - filled
        elif status == "rejected":
            pending, cancelled = 0, quantity
        else:
            pending, cancelled = quantity - filled, 0
        return {"order_id": order_id, "exchange_code": "NSE", "stock_code": "STABAN", "product_type": "Cash", "action": "Buy", "order_type": "Limit", "quantity": str(quantity), "price": f"{price:.2f}",
                "validity": "Day", "average_price": str(average), "cancelled_quantity": str(cancelled), "pending_quantity": str(pending), "status": raw if raw is not None else self.RAW[status],
                "user_remark": tag, "order_datetime": self.TIME}

    def orders_reply(self, rows):
        return self._ok(rows)

    def place_reply(self, order_id=ORDER_ID):
        return self._ok({"order_id": order_id, "message": "Successfully placed your order"})

    def place_reply_without_id(self):
        return self._ok({"message": "Successfully placed your order"})

    def cancel_reply(self, order_id=ORDER_ID):
        return self._ok({"order_id": order_id, "message": "Successfully Cancelled the order"})

    # Evidence per shape (read 2026-12-22): funds sample (`allocated_equity`, `block_by_trade_equity`), order row fields, place and cancel bodies and the statuses: DOCUMENTED
    # (https://api.icicidirect.com/breezeapi/documents/index.html); the {Success, Status, Error} envelope of an ERROR and the HTTP code of a refusal are NOT STATED there, so the refusal below
    # (HTTP 200, envelope Status 400) and the expired-session answer are ASSUMED, and the adapter keeps such an envelope an unknown outcome.
    def refusal_reply(self, message="refused"):
        return 200, {"Success": None, "Status": 400, "Error": message}

    def expired_reply(self, message=None):
        return 401, {"Success": None, "Status": 401, "Error": message or "Session token is invalid or expired"}

    def placed(self, call):
        b = call.sent()
        return {"symbol": "SBIN" if b["stock_code"] == "STABAN" else b["stock_code"], "exchange": b["exchange_code"], "side": b["action"].upper(), "quantity": int(b["quantity"]), "price": float(b["price"]),
                "product": "delivery" if b["product"] == "cash" else b["product"], "order_type": "limit" if b["order_type"] == "limit" else b["order_type"], "validity": "day" if b["validity"] == "day" else b["validity"]}

    def tag(self, call):
        return call.sent()["user_remark"]

    def tag_ok(self, tag):
        return bool(re.fullmatch(r"[A-Za-z0-9]{1,40}", tag))  # "no spaces or special characters" (the length limit is not documented; 40 is the adapter's own)


# ---------------------------------------------------------------------------------------------------------------------------------------
# Upstox. https://upstox.com/developer/api-documentation/v3/place-order/ and /v3/cancel-order/ (api-hft.upstox.com), /get-order-book/,
# /get-holdings/, the funds model of github.com/upstox/upstox-python (docs/UserFundMarginData.md), /appendix/order-status/ (statuses),
# /error-codes/ (UDAPI100050 invalid token, HTTP 401). The tag limit is 40 characters (UDAPI1119); its character set is an assumption.
class Upstox(Profile):
    key = "upstox"
    MAPS_SYMBOLS = True
    settings = {"UPSTOX_ACCESS_TOKEN": "upstox-tok-8c20ab"}
    secrets = ("upstox-tok-8c20ab",)
    PLACE_KEYS = frozenset({"quantity", "product", "validity", "price", "tag", "instrument_token", "order_type", "transaction_type", "disclosed_quantity", "trigger_price", "is_amo", "slice"})
    NEUTRAL = {"disclosed_quantity": 0, "trigger_price": 0, "is_amo": False, "slice": False}
    TIME = "2026-10-26 10:05:07"
    RAW = {"open": "open", "filled": "complete", "cancelled": "cancelled", "rejected": "rejected"}
    FOREIGN = {"product": "I", "order_type": "MARKET", "price": None}
    DROP = ("filled_quantity", "order_id")
    HELP = "access token expired or is invalid (it lasts until 03:30 the next morning)"
    INSTRUMENTS = [{"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "SBIN", "instrument_key": "NSE_EQ|INE062A01020", "isin": "INE062A01020", "exchange": "NSE", "name": "STATE BANK OF INDIA"}]

    def build(self, transport, tmp_path):
        from athena.brokers.live.upstox import UpstoxBroker

        return UpstoxBroker(settings=dict(self.settings), transport=transport, ledger_dir=tmp_path, instruments_loader=lambda exchange: self.INSTRUMENTS, today=lambda: date(2026, 10, 26))

    def classify(self, method, url, data):
        from athena.brokers.live import upstox

        return {upstox.FUNDS_URL: "funds", upstox.HOLDINGS_URL: "holdings", upstox.ORDERS_URL: "orders", upstox.PLACE_URL: "place", upstox.CANCEL_URL: "cancel"}[url]

    @staticmethod
    def _ok(data: Any) -> tuple[int, dict]:
        return 200, {"status": "success", "data": data}

    def funds_reply(self, available):
        return self._ok({"equity": {"available_margin": available, "used_margin": 1000.0}})

    def holdings_reply(self):
        return self._ok([{"trading_symbol": "SBIN", "exchange": "NSE", "quantity": 10, "average_price": 600.5, "isin": "INE062A01020"}])

    def order_row(self, status="open", quantity=5, filled=0, price=101.0, average=0.0, order_id=ORDER_ID, tag="c1", raw=None):
        return {"order_id": order_id, "status": raw if raw is not None else self.RAW[status], "product": "D", "order_type": "LIMIT", "exchange": "NSE", "trading_symbol": "SBIN", "transaction_type": "BUY",
                "quantity": quantity, "price": price, "filled_quantity": filled, "average_price": average, "tag": tag, "order_timestamp": self.TIME, "exchange_timestamp": self.TIME,
                "status_message": "RMS:Margin Exceeds" if status == "rejected" else None}

    def orders_reply(self, rows):
        return self._ok(rows)

    def place_reply(self, order_id=ORDER_ID):
        return 200, {"status": "success", "data": {"order_ids": [order_id]}, "metadata": {"latency": 12}}

    def place_reply_without_id(self):
        return 200, {"status": "success", "data": {"order_ids": []}, "metadata": {"latency": 12}}

    def cancel_reply(self, order_id=ORDER_ID):
        return 200, {"status": "success", "data": {"order_id": order_id}, "metadata": {"latency": 9}}

    # Evidence per shape (read 2026-12-22): place and cancel answers, the order book, holdings, funds and the statuses: DOCUMENTED (https://upstox.com/developer/api-documentation/v3/place-order/, /v3/cancel-order/,
    # /get-order-book/, /get-holdings/, /get-user-fund-margin/, /appendix/order-status/); an invalid token is UDAPI100050 with HTTP 401: DOCUMENTED (/error-codes/); the error BODY shape is not stated (the page it points to
    # was not read), so the errors list below is ASSUMED.
    def refusal_reply(self, message="refused"):
        return 400, {"status": "error", "errors": [{"errorCode": "UDAPI100010", "message": message, "propertyPath": None, "invalidValue": None}]}

    def expired_reply(self, message=None):
        return 401, {"status": "error", "errors": [{"errorCode": "UDAPI100050", "message": message or "Invalid token used to access API", "propertyPath": None, "invalidValue": None}]}

    def placed(self, call):
        b = call.sent()
        return {"symbol": "SBIN" if b["instrument_token"] == "NSE_EQ|INE062A01020" else b["instrument_token"], "exchange": "NSE" if b["instrument_token"].startswith("NSE_") else "?", "side": b["transaction_type"],
                "quantity": int(b["quantity"]), "price": float(b["price"]), "product": "delivery" if b["product"] == "D" else b["product"], "order_type": "limit" if b["order_type"] == "LIMIT" else b["order_type"],
                "validity": "day" if b["validity"] == "DAY" else b["validity"]}

    def tag(self, call):
        return call.sent()["tag"]

    def tag_ok(self, tag):
        return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,40}", tag))


PROFILES: dict[str, Profile] = {p.key: p for p in (AngelOne(), Zerodha(), Groww(), Icici(), Upstox())}
assert sorted(PROFILES) == sorted(ADAPTERS), "a fake for every adapter, and no other"


def profile_of(key: str) -> Profile:
    return PROFILES[key]


def fake_broker(key: str, script: Script, tmp_path: Path) -> LiveBroker:
    """The real adapter class for `key` with its transport replaced by a scripted fake; its ledger and caches are under `tmp_path`.
    The transport is `broker._transport` (calls recorded in `.calls`)."""
    profile = PROFILES[key]
    transport = FakeTransport(profile, script)
    broker = profile.build(transport, Path(tmp_path))
    assert isinstance(broker, getattr(import_module(ADAPTERS[key][0]), ADAPTERS[key][1]))
    return broker


def transport_of(broker: LiveBroker) -> FakeTransport:
    return broker._transport  # type: ignore[return-value]
