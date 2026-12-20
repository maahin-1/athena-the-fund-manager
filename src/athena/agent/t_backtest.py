"""The backtest and strategies tools.

``backtest`` runs the existing ``python -m athena.backtest`` command and keeps its report.
It is not read-only: the command refreshes the reference data in the local store and
fetches prices over the network. ``strategies_list`` and ``strategies_show`` only read the
ready-made strategies that ship with the code.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from athena.agent import paths
from athena.agent.capture import run_main
from athena.agent.envelope import fail, ok, rated
from athena.agent.tools import Param, Tool, clean_symbol, redact, register
from athena.strategies.describe import describe
from athena.strategies.presets import PRESET_DATA, PRESETS

RULES = ("trend", "persona", "both")
MAX_YEARS = 30
STRATEGY_TEXT_MAX = 100_000
_QUOTED = re.compile(r"""'[^']{0,200}'|"[^"]{0,200}\"""")  # a name or value the strategy parser quotes back in its message
DEFAULT_YEARS = 8  # what ``python -m athena.backtest`` uses when no years are given


def _opt(args: dict, name: str) -> Any:
    """An optional argument; JSON null and an empty string both mean it was left out."""
    value = args.get(name)
    return None if value is None or value == "" else value


def _years(args: dict) -> int | None:
    years = _opt(args, "years")
    if years is None:
        return None
    if isinstance(years, bool) or not isinstance(years, int) or not 1 <= years <= MAX_YEARS:
        raise ValueError(f"years must be a whole number from 1 to {MAX_YEARS}, got {years!r}")
    return years


def _choice(args: dict, name: str, allowed: tuple[str, ...]) -> str | None:
    value = _opt(args, name)
    if value is None:
        return None
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}, got {value!r}")
    return value


def _strategy_text(args: dict) -> str | None:
    strategy = _opt(args, "strategy")
    if strategy is None:
        return None
    if not isinstance(strategy, str):
        raise ValueError("strategy must be a file path or the strategy as JSON text")
    if len(strategy) > STRATEGY_TEXT_MAX:
        raise ValueError(f"strategy is longer than {STRATEGY_TEXT_MAX} characters")
    return strategy


def _own_file(text: str) -> str:
    """The strategy file as an absolute path, if it is inside the Athena folder.

    A tool must not be a way to point the backtest at any file on the machine, and its error text can
    quote what it found there. JSON text has no such limit, since it is the caller's own.
    """
    try:
        # a relative path is relative to the root, where every tool runs; ``resolve`` follows links and ``..``: what is checked is where the file really is
        resolved = (paths.ROOT / text).resolve()
        resolved.relative_to(paths.ROOT.resolve())
    except ValueError:  # outside the folder, or a text that is not a path at all
        raise ValueError("a strategy file must be inside the Athena folder; give the strategy as JSON text instead") from None
    except OSError:
        raise ValueError("the strategy file path cannot be used") from None
    return str(resolved)


def _strategy_file(text: str) -> tuple[str, str | None]:
    """The path to give the command, and a temp file to delete afterwards (or None).

    The command reads a strategy from a file, so JSON text is checked here and written to
    a temporary one; a path must lead to a file inside the Athena folder.
    """
    if not text.lstrip().startswith("{"):
        return _own_file(text), None
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:  # the position only: the message of a parse error can quote the text
        raise ValueError(f"strategy is not valid JSON ({exc.msg} at line {exc.lineno} column {exc.colno})") from None
    except ValueError:
        raise ValueError("strategy is not valid JSON") from None
    handle, name = tempfile.mkstemp(prefix="athena-strategy-", suffix=".json")
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    return name, name


def _backtest(args: dict) -> dict:
    symbol = clean_symbol(args.get("symbol"))
    rule = _choice(args, "rule", RULES)
    preset = _choice(args, "preset", tuple(PRESETS))
    strategy = _strategy_text(args)
    years = _years(args)
    argv = [symbol]
    if rule:
        argv += ["--rule", rule]
    if preset:
        argv += ["--preset", preset]
    temp: str | None = None
    from_file = False
    try:
        if strategy:
            path, temp = _strategy_file(strategy)
            from_file = temp is None
            argv.append(f"--strategy={path}")  # one item, so a path that starts with "-" is still a value
        if years:
            argv += ["--years", str(years)]
        from athena.backtest import cli as backtest_cli  # heavy imports, only needed to run one

        got = run_main(backtest_cli.main, argv)
    finally:
        if temp:
            Path(temp).unlink(missing_ok=True)
    text = redact(got.out.rstrip())
    if got.code == 0:
        return ok({"text": text})
    # the command reports its errors on stdout; when it says nothing there, what it wrote to stderr is the reason
    short = " ".join((text or redact(got.err)).split())[:300]
    if from_file:  # the message may quote a key or value out of the person's file: say what is wrong, not what it said
        short = _QUOTED.sub(lambda found: found.group(0)[0] + "..." + found.group(0)[0], short)
    if got.code == 2:  # the name fits more than one instrument
        return fail(f"{symbol} could be more than one instrument: {short}", f"find the exact symbol with `athena search {symbol}`")
    return fail(f"the backtest of {symbol} failed: {short}", "check the symbol, the strategy and the years, then try again")


def _strategy_row(key: str) -> dict:
    strategy = PRESETS[key]
    return {"name": key, "title": strategy.name, "description": describe(strategy)}


def _strategies_list(args: dict) -> dict:
    return ok([_strategy_row(key) for key in PRESETS])


def _strategies_show(args: dict) -> dict:
    name = args.get("name")
    if not isinstance(name, str) or name not in PRESETS:
        return fail(f"unknown strategy: {name!r}", f"the ready-made strategies are: {', '.join(PRESETS)}")
    return ok({**_strategy_row(name), "spec": PRESET_DATA[name]})


register(
    Tool(
        name="backtest",
        summary=(
            "Backtest the built-in rules, a ready-made strategy or your own strategy on one stock or ETF. "
            "It fetches prices over the network and refreshes reference data in the local store"
        ),
        params=(
            Param("symbol", str, "ticker, for example SBIN"),
            Param("rule", str, "built-in rule: trend, persona or both (the default when no strategy is given)", required=False, choices=RULES),
            Param("preset", str, "a ready-made strategy; see `athena strategies list`", required=False, choices=tuple(PRESETS)),
            Param("strategy", str, "your own strategy: the path of a JSON file, or the JSON text", required=False),
            Param("years", int, f"years of history (default {DEFAULT_YEARS})", required=False),
        ),
        run=lambda args: rated(_backtest(args)),
        read_only=False,  # it refreshes reference data in the local store
    )
)
register(
    Tool(
        name="strategies_list",
        summary="The ready-made strategies, each with a one-line description",
        params=(),
        run=_strategies_list,
        read_only=True,
    )
)
register(
    Tool(
        name="strategies_show",
        summary="One ready-made strategy in words and as its JSON definition",
        params=(Param("name", str, "strategy name, from `athena strategies list`"),),
        run=_strategies_show,
        read_only=True,
    )
)
