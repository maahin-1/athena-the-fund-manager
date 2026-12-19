"""``athena agents setup``, ``.mcp.json`` and docs/agents.md.

Nothing here needs the MCP SDK, a broker, a model or the network.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from athena.agent import cli, t_agents, tools

tools.load_all()

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "agents.md"


def kind_of(tool: tools.Tool) -> str:
    """The words docs/agents.md uses for a tool, from the registry."""
    parts = ["read-only" if tool.read_only else "changes state"]
    if tool.calls_model:
        parts.append("spends model calls")
    return ", ".join(parts)


def docs_line(tool: tools.Tool) -> str:
    return f"| `{tool.name}` | {tool.summary} | {kind_of(tool)} |"


# ---- agents setup ---------------------------------------------------------------------------------


@pytest.mark.parametrize("agent", t_agents.AGENTS)
def test_setup_snippets_run_the_mcp_module(agent):
    result = tools.call("agents_setup", {"agent": agent})
    assert result["ok"] is True
    data = result["data"]
    assert set(data) == {"agent", "file", "snippet", "steps"}
    assert data["agent"] == agent
    assert "athena.agent.mcp" in data["snippet"]
    assert data["file"] and data["steps"] and all(isinstance(step, str) and step for step in data["steps"])


def test_agents_are_the_five_the_brief_names():
    assert t_agents.AGENTS == ("claude-code", "codex", "gemini", "cursor", "other")
    assert tools.REGISTRY["agents_setup"].params[0].choices == t_agents.AGENTS


def test_the_json_snippets_parse_and_the_codex_snippet_is_toml(tmp_path):
    root = tmp_path / "repo"
    for agent in ("claude-code", "gemini", "cursor", "other"):
        server = json.loads(t_agents.agents_setup({"agent": agent}, root)["data"]["snippet"])["mcpServers"]["athena"]
        assert server["command"] == "python" and server["args"] == ["-m", "athena.agent.mcp"], agent
    gemini = json.loads(t_agents.agents_setup({"agent": "gemini"}, root)["data"]["snippet"])["mcpServers"]["athena"]
    assert gemini["cwd"] == root.as_posix()  # the repo root is the working directory
    codex = tomllib.loads(t_agents.agents_setup({"agent": "codex"}, root)["data"]["snippet"])["mcp_servers"]["athena"]
    assert codex == {"command": "python", "args": ["-m", "athena.agent.mcp"], "cwd": root.as_posix()}


def test_each_agent_is_told_where_the_snippet_goes():
    files = {agent: tools.call("agents_setup", {"agent": agent})["data"]["file"] for agent in t_agents.AGENTS}
    assert files["claude-code"] == ".mcp.json"
    assert files["codex"] == "~/.codex/config.toml"
    assert files["gemini"] == ".gemini/settings.json"
    assert files["cursor"] == ".cursor/mcp.json"


def test_setup_writes_nothing(tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    for agent in t_agents.AGENTS:
        t_agents.agents_setup({"agent": agent}, tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == before == []
    assert tools.REGISTRY["agents_setup"].read_only is True


def test_an_unknown_agent_is_a_failure_envelope():
    for bad in ("vim", None, ""):
        result = tools.call("agents_setup", {"agent": bad})
        assert result["ok"] is False and "claude-code" in result["error"]


def test_the_command_prints_the_setup(capsys):
    assert cli.main(["agents", "setup", "codex"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is True and "[mcp_servers.athena]" in printed["data"]["snippet"]
    assert cli.main(["agents", "setup", "vim"]) == 2  # argparse refuses a choice it does not know
    capsys.readouterr()


# ---- .mcp.json ------------------------------------------------------------------------------------


def test_mcp_json_is_valid_and_points_at_the_module():
    config = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
    assert config == {"mcpServers": {"athena": {"command": "python", "args": ["-m", "athena.agent.mcp"]}}}


def test_the_claude_code_snippet_is_the_committed_mcp_json():
    snippet = tools.call("agents_setup", {"agent": "claude-code"})["data"]["snippet"]
    assert json.loads(snippet) == json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))


# ---- docs/agents.md -------------------------------------------------------------------------------


def test_docs_list_every_tool():
    text = DOCS.read_text(encoding="utf-8")
    for name in tools.REGISTRY:
        assert f"`{name}`" in text, name


def test_docs_say_what_each_tool_does_and_what_it_costs():
    """The table in docs/agents.md is the registry's, line for line, so it cannot drift."""
    lines = set(DOCS.read_text(encoding="utf-8").splitlines())
    missing = [tool.name for tool in tools.REGISTRY.values() if docs_line(tool) not in lines]
    assert not missing, f"docs/agents.md has a stale or missing line for: {missing}"


def test_docs_carry_the_setup_steps_and_the_safety_rules():
    text = DOCS.read_text(encoding="utf-8")
    assert "pip install -e ." in text
    assert "athena status" in text
    for agent in t_agents.AGENTS:
        assert f"athena agents setup {agent}" in text, agent
    flat = " ".join(text.split())
    assert "paper" in flat and "No agent sends a real order" in flat
    assert "typed back at a console by that person" in flat
