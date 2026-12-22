---
name: athena-operate
description: Use when the user asks to analyse an NSE stock, run a backtest, check the background data jobs, start or stop the Athena terminal, or asks what Athena can do. Gives the current command for each, what needs a model key or the running terminal, and the safety rules.
---

# Operate Athena

Athena is a free-data research desk and terminal for NSE stocks. It is research output, not investment advice. Run every command from the repository root. Read `AGENTS.md` first for the access policy; this skill adds the commands.

## What you can do

| The user wants | Run | Needs |
|---|---|---|
| A full analysis of one stock | `python -m athena.cli SBIN` | A model key; this calls a model |
| A backtest of rules or strategies on one or more stocks, over all the history or between dates (see the `athena-backtest` skill) | `athena backtest SBIN TCS --from 2019-01-01 --to 2023-12-31 --preset golden_cross` (one stock: `python -m athena.backtest SBIN --preset <name> --years 5`) | Network for prices; no model, no key |
| The rules, presets and options a backtest accepts | `python -m athena.backtest --help` | Nothing |
| The background data jobs and when each last ran | `python -m athena.ops.supervisor --list` | Nothing; read-only |
| Jobs and data gates checked | `python -m athena.ops check` | Nothing; read-only |
| The terminal (prices, charts, options) (Windows PowerShell) | `scripts/terminal.ps1` | The npm and cargo toolchains; Angel One settings in the settings file |
| The terminal with no broker (Windows PowerShell) | `scripts/terminal.ps1 -Fake` | The npm and cargo toolchains; no broker; made-up prices |
| What brokers exist (paper desk) | `python -m athena.brokers brokers` | Nothing; places no order |
| Dashboard, jobs, data freshness and which keys are set | `athena status` | Nothing; read-only |
| One stock's fundamentals, valuation and stored verdict | `athena research SBIN` | Stored data; no model |
| The background data jobs, their switches, last errors, the schedule and the last checks | `athena jobs list` | Nothing; read-only |
| A data job switched on or off, its gap changed, or one run now (see the `athena-jobs` skill) | `athena jobs on NAME`, `athena jobs off NAME`, `athena jobs every NAME 24`, `athena jobs run NAME` | Only when asked; the network (some jobs call a model); changes `.athena/jobs.json` |
| The operating-system schedule for the data jobs | `athena jobs schedule on`, `off` or `status` | Only when asked; off by default |
| Every tool, with what it does and what it costs | `athena tools` | Nothing; read-only |

Prefer `athena <command>` wherever a tool exists: it prints one JSON object (`{ok, data, as_of}`, or `{ok: false, error, hint}`), which is easier to read than the output of the `python -m` commands. If your client supports MCP, the same tools are served by `python -m athena.agent.mcp`; `athena agents setup <agent>` prints the configuration, and `.mcp.json` already has it for Claude Code. `docs/agents.md` lists every tool and the setup for each agent. Use `python -m athena.cli SBIN` for a full analysis; `athena analyse` also spends model calls, so run it only when asked.

An answer that carries a rating has a `disclaimer` field: pass it on with any rating you repeat to the user.

Use `python -m athena.backtest --help` to get the real preset names before you pass `--preset`; do not guess one. `scripts/terminal.ps1` runs until stopped, so start it as a background process, never in the foreground of your own shell. It builds first (npm and cargo, which can take minutes) and opens a browser. The live mode also starts the background data-job supervisor (network, and some jobs call a model); `-Fake` uses made-up prices and starts no jobs. The terminal listens on `http://127.0.0.1:8700` (add `-Port 8701` for another port). Only start it when the user asks, and stop only a process you started, by its process id.

## What needs what

- The terminal running: only the browser screens. The commands above run without it.
- A model key: only `python -m athena.cli SYMBOL`. OpenRouter is the primary provider and `OPENROUTER_API_KEY` alone is enough; NVIDIA NIM and OpenAI are fallbacks. Tiers and fallback order are in `src/athena/llm/router.py`. Run it only when the user asks for a fresh analysis or verdict. Tests and CI never call a model.
- A broker: only the real terminal feed. `-Fake` and the paper desk need none.

## Safety

- No agent sends a real order. Real orders need live mode set by a person, a pinned limits file and the order typed back at a console by that person.
- Never print keys or tokens.
- Everything binds to `127.0.0.1`.
- Do not read, search within, edit or print environment files at any depth (see `AGENTS.md`).
- A fix applies to every symbol, never to one ticker.

## Where to look next

- `src/athena/CONTEXT.md`: which sub-package holds backtests, valuation, brokers and data jobs.
- `scripts/CONTEXT.md`: launch and check scripts.
- `AGENTS.md`: test commands and the access policy.
