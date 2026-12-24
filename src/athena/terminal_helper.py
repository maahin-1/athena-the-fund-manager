"""A long-running helper for the terminal server: the Fundamentals page, the valuation and the split-adjusted daily bars, from one warm process.

Starting Python and importing the modules took most of each request (about 1.2 s of 1.3 s for a page); kept running, a page takes about 0.1 s, a
valuation 0.2 s and a chart's daily bars 0.3 s. Each request runs the same command-line entry the server used to start (`athena.fundamentals.page`,
`athena.valuation.page`, `athena.warehouse.chart_bars`) with the same arguments, so the answer is byte for byte what the command prints.

    python -m athena.terminal_helper [--no-warm]

    in:   {"id": 1, "op": "page", "args": ["TCS", "--basis", "consolidated", "--store", ".athena/fundamentals.duckdb", "--price", "3200"]}
    out:  {"ready": true}                                        (once, when the modules are loaded)
          {"id": 1, "ok": true, "out": "<what the command printed>"}
          {"id": 1, "ok": false, "error": "ClassName"}           (the server then runs the command itself, as before)

Anything else the libraries print goes to stderr, so stdout carries only protocol lines."""
from __future__ import annotations

import contextlib
import io
import json
import sys
from collections.abc import Callable, Sequence
from typing import Any, TextIO

MAX_ARGS = 16
MAX_ARG = 300


def portfolio(argv: Sequence[str]) -> int:
    """The ``brokers_portfolio`` tool's envelope, as one line of JSON. Whatever a library prints while the brokers are read goes to stderr, not into the reply."""
    from athena.agent import tools
    from athena.agent.envelope import dumps

    with contextlib.redirect_stdout(sys.stderr):  # loading the tools prints too: nothing may reach stdout but the reply
        tools.load_all()
        result = tools.call("brokers_portfolio", {})
    print(dumps(result))
    return 0


def models_status(argv: Sequence[str]) -> int:
    from athena import terminal_models

    return terminal_models.models_status(argv)


def models_key_set(argv: Sequence[str]) -> int:
    from athena import terminal_models

    return terminal_models.key_set(argv)


def models_key_delete(argv: Sequence[str]) -> int:
    from athena import terminal_models

    return terminal_models.key_delete(argv)


def _chat(name: str) -> Callable[[Sequence[str]], int]:
    """A chat operation, imported when it is first called, so the helper starts without them."""
    def run(argv: Sequence[str]) -> int:
        from athena import terminal_chat

        return getattr(terminal_chat, name)(argv)

    run.__name__ = name
    return run


def _jobs(name: str) -> Callable[[Sequence[str]], int]:
    """A jobs panel operation, imported when it is first called, like the chat's."""
    def run(argv: Sequence[str]) -> int:
        from athena import terminal_jobs

        return getattr(terminal_jobs, name)(argv)

    run.__name__ = name
    return run


# --- Connections (Task 7): provider and agent status, the broker guide ---
CONNECTIONS_OPERATIONS = ("connections_status", "broker_guide", "agent_login")


def _connections(name: str) -> Callable[[Sequence[str]], int]:
    """A Connections operation, imported when it is first called."""
    def run(argv: Sequence[str]) -> int:
        from athena import connections

        return getattr(connections, {"broker_guide": "broker_guide_op", "agent_login": "agent_login_op"}.get(name, name))(argv)

    run.__name__ = name
    return run


# --- end Connections ---

# --- Model picker (Task 6): the view, the picks, other APIs and their keys (imported on first use) ---
PICKER_OPERATIONS = ("models_picker", "models_picks_save", "models_custom_save", "models_custom_delete", "models_custom_key_set", "models_custom_key_delete")
_PICKER_FUNCTIONS = {"models_picker": "models_picker", "models_picks_save": "picks_save", "models_custom_save": "custom_save",
                     "models_custom_delete": "custom_delete", "models_custom_key_set": "custom_key_set", "models_custom_key_delete": "custom_key_delete"}


def _picker(name: str) -> Callable[[Sequence[str]], int]:
    """A model picker operation, imported when it is first called, so the helper starts without it."""
    def run(argv: Sequence[str]) -> int:
        from athena import terminal_models

        return getattr(terminal_models, _PICKER_FUNCTIONS[name])(argv)

    run.__name__ = name
    return run


