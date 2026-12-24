"""The ``athena`` command: one subcommand per tool in the shared registry.

Every command prints one JSON object (``--text`` prints it for a person) and
exits 0 when the tool succeeded, 1 when it failed and 2 for a usage mistake.
Required parameters are positional; optional ones are ``--name`` flags.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import sys
from collections.abc import Iterator, Sequence

from athena.agent import paths, tools
from athena.agent.envelope import dumps, fail

tools.load_all()


class _UsageError(Exception):
    """A command line argparse refused."""


class _Parser(argparse.ArgumentParser):
    """An argparse parser that raises instead of printing usage and exiting."""

    def error(self, message: str):  # noqa: ANN201
        raise _UsageError(message)


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


def _add_param(parser: argparse.ArgumentParser, param: tools.Param) -> None:
    """Map one tool parameter onto the leaf parser."""
    common: dict = {"help": param.help}
    if param.kind is bool:
        parser.add_argument(_flag(param.name), dest=param.name, action="store_true", default=None, **common)
        return
    common["type"] = param.kind
    if param.choices:
        common["choices"] = param.choices
    if param.many:
        common["nargs"] = "+"
    if param.required:
        parser.add_argument(param.name, **common)
    elif param.many:  # `--route a --route b` and `--route a b` both give [a, b]; a plain flag would keep only the last
        parser.add_argument(_flag(param.name), dest=param.name, default=None, action="extend", **common)
    else:
        parser.add_argument(_flag(param.name), dest=param.name, default=None, **common)


def build_parser() -> argparse.ArgumentParser:
    """One subparser per registered tool; grouped tools nest (``athena trade preview``)."""
    tools.load_all()
    parser = _Parser(prog="athena", description="Athena fund manager. Every command prints one JSON object.")
    parser.add_argument("--text", dest="as_text", action="store_true", help="print for a person instead of JSON")
    top = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    groups: dict[str, argparse._SubParsersAction] = {}
    for tool in sorted(tools.REGISTRY.values(), key=lambda t: t.cli_path):
        path = tool.cli_path
        holder = top
        if len(path) == 2:
            if path[0] not in groups:
                group = top.add_parser(path[0], help=f"{path[0]} tools")
                groups[path[0]] = group.add_subparsers(dest=f"{path[0]}_command", required=True, metavar="<command>")
            holder = groups[path[0]]
        leaf = holder.add_parser(path[-1], help=tool.summary, description=tool.summary)
        leaf.add_argument("--text", dest="as_text", action="store_true", default=argparse.SUPPRESS, help="print for a person instead of JSON")
        for param in tool.params:
            _add_param(leaf, param)
        leaf.set_defaults(_tool=tool.name)
    top.add_parser("mcp", help="serve every tool over MCP on standard input and output (for an agent client)").set_defaults(_mcp=True)
    return parser


def _args_for(tool: tools.Tool, ns: argparse.Namespace) -> dict:
    """The tool's argument dict: what was given, else the declared default."""
    args: dict = {}
    for param in tool.params:
        value = getattr(ns, param.name, None)
        if value is None:
            value = param.default
        if value is not None:
            args[param.name] = value
    return args


def render_text(result: dict) -> str:
    """The ``--text`` form of a result."""
    if not result.get("ok"):
        lines = [f"error: {result.get('error', '')}"]
        if result.get("hint"):
            lines.append(f"hint: {result['hint']}")
        return "\n".join(lines)
    data = result.get("data")
    if isinstance(data, dict) and isinstance(data.get("text"), str):
        body = data["text"]
    else:
        clean = json.loads(dumps(result))["data"]  # the same NaN-safe form the JSON mode prints
        body = json.dumps(clean, indent=2)
    return f"{body}\n{result['disclaimer']}" if result.get("disclaimer") else body


def _emit(text: str) -> None:
    """Print, falling back to ASCII on a console that cannot show the text."""
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"))


MCP_REQUIREMENT = "mcp==2.4.0"  # the version pyproject.toml and ci/python-constraints.txt pin
# The top-level modules of the MCP SDK and the packages it needs. A failed import of anything else is a
# bug in Athena, and is not reported as a missing package.
_SDK_MODULES = frozenset(
    {
        "mcp", "mcp_types", "anyio", "httpx2", "httpcore2", "h11", "idna", "jsonschema", "jsonschema_specifications",
        "referencing", "rpds", "attr", "attrs", "opentelemetry", "pydantic", "pydantic_core", "annotated_types",
        "typing_inspection", "typing_extensions", "jwt", "cryptography", "cffi", "pycparser", "multipart",
        "python_multipart", "sse_starlette", "starlette", "uvicorn", "click", "truststore", "certifi",
        "pywintypes", "pythoncom", "win32api", "win32con", "win32file", "win32pipe", "win32event", "win32security",
    }
)


def _serve_mcp() -> int:
    """``athena mcp``: not a registry tool, since it serves the registry rather than being in it."""
    try:
        server = importlib.import_module("athena.agent.mcp")  # by name, so a missing SDK is reported here and not at startup
    except ImportError as exc:
        if (exc.name or "").split(".")[0] not in _SDK_MODULES:
            raise
        print(dumps(fail("the MCP server needs the mcp package, which is not installed", f"pip install {MCP_REQUIREMENT}")))
        return 1
    return server.main()


def _own_strategy_path(ns: argparse.Namespace) -> None:
    """Make a relative ``--strategy`` file path absolute against the directory the command was typed in.

    The command moves to the repository root next, so a path left relative would name another file.
    JSON text given in place of a path is left as it is.
    """
    strategy = getattr(ns, "strategy", None)
    if isinstance(strategy, str) and strategy.strip() and not strategy.lstrip().startswith("{"):
        ns.strategy = os.path.abspath(strategy)


@contextlib.contextmanager
def _stdout_to_stderr() -> Iterator[None]:
    """Run with everything meant for standard output going to standard error, both the Python stream and descriptor 1.

    A command prints exactly one JSON line. A wrapped command, a library or a child process that writes
    to stdout (``print``, or straight to the descriptor) would put a second line in front of it.
    """
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    try:
        saved = os.dup(1)
    except OSError:  # no standard output descriptor to move
        saved = None
    try:
        if saved is not None:
            with contextlib.suppress(OSError):
                os.dup2(2, 1)
        with contextlib.redirect_stdout(sys.stderr):
            yield
    finally:
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(Exception):
                stream.flush()
        if saved is not None:
            with contextlib.suppress(OSError):
                os.dup2(saved, 1)
            os.close(saved)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        ns = parser.parse_args(argv)
    except _UsageError as exc:
        print(dumps(fail(tools.redact(f"usage error: {exc}"), "run `athena --help`, or `athena <command> --help`")))
        return 2
    except SystemExit as exc:  # --help
        return exc.code if isinstance(exc.code, int) else 0
    _own_strategy_path(ns)
    paths.enter_root()  # every store is a path relative to the root, wherever the command was typed
    if getattr(ns, "_mcp", False):
        return _serve_mcp()
    with _stdout_to_stderr():
        result = tools.call(ns._tool, _args_for(tools.REGISTRY[ns._tool], ns))
    _emit(render_text(result) if getattr(ns, "as_text", False) else dumps(result))
    return 0 if result.get("ok") else 1
