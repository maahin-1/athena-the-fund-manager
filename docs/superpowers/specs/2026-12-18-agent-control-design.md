# Agent control for Athena: design

Date: 18 December 2026. Status: approved by the owner on 18 December 2026 ("start implementing these"), with real-order preparation added (decision 1).

## Intent

The owner wants Athena to be operated from any coding agent's chat (Claude Code, Codex, Gemini CLI, Hermes, Grok, Cursor and the like), whatever subscription the user has, with OpenRouter as the model provider. From chat, an agent must be able to run what the dashboard runs: analyses, verdicts, screens, valuation, fundamentals, backtests over a period the user names, and the scheduled data jobs, which the user switches on and off. The repository is organised with the ICM method from `RinDig/icm-architect` (folder structure as agent architecture) so a new agent can orient itself from the files alone. The broker support beyond Angel One is checked and reported. At the end the main dashboard is started and the whole path is verified with the owner.

Success: an agent with no memory of this project opens the repository, reads `AGENTS.md`, and can answer "backtest golden cross on SBIN and TCS from 2019 to 2023", "switch off the annual-reports job", "what is the valuation range for INFY" with the same numbers the dashboard shows.

## Goals

1. One entry file, `AGENTS.md`, read by every agent; one-line pointers for tools that read another name.
2. One command, `athena`, with JSON output, covering every operation an agent needs.
3. An MCP server exposing the same operations as typed tools, calling the same functions.
4. Backtests with a start and end date and several symbols per run, identical from the panel, the command and the MCP tool.
5. Jobs switched on and off from the dashboard, the command and the MCP tool; optional runs while the dashboard is closed; the two failing jobs fixed.
6. OpenRouter as the first provider for every model tier, including the judge.
7. A broker verification report for all five adapters.
8. The dashboard started and the path verified end to end with the owner.

## Non-goals

- A chat window inside the dashboard. The chat is the agent's own.
- Portfolio backtests (one combined equity curve over several symbols). "Several symbols" means one result per symbol plus a comparison table.
- Market data from brokers other than Angel One.
- Changing the analysts, the council or the valuation model.
- Removing NVIDIA NIM or OpenAI support. They stay as fallbacks.

## Anti-goals (a failure even if everything else works)

- An agent sends a real order on its own. Agents may prepare and preview real orders (see decision 1), but a real order is sent only under the existing rule: live mode and a pinned limits file set by a person, and the order typed back at a console by that person.
- Any tool or command prints a key or the contents of a secrets file. Status reports a key as "set" or "not set", never its value.
- The agent path and the dashboard give different numbers for the same request.
- Anything listens beyond `127.0.0.1`.
- A new paid service becomes necessary.

## Constraints

- Windows 11 is the main platform (PowerShell); the Python and Rust parts stay cross-platform.
- Python 3.11 package `athena` (src layout, `.venv`), Rust server `terminal/`, TypeScript web `terminal/web`.
- The access policy in the current `AGENTS.md` (environment files off limits at any depth, search with the exclusions) is kept word for word in the new `AGENTS.md`.
- Tests stay offline. `ci/expected-counts.json` pins the Python and Rust counts; a change in count is explained in the same pull request.
- Free data only. A fix applies to every symbol, never to one ticker.
- Commits as `maahin-1 <177068896+maahin-1@users.noreply.github.com>`, no attribution lines. `main` changes only through pull requests.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | One `athena` command with JSON output, plus a thin MCP server over the same functions | Reaches every agent that has a shell, and gives typed tools to agents that speak MCP; two thin layers over one core |
| B | The command and a skill only, no MCP | Simplest, but no typed tools, and chat apps without a shell are left out |
| C | Agents call the terminal's web routes | Needs the dashboard running, jobs cannot be switched yet, raw requests by hand |

The owner chose A on 18 December 2026.

## Design

### 1. Repository layout for agents (ICM)

