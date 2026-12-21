"""The backtest and strategies tools.

``backtest`` takes one or more symbols and an optional start and end, and runs them through
``athena.backtest.request.run_request``, the one runner the dashboard uses too, so the same request gives the
same numbers on both. It is not read-only: the world it builds refreshes the reference data in the local
store and fetches prices over the network. ``strategies_list`` and ``strategies_show`` only read the
ready-made strategies that ship with the code and the saved ones; ``strategies_save`` adds one to the saved ones, the document the dashboard's
strategy builder keeps too.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import time
from typing import Any

from athena.agent import paths
from athena.agent.envelope import fail, ok, rated
from athena.agent.schema import unknown_arguments
from athena.agent.tools import Param, Tool, redact, register
from athena.backtest.cli import BacktestWorld
from athena.contracts import AthenaError
from athena.backtest.request import MAX_SYMBOLS, format_report, parse_request, report_json, run_request
from athena.strategies import saved
from athena.strategies.describe import describe
from athena.strategies.parse import parse_strategy
from athena.strategies.presets import PRESET_DATA, PRESETS

RULES = ("trend", "persona", "both")
TOOL_DEADLINE_SECONDS = 480  # no new symbol is started after this; with the work in progress it keeps a chat turn under 900 s
STRATEGY_TEXT_MAX = 100_000
_QUOTED = re.compile(r"""'[^']{0,200}'|"[^"]{0,200}\"""")  # a name or value the strategy parser quotes back in its message


def _world() -> BacktestWorld:
    """The world a backtest runs over (the seam the tests replace): real sources, the same as the dashboard's."""
    from athena.backtest.cli import live_world  # heavy imports, only needed to run one

    return live_world()


def _now() -> float:
    return time.monotonic()


def _saved_lookup() -> Any:
    """How a saved strategy's name becomes its strategy: the shared document the panel and the agents keep."""
    return saved.lookup()


def _opt(args: dict, name: str) -> Any:
    """An optional argument; JSON null and an empty string both mean it was left out."""
    value = args.get(name)
    return None if value is None or value == "" else value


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
        inside = resolved.relative_to(paths.ROOT.resolve())
    except ValueError:  # outside the folder, or a text that is not a path at all
        raise ValueError("a strategy file must be inside the Athena folder; give the strategy as JSON text instead") from None
    except OSError:
        raise ValueError("the strategy file path cannot be used") from None
    if _private(inside.parts):  # the same words whether or not the file exists
        raise ValueError("a strategy file cannot be in a private folder (.athena, logs) or be an environment file; give the strategy as JSON text instead")
    return str(resolved)


def _private(parts: tuple[str, ...]) -> bool:
    """Whether a path below the root is in the private data (``.athena``, ``logs``) or is an environment-type file: never read as a strategy."""
    return any(part.lower() in (".athena", "logs") or part.lower().startswith(".env") or part.lower().endswith(".env") for part in parts)


def _strategy_tree(text: str) -> tuple[Any, bool]:
    """The strategy's JSON, and whether it came from a file: JSON text is read as it is, a path must lead to a file inside the Athena folder."""
    from_file = not text.lstrip().startswith("{")
    if from_file:
        try:
            with open(_own_file(text), encoding="utf-8") as handle:
                text = handle.read(STRATEGY_TEXT_MAX + 1)
        except OSError:
            raise ValueError("the strategy file cannot be read") from None
    try:
        return json.loads(text), from_file
    except json.JSONDecodeError as exc:  # the position only: the message of a parse error can quote the text
        raise ValueError(f"strategy is not valid JSON ({exc.msg} at line {exc.lineno} column {exc.colno})") from None
    except ValueError:
        raise ValueError("strategy is not valid JSON") from None


