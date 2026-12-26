"""The chat's tool loop.

Each model call is one step, at most ``MAX_STEPS`` for a message, a confirm included. A tool runs only when a step
names it in the fixed form and the policy offers it; anything that changes state or spends model calls ends the turn
with a card and runs after a click. A paper order token is taken out of the preview before the model, the history or
the page can see it, and is kept only with the card that sends it.
"""
from __future__ import annotations

import importlib
import json
import secrets
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from athena.agent import paths, schema, t_research, tools
from athena.agent.envelope import dumps, fail
from athena.chat import fast, history, policy, protocol
from athena.chat.history import CHAT_DIR, ChatSettings, Entry, Pending
from athena.chat.toolcache import ToolCache, cached_call
from athena.contracts import AthenaError

if TYPE_CHECKING:
    from athena.llm.router import ChatClient

Emit = Callable[[dict], None]

# Names this module offers but imports only when first used: a plain price question is answered with no model, and must not pay for
# the model router (and the http libraries it brings), the trading tools or the backtester (pandas and talib).
_LAZY: dict[str, tuple[str, str | None]] = {
    "t_backtest": ("athena.agent.t_backtest", None), "t_trade": ("athena.agent.t_trade", None),
    "AGENTS": ("athena.llm.agent_client", "AGENTS"),
    "BUDGET_PATH": ("athena.llm.budget", "BUDGET_PATH"), "USAGE_PATH": ("athena.llm.budget", "USAGE_PATH"),
    "BudgetExceeded": ("athena.llm.budget", "BudgetExceeded"), "BudgetUnavailable": ("athena.llm.budget", "BudgetUnavailable"),
    "Meter": ("athena.llm.budget", "Meter"),
    "HEALTH_PATH": ("athena.llm.router", "HEALTH_PATH"), "ChatClient": ("athena.llm.router", "ChatClient"),
    "build_router": ("athena.llm.router", "build_router"),
}


def _lazy(name: str) -> Any:
    """The module global ``name``: what a test put there, else imported now and kept."""
    found = globals().get(name)
    if found is None:
        module, attribute = _LAZY[name]
        value = importlib.import_module(module)
        found = globals()[name] = value if attribute is None else getattr(value, attribute)
    return found


