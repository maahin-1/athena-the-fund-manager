"""The fast path: a plain price question is answered from one ``quote`` call, with no model.

``match`` accepts only a short message that is nothing but a price question about one name. Anything else (a question
with more in it, a name that is not clearly one, a quote that fails or is empty) is left to the normal loop, so the
fast path can only ever be faster, never different in what it allows. No model is called here.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from athena.chat.toolcache import ToolCache, cached_call

FAST_MAX_CHARS = 80
_NAME_TOKENS = 4
_NAME_CHARS = 40
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9&.\-]*")
_WORDS = frozenset((  # a word in the name text means the message is not just a name
    "what", "whats", "what's", "is", "are", "the", "a", "an", "of", "for", "price", "prices", "quote", "ltp", "stock", "share", "shares",
    "current", "latest", "live", "last", "today", "todays", "and", "or", "vs", "versus", "its", "it", "with", "pe", "pb", "should", "i", "we",
    "buy", "sell", "hold", "compare", "tell", "me", "show", "give", "how", "much", "does", "do", "cost", "now", "please", "about", "on", "in",
    "target", "fair", "intrinsic",  # a target or fair price is a valuation, not a quote
))
_ASK = (
    r"(?:(?:what(?:'s|s| is| are)|tell me|show me|give me|get me)\s+)?(?:the\s+)?(?:(?:current|latest|live|last|today'?s)\s+)?"
    r"(?:(?:stock|share)\s+)?(?:price|quote|ltp)\s+(?:of|for)\s+(?P<n>.+)"
)
_PATTERNS = (
    re.compile(rf"^{_ASK}$", re.IGNORECASE),
    re.compile(r"^(?:quote|ltp)\s+(?P<n>.+)$", re.IGNORECASE),
    re.compile(r"^(?P<n>.+?)\s+(?:(?:stock|share)\s+)?(?:price|quote|ltp)$", re.IGNORECASE),
)
NOT_LIVE = "last stored daily close, not a live price"


def match(message: str) -> str | None:
    """The name text of a pure price question, else None."""
    if not isinstance(message, str):
        return None
    text = " ".join(message.split()).rstrip(" ?.!")
    if not text or len(text) > FAST_MAX_CHARS:
        return None
    for pattern in _PATTERNS:
        found = pattern.match(text)
        if found is None:
            continue
        name = found.group("n").strip()
        tokens = name.split()
        if (1 <= len(tokens) <= _NAME_TOKENS and len(name) <= _NAME_CHARS and all(_TOKEN.fullmatch(token) for token in tokens)
                and not any(token.lower() in _WORDS or token.isdigit() for token in tokens)):  # a bare number is a year: not a name
            return name
        return None  # the question shape was right and the name was not: no other shape fits either
    return None


def _percent(value: object) -> str | None:
    return f"{value * 100:+.1f}%" if isinstance(value, int | float) and not isinstance(value, bool) else None


def quote_reply(row: dict) -> str:
    """The close, its day, that it is not live, and the 1 day and 1 year change when the row has them."""
    name, symbol = row.get("name"), row.get("symbol")
    who = f"{name} ({symbol})" if name else str(symbol)
    close, day = row.get("close"), row.get("data_as_of")
    shown = f"{close:,.2f}" if isinstance(close, int | float) else str(close)
    said = f"{who}: close {shown}" + (f" on {day}" if day else "") + f" ({NOT_LIVE})."
    moves = [f"{label} {text}" for label, text in (("1 day", _percent(row.get("ret_1d"))), ("1 year", _percent(row.get("ret_1y")))) if text]
    return said + (" Change: " + ", ".join(moves) + "." if moves else "")


@dataclass(frozen=True)
class FastAnswer:
    symbol: str
    result: dict
    reply: str
    tool: str  # the tool whose result this is, recorded as the turn's one tool call
    args: dict  # that call's arguments
    label: str  # what the reply says about how fresh it is (a later live variant only adds a branch)


def try_fast(message: str, *, resolve: Callable[[str], str | None], call: Callable[[str, dict], dict],
             cache: ToolCache | None) -> FastAnswer | None:
    """One ``quote`` call for a plain price question; None when the message is anything else or the quote is not a clean answer."""
    name = match(message)
    if name is None:
        return None
    try:
        symbol = resolve(name)
    except Exception:  # noqa: BLE001 - a missing warehouse or any other fault: the normal loop reports it
        return None
    if not symbol:
        return None
    result, _hit = cached_call(cache, call, "quote", {"symbols": [symbol]})
    data = result.get("data") if result.get("ok") is True else None
    rows = data.get("rows") if isinstance(data, dict) else None
    row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
    if row is None or row.get("symbol") != symbol or not isinstance(row.get("close"), int | float):
        return None
    return FastAnswer(symbol, result, quote_reply(row), tool="quote", args={"symbols": [symbol]}, label=NOT_LIVE)
