# Athena

Athena is a free-data research desk and terminal for NSE stocks: a Python
research app (`src/athena/`) and a Rust and TypeScript terminal (`terminal/`).
It is research output, not investment advice. This file is the entry point for
every coding agent (Claude Code, Codex, Gemini, Hermes, Cursor, Copilot).

## Access policy

- Do not read, search within, edit, create, delete, copy, or print environment
  files: `.env`, `.env.*` (including templates/examples), `*.env`, and `.envrc`,
  at any depth. Do not inspect exported credential values either.
- Scope reads to named source files. Every shell content search must include
  `--glob '!**/.env*' --glob '!**/*.env' --glob '!**/.envrc'` when using `rg`.
  Do not use broad file reads, wildcard reads, or scripts to bypass this policy.
- Live model calls only when the user asks for a fresh analysis or verdict; tests and CI never call a model.
- `scripts/block_env_access.py` enforces common Claude Code tool paths through
  the local `.claude/settings.json` PreToolUse registration.
  Codex follows this instruction file; the Claude hook does not intercept Codex
  tools. Neither mechanism is an operating-system file sandbox.

## Safety

- No agent sends a real order. Real orders need live mode set by a person, a
  pinned limits file and the order typed back at a console by that person.
- Never print keys or tokens.
- Everything binds to `127.0.0.1`.
- A fix applies to every symbol, never to one ticker.

## Run things

- `python -m athena.cli SYMBOL` runs a full analysis (calls a model).
- `python -m athena.backtest --help` lists the backtest rules, presets and options.
- `python -m athena.ops.supervisor --list` shows the background data jobs.
- `athena jobs list | on | off | every | run | schedule` shows and changes them: a switch, the gap in hours, a run now, and the optional operating-system schedule (off unless asked for). Change switches with these commands, not by editing `.athena/jobs.json`. See `.agents/skills/athena-jobs/SKILL.md`.
- `scripts/terminal.ps1` (Windows PowerShell) runs until stopped, so start it as
  a background process. It builds first (npm and cargo) and opens a browser.
  Live mode also starts the background data-job supervisor (network; some jobs
  call a model). `-Fake` uses made-up prices and starts no jobs.
- `athena status` and `athena tools` run the same tools with JSON output (after `pip install -e .`). Setup and the tool list: `docs/agents.md`.
- `python -m athena.agent.mcp` serves them over MCP; `athena agents setup <agent>` prints the client config (`.mcp.json` is set for Claude Code).

## Models

OpenRouter is the primary model provider; `OPENROUTER_API_KEY` alone is enough.
NVIDIA NIM and OpenAI are fallbacks. Tiers and fallback order are set in
`src/athena/llm/router.py`. OpenRouter model per tier:

| Tier | OpenRouter model |
|---|---|
| cheap | google/gemma-4-26b-a4b-it:free |
| mid | nvidia/nemotron-3-super-120b-a12b:free, then nvidia/nemotron-3-ultra-550b-a55b:free |
| strong | nvidia/nemotron-3-ultra-550b-a55b:free |
| judge | nvidia/nemotron-3-ultra-550b-a55b:free |

All OpenRouter models are free tiers (`:free`), which have daily request caps; the judge's free-vs-paid choice is the owner's.

## Tests

From the repo root, in PowerShell or bash:

```
python -m pytest -q
cargo test --manifest-path terminal/Cargo.toml
npm --prefix terminal/web test
```

Expected counts are pinned in `ci/expected-counts.json`; change them in the same
pull request that adds or removes tests.

## Where to go

- `src/athena/CONTEXT.md`: the Python package.
- `terminal/CONTEXT.md`: the Rust terminal server.
- `terminal/web/CONTEXT.md`: the web front end.
- `tests/CONTEXT.md`: the Python tests.
- `ci/CONTEXT.md`: CI and the pinned counts.
- `scripts/CONTEXT.md`: launch and maintenance scripts.
- `.agents/skills/athena-operate/SKILL.md`: how to operate Athena as an agent.
