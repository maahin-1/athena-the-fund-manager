"""The shared tool registry.

Every capability the ``athena`` command, the MCP server and the dashboard chat
offer is one ``Tool`` here, so the three front ends cannot drift apart.
"""
from __future__ import annotations

import importlib
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from athena.agent.envelope import fail
from athena.contracts import AthenaError
from athena.llm.envfile import read_setting
from athena.llm.store import KEYS_PATH, load_stored_keys

# Tool names that start with one of these become ``athena <group> <rest>``.
GROUPED = ("jobs", "dashboard", "trade", "strategies", "brokers", "agents", "models")

_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&.-]{0,19}")

# ``https://host/path?<query>`` and the path-only form that ``requests`` prints
# (``with url: /path?<query>``).
_URL_QUERY = re.compile(r"""([A-Za-z][A-Za-z0-9+.-]{0,31}://[^\s?'"]*)\?[^\s'"]*""")  # the scheme is bounded: an unbounded one is quadratic on "a-a-a-..."
_REQUEST_PATH_QUERY = re.compile(r"""(\burl: [^\s?'"]*)\?[^\s'"]*""")
# ``https://user:pass@host``: everything between the scheme and the last ``@`` of the authority.
_URL_USERINFO = re.compile(r"""(\b[A-Za-z][A-Za-z0-9+.-]{0,31}://)[^\s/?#'"]+@""")
_BEARER = re.compile(r"""\b(Bearer)\s+[^\s'",;]+""", re.IGNORECASE)
# A quoted value, else a bare one. The quoted forms are bounded so a stray quote cannot make a scan run to the end of the text.
_VALUE = r"""(?:"[^"]{0,5000}"|'[^']{0,5000}'|["']?[^\s"'&,;]+)"""
# ``Authorization: <scheme> <value>`` in any case, as a header or a JSON key: the scheme (Bearer, Basic, token, ...) and the value both go.
_AUTHORIZATION = re.compile(
    r"""(?<![A-Za-z0-9])(Authorization["']?\s*[=:]\s*)(?:"[^"]{0,5000}"|'[^']{0,5000}'|["']?[^\s"',;]+(?:[ \t]+[^\s"',;]+)?)""",
    re.IGNORECASE,
)
# ``name=value`` or ``name: value`` where the name ends in a secret word: OPENAI_API_KEY, access_token,
# X-PrivateKey, clientSecret, jwtToken, ANGEL_PIN, totp. The name is at most 64 characters, so the scan stays linear.
_SECRET_PAIR = re.compile(
    r"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{0,63}?(?:key|token|secret|password|pin|totp))([\"']?\s*[=:]\s*)" + _VALUE,
    re.IGNORECASE,
)

# The settings whose values are replaced wherever they turn up in error text: the model keys and every broker credential.
SECRET_SETTINGS = (
    "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "OPENAI_API_KEY",
    "KITE_API_KEY", "KITE_ACCESS_TOKEN", "KITE_API_SECRET",
    "ANGEL_API_KEY", "ANGEL_TOTP_SECRET", "ANGEL_PIN",
    "GROWW_ACCESS_TOKEN",
    "ICICI_APP_KEY", "ICICI_SECRET_KEY", "ICICI_SESSION_TOKEN",
    "UPSTOX_ACCESS_TOKEN", "UPSTOX_API_KEY", "UPSTOX_API_SECRET",
)
_SECRET_MIN_LENGTH = 8  # a shorter value would also hide ordinary words
REDACT_MAX_CHARS = 20000  # error text longer than this is cut, so the patterns below stay fast
_TRUNCATED = " ...[truncated]"
SECRET_CACHE_SECONDS = 300  # a key set or changed while the process runs is hidden from the next read after this long
_secret_cache: tuple[tuple[str, ...], float] | None = None  # the values, and when they were read
_UNREAD = (-1, -1, -1)  # no file has this stamp: the key store is read at the next use
_secret_stamp: tuple[int, int, int] | None = _UNREAD  # the key store as it was at the last read that worked

# Tool modules ``load_all`` imports. Each module registers its tools on import.
_TOOL_MODULES = ("t_status", "t_research", "t_backtest", "t_jobs", "t_dashboard", "t_trade", "t_agents")


@dataclass(frozen=True)
class Param:
    name: str
    kind: type
    help: str
    required: bool = True
    many: bool = False
    default: Any = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tool:
    name: str  # the CLI path joined by underscores, e.g. "trade_preview"
    summary: str
    params: tuple[Param, ...]
    run: Callable[[dict], dict]
    read_only: bool
    calls_model: bool = False
    cache_sources: tuple[str, ...] = ()  # the stores a read of this tool depends on (the chat's tool cache); empty means never cached

    @property
    def cli_path(self) -> list[str]:
        head = self.name.split("_", 1)[0]
        if head in GROUPED and "_" in self.name:
            return self.name.split("_", 1)
        return [self.name]


