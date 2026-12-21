# Agent layout (ICM) and OpenRouter first: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Step 1 of the agent-control design: any coding agent orients itself from `AGENTS.md` and per-folder `CONTEXT.md` files, and OpenRouter is the first provider in every model tier.

**Architecture:** Plain markdown files at fixed paths (ICM layout), pinned by one offline test module that checks sizes, pointers, verbatim policy text and that referenced paths exist. One data change in `src/athena/llm/router.py` (tier order). No new runtime code.

**Tech Stack:** Python 3.11, pytest; markdown; Agent Skills format (`SKILL.md` with `name` and `description` frontmatter).

**Spec:** `docs/superpowers/specs/2026-12-18-agent-control-design.md` (sections "1. Repository layout for agents", "6. OpenRouter first", decision 7).

## Global Constraints

- Work in the worktree `D:\projects\learn-project\athena-agents`, branch `feat/agent-control`. Never switch the main checkout's branch.
- Environment files (`.env`, `.env.*`, `*.env`, `.envrc`) are off limits at any depth: never read, search, create or print them. Shell searches use the exclusion globs.
- Tests stay offline: no network, no model calls.
- `AGENTS.md` keeps these three bullets of the current access policy word for word: the one starting "Do not read, search within, edit, create, delete, copy, or print environment", the one starting "Scope reads to named source files.", and the one starting "`scripts/block_env_access.py` enforces". The bullet "Do not make live LLM calls during the November 12 audit; credentials are exhausted. Offline fakes and public repository reads are fine." is replaced by: "Live model calls only when the user asks for a fresh analysis or verdict; tests and CI never call a model."
- Sizes (tokens estimated as words x 4 / 3): `AGENTS.md` at most 800 tokens; each `CONTEXT.md` at most 500 tokens.
- Pointer files hold one line and nothing else: `CLAUDE.md` = `@AGENTS.md`; `GEMINI.md` = `@./AGENTS.md`; `.github/copilot-instructions.md` = `Read AGENTS.md first.`
- Commits as `maahin-1 <177068896+maahin-1@users.noreply.github.com>`, no attribution lines. Commit messages written to a file without a byte-order mark.
- A change in the Python test count is recorded in `ci/expected-counts.json` with the reason, in the same pull request.

## Review Focus

1. A fresh clone has no `.athena/`, `.claude/` or `.venv/`: the layout tests must still pass (paths under those prefixes are local-only and not checked). Test in Task 2.
2. Only `OPENROUTER_API_KEY` is set: every role in `ROLE_TIERS` must get a working chain whose first model is OpenRouter. Test in Task 1.
3. Git on Windows may check files out with CRLF: every layout test normalises line endings before comparing. Test in Task 2 (pointer files compared after `.strip()`, policy text compared with whitespace collapsed).
4. A skill whose `name` differs from its folder name is ignored by Agent Skills clients. Test in Task 4.
5. A router file names a path that was later moved: agents follow a dead link. Every backticked repo path in `AGENTS.md` and each `CONTEXT.md` must exist. Test in Task 2, applied to Task 3's files.

---

### Task 1: OpenRouter first in every tier

**Files:**
- Modify: `src/athena/llm/router.py:38-64` (the `TIERS` table, the judge line and their comments)
- Test: `tests/test_llm_router.py:76-80` (replace) and new tests in the same file

**Interfaces:**
- Produces: `TIERS` with OpenRouter entries first in each tier. Same model ids as today, reordered: in each tier the OpenRouter entries keep their relative order, then NVIDIA, then OpenAI. Judge: `("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free")`, then `("nvidia", "nvidia/nemotron-3-ultra-550b-a55b")`, then `("openai", "gpt-5.4")`.

- [ ] **Step 1: Write the failing tests** in `tests/test_llm_router.py`:
  - Rename `test_build_router_with_all_keys_chains_nvidia_then_openrouter_then_openai` to `test_build_router_with_all_keys_chains_openrouter_then_nvidia_then_openai` and assert the specialist chain's providers are `["openrouter", "openrouter", "nvidia", "nvidia", "openai"]`.
  - `test_every_tier_starts_with_openrouter`: for every tier in `TIERS`, `entries[0][0] == "openrouter"`.
  - `test_openrouter_key_alone_serves_every_role`: `build_router(env_file=tmp_path / "none.env", environ={"OPENROUTER_API_KEY": "k"})`; for every role in `ROLE_TIERS`, `client_for(role).names` is non-empty and every name starts with `"openrouter:"`.
  - `test_build_router_uses_only_providers_with_keys` (line 69) still passes unchanged: with only the NVIDIA key the judge chain is `["nvidia:nvidia/nemotron-3-ultra-550b-a55b"]`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_llm_router.py -q`
Expected: the renamed test and `test_every_tier_starts_with_openrouter` fail; `test_openrouter_key_alone_serves_every_role` passes or fails depending on order (either is fine).

- [ ] **Step 3: Reorder `TIERS` and the judge line** as in Interfaces. Rewrite the two comments: the tier comment says OpenRouter is the primary provider (owner, 18 December 2026) with NVIDIA NIM and OpenAI as fallbacks; the judge comment says the judge now starts on OpenRouter, with OpenAI last. Keep the 27 October note about the withdrawn mid-tier model.

- [ ] **Step 4: Run the LLM tests**

Run: `.venv\Scripts\python.exe -m pytest tests/test_llm_router.py tests/test_llm_resilience.py tests/test_llm_basics.py tests/test_llm_budget.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** `feat(llm): OpenRouter first in every model tier, NVIDIA NIM and OpenAI as fallbacks`

