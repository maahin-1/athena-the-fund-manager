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

# Tool names that start with one of these become ``athena <group> <rest>``.
GROUPED = ("jobs", "dashboard", "trade", "strategies", "brokers", "agents")

_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&.-]{0,19}")

# ``https://host/path?<query>`` and the path-only form that ``requests`` prints
# (``with url: /path?<query>``).
_URL_QUERY = re.compile(r"""([A-Za-z][A-Za-z0-9+.-]*://[^\s?'"]*)\?[^\s'"]*""")
_REQUEST_PATH_QUERY = re.compile(r"""(\burl: [^\s?'"]*)\?[^\s'"]*""")

# Tool modules ``load_all`` imports. Each module registers its tools on import.
_TOOL_MODULES = ("t_status", "t_research", "t_backtest", "t_jobs", "t_dashboard")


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
        return fail(hide_queries(str(exc)), "check the arguments and try again")
    except SystemExit as exc:  # a wrapped CLI main may call sys.exit
        if exc.code in (None, 0):
            return fail("the tool stopped without a result", "check the arguments and try again")
        return fail(hide_queries(f"the tool exited: {exc.code}"), "check the arguments and try again")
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
