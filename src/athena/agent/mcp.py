"""The MCP server: every tool in the shared registry, offered over standard input and output.

One MCP tool per registry entry, so the ``athena`` command, this server and the dashboard chat
cannot drift apart. A call returns the tool's one JSON envelope as a single text block, and the
result is marked as an error when the envelope says ``ok: false``.

Two rules keep the wire clean and the order desk safe:

- Standard output is the protocol channel, so each call runs with ``sys.stdout`` sent to
  ``sys.stderr``. That switch is process-wide, so calls run one at a time.
- Nothing here adds a way to send a real order: the tools are the registry's, and
  ``trade_confirm`` refuses in live mode.

Run it with ``athena mcp`` or ``python -m athena.agent.mcp``. This module is called ``mcp`` like
the SDK it uses; the imports below are absolute, so they reach the SDK, not this file.
"""
from __future__ import annotations

import contextlib
import importlib.metadata
import sys
import threading
from typing import Any

import anyio
import anyio.to_thread
import mcp_types as types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

from athena.agent import paths, tools
from athena.agent.envelope import dumps, fail

SERVER_NAME = "athena"
INSTRUCTIONS = (
    "Athena fund manager. Every tool answers with one JSON object: {ok, data, as_of} when it worked, "
    "{ok: false, error, hint} when it did not. No tool sends a real order: in live mode a person "
    "confirms at a console. A `disclaimer` field comes with a rating: pass it on with any rating "
    "you repeat."
)
CHANGES_STATE = " Changes local state."
# Cancel and kill act on the broker's own orders when the mode is live, which is more than a local change.
CHANGES_STATE_AND_BROKER = " Changes local state; in live mode acts on real orders at the broker."
ACTS_ON_BROKER_TOOLS = frozenset({"trade_cancel", "trade_kill"})
SPENDS_MODEL_CALLS = " Spends model calls."

# The MCP hints that the registry does not carry, in one place so what a client asks a person to approve
# is decided here and nowhere else. ``destructiveHint``: the tool cancels orders or stops a running process.
DESTRUCTIVE_TOOLS = frozenset({"trade_cancel", "trade_kill", "dashboard_stop"})
# ``openWorldHint``: the tool reaches a broker, the network or a model. Every ``trade_*`` tool counts, and so
# does each tool in this set; any other tool counts when the registry says it ``calls_model``.
# ``brokers_portfolio`` is: it logs in to the configured broker and reads its book. ``brokers_status`` is not in it: it reads the limits file and the list of known brokers, and calls nobody.
OPEN_WORLD_TOOLS = frozenset({"backtest", "analyse", "verdict", "dashboard_start", "brokers_portfolio"})
OPEN_WORLD_PREFIXES = ("trade_",)

_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}

# The stdout switch in ``_run_one`` is process-wide, so one tool runs at a time, across every server in the process.
_ONE_AT_A_TIME = threading.Lock()
# So that one worker thread waits for that lock, not one per queued call: a burst of calls cannot use up the thread pool.
_ONE_THREAD = anyio.CapacityLimiter(1)


def _json_type(param: tools.Param) -> str:
    try:
        return _JSON_TYPES[param.kind]
    except KeyError:
        raise TypeError(f"parameter {param.name!r} has a type with no JSON form: {param.kind!r}") from None


def input_schema(tool: tools.Tool) -> dict[str, Any]:
    """The JSON schema of a tool's arguments, from its ``Param`` list."""
    properties: dict[str, Any] = {}
    for param in tool.params:
        item: dict[str, Any] = {"type": _json_type(param)}
        if param.choices:
            item["enum"] = list(param.choices)
        prop = {"type": "array", "items": item} if param.many else item
        prop["description"] = param.help
        if param.default is not None:
            prop["default"] = param.default
        properties[param.name] = prop
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    required = [param.name for param in tool.params if param.required]
    if required:
        schema["required"] = required
    return schema