---

### Task 2: `AGENTS.md` entry file, pointer files, layout tests

**Files:**
- Create: `tests/test_agent_layout.py`
- Rewrite: `AGENTS.md`
- Create: `CLAUDE.md`, `GEMINI.md`, `.github/copilot-instructions.md`

**Interfaces:**
- Produces (in `tests/test_agent_layout.py`, reused by Tasks 3 and 4):
  - `ROOT: Path` (repository root)
  - `tokens(text: str) -> int`: `len(text.split()) * 4 // 3`
  - `repo_paths(text: str) -> list[str]`: backticked tokens that contain `/` or end in `.md`, `.py`, `.toml`, `.json`, `.ps1`, `.rs`, `.ts`, with no `*`, `!`, space or `<`, and not starting with `http`. A leading `./` is dropped and a trailing `/` kept for folders.
  - `LOCAL_ONLY = (".athena/", ".claude/", ".venv/", "node_modules/")`: prefixes not checked.
  - `assert_paths_exist(md: Path)`: each `repo_paths` entry, unless it starts with a `LOCAL_ONLY` prefix, exists relative to `ROOT` (or relative to `md.parent` if not found at the root).

- [ ] **Step 1: Write the failing tests**
  - `test_agents_md_is_small_and_keeps_the_access_policy`: `tokens(AGENTS.md) <= 800`; with whitespace collapsed, the file contains each of the three kept policy bullets (Global Constraints) word for word, contains "Live model calls only when the user asks for a fresh analysis or verdict; tests and CI never call a model.", and does not contain "November 12 audit".
  - `test_pointer_files_hold_one_line`: `CLAUDE.md`, `GEMINI.md` and `.github/copilot-instructions.md`, after `.strip()`, equal their pointer text exactly.
  - `test_agents_md_paths_exist`: `assert_paths_exist(ROOT / "AGENTS.md")`.
  - `test_agents_md_names_the_routers`: `AGENTS.md` mentions each of the six `CONTEXT.md` paths from Task 3.

- [ ] **Step 2: Run and see them fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_agent_layout.py -q`
Expected: FAIL (pointer files missing, size and policy checks fail).

- [ ] **Step 3: Write `AGENTS.md`.** Sections, in order:
  1. One paragraph on what Athena is (free-data research desk and terminal for NSE stocks; not investment advice).
  2. "Access policy": the three kept bullets word for word plus the replacement line.
  3. "Safety": no agent sends a real order (real orders need live mode set by a person, a pinned limits file and the order typed at a console); never print keys; everything binds to `127.0.0.1`; a fix applies to every symbol, never one ticker.
  4. "Run things": the current entry points: `python -m athena.cli SYMBOL`, `python -m athena.backtest --help`, `python -m athena.ops.supervisor --list`, `scripts/terminal.ps1` (and `-Fake`). One line saying an `athena` command and an MCP server are coming (spec step 2).
  5. "Models": OpenRouter is the primary provider; `OPENROUTER_API_KEY` alone is enough; tiers are set in `src/athena/llm/router.py`.
  6. "Tests": the three commands from the README's Testing section and the rule that counts are pinned in `ci/expected-counts.json`.
  7. "Where to go": one line per `CONTEXT.md` from Task 3, and `.agents/skills/athena-operate/SKILL.md`.
  Paths are backticked so the link test sees them.

- [ ] **Step 4: Create the three pointer files** with exactly the text in Global Constraints (one line, trailing newline).

- [ ] **Step 5: Run the layout tests**

Run: `.venv\Scripts\python.exe -m pytest tests/test_agent_layout.py -q`
Expected: all pass except `test_agents_md_paths_exist` and `test_agents_md_names_the_routers`, which wait for Task 3's files. (Implement Task 3 before committing if you prefer one commit; otherwise mark these two `xfail(strict=True)` and remove the marks in Task 3.)

- [ ] **Step 6: Commit** `docs(agents): AGENTS.md as the entry file for every coding agent, with one-line pointers for Claude, Gemini and Copilot`

---

### Task 3: `CONTEXT.md` routers in six folders

**Files:**
- Create: `src/athena/CONTEXT.md`, `terminal/CONTEXT.md`, `terminal/web/CONTEXT.md`, `tests/CONTEXT.md`, `ci/CONTEXT.md`, `scripts/CONTEXT.md`
- Modify: `tests/test_agent_layout.py`

**Interfaces:**
- Consumes: `tokens`, `assert_paths_exist`, `ROOT` from Task 2.
- Produces: `CONTEXT_FILES: tuple[str, ...]` listing the six paths, in `tests/test_agent_layout.py`.

- [ ] **Step 1: Write the failing test** `test_each_context_file_is_a_small_router`, parametrised over `CONTEXT_FILES`: the file exists; `tokens(...) <= 500`; the first line is a `# ` heading; it has the headings `## Read for`, `## Do not load` and `## Commands`; `assert_paths_exist` passes. Remove any `xfail` marks from Task 2.

