"""The ``tools`` and ``agents_setup`` tools: what the agent can call, and how to connect an agent client.

Both only read and print: ``agents_setup`` shows a configuration snippet and where it goes, and writes
nothing, so a person copies it where they want it.
"""
from __future__ import annotations

import json
from pathlib import Path

from athena.agent.envelope import ok
from athena.agent.tools import REGISTRY, Param, Tool, register

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENTS = ("claude-code", "codex", "gemini", "cursor", "other")

_MODULE = "athena.agent.mcp"
_PYTHON_HINT = "`python` must be the interpreter where `pip install -e .` was run in the repository"


def tools_list() -> dict:
    """Every registered tool: its name, what it does, whether it only reads, and whether it spends model calls."""
    return ok(
        [
            {"name": tool.name, "summary": tool.summary, "read_only": tool.read_only, "calls_model": tool.calls_model}
            for _, tool in sorted(REGISTRY.items())
        ]
    )


def _json_snippet(root: str, with_cwd: bool) -> str:
    server: dict = {"command": "python", "args": ["-m", _MODULE]}
    if with_cwd:
        server["cwd"] = root
    return json.dumps({"mcpServers": {"athena": server}}, indent=2)


def _setup(agent: str, root: Path) -> dict:
    """The snippet, file and steps for one agent. ``root`` is the repository root the server runs in."""
    where = root.as_posix()
    if agent == "claude-code":
        return {
            "file": ".mcp.json",
            "snippet": _json_snippet(where, with_cwd=False),
            "steps": [
                "This file is already in the repository root: nothing to write.",
                "Start Claude Code in the repository root and approve the project's `athena` server when it asks.",
                f"{_PYTHON_HINT}.",
            ],
        }
    if agent == "codex":
        snippet = f'[mcp_servers.athena]\ncommand = "python"\nargs = ["-m", "{_MODULE}"]\ncwd = {json.dumps(where)}\n'
        return {
            "file": "~/.codex/config.toml",
            "snippet": snippet,
            "steps": [
                "Add the snippet to ~/.codex/config.toml.",
                "Restart Codex; `/mcp` lists the `athena` server.",
                f"{_PYTHON_HINT}.",
            ],
        }
    if agent == "gemini":
        return {
            "file": ".gemini/settings.json",
            "snippet": _json_snippet(where, with_cwd=True),
            "steps": [
                "Add the `mcpServers` entry to .gemini/settings.json in the repository root (merge it if the file exists).",
                "Restart Gemini CLI; `/mcp` lists the `athena` server.",
                f"{_PYTHON_HINT}.",
            ],
        }
    if agent == "cursor":
        return {
            "file": ".cursor/mcp.json",
            "snippet": _json_snippet(where, with_cwd=False),
            "steps": [
                "Save the snippet as .cursor/mcp.json in the repository root (merge it if the file exists).",
                "Open the repository root as the Cursor workspace, so the server starts there, and enable `athena` under MCP settings.",
                f"{_PYTHON_HINT}.",
            ],
        }
    return {
        "file": "the MCP configuration of your client",
        "snippet": _json_snippet(where, with_cwd=True),
        "steps": [
            f"Run `python -m {_MODULE}` with the repository root as the working directory; it speaks MCP over standard input and output.",
            "If the client has no setting for a working directory, start it from the repository root.",
            f"{_PYTHON_HINT}. Without a client, `athena <command>` gives the same tools on the command line.",
        ],
    }


def agents_setup(args: dict, root: Path = REPO_ROOT) -> dict:
    """The MCP configuration for one agent client. Prints; writes nothing."""
    agent = args.get("agent")
    if agent not in AGENTS:
        raise ValueError(f"agent must be one of {', '.join(AGENTS)}, got {agent!r}")
    return ok({"agent": agent, **_setup(agent, root)})


register(
    Tool(
        name="tools",
        summary="List every tool: its name, what it does, whether it only reads and whether it calls a model",
        params=(),
        run=lambda args: tools_list(),
        read_only=True,
    )
)

register(
    Tool(
        name="agents_setup",
        summary="The MCP configuration for one agent client and where it goes; prints it and writes nothing",
        params=(Param("agent", str, "the agent client to set up", choices=AGENTS),),
        run=agents_setup,
        read_only=True,
    )
)