# --- end Model picker ---

# --- The acknowledgement of a contained coding agent: set and withdraw (imported on first use) ---
ACK_OPERATIONS = ("agent_ack_set", "agent_ack_delete")


def _ack(name: str) -> Callable[[Sequence[str]], int]:
    def run(argv: Sequence[str]) -> int:
        from athena import terminal_models

        return getattr(terminal_models, name)(argv)

    run.__name__ = name
    return run


# --- end acknowledgement ---

JOBS_OPERATIONS = ("jobs_view", "jobs_set", "jobs_run")
CHAT_OPERATIONS = ("chat_history", "chat_clear", "chat_settings_get", "chat_settings_set", "models_settings_save", "setup_status")


# --- OpenRouter OAuth PKCE (imported on first use) ---
def oauth_openrouter_start(argv: Sequence[str]) -> int:
    from athena import terminal_models

    return terminal_models.oauth_start(argv)


def oauth_openrouter_finish(argv: Sequence[str]) -> int:
    from athena import terminal_models

    return terminal_models.oauth_finish(argv)


OAUTH_OPERATIONS = ("oauth_openrouter_start", "oauth_openrouter_finish")
# --- end OpenRouter OAuth PKCE ---


def operations() -> dict[str, Callable[[Sequence[str]], int]]:
    from athena.flow import board
    from athena.fundamentals import page
    from athena.valuation import page as valuation
    from athena.warehouse import chart_bars

    return {"page": page.main, "valuation": valuation.main, "chart_bars": chart_bars.main, "flow_board": board.main, "portfolio": portfolio,
            "models_status": models_status, "models_key_set": models_key_set, "models_key_delete": models_key_delete,
            **{name: globals()[name] for name in OAUTH_OPERATIONS},
            **{name: _chat(name) for name in CHAT_OPERATIONS}, **{name: _jobs(name) for name in JOBS_OPERATIONS},
            **{name: _connections(name) for name in CONNECTIONS_OPERATIONS}, **{name: _picker(name) for name in PICKER_OPERATIONS},
            **{name: _ack(name) for name in ACK_OPERATIONS}}


def handle(ops: dict[str, Callable[[Sequence[str]], int]], request: dict[str, Any]) -> dict[str, Any]:
    """The reply to one request. Never raises."""
    reply: dict[str, Any] = {"id": request.get("id")}
    op, args = request.get("op"), request.get("args")
    if op not in ops or not isinstance(args, list) or len(args) > MAX_ARGS or not all(isinstance(a, str) and len(a) <= MAX_ARG for a in args):
        return {**reply, "ok": False, "error": "bad request"}
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = ops[op](list(args))
    except SystemExit as exc:  # argparse refusing the arguments
        return {**reply, "ok": False, "error": f"exit {exc.code}"}
    except Exception as exc:  # the server falls back to running the command, which reports the failure its own way
        return {**reply, "ok": False, "error": type(exc).__name__}
    if code not in (0, None):
        return {**reply, "ok": False, "error": f"exit {code}"}
    return {**reply, "ok": True, "out": out.getvalue()}


def warm(ops: dict[str, Callable[[Sequence[str]], int]], symbol: str = "TCS") -> None:
    """One page and one valuation thrown away, so the setup the first call does (about 0.7 s) is not paid by the first page a person opens. A failure is ignored."""
    for op in ("page", "valuation"):
        if op in ops:
            handle(ops, {"op": op, "args": [symbol]})


def serve(lines: TextIO, write: TextIO, ops: dict[str, Callable[[Sequence[str]], int]]) -> None:
    write.write(json.dumps({"ready": True}) + "\n")
    write.flush()
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            request = {}
        reply = handle(ops, request if isinstance(request, dict) else {})
        write.write(json.dumps(reply) + "\n")
        write.flush()


def main(argv: Sequence[str] | None = None) -> int:
    """Serve requests on stdin. ``--no-warm`` skips the throwaway page and valuation: the pool that only reads the broker never asks for either."""
    args = list(sys.argv[1:] if argv is None else argv)
    protocol = sys.stdout
    sys.stdout = sys.stderr  # a stray print from a library must not break the protocol
    ops = operations()
    if "--no-warm" not in args:
        warm(ops)
    serve(sys.stdin, protocol, ops)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