- `AGENTS.md` at the root becomes the entry file (aim: under 800 tokens). It says what Athena is, the access policy (unchanged), the safety rules above, how to operate the system (`athena --help`, the MCP server), the test commands, and a short map of where to go next (each folder's `CONTEXT.md`).
- Pointer files, one line each, never a second copy: `CLAUDE.md` holds `@AGENTS.md`; `GEMINI.md` holds `@./AGENTS.md`; a file for any other agent that reads its own name says "Read AGENTS.md first." (the builder confirms the current file names for Codex, Grok and Copilot).
- A `CONTEXT.md` router (200 to 500 tokens) in `src/athena/`, `terminal/`, `terminal/web/`, `tests/`, `ci/` and `scripts/`: what the folder is for, what to read for a given job, what not to load.
- Skills in the open Agent Skills format at `.agents/skills/`: `athena-operate` (using the command and the tools), `athena-backtest` (turning a request in plain words into the strategy form and a date range), `athena-jobs`. `.claude/skills/` gets pointer skills to the same files.
- Ready-made MCP settings: `.mcp.json` for Claude Code, and documented snippets for Codex, Gemini CLI, Hermes and Cursor in `docs/agents.md`. `athena agents setup <agent>` prints the snippet for that agent.

### 2. The `athena` command

A console script (`[project.scripts] athena = ...`) in a new module `src/athena/agent/`. Every subcommand prints one JSON object: `{"ok": true, "data": ..., "as_of": ...}` or `{"ok": false, "error": "...", "hint": "..."}`, and exits 0 on success, non-zero on failure. `--text` prints a readable version for people.

| Group | Subcommands |
|---|---|
| status | `status` (dashboard up or not, data dates, jobs, which keys are set) |
| research | `research SYM` (stored analysis), `analyse SYM` (fresh analysis with the models), `verdict SYM [--fresh]`, `valuation SYM`, `fundamentals SYM`, `screen [PRESET]`, `search TEXT` |
| backtest | `backtest SYM [SYM ...] [--from DATE] [--to DATE] [--preset NAME] [--strategy FILE or JSON] [--rule trend|persona|both]`, `strategies list | show | save` |
| jobs | `jobs list`, `jobs on NAME`, `jobs off NAME`, `jobs run NAME` (due now), `jobs every NAME HOURS`, `jobs schedule on|off|status` |
| dashboard | `dashboard start [--fake] | stop | status` |
| brokers | `brokers status`, `trade preview | confirm | book | orders | cancel` (confirm in paper mode only; see decision 1) |
| agents | `agents setup <agent>` |

Each subcommand calls the existing Python functions directly, the same ones the dashboard's worker calls. Nothing is reimplemented.

### 3. The MCP server

`python -m athena.agent.mcp` (and `athena mcp`), standard input/output transport, built on the official MCP Python SDK (new dependency, pinned). One tool per subcommand above, same names with underscores, same JSON. Read-only tools are marked read-only. Tools that change something (jobs, saved strategies, paper orders, dashboard start/stop) say so in their description. There is no tool for real orders, the kill switch excepted (switching trading off is always safe).

### 4. Backtests

- The engine takes a start and end date (default: the last eight years, as the panel does today). Data before the start is still used to warm up indicators; no trade is made before the start. Blinding and point-in-time rules are unchanged.
- Several symbols run one after another; the result is one summary per symbol (each against buy and hold) and a comparison table.
- The panel's strategy form (the JSON tree `/api/backtest` already takes), the presets and the built-in rules are the three inputs, from every path.
- The panel gains a date range; `/api/backtest` takes `from`, `to` and `symbols`.
- A request in plain words ("buy when the 50-day average crosses above the 200-day, sell on the reverse") is turned into the strategy form by the agent itself, guided by the `athena-backtest` skill. Athena does not call a model for it.

### 5. Jobs

- Switches live in `.athena/jobs.json`, the file the supervisor already reads (`disabled`, `every_hours`). The command, the MCP tool and a new Jobs panel in the dashboard all write it through one function that writes atomically.
- The dashboard gets `PUT /api/jobs/:name` and a Jobs panel: each job with its last run, next due time, last error, an on/off switch and "run now".
- Optional runs while the dashboard is closed: `athena jobs schedule on` registers one operating-system task (Windows Task Scheduler; cron on Linux and macOS) that runs `python -m athena.ops.supervisor --once` at set times; `off` removes it. Off by default. It runs only the switched-on jobs and respects the same locks.
- The two failing jobs are investigated and fixed: `prices` (no success since 7 November, last exit 124, a timeout) and `checks` (21 failures in a row, exit 2).

### 6. OpenRouter first

Every tier lists OpenRouter first, then NVIDIA NIM, then OpenAI; the judge too. With only `OPENROUTER_API_KEY` set, everything works. The monthly call ceiling and the reply cache stay. The model chosen for each tier on OpenRouter is listed in `AGENTS.md` and can be changed in one place.

### 7. Broker verification

A report, `docs/brokers/verification-2026-12.md`, covering Angel One, Zerodha, Groww, ICICI Direct and Upstox: for each, what the adapter implements, what was checked against the broker's current published API, what offline tests cover, the paper-trading path through it, and what can only be proven with a real account. Defects found are fixed generically. No live order is placed.

### 8. Start and verify

Start the dashboard with live prices, then check with the owner: from at least two agents (Claude Code and Codex), run status, a stored analysis, a valuation, a backtest with a date range on two symbols (and compare with the panel), switch a job off and on, and a paper order preview. Every check is written down with its result.

## Order of work

1. ICM layout, pointers, skills, OpenRouter first.
2. The `athena` command and the MCP server (research, status, dashboard).
3. Backtests with dates and several symbols, panel included.
4. Jobs: switches, Jobs panel, optional schedule, the two failing jobs.
5. Broker verification report.
6. Start the dashboard and verify with the owner.

Each step is its own pull request.

## Decisions from the builder check (designer's calls, for the owner to check)

1. **Paper by default, real orders prepared but never sent by an agent** (owner, 18 December: "can also [be used] for real trading if they want"). The agent path uses the desk's own mode: paper unless the person has set live mode in `.athena/broker.json` and pinned the limits. In live mode an agent may run `trade preview` (limits checked, one-time token printed, order summary returned) for one or several symbols, but there is no agent command or MCP tool that sends a real order: the person runs `python -m athena.brokers confirm TOKEN` in a console and types the order back, as today. In paper mode an agent may preview and confirm. Agent orders share the dashboard's book and audit log. A preview needs a live quote, so it needs the dashboard running; without it the command refuses with a hint (`athena dashboard start`). Subcommands are renamed `trade preview | confirm | book | orders | cancel`; `confirm` refuses in live mode and says how the person confirms.
7. **Model calls.** The 12 November audit's "no live LLM calls" line in `AGENTS.md` is replaced by: live model calls only when the user asks for a fresh analysis or verdict; tests and CI never call a model. The rest of the access policy stays word for word.
2. **"Run now" starts the job at once** as a detached child process with the supervisor's own command for that job, under the same locks: if another job holds a lock, it refuses with the holder's name. It works with the dashboard closed. It runs a switched-off job too, because the person asked for it explicitly; the switch still governs the schedule.
3. **One writer for `jobs.json`.** The Rust route `PUT /api/jobs/:name` does not write the file; it calls the same Python function through the dashboard's existing Python helper. The function writes atomically (temporary file, then rename).
4. **Backtest range.** The warehouse holds daily prices from 2010. A requested start before the earliest bar (less the indicator warm-up) is moved to the earliest possible date, and the result says so. With no dates, the window is the panel's current eight years, so today's results and golden tests are unchanged.
5. **The command works on its own.** It opens the stores read-only and builds its own service; a long-lived MCP server pays the start-up cost once. Same functions as the dashboard, so the same numbers. Only commands that need live prices (paper preview, live quotes) need the dashboard running.
6. **Keys.** The person puts `OPENROUTER_API_KEY` in the settings file by hand; agents never touch that file. `athena status` reports which keys are set (never their values) and what each missing key switches off.

## Left to the builder

- Module layout under `src/athena/agent/`, tool and argument names beyond those above.
- The MCP SDK version, and how long-running calls (a fresh analysis takes up to about two minutes) report progress.
- Current config file names and locations for Codex, Grok, Copilot, Cursor and Hermes, checked against their documentation.
- The OpenRouter model for each tier (free or paid), with the reasons written in `AGENTS.md`.
- The schedule times for the optional operating-system task.