- [ ] **Step 2: Run and see it fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_agent_layout.py -q`
Expected: FAIL, files missing.

- [ ] **Step 3: Write the six files** from what each folder really holds (list it with `git ls-files <folder>`; read module docstrings, not whole files). Shape (ICM L2 contract): heading `# <folder> - <one job>`; one line on the folder's job; `## Read for`: a short table "task -> files to open" (for example in `src/athena/CONTEXT.md`: valuation -> `src/athena/valuation/`, model routing -> `src/athena/llm/router.py`, data jobs -> `src/athena/ops/supervisor.py`, backtests -> `src/athena/backtest/`, brokers -> `src/athena/brokers/`); `## Do not load`: what to skip (other folders' internals, generated files, `.athena/` data); `## Commands`: the build and test commands for that folder.

- [ ] **Step 4: Run the layout tests**

Run: `.venv\Scripts\python.exe -m pytest tests/test_agent_layout.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** `docs(agents): CONTEXT.md routers for src, terminal, web, tests, ci and scripts`

---

### Task 4: The `athena-operate` skill

**Files:**
- Create: `.agents/skills/athena-operate/SKILL.md`
- Create: `.claude/skills/athena-operate/SKILL.md` (pointer skill)
- Modify: `tests/test_agent_layout.py`

The backtest and jobs skills are written in spec steps 3 and 4, with the commands they describe (plan call: a skill should not describe commands that do not exist yet).

- [ ] **Step 1: Write the failing tests**
  - `test_skills_follow_the_agent_skills_format`: for each `SKILL.md` under `.agents/skills/`, the frontmatter (between the first two `---` lines, parsed with `yaml.safe_load`) has `name` equal to the folder name and a `description` of 1 to 1,024 characters; `assert_paths_exist` passes on the file.
  - `test_claude_skill_points_at_the_shared_skill`: `.claude/skills/athena-operate/SKILL.md` has the same `name` and `description` as the shared skill, and its body contains `.agents/skills/athena-operate/SKILL.md`.
  - Remove `.claude/` from `LOCAL_ONLY` only for this one file's check (the folder is local in general; this file is tracked).

- [ ] **Step 2: Run and see them fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_agent_layout.py -q`
Expected: FAIL, files missing.

- [ ] **Step 3: Write the skill.** `description`: when to use it (the user asks to analyse a stock, run a backtest, check or change data jobs, start or stop the terminal, or asks what Athena can do), in under 400 characters. Body: the current entry points from `AGENTS.md` section 4 with one example each, what needs the terminal running, what needs a model key, and the safety rules (no real orders by an agent, never print keys). The pointer skill's body is one line: "Read `.agents/skills/athena-operate/SKILL.md` and follow it."

- [ ] **Step 4: Check that `.claude/skills/athena-operate/SKILL.md` is not ignored**

Run: `git check-ignore -v .claude/skills/athena-operate/SKILL.md`
Expected: no output (exit 1). If the local ignore rules match it, track it with `git add -f`.

- [ ] **Step 5: Run the layout tests**

Run: `.venv\Scripts\python.exe -m pytest tests/test_agent_layout.py -q`
Expected: all pass.

- [ ] **Step 6: Commit** `docs(agents): athena-operate skill in the open Agent Skills format, with a Claude Code pointer`

---

### Task 5: Pin the count and open the pull request

**Files:**
- Modify: `ci/expected-counts.json`

- [ ] **Step 1: Run the full Python suite**

Run: `.venv\Scripts\python.exe -m pytest -q`
Expected: no failures. Note `passed` and `skipped`.

- [ ] **Step 2: Update `python.passed`** in `ci/expected-counts.json` to the measured number and append to `note`: the new tests (`tests/test_agent_layout.py`, the two new router tests) and their count. If `passed` moved by anything other than the new tests, stop and explain before continuing.

- [ ] **Step 3: Run the CI policy tests**

Run: `.venv\Scripts\python.exe -m pytest tests/test_ci_repo_policy.py tests/test_ci_checkout_identity.py -q`
Expected: all pass.

- [ ] **Step 4: Commit** `ci: expect <N> Python tests (agent layout and OpenRouter-first tests added)`

- [ ] **Step 5: Push the branch and open a pull request** against `main` titled "Agent layout (ICM) and OpenRouter first", body listing the files, the test counts and the test plan. Push with `git -c credential.helper= -c "credential.helper=!gh auth git-credential" push -u origin feat/agent-control`.