def describe(tool: tools.Tool) -> str:
    """The tool's summary, then what a caller should know before using it."""
    says_model_calls = "model call" in tool.summary.lower()  # do not say it twice
    changes = CHANGES_STATE_AND_BROKER if tool.name in ACTS_ON_BROKER_TOOLS else CHANGES_STATE
    notes = ("" if tool.read_only else changes) + (SPENDS_MODEL_CALLS if tool.calls_model and not says_model_calls else "")
    if not notes:
        return tool.summary
    # a summary with no full stop would run into the note
    return (tool.summary if tool.summary.endswith((".", "!", "?")) else tool.summary + ".") + notes


def is_open_world(tool: tools.Tool) -> bool:
    """Does the tool reach a broker, the network or a model."""
    return tool.calls_model or tool.name in OPEN_WORLD_TOOLS or tool.name.startswith(OPEN_WORLD_PREFIXES)


def _mcp_tool(tool: tools.Tool) -> types.Tool:
    return types.Tool(
        name=tool.name,
        description=describe(tool),
        input_schema=input_schema(tool),
        annotations=types.ToolAnnotations(
            read_only_hint=tool.read_only,
            destructive_hint=tool.name in DESTRUCTIVE_TOOLS,
            open_world_hint=is_open_world(tool),
        ),
    )


def _run_one(name: str, args: dict) -> dict:
    """Run one tool with stray printing sent to stderr, never between two other calls."""
    with _ONE_AT_A_TIME, contextlib.redirect_stdout(sys.stderr):
        return tools.call(name, args)


def _as_result(result: Any) -> types.CallToolResult:
    ok = isinstance(result, dict) and result.get("ok") is True
    try:
        text = dumps(result)
    except (TypeError, ValueError):  # a result JSON cannot hold: say so instead of dropping the call
        text, ok = dumps(fail("the tool's result could not be written as JSON", "run the same command with `athena`")), False
    return types.CallToolResult(content=[types.TextContent(text=text)], is_error=not ok)


async def _list_tools(ctx: ServerRequestContext, params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
    return types.ListToolsResult(tools=[_mcp_tool(tool) for _, tool in sorted(tools.REGISTRY.items())])


def unknown_arguments(name: str, given: Any) -> dict | None:
    """A failure naming the arguments the tool does not have, or None when there are none (or the tool is not known).

    The tools read the keys they know and would drop the rest without a word, so a misspelt option (``from`` for ``years``)
    would run the call as if it had not been given. Better to say so.
    """
    tool = tools.REGISTRY.get(name)
    if tool is None or not isinstance(given, dict):
        return None
    known = [param.name for param in tool.params]
    extra = sorted(str(key)[:40] for key in given if key not in known)
    if not extra:
        return None
    return fail(
        f"unknown argument(s) for {name}: {', '.join(extra)}",
        f"the arguments of {name} are: {', '.join(known) or 'none'}",
    )


async def _call_tool(ctx: ServerRequestContext, params: types.CallToolRequestParams) -> types.CallToolResult:
    unknown = unknown_arguments(params.name, params.arguments)
    if unknown is not None:
        return _as_result(unknown)
    # A JSON null means "not given"; the tools read a missing key and a null the same way.
    args = {key: value for key, value in (params.arguments or {}).items() if value is not None}
    # ``tools.call`` is synchronous and can take a while (a backtest, a probe): keep the event loop free.
    result = await anyio.to_thread.run_sync(_run_one, params.name, args, limiter=_ONE_THREAD)
    return _as_result(result)


def _version() -> str:
    try:
        return importlib.metadata.version("athena")
    except importlib.metadata.PackageNotFoundError:  # run from a source checkout that was never installed
        return "0"


def build_server() -> Server:
    """The MCP server with one tool per registry entry."""
    tools.load_all()
    return Server(
        SERVER_NAME,
        version=_version(),
        instructions=INSTRUCTIONS,
        on_list_tools=_list_tools,
        on_call_tool=_call_tool,
    )


def main() -> int:
    """Serve over standard input and output until the client closes it. Returns the exit code."""
    paths.enter_root()  # every store is a path relative to the root, whatever directory the client started this in
    if sys.stdin is None or sys.stdout is None:  # started with a standard stream closed: there is no client to serve
        with contextlib.suppress(Exception):
            print("athena mcp: standard input and output must be open", file=sys.stderr)
        return 0
    server = build_server()

    async def serve() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    with contextlib.suppress(KeyboardInterrupt):
        anyio.run(serve)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
