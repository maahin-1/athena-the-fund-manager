"""The shared tool registry.

Every capability the ``athena`` command, the MCP server and the dashboard chat
offer is one ``Tool`` here, so the three front ends cannot drift apart.
"""
from __future__ import annotations

import importlib
import re
from dataclasses import dataclass
from typing import Any, Callable

from athena.agent.envelope import fail
from athena.contracts import AthenaError
from athena.llm.envfile import read_setting

# Tool names that start with one of these become ``athena <group> <rest>``.
GROUPED = ("jobs", "dashboard", "trade", "strategies", "brokers", "agents")

_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&.-]{0,19}")

# ``https://host/path?<query>`` and the path-only form that ``requests`` prints
# (``with url: /path?<query>``).
_URL_QUERY = re.compile(r"""([A-Za-z][A-Za-z0-9+.-]*://[^\s?'"]*)\?[^\s'"]*""")
_REQUEST_PATH_QUERY = re.compile(r"""(\burl: [^\s?'"]*)\?[^\s'"]*""")
# ``https://user:pass@host``: everything between the scheme and the last ``@`` of the authority.
_URL_USERINFO = re.compile(r"""(\b[A-Za-z][A-Za-z0-9+.-]*://)[^\s/?#'"]+@""")
_BEARER = re.compile(r"""\b(Bearer)\s+[^\s'",;]+""", re.IGNORECASE)
# ``name=value`` or ``name: value`` where the name ends in a secret word (``OPENAI_API_KEY``, ``access_token``).
_SECRET_PAIR = re.compile(
    r"""(?<![A-Za-z0-9])((?:[A-Za-z0-9]+[_-])*(?:api[_-]?key|access[_-]?token|key|token|secret|password))(["']?\s*[=:]\s*)(?:"[^"]*"|'[^']*'|[^\s"'&,;]+)""",
    re.IGNORECASE,
)

# The settings whose values are replaced wherever they turn up in error text.
SECRET_SETTINGS = ("OPENROUTER_API_KEY", "NVIDIA_API_KEY", "OPENAI_API_KEY")
_SECRET_MIN_LENGTH = 8  # a shorter value would also hide ordinary words
_secret_cache: tuple[str, ...] | None = None

# Tool modules ``load_all`` imports. Each module registers its tools on import.
_TOOL_MODULES = ("t_status", "t_research", "t_backtest", "t_jobs", "t_dashboard", "t_trade")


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


def _configured_secrets() -> tuple[str, ...]:
    """The values of the configured key settings, longest first. Read once per process, never shown."""
    global _secret_cache
    if _secret_cache is None:
        found: set[str] = set()
        for name in SECRET_SETTINGS:
            try:
                value = read_setting(name)
            except Exception:  # noqa: BLE001 - an unreadable settings file must not break error text
                continue
            if isinstance(value, str) and len(value) >= _SECRET_MIN_LENGTH:
                found.add(value)
        _secret_cache = tuple(sorted(found, key=len, reverse=True))
    return _secret_cache


def redact(text: str) -> str:
    """Hide anything in ``text`` that can be a credential, so error text is safe to return.

    Covers the configured key values, the user and password of a URL, URL query strings,
    ``Bearer`` tokens and ``key=value`` pairs for the usual secret names. It only replaces;
    a key value is never printed or logged.
    """
    for secret in _configured_secrets():
        text = text.replace(secret, "<redacted>")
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
