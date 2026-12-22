# src/athena - the Python research package

Analysis, valuation, backtests, data jobs, the order desk and the Streamlit dashboard. Open only the sub-package the job names.

## Read for

| Task | Open |
|---|---|
| Full analysis of one symbol (calls a model) | `src/athena/cli.py`, `src/athena/orchestrator/`, `src/athena/agents/` |
| Bull/bear debate and judge | `src/athena/council/` |
| Model providers, tiers, fallback, budget | `src/athena/llm/router.py`, `src/athena/fallback.py` |
| Valuation (DCF, cost of capital, ranges) | `src/athena/valuation/` |
| Backtests and rules; dated and multi-symbol runs; strategies saved for the panel and the agents | `src/athena/backtest/`, `src/athena/backtest/request.py`, `src/athena/backtest/window.py`, `src/athena/strategies/saved.py` |
| Orders, paper desk, live-order limits | `src/athena/brokers/registry.py` (brokers), `src/athena/brokers/safety.py` (limits), `src/athena/brokers/` |
| Background data jobs and their status | `src/athena/ops/supervisor.py`, `src/athena/ops/jobs.py` |
| The jobs' switches (the one writer of the jobs file), run now, and the optional operating-system schedule | `src/athena/ops/switches.py`, `src/athena/ops/filelock.py`, `src/athena/ops/run_now.py`, `src/athena/ops/detach.py`, `src/athena/ops/schedule.py`; the commands in `src/athena/agent/t_jobs.py`, the panel's operations in `src/athena/terminal_jobs.py` |
| Filings, statements, shareholding | `src/athena/fundamentals/`, `src/athena/pit/` |
| Prices, corporate actions, warehouse | `src/athena/warehouse/`, `src/athena/adapters/prices.py`, `src/athena/loaders/` |
| Saved verdicts and calibration | `src/athena/verdicts/` |
| Streamlit dashboard | `src/athena/dashboard/` |
| The dashboard chat (tool policy, step form, history, tool loop, one job per turn) | `src/athena/chat/policy.py`, `src/athena/chat/protocol.py`, `src/athena/chat/history.py`, `src/athena/chat/loop.py`, `src/athena/chat/job.py`, `src/athena/terminal_chat.py`, `docs/agents.md` |
| Helper the Rust terminal starts | `src/athena/terminal_helper.py` |
| The `athena` command and MCP server (one tool registry) | `src/athena/agent/tools.py`, `src/athena/agent/cli.py`, `src/athena/agent/mcp.py`, `docs/agents.md` |

## Do not load

- `.athena/`: local data stores, logs and job status. Never commit or read in bulk.
- `terminal/` and `docs/audit-2026-11-12/`: other layers and audit records.
- Environment files of any kind (see `AGENTS.md`).
- Sub-packages the task does not name; most are independent of each other.

## Commands

From the repo root:

- `python -m pytest -q`
- `python -m pytest tests/test_llm_router.py -q` (one file)
- `python -m athena.backtest --help`
- `python -m athena.brokers brokers` (paper desk, places nothing)
- `python -m athena.ops check` (jobs and data gates, read-only)
- `python -m athena.ops.supervisor --list`
- `python -m athena.dashboard`
- `python -m athena.agent.mcp` (the MCP server; `athena tools` lists the tools)
