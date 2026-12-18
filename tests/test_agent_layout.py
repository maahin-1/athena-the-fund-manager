"""Layout checks for the agent entry files (AGENTS.md, pointer files, routers).

The helpers here are reused by the CONTEXT.md and skill tests, so they use only
the standard library.
"""

from __future__ import annotations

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


@pytest.mark.xfail(
    strict=True,
    reason="the athena-operate skill file arrives in Task 4; Task 4 removes this mark",
)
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