def _backtest(args: dict) -> dict:
    stale = unknown_arguments("backtest", args)  # `symbol` and `years` went with the new names: never run them as a default
    if stale is not None:
        return stale
    raw: dict[str, Any] = {name: _opt(args, name) for name in ("symbols", "from", "to", "rule", "preset", "saved")}
    text = _strategy_text(args)
    from_file = False
    if text:
        raw["strategy"], from_file = _strategy_tree(text)
    try:
        request = parse_request(raw, _saved_lookup())
    except ValueError as exc:
        if from_file:  # the message may quote a key or value out of the person's file: say what is wrong, not what it said
            raise ValueError(_QUOTED.sub(lambda found: found.group(0)[0] + "..." + found.group(0)[0], str(exc))) from None
        raise
    deadline = _now() + TOOL_DEADLINE_SECONDS
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):  # nothing a library prints reaches the protocol
        try:
            world = _world()
        except AthenaError as exc:  # the project's own sentence
            return fail(redact(str(exc)), "check the network and try again")
        except Exception as exc:  # a library's text can carry a host, a path or a key: only its class is said
            return fail(f"the backtest sources could not be loaded ({type(exc).__name__})", "check the network and the local store, then try again")
        report = run_request(world, request, deadline=deadline, now=_now)
    if not report.ok:
        reasons = [f"{symbol.symbol}: {symbol.error}" for symbol in report.symbols if symbol.error] + [f"{name}: not run, the time limit came first" for name in report.not_run]
        return fail(redact("no symbol ran. " + "; ".join(reasons)), "check the symbols and the dates; `athena search NAME` finds the exact symbol")
    data = report_json(report, curves=_opt(args, "curves") is True)
    return rated(ok({**data, "text": redact(format_report(report))}))


def backtest_card_line(args: dict) -> str:
    """What the chat's confirm card says about a backtest: the symbols, the dates and the time it may take. Never raises: a bad argument is the call's to refuse."""
    given = args.get("symbols") if isinstance(args, dict) else None
    names = [given] if isinstance(given, str) else list(given) if isinstance(given, (list, tuple)) else []
    shown = ", ".join(str(name).strip().upper()[:20] for name in names[:MAX_SYMBOLS] if str(name).strip()) or "no symbol"
    start, end = (args.get(key) if isinstance(args, dict) else None for key in ("from", "to"))
    dates = [f"from {start}" if isinstance(start, str) and start else "", f"to {end}" if isinstance(end, str) and end else ""]
    window = " ".join(part for part in dates if part) or "over the default window (about eight years)"
    return f"Backtest {shown} {window}. It fetches prices and may take about a minute per symbol."


def strategies_save_card_line(args: dict) -> list[str]:
    """What the chat's confirm card says about saving a strategy: the name, the strategy in words and what an existing entry of that name would
    lose. Never raises: a bad argument is the call's to refuse, and the card says so."""
    name = args.get("name") if isinstance(args, dict) else None
    shown = str(name).strip()[:60] if isinstance(name, str) and name.strip() else "(no name)"
    lines = [f"Save as {shown!r} in the dashboard's saved strategies."]
    text = args.get("strategy") if isinstance(args, dict) else None
    if not isinstance(text, str) or not text.strip():
        return lines + ["No strategy was given, so the save will be refused."]
    try:
        tree, _ = _strategy_tree(text)
        lines.append("What it does: " + describe(parse_strategy(tree)))
    except ValueError as exc:  # the card never quotes a file's content: the messages of _strategy_tree and the parser are already scrubbed of it
        lines.append("The strategy is refused as given: " + _QUOTED.sub("...", str(exc))[:300])
    entries, problem = saved.load_saved(saved.SAVED_PATH)
    if problem:
        return lines + [f"The saved strategies cannot be read ({problem}), so the save will be refused."]
    taken = next((entry for entry in entries if isinstance(name, str) and entry.name.lower() == name.strip().lower()), None)
    if taken is None:
        return lines + ["No saved strategy has this name, so nothing is overwritten."]
    replace = args.get("replace") is True
    if not replace:
        return lines + [f"A saved strategy named {taken.name!r} exists: without replace the save will be refused."]
    if taken.source != "agent":
        return lines + [f"{taken.name!r} was typed in the dashboard panel; replacing it by an agent will be refused, because its formulas would be lost."]
    return lines + [f"This replaces the saved strategy {taken.name!r}: its formulas are replaced by the ones above."]


def _strategy_row(key: str) -> dict:
    strategy = PRESETS[key]
    return {"name": key, "title": strategy.name, "description": describe(strategy), "kind": "preset", "runnable": True}


def _saved_row(entry: saved.Saved) -> dict:
    if entry.tree is None:
        description = "Typed in the dashboard panel and not yet run-ready: open it in the panel and save it once to make it runnable."
    else:
        description = entry.description or "Saved without a description."
    return {"name": entry.name, "title": entry.name, "description": description, "kind": "saved", "runnable": entry.tree is not None, "source": entry.source or "panel"}