def __getattr__(name: str) -> Any:
    """``loop.build_router``, ``loop.t_trade`` and the other lazy names still resolve (``from athena.chat.loop import Meter`` works)."""
    if name in _LAZY:
        return _lazy(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


CEILING = "The monthly model ceiling is reached; see athena models status."
NO_MODEL = "No model is set up for the chat. Add a provider key or a coding agent in Settings."
NO_FREE_MODELS = (" With broker tools on, Codex and Gemini CLI are not used, and OpenRouter free models and NVIDIA's free catalogue are left out "
                  "unless you allow free models in Settings.")
CANCEL_AT_CONSOLE = "cancelling a real order is done at a console: the chat only works on the paper desk (live preview only)"
NO_ANSWER = "No model answered. Check the models in Settings, or run athena models status."
STEP_LIMIT = f"I stopped at the step limit ({protocol.MAX_STEPS} steps) before finishing. Send a message to carry on."
NO_CARD = "That card is no longer waiting: it has run, was dismissed or has expired. Ask again."
EMPTY = "The model gave an empty answer."
CARD_TOO_LONG = "That is too long to show in full on a confirm card, so I will not ask you to approve it. Save it from the Strategy panel instead."
CARD_TOO_LONG_PLAIN = "That is too long to show in full on a confirm card, so I will not ask you to approve it."  # every card but a strategy save
TOKEN_KEPT = "token kept for the confirm card"
FAST_SAY = "looked up directly"
SCREEN_TOO_LONG = "the whole market is too long to show; call screen with symbols, or with sort and limit, or call quote"
SCREEN_SORT_ROWS = 25  # a sorted screen with no limit shows the model at most this many top rows
_LINE_CHARS = 500  # this and the next two are the page's bounds (``chat.job``): a card the page would cut is never made
_LINE_ESCAPED = 2000
_CARD_LINES = 20
_NAME_CHARS = 60
_REPLACE_TITLE = "Replace the saved strategy?"
_TITLES = {
    "analyse": "Run a fresh analysis?",
    "verdict": "Make a new verdict?",
    "backtest": "Run a backtest?",
    "jobs_on": "Switch a data job on?",
    "jobs_off": "Switch a data job off?",
    "jobs_every": "Change how often a data job runs?",
    "jobs_run": "Run a data job now?",
    "strategies_save": "Save this strategy?",
    "trade_cancel": "Cancel this order?",
    "trade_kill": "Switch trading off? Open paper orders are cancelled; live orders are not.",
}
_PAPER_TITLE = "Place this paper order?"


@dataclass(frozen=True)
class Card:
    id: str
    kind: str
    tool: str
    title: str
    lines: list[str]


@dataclass(frozen=True)
class TurnResult:
    reply: str | None
    card: Card | None
    disclaimer: bool
    steps: int  # model calls made in this turn
    stopped: str | None  # why it ended early: "steps", "ceiling", "no_model", "error" or "expired"
    route: Literal["model", "fast"] = "model"  # "fast": answered from one quote call, no model
    source: str = ""  # which model answered (the client's ``last_source``); empty when none did


class _NoModel(AthenaError):
    """No router could be built for the chat."""


class _LazyChat:
    """The chat's model, built when it is first asked: a dismissed card needs none."""

    name = "chat"

    def __init__(self, settings: ChatSettings):
        self._settings = settings
        self._client: ChatClient | None = None

    @property
    def last_source(self) -> str:
        return str(getattr(self._client, "last_source", ""))

    def complete(self, system: str, user: str) -> str:
        if self._client is None:
            try:
                # absolute: the ceiling, the ledger and the health list must not depend on the directory the job started in
                meter = _lazy("Meter")(usage_path=paths.ROOT / _lazy("USAGE_PATH"), budget_path=paths.ROOT / _lazy("BUDGET_PATH"))
                router = _lazy("build_router")(meter=meter, cache=None, health_path=paths.ROOT / _lazy("HEALTH_PATH"), private=self._settings.broker_tools,
                                               allow_free_private=self._settings.allow_free_private)
                self._client = router.client_for("chat")
            except AthenaError as exc:
                raise _NoModel(str(exc)) from None
        return self._client.complete(system, user)


def chat_llm(settings: ChatSettings) -> ChatClient:
    """The metered, uncached ``chat`` role; with broker tools on, routed as private."""
    return _LazyChat(settings)


class _Turn:
    def __init__(self, llm: ChatClient, call: Callable[[str, dict], dict], settings: ChatSettings, root: Path, emit: Emit,
                 now: Callable[[], datetime], cache: ToolCache | None = None):
        self.llm, self.call, self.settings, self.root, self.emit, self.now = llm, call, settings, root, emit, now
        self.cache = cache
        entries = history.today(root, now())[0]
        if settings.broker_tools:
            self.entries = entries
        else:  # not routed as private: nothing a broker tool returned, or a reply made from it, is sent again
            self.entries = [entry for entry in entries if entry.role == "user" or not entry.private]
        self.private = any(entry.private for entry in self.entries)  # the model is shown broker data, so what it says may repeat it
        # a rating anywhere in what the model is shown can be repeated, so the reply carries the notice
        self.disclaimer = any(entry.disclaimer for entry in self.entries)
        self.steps = 0
        self.route: Literal["model", "fast"] = "model"
        self.notes: list[str] = []  # said under whatever reply ends the turn

    def add(self, role: str, text: str, **fields: object) -> None:
        # privacy belongs to the data, not to the switch: any call that names a broker tool holds order or account fields
        private = role != "user" and (self.private or _is_broker(fields.get("tool")))
        entry = history.cleaned(Entry(at=self.now().isoformat(), role=role, text=text, private=private, **fields))  # type: ignore[arg-type]
        self.private = self.private or private
        history.append(entry, self.root)
        self.entries.append(entry)

    def step(self, n: int, tool: str | None, said: str) -> None:
        self.emit({"event": "step", "n": n, "tool": None if tool is None else tools.redact(tool)[:_NAME_CHARS], "say": tools.redact(said)})

    def done(self, reply: str, stopped: str | None = None) -> TurnResult:
        text = "\n\n".join([tools.redact(reply).strip() or EMPTY, *self.notes])
        self.add("assistant", text, disclaimer=self.disclaimer)
        return TurnResult(text, None, self.disclaimer, self.steps, stopped, self.route, self.source())

    def source(self) -> str:
        """Which model answered this turn; empty when no model was called."""
        return str(getattr(self.llm, "last_source", "")) if self.steps > 0 and self.route == "model" else ""

    def ask(self, kind: Literal["tool", "paper_order"], tool: str, args: dict, title: str, lines: list[str], steps_left: int,
            secret: str | None = None, done: str = "") -> TurnResult:
        """End the turn with a card; when it cannot be shown in full, with a reply that says so and nothing waiting.

        ``done`` says what a click has just run, as in ``run``, and leads that reply.
        """
        shown = card_lines(lines)
        if shown is None:  # a person approves what they can read, so there is no partial card
            return self.done(done + (CARD_TOO_LONG if tool == "strategies_save" else CARD_TOO_LONG_PLAIN), "error")
        card = Card(secrets.token_hex(8), kind, tool, title, shown)
        history.save_pending(Pending(card.id, kind, tool, args, steps_left, self.now().isoformat(), secret), self.root)
        self.add("card", card.title, tool=tool, args=args, card=asdict(card), disclaimer=self.disclaimer)
        return TurnResult(None, card, self.disclaimer, self.steps, None, self.route, self.source())

    def refusal(self, name: str, args: dict) -> dict | None:
        """Why the chat will not run this call; None when it may."""
        if not policy.is_offered(name, self.settings.broker_tools):
            return fail(f"{name[:_NAME_CHARS]} is not available in the chat", "use one of the listed tools")
        if name == "trade_cancel" and not self.paper_mode():  # live is preview only; an unreadable mode is not taken for paper. trade_kill stays: in live mode it only switches trading off
            return fail(CANCEL_AT_CONSOLE, _lazy("t_trade").CONFIRM_AT_CONSOLE)
        return schema.unknown_arguments(name, args)

    def paper_mode(self) -> bool:
        """Whether the trading mode is paper, read from ``brokers_status`` (limits only: no broker login)."""
        status = self.call("brokers_status", {})
        data = status.get("data") if status.get("ok") is True else None
        return isinstance(data, dict) and data.get("mode") == _lazy("t_trade").PAPER_MODE

    def record(self, name: str, args: dict, result: dict, secret: str | None = None, refused: bool = False) -> None:
        """Keep a tool's answer for the model and the page, without ``secret`` wherever it turns up."""
        rated = bool(result.get("disclaimer"))
        if rated:  # first, so that a long result that is cut for the model keeps it
            result = {"disclaimer": result["disclaimer"], **result}
            self.disclaimer = True
        if name == "trade_preview":  # the token never leaves the call, however the answer is shaped
            result, found = _without_token(result)
            secret = secret or found
        elif name == "research":
            result = _research_for_the_model(result)
        elif name == "backtest":
            result = _backtest_for_the_model(result)
        elif name == "screen":
            result = _screen_for_the_model(result, args)
        elif name == "quote":
            result = _quote_for_the_model(result)
        text = dumps(result)
        if secret:
            text = text.replace(secret, TOKEN_KEPT)
        self.add("tool", text, tool=name[:_NAME_CHARS], args=args or None, ok=result.get("ok") is True, disclaimer=rated, refused=refused)

    def preview(self, args: dict, result: dict, steps_left: int, done: str = "") -> TurnResult | None:
        """``trade_preview``: the token leaves the answer here. In paper mode an order that passed becomes a card."""
        result, token = _without_token(result)
        self.record("trade_preview", args, result, secret=token)
        data = result.get("data")
        if not isinstance(data, dict):
            return None
        lines = [str(line) for line in data["lines"]] if isinstance(data.get("lines"), list) else []
        t_trade = _lazy("t_trade")
        if data.get("mode") == t_trade.LIVE_MODE and t_trade.CONFIRM_AT_CONSOLE not in self.notes:
            self.notes.append(t_trade.CONFIRM_AT_CONSOLE)
        if not (token and data.get("mode") == t_trade.PAPER_MODE and data.get("ok_to_send") is True):
            return None
        shown = [line for line in lines if line != TOKEN_KEPT]
        return self.ask("paper_order", "trade_confirm", args, _PAPER_TITLE, [*shown, *_argument_lines({"reason": args.get("reason")})],
                        steps_left, secret=token, done=done)

    def run(self, budget: int, used: int = 0, done: str = "") -> TurnResult:
        """Ask the model for steps until it replies, a card is needed or ``budget`` model calls are made.

        ``used`` is the number of steps the message took before a click, for the page's count; ``done`` says what a click
        has just run, and leads a reply that reports a failure to carry on.
        """
        offered = policy.offered(self.settings.broker_tools)
        system = protocol.build_system(offered)
        while self.steps < budget:
            try:
                answer = self.llm.complete(system, protocol.build_user(self.entries))
                banner = str(getattr(self.llm, "last_source", "")).split(":", 1)[0] in _lazy("AGENTS")  # only a coding agent prints status lines
            except (_lazy("BudgetExceeded"), _lazy("BudgetUnavailable")):
                return self.done(done + CEILING, "ceiling")
            except _NoModel:
                return self.done(done + NO_MODEL + (NO_FREE_MODELS if self.settings.broker_tools else ""), "no_model")
            except AthenaError:
                return self.done(done + NO_ANSWER, "error")
            self.steps += 1
            step = protocol.parse_step(answer, banner)
            if isinstance(step, protocol.Reply):
                self.step(used + self.steps, None, "")
                return self.done(step.text)
            name, args = step.tool, {key: value for key, value in step.args.items() if value is not None}
            self.step(used + self.steps, name, step.say)
            refused = self.refusal(name, args)
            if refused is not None:
                self.record(name, args, refused, refused=True)
            elif policy.needs_confirm(name, args):
                described = [schema.describe(tools.REGISTRY[name])]
                title = _TITLES.get(name, f"Run {name}?")
                if name == "backtest":  # the symbols, the dates and the time it may take, in words, before the raw arguments
                    described.append(_lazy("t_backtest").backtest_card_line(args))
                elif name == "strategies_save":  # what is saved and what it overwrites, and the strategy itself in full: the person approves what they can read
                    described += _lazy("t_backtest").strategies_save_card_line(args)
                    title = _REPLACE_TITLE if args.get("replace") is True else title
                lines = [*described, *_argument_lines(args)]
                return self.ask("tool", name, args, title, lines, budget - self.steps, done=done)
            elif name == "trade_preview":
                card = self.preview(args, self.call(name, args), budget - self.steps, done)
                if card is not None:
                    return card
            else:
                self.record(name, args, cached_call(self.cache, self.call, name, args)[0])
        return self.done(done + STEP_LIMIT, "steps")


def _is_broker(name: object) -> bool:
    """Does a call of this tool hold account or order fields."""
    rule = policy.RULES.get(name) if isinstance(name, str) else None
    return name == "trade_confirm" or (rule is not None and rule.broker)


def _without_token(result: dict) -> tuple[dict, str | None]:
    """``result`` with every ``token`` key gone and every text that held the token replaced; and the token."""
    found: list[str] = []

    def collect(value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(key, str) and key.lower() == "token" and isinstance(item, str) and item:
                    found.append(item)
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    def strip(value: object) -> object:
        if isinstance(value, dict):
            return {key: strip(item) for key, item in value.items() if not (isinstance(key, str) and key.lower() == "token")}
        if isinstance(value, list):
            return [strip(item) for item in value]
        if isinstance(value, str) and any(token in value for token in found):
            return TOKEN_KEPT
        return value

    collect(result)
    return strip(result), (found[0] if found else None)  # type: ignore[return-value]


def _research_for_the_model(result: dict) -> dict:
    """The verdict and the valuation first, then the rest; the long statements are left to the ``fundamentals`` tool, so the
    verdict (the last part of the answer) is not cut off."""
    data = result.get("data")
    if result.get("ok") is not True or not isinstance(data, dict):
        return result
    parts = {name: data[name] for name in ("verdict", "valuation") if name in data}
    parts.update({name: part for name, part in data.items() if name not in parts and name != "fundamentals"})
    if "fundamentals" in data:
        part = data["fundamentals"]
        failed = isinstance(part, dict) and "error" in part
        parts["fundamentals"] = part if failed else {"left_out": "the statements are long; call the fundamentals tool for them"}
    return {**result, "data": parts}


def _fit_rows(result: dict, rows: list, extra: dict, total: int | None = None) -> dict:
    """``result`` with as many of ``rows`` as fit in what the model is shown, and how many that is of how many there are, so that
    a cut list is never taken for the whole answer."""
    total = len(rows) if total is None else total

    def build(shown: int) -> dict:
        data = {**extra, "rows": rows[:shown], "rows_total": total, "rows_shown": shown}
        if shown < total:
            data["left_out"] = "more rows than fit; ask again with fewer symbols or a smaller limit for the rest"
        return {**result, "data": data}

    low, high = 1, len(rows)  # the most rows that fit, by halving: a handful of serialisations whatever the row count
    if high <= low or len(dumps(build(high))) <= protocol.RESULT_CHARS:
        return build(max(high, 1) if rows else 0)
    while low < high:
        middle = (low + high + 1) // 2
        if len(dumps(build(middle))) <= protocol.RESULT_CHARS:
            low = middle
        else:
            high = middle - 1
    return build(low)


def _compact(row: object, columns: tuple[str, ...]) -> object:
    """A table row cut to ``columns`` with its figures rounded; anything that is not a row as it is."""
    if not isinstance(row, dict):
        return row
    return {name: round(row[name], 4) if isinstance(row[name], float) else row[name] for name in columns if name in row}


def _screen_for_the_model(result: dict, args: dict | None = None) -> dict:
    """A screen answer that fits is shown whole. One that does not and was asked for (symbols, a sort or a limit) is a compact
    table: the quote columns and the sort column, as many rows as fit, and how many there are. A whole-market call, which
    is the only one that is never short enough, is a row count and a hint."""
    args = args or {}
    data = result.get("data")
    if result.get("ok") is not True or len(dumps(result)) <= protocol.RESULT_CHARS:
        return result
    rows = data if isinstance(data, list) else data.get("rows") if isinstance(data, dict) else None
    count = len(rows) if isinstance(rows, list) else 0
    if not any(args.get(name) for name in ("symbols", "sort", "limit")) or not isinstance(rows, list):
        return {**result, "data": {"rows": count, "left_out": SCREEN_TOO_LONG}}
    columns = (*t_research.QUOTE_FIELDS, *([args["sort"]] if isinstance(args.get("sort"), str) and args["sort"] not in t_research.QUOTE_FIELDS else []))
    extra = {key: value for key, value in data.items() if key != "rows"} if isinstance(data, dict) else {}
    first = next((row for row in rows if isinstance(row, dict)), {})
    left = [name for name in first if name not in columns]
    if left:  # said, so that the model does not take a missing pe or market cap for a missing figure
        extra["columns_left_out"] = left
        extra["columns_note"] = "these columns were not shown; the screen tool has no columns argument, so ask for them with the fundamentals or research tool"
    if not any(args.get(name) for name in ("symbols", "limit")):  # a sort of the whole market: its top rows, not all of them
        rows = rows[:SCREEN_SORT_ROWS]
        return _fit_rows(result, [_compact(row, columns) for row in rows], extra, total=count)
    return _fit_rows(result, [_compact(row, columns) for row in rows], extra)


def _quote_for_the_model(result: dict) -> dict:
    """A quote of many symbols that does not fit is the same compact table, with how many rows are shown."""
    data = result.get("data")
    if result.get("ok") is not True or not isinstance(data, dict) or not isinstance(data.get("rows"), list) or len(dumps(result)) <= protocol.RESULT_CHARS:
        return result
    extra = {key: value for key, value in data.items() if key != "rows"}
    return _fit_rows(result, [_compact(row, t_research.QUOTE_FIELDS) for row in data["rows"]], extra)


def _backtest_for_the_model(result: dict) -> dict:
    """What a backtest says that fits what the history keeps: who ran and who did not, the comparison table and each symbol's window and
    notes. The per-rule panels, the trades and the long text are left out, so that the symbols not run (the last thing the answer
    says) are never cut off; the rest is in the dashboard's backtest view."""
    data = result.get("data")
    if result.get("ok") is not True or not isinstance(data, dict) or len(dumps(result)) <= protocol.RESULT_CHARS:
        return result  # an answer that fits is shown whole
    rows = [row for row in data.get("symbols", []) if isinstance(row, dict)]
    differs = [f"{row.get('symbol')}/{panel.get('rule')}" for row in rows for panel in row.get("panels", []) if isinstance(panel, dict) and panel.get("blinded_identical") is False]
    windows: list[str] = []
    said: dict[str, list[str]] = {}  # each distinct note or moved start, with the symbols it belongs to
    for row in rows:
        if row.get("ok") is not True:
            continue
        window = row.get("window") if isinstance(row.get("window"), dict) else {}
        windows.append(f"{row.get('symbol')} {window.get('from')}..{window.get('to')} {window.get('bars')} bars")
        for text in [window.get("moved"), window.get("clipped"), *(row.get("notes") or [])]:
            if text:
                symbols = said.setdefault(str(text)[:200], [])
                if str(row.get("symbol")) not in symbols:  # the worker puts a moved start in the notes as well as in the window: one entry each
                    symbols.append(str(row.get("symbol")))
    columns = ["symbol", "rule", "return", "buy_hold", "excess", "yearly", "drawdown", "sharpe", "trades", "win_rate", "window_differs"]
    keys = ["symbol", "rule", "total_return", "benchmark_total_return", "excess_return", "cagr", "max_drawdown", "sharpe", "trades", "win_rate", "window_differs"]
    table = [[round(value, 3) if isinstance(value, float) else value for value in (row.get(key) for key in keys)] for row in data.get("comparison", []) if isinstance(row, dict)]
    assumptions = next((str(row["assumptions"])[:200] for row in rows if row.get("assumptions")), "")
    kept = {
        "request": data.get("request"),
        "not_run": data.get("not_run", []),
        "failed": [{"symbol": row.get("symbol"), "error": str(row.get("error"))[:240]} for row in rows if row.get("ok") is not True],
        "blinding_differs": differs,  # a rule whose trades changed when the ticker and dates were hidden: its result is not to be trusted
        "windows": windows,
        "window_notes": [{"symbols": symbols, "note": note} for note, symbols in said.items()],
        "columns": columns,
        "comparison": table,
        "assumptions": assumptions,
        "limitations": data.get("limitations", []),
        "left_out": "the per-rule tables and trades: run it again in the dashboard's backtest panel to see them",
    }
    return {**result, "data": kept}


def card_lines(lines: list[str]) -> list[str] | None:
    """``lines`` as a card shows them: split, never cut, into pieces the page keeps whole; None when a card cannot hold them all.

    Each line is redacted before it is split, key shapes too, so that no secret is left in two halves that a later cleaning
    would not know. A piece is measured as ``history.cut`` measures it.
    """
    pieces: list[str] = []
    for line in lines:
        text = history.cleaned_value(line)
        start, used = 0, 0
        for end, char in enumerate(text):
            size = len(json.dumps(char)) - 2
            if end - start == _LINE_CHARS or used + size > _LINE_ESCAPED:
                pieces.append(text[start:end])
                start, used = end, 0
            used += size
        pieces.append(text[start:])
    return pieces if len(pieces) <= _CARD_LINES else None


def _argument_lines(args: dict) -> list[str]:
    """One line per argument, as JSON, so that a value with a line break cannot look like another argument."""
    return [f"{key}: {json.dumps(value, default=str)}" for key, value in args.items()]


def run_message(text: str, *, llm: ChatClient, call: Callable[[str, dict], dict] = tools.call, settings: ChatSettings,
                root: Path = CHAT_DIR, emit: Emit, now: Callable[[], datetime], cache: ToolCache | None = None,
                fast_path: bool = False, resolve: Callable[[str], str | None] = t_research.resolve_symbol) -> TurnResult:
    """One message from the user. With ``fast_path``, a plain price question is answered from one ``quote`` call and no model
    (it never builds the model); anything else goes through the loop."""
    turn = _Turn(llm, call, settings, root, emit, now, cache)
    turn.add("user", tools.redact(text.strip())[:protocol.MESSAGE_CHARS])
    if fast_path:
        answer = fast.try_fast(text, resolve=resolve, call=call, cache=cache)
        if answer is not None:
            turn.route = "fast"
            turn.record(answer.tool, answer.args, answer.result)
            turn.step(0, answer.tool, FAST_SAY)
            return turn.done(answer.reply)
    tools.load_all()  # every tool the model may name is registered now: the fast path above loads only what a quote needs
    return turn.run(protocol.MAX_STEPS)


def run_confirmed(action_id: str, decision: Literal["run", "dismiss"], *, llm: ChatClient,
                  call: Callable[[str, dict], dict] = tools.call, settings: ChatSettings, root: Path = CHAT_DIR, emit: Emit,
                  now: Callable[[], datetime], cache: ToolCache | None = None) -> TurnResult:
    """The user's click on a card. Only ``"run"`` runs anything; a dismissal calls no model. The card's own tool is never
    read from the cache (a tool that needs a click is not cacheable); the cache serves the reads of the steps after it."""
    turn = _Turn(llm, call, settings, root, emit, now, cache)
    card = history.take_pending(action_id, root, now())
    if card is None:
        return turn.done(NO_CARD, "expired")
    paper = card.kind == "paper_order"
    name = "trade_confirm" if paper else card.tool
    if decision != "run":
        turn.add("note", f"Dismissed: {_PAPER_TITLE if paper else _TITLES.get(name, name)}")
        return TurnResult(None, None, turn.disclaimer, 0, None)
    tools.load_all()
    if paper:  # ``trade_confirm`` is never offered to the model; this card is the one way to it
        allowed = settings.broker_tools and bool(card.secret)
        refused = None if allowed else fail("broker tools are switched off, so no order was placed", "switch them on and preview again")
    else:
        refused = turn.refusal(name, card.args)
        if refused is None and not policy.needs_confirm(name, card.args):  # a card exists because a click was needed
            refused = fail(f"{name} does not need a card, so it is not run from one", "ask again")
    if refused is not None:
        turn.record(name, card.args, refused, refused=True)
        return turn.done(str(refused["error"]), "error")
    left = max(0, min(card.steps_left, protocol.MAX_STEPS))
    used = protocol.MAX_STEPS - left
    turn.step(used, name, f"running {name}")
    result = call(name, {"token": card.secret} if paper else card.args)
    turn.record(name, card.args, result, secret=card.secret)
    outcome = "done" if result.get("ok") is True else f"it failed: {str(result.get('error', ''))[:_LINE_CHARS]}"
    done = f"{name} ran ({outcome}). "
    if card.secret:
        done = done.replace(card.secret, TOKEN_KEPT)
    return turn.run(left, used, done)