REGISTRY: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    if tool.name in REGISTRY:
        raise ValueError(f"tool already registered: {tool.name}")
    REGISTRY[tool.name] = tool
    return tool


def hide_queries(message: str) -> str:
    """Replace every URL query string in ``message``: it can carry an API key."""
    message = _URL_QUERY.sub(r"\1?<redacted>", message)
    return _REQUEST_PATH_QUERY.sub(r"\1?<redacted>", message)


def _now() -> float:
    """A clock that only goes forward. A seam the tests replace."""
    return time.monotonic()


def _keys_stamp() -> tuple[int, int, int] | None:
    """When the key store last changed, how long it is and which file it is (a store is replaced, not rewritten); None when there is none."""
    try:
        info = KEYS_PATH.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size, info.st_ino


def reset_secret_cache() -> None:
    """Read the configured values again at the next use. The ones already read are kept until that read works."""
    global _secret_stamp
    _secret_stamp = _UNREAD


def _configured_secrets() -> tuple[str, ...]:
    """The values of the configured key settings and of the keys stored from the dashboard, longest first. Read again after ``SECRET_CACHE_SECONDS``, or at once when the key store changes, never shown.

    A server that runs for days would otherwise keep hiding only the keys it saw at start: a key added later to the settings
    file would show in error text. A key store that cannot be read leaves the values already hidden in place and is
    read again at the next use.
    """
    global _secret_cache, _secret_stamp
    stamp = _keys_stamp()  # taken before the read: a change during it is seen next time
    if _secret_cache is None or stamp != _secret_stamp or _now() - _secret_cache[1] >= SECRET_CACHE_SECONDS:
        values: list[object] = []
        for name in SECRET_SETTINGS:
            try:
                values.append(read_setting(name))
            except Exception:  # noqa: BLE001 - an unreadable settings file must not break error text
                continue
        try:
            values.extend(load_stored_keys(KEYS_PATH).values())
            _secret_stamp = stamp
        except Exception:  # noqa: BLE001 - nor an unreadable key store
            values.extend(_secret_cache[0] if _secret_cache else ())
            _secret_stamp = _UNREAD
        found = {value for value in values if isinstance(value, str) and len(value) >= _SECRET_MIN_LENGTH}
        _secret_cache = (tuple(sorted(found, key=len, reverse=True)), _now())
    return _secret_cache[0]


def redact(text: str) -> str:
    """Hide anything in ``text`` that can be a credential, so error text is safe to return.

    Covers the configured key and broker credential values, the user and password of a URL,
    URL query strings, ``Authorization`` headers, ``Bearer`` tokens and ``name=value`` pairs
    whose name ends in key, token, secret, password, pin or totp. It only replaces; a key
    value is never printed or logged. Text over ``REDACT_MAX_CHARS`` is cut with a note.
    """
    for secret in _configured_secrets():  # on the whole text, so a value near the cut is not left half showing
        text = text.replace(secret, "<redacted>")
    if len(text) > REDACT_MAX_CHARS:
        text = text[:REDACT_MAX_CHARS] + _TRUNCATED
    text = _AUTHORIZATION.sub(r"\1<redacted>", text)
    text = _URL_USERINFO.sub(r"\1<redacted>@", text)
    text = hide_queries(text)
    text = _BEARER.sub(r"\1 <redacted>", text)
    return _SECRET_PAIR.sub(r"\1\2<redacted>", text)


def load_all() -> dict[str, Tool]:
    """Import every tool module, which registers its tools, and return the registry."""
    for module in _TOOL_MODULES:
        importlib.import_module(f"athena.agent.{module}")
    return REGISTRY


def call(name: str, args: dict) -> dict:
    """Run one tool and always return an envelope, never raise."""
    tool = REGISTRY.get(name)
    if tool is None:
        return fail(f"unknown tool: {name}", "list the tools with `athena tools`")
    try:
        return tool.run(args)
    except (AthenaError, ValueError, OSError) as exc:
        return fail(redact(str(exc)), "check the arguments and try again")
    except SystemExit as exc:  # a wrapped CLI main may call sys.exit
        if exc.code in (None, 0):
            return fail("the tool stopped without a result", "check the arguments and try again")
        return fail(redact(f"the tool exited: {exc.code}"), "check the arguments and try again")
    except Exception as exc:  # noqa: BLE001 - the contract is that call never raises
        return fail(f"internal error: {type(exc).__name__}", "the error text is hidden; run the underlying python -m command to see it")


def clean_symbol(text: str) -> str:
    """Normalise a ticker and refuse anything that is not shaped like one."""
    if not isinstance(text, str):
        raise ValueError(f"not a symbol: {text!r}")
    symbol = text.strip().upper()
    if not _SYMBOL.fullmatch(symbol):
        raise ValueError(f"not a symbol: {text!r}")
    return symbol
