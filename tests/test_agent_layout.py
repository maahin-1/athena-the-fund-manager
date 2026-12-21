"""Layout checks for the agent entry files (AGENTS.md, pointer files, routers).

The helpers here are reused by the CONTEXT.md and skill tests, so they use only
the standard library.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Prefixes that exist only on a developer machine, so a fresh checkout lacks them.
LOCAL_ONLY = (".athena/", ".claude/", ".venv/", "node_modules/")

_SUFFIXES = (".md", ".py", ".toml", ".json", ".ps1", ".rs", ".ts")
_BACKTICKED = re.compile(r"`([^`\n]+)`")

POLICY_BULLETS = (
    "Do not read, search within, edit, create, delete, copy, or print environment "
    "files: `.env`, `.env.*` (including templates/examples), `*.env`, and `.envrc`, "
    "at any depth. Do not inspect exported credential values either.",
    "Scope reads to named source files. Every shell content search must include "
    "`--glob '!**/.env*' --glob '!**/*.env' --glob '!**/.envrc'` when using `rg`. "
    "Do not use broad file reads, wildcard reads, or scripts to bypass this policy.",
    "`scripts/block_env_access.py` enforces common Claude Code tool paths through "
    "the local `.claude/settings.json` PreToolUse registration. "
    "Codex follows this instruction file; the Claude hook does not intercept Codex "
    "tools. Neither mechanism is an operating-system file sandbox.",
)

LIVE_CALL_LINE = (
    "Live model calls only when the user asks for a fresh analysis or verdict; "
    "tests and CI never call a model."
)

ROUTERS = (
    "src/athena/CONTEXT.md",
    "terminal/CONTEXT.md",
    "terminal/web/CONTEXT.md",
    "tests/CONTEXT.md",
    "ci/CONTEXT.md",
    "scripts/CONTEXT.md",
)

POINTERS = {
    "CLAUDE.md": "@AGENTS.md",
    "GEMINI.md": "@./AGENTS.md",
    ".github/copilot-instructions.md": "Read AGENTS.md first.",
}


def tokens(text: str) -> int:
    """Rough token estimate: words x 4 / 3."""
    return len(text.split()) * 4 // 3


def repo_paths(text: str) -> list[str]:
    """Backticked path-like tokens in `text`, with a leading ./ dropped."""
    found: list[str] = []
    for token in _BACKTICKED.findall(text):
        if any(ch in token for ch in ("*", "!", " ", "<")) or token.startswith("http"):
            continue
        if "/" not in token and not token.endswith(_SUFFIXES):
            continue
        if token.startswith("./"):
            token = token[2:]
        found.append(token)
    return found


def assert_paths_exist(md: Path) -> None:
    """Every repo path named in `md` exists (local-only folders are skipped)."""
    missing = []
    for rel in repo_paths(md.read_text(encoding="utf-8")):
        if rel.startswith(LOCAL_ONLY):
            continue
        if not ((ROOT / rel).exists() or (md.parent / rel).exists()):
            missing.append(rel)
    assert not missing, f"{md.name} names paths that do not exist: {missing}"


def _collapse(text: str) -> str:
    return " ".join(text.split())


def test_agents_md_is_small_and_keeps_the_access_policy():
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert tokens(text) <= 800
    flat = _collapse(text)
    for bullet in POLICY_BULLETS:
        assert bullet in flat, f"policy bullet missing: {bullet[:50]}"
    assert LIVE_CALL_LINE in flat
    assert "the order typed back at a console by that person" in flat
    assert "November 12 audit" not in text


def test_pointer_files_hold_one_line():
    for name, pointer in POINTERS.items():
        text = (ROOT / name).read_text(encoding="utf-8")
        assert text.strip() == pointer, name


def test_repo_paths_helper_reads_backticks():
    sample = (
        "`src/athena/` and `README.md`, `./ci/x.json`, `a b.md`, `*.env`, "
        "`https://x.io/a.md`, `word`, `--glob '!**/.env*'`"
    )
    assert repo_paths(sample) == ["src/athena/", "README.md", "ci/x.json"]


def test_agents_md_paths_exist():
    assert_paths_exist(ROOT / "AGENTS.md")


def test_agents_md_names_the_routers():
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for router in ROUTERS:
        assert f"`{router}`" in text, router
    for router in ROUTERS:
        assert (ROOT / router).exists(), router


CONTEXT_FILES = ROUTERS


@pytest.mark.parametrize("rel", CONTEXT_FILES)
def test_each_context_file_is_a_small_router(rel):
    path = ROOT / rel
    assert path.exists(), rel
    text = path.read_text(encoding="utf-8")
    assert tokens(text) <= 500, f"{rel} is {tokens(text)} tokens"
    assert text.startswith("# "), rel
    for heading in ("## Read for", "## Do not load", "## Commands"):
        assert heading in text, f"{rel} lacks {heading}"
    assert_paths_exist(path)


def frontmatter(md: Path) -> dict[str, str]:
    """Parse `key: value` lines between the first two `---` lines (no YAML library)."""
    lines = md.read_text(encoding="utf-8").splitlines()
    assert lines and lines[0].strip() == "---", f"{md} has no frontmatter"
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    assert end is not None, f"{md} frontmatter is not closed"
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        assert sep, f"{md}: not a key: value line: {line!r}"
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key.strip()] = value
    return fields


SKILL_FILES = sorted((ROOT / ".agents" / "skills").glob("*/SKILL.md"))


def test_skills_follow_the_agent_skills_format():
    assert SKILL_FILES, "no skills under .agents/skills/"
    assert (ROOT / ".agents/skills/athena-operate/SKILL.md") in SKILL_FILES
    for path in SKILL_FILES:
        fields = frontmatter(path)
        assert fields.get("name") == path.parent.name, path
        description = fields.get("description", "")
        assert 1 <= len(description) <= 1024, path
        assert_paths_exist(path)


def test_athena_operate_description_says_when_to_use_it():
    description = frontmatter(ROOT / ".agents/skills/athena-operate/SKILL.md")["description"]
    assert len(description) < 400
    assert description.startswith("Use when")


def test_athena_operate_keeps_the_order_rule_and_key_rule():
    text = _collapse((ROOT / ".agents/skills/athena-operate/SKILL.md").read_text(encoding="utf-8"))
    assert "No agent sends a real order" in text
    assert (
        "Real orders need live mode set by a person, a pinned limits file and the "
        "order typed back at a console by that person."
    ) in text
    assert "Never print keys or tokens" in text


def test_repo_policy_passes_on_the_tracked_tree(capsys):
    """The CI policy job (scripts/ci/check_repo_policy.py) accepts what this branch tracks."""
    path = ROOT / "scripts/ci/check_repo_policy.py"
    spec = importlib.util.spec_from_file_location("check_repo_policy", path)
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    status = checker.main(["--repo", str(ROOT)])
    output = capsys.readouterr().out
    assert status == 0, output
    assert "repository policy: ok" in output


_PYTHON_M = re.compile(r"python -m ([A-Za-z_][\w.]*)")


def test_named_python_modules_exist(monkeypatch):
    """Every `python -m <module>` that the agent files tell an agent to run can be found."""
    monkeypatch.syspath_prepend(str(ROOT / "src"))
    files = [ROOT / "AGENTS.md", ROOT / ".agents/skills/athena-operate/SKILL.md"]
    files += [ROOT / router for router in ROUTERS]
    named: set[str] = set()
    for md in files:
        named.update(_PYTHON_M.findall(md.read_text(encoding="utf-8")))
    assert {"athena.cli", "athena.backtest", "athena.ops.supervisor"} <= named
    missing = sorted(m for m in named if importlib.util.find_spec(m) is None)
    assert not missing, f"agent files name python modules that do not exist: {missing}"


BACKTEST_SKILL = ROOT / ".agents/skills/athena-backtest/SKILL.md"


def test_athena_backtest_skill_follows_the_format_and_says_when_to_use_it():
    assert BACKTEST_SKILL in SKILL_FILES
    fields = frontmatter(BACKTEST_SKILL)
    assert fields["name"] == "athena-backtest"
    assert fields["description"].startswith("Use when") and len(fields["description"]) < 500
    text = _collapse(BACKTEST_SKILL.read_text(encoding="utf-8"))
    assert "calls no model" in text and "`disclaimer`" in text
    assert "moved" in text and "comparison" in text.lower()
    assert tokens(BACKTEST_SKILL.read_text(encoding="utf-8")) <= 2500


def test_every_strategy_example_in_the_backtest_skill_parses():
    from athena.strategies.parse import parse_strategy

    blocks = re.findall(r"```json\n(.*?)```", BACKTEST_SKILL.read_text(encoding="utf-8"), re.S)
    assert len(blocks) >= 2, "the skill has two worked examples"
    for block in blocks:
        parse_strategy(json.loads(block))


def test_the_backtest_skill_names_every_preset_and_the_date_flags():
    from athena.strategies.presets import PRESETS

    text = BACKTEST_SKILL.read_text(encoding="utf-8")
    for key in PRESETS:
        assert f"`{key}`" in text, key
    assert "--from" in text and "--to" in text
    assert "athena backtest SBIN TCS --from 2019-01-01 --to 2023-12-31 --preset golden_cross" in text
    assert "athena strategies save" in text or "strategies_save" in text