def _strategies_list(args: dict) -> dict:
    entries, problem = saved.load_saved(saved.SAVED_PATH)
    answer = ok([*(_strategy_row(key) for key in PRESETS), *(_saved_row(entry) for entry in entries)])
    return {**answer, "note": f"{problem}; the saved strategies are left out"} if problem else answer


def _strategies_show(args: dict) -> dict:
    name = args.get("name")
    if isinstance(name, str) and name in PRESETS:
        return ok({**_strategy_row(name), "spec": PRESET_DATA[name]})
    entries, problem = saved.load_saved(saved.SAVED_PATH)
    found = next((entry for entry in entries if isinstance(name, str) and entry.name.lower() == name.strip().lower()), None)
    if found is not None:
        return ok({**_saved_row(found), "spec": found.tree})
    names = [*PRESETS, *(entry.name for entry in entries[:20])]
    return fail(f"unknown strategy: {str(name)[:60]!r}", f"the strategies are: {', '.join(names)}" + (f" ({problem})" if problem else ""))


def _strategies_save(args: dict) -> dict:
    name = args.get("name")
    text = _strategy_text(args)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("give the strategy a name of 1 to 60 characters")
    if text is None:
        raise ValueError("strategy is required: a file path or the strategy as JSON text")
    tree, from_file = _strategy_tree(text)
    try:
        strategy = parse_strategy(tree)
    except ValueError as exc:
        if from_file:  # the message may quote a key or value out of the person's file
            raise ValueError(_QUOTED.sub(lambda found: found.group(0)[0] + "..." + found.group(0)[0], str(exc))) from None
        raise
    entry = saved.save_saved(name, strategy, replace=_opt(args, "replace") is True, path=saved.SAVED_PATH)
    return ok({**_saved_row(entry), "saved_in": "the dashboard's saved strategies; run it with backtest saved=NAME"})


register(
    Tool(
        name="backtest",
        summary=(
            "Backtest the built-in rules, a ready-made strategy, a saved one or your own strategy on one or more stocks or ETFs, over all the history or between two dates. "
            "It fetches prices over the network and refreshes reference data in the local store"
        ),
        params=(
            Param("symbols", str, f"one or more tickers, for example SBIN TCS (at most {MAX_SYMBOLS})", many=True),
            Param("from", str, "first day, written like 2024-01-31 (default: the long history, as always)", required=False),
            Param("to", str, "last day, written like 2024-01-31 (default: the latest bar)", required=False),
            Param("rule", str, "built-in rule: trend, persona or both (the default when no strategy is given)", required=False, choices=RULES),
            Param("preset", str, "a ready-made strategy; see `athena strategies list`", required=False, choices=tuple(PRESETS)),
            Param("strategy", str, "your own strategy: the path of a JSON file, or the JSON text", required=False),
            Param("saved", str, "the name of a saved strategy", required=False),
            Param("curves", bool, "include the equity curves (large; off by default)", required=False),
        ),
        run=lambda args: _backtest(args),
        read_only=False,  # it refreshes reference data in the local store
    )
)
register(
    Tool(
        name="strategies_list",
        summary="The ready-made strategies and the saved ones, each with a one-line description, its kind (preset or saved) and whether it can run",
        params=(),
        run=_strategies_list,
        read_only=True,
    )
)
register(
    Tool(
        name="strategies_show",
        summary="One ready-made or saved strategy in words and as its JSON definition",
        params=(Param("name", str, "strategy name, from `athena strategies list`"),),
        run=_strategies_show,
        read_only=True,
    )
)
register(
    Tool(
        name="strategies_save",
        summary="Save a strategy under a name in the dashboard's saved strategies (checked by the backtest engine first), so that backtest can run it by name and the panel can open it",
        params=(
            Param("name", str, "the name to save it under, 1 to 60 characters"),
            Param("strategy", str, "the strategy: the path of a JSON file inside the Athena folder, or the JSON text"),
            Param("replace", bool, "overwrite a saved strategy of that name (default: refuse)", required=False),
        ),
        run=_strategies_save,
        read_only=False,  # it writes the saved strategies document
    )
)
