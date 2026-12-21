# The `athena` command and MCP server: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One `athena` command with JSON output, and an MCP server built from the same tool list, so any coding agent (and later the dashboard chat) can run Athena through one path.

**Architecture:** A new package `src/athena/agent/`. One registry (`tools.py`) describes every tool once: its name, parameters, whether it is read-only, and a `run` function that calls existing Athena code. The console command (`cli.py`) and the MCP server (`mcp.py`) are both built from that registry. Where an existing module already has a `main(argv)` that prints, the tool runs it with standard output captured (the pattern `athena.terminal_helper` uses). Nothing is reimplemented.

**Tech Stack:** Python 3.11+, argparse, the official MCP Python SDK (`mcp`, pinned), pytest.

**Specs:** `docs/superpowers/specs/2026-12-18-agent-control-design.md` (sections 2 and 3, builder-check decisions 1, 2, 5 and 6) and `docs/superpowers/specs/2026-12-18-dashboard-chat-portfolio-design.md` (Decisions: the trade commands belong to this step; the chat reuses this tool list).

**Branch:** `feat/agent-command`, from the head of `feat/agent-control` after its pull request is open. One pull request.

## Global Constraints

- Every subcommand prints exactly one JSON object: `{"ok": true, "data": ..., "as_of": ...}` or `{"ok": false, "error": "...", "hint": "..."}`. Exit code 0 on success, non-zero on failure. `--text` prints a readable version for people instead.
- JSON goes out with `ensure_ascii=True` and `allow_nan=False` (a Windows pipe uses a legacy code page).
- `as_of` is the UTC time the answer was made, ISO 8601 (`athena.clock.utc_now().isoformat()`).
- Each subcommand calls the existing Python functions directly. Nothing is reimplemented.
- The command works standalone. It opens stores read-only where it only reads, and it does not need the dashboard running except for live prices and `dashboard status`.
- Keys: status shows `"set"` or `"not set"` only. A key value is never printed, logged or returned.
- Paper trading is the default. `trade confirm` refuses when the mode is live (`.athena/broker.json` `"mode": "live_delivery"`). There is no tool for real orders. `trade kill` is the only exception: switching trading off is always safe. There is no tool for `resume`, `pin-limits`, `resolve` or `resolve-send`.
- MCP: `python -m athena.agent.mcp` and `athena mcp`, standard input/output transport, the official MCP Python SDK pinned to one exact version. One tool per subcommand, the same names with underscores, the same JSON. Read-only tools are marked read-only. Tools that change something say so in their description.
- Everything that listens binds to 127.0.0.1.
- Tests and CI never call a model, a broker or the network. Each tool's `run` is tested with the Athena function it calls replaced by a fake.
- Access policy: never read, search, edit, create, copy or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`) at any depth. Every `rg` search includes `--glob '!**/.env*' --glob '!**/*.env' --glob '!**/.envrc'`.
- Commits author: `maahin-1 <177068896+maahin-1@users.noreply.github.com>`. No AI attribution lines in commits or the PR.
- `ci/expected-counts.json` `python.passed` changes in the same pull request that adds tests. New test modules are `tests/test_agent_*.py` (not in `docs/audit-2026-11-12/git-prep/verify/python-exclusions.json`).

Test command (PowerShell, from the worktree):
`$env:PYTHONPATH='<worktree>\src;<worktree>\tests'; & 'D:\projects\learn-project\athena-the-fund-manager\.venv\Scripts\python.exe' -m pytest tests/test_agent_*.py -q -p no:cacheprovider`

## Review Focus

1. **A stray `print` from a library while a tool runs.** Over MCP stdio, any byte on standard output that is not protocol breaks the session. Every tool run captures standard output. Test: in Task 6, a tool whose fake prints to stdout still gives a well-formed MCP reply.
2. **A fresh clone with no stores** (`.athena/` missing). Each read tool returns `ok: false` with a hint naming the command that fills the store, not a traceback. Test: in Task 3, `research` with a missing store path.
3. **A symbol typed oddly** (`sbin`, ` SBIN `, `NOTASTOCK`, `SBIN;rm`). Upper-case and trim it. An unknown symbol gives `ok: false`, exit 1 and a hint. Anything that is not a symbol is refused before any Athena code runs. Test: in Task 1 (`clean_symbol`) and Task 3.
4. **`trade confirm` in live mode, or a reused token.** Refused with `ok: false`, and nothing is sent. Test: in Task 5.
5. **`dashboard start` when it is already running or the port is taken.** It reports the running one and starts no second copy. `dashboard stop` stops only a process this command started (its PID file). Test: in Task 4.

---

### Task 1: Envelope, captured runs and the tool registry

**Files:**
- Create: `src/athena/agent/__init__.py` (empty), `src/athena/agent/envelope.py`, `src/athena/agent/capture.py`, `src/athena/agent/tools.py`
- Test: `tests/test_agent_core.py`

**Interfaces:**
- Produces:
  - `envelope.ok(data: Any) -> dict` gives `{"ok": True, "data": data, "as_of": <utc iso>}`.
  - `envelope.fail(error: str, hint: str = "") -> dict` gives `{"ok": False, "error": error, "hint": hint}`.
  - `envelope.dumps(result: dict) -> str` uses `ensure_ascii=True, allow_nan=False`. A NaN is written as `null`: convert NaN and inf to `None` before dumping.
  - `capture.run_main(main: Callable[[Sequence[str]], int | None], argv: Sequence[str]) -> Captured`, where `Captured(code: int, out: str, err: str)` is a frozen dataclass. stdout and stderr are both captured. `SystemExit` becomes its code (`None` becomes 0). Other exceptions propagate.
  - `capture.as_data(out: str) -> Any` gives the parsed JSON if `out` is one JSON document, otherwise `{"text": out.rstrip()}`.
  - `tools.Param(name: str, kind: type, help: str, required: bool = True, many: bool = False, default: Any = None, choices: tuple[str, ...] = ())`
  - `tools.Tool(name: str, summary: str, params: tuple[Param, ...], run: Callable[[dict], dict], read_only: bool, calls_model: bool = False)`. `name` is the CLI path joined by underscores (`trade_preview`). `cli_path` is a property: `name.split("_", 1)` for names in `GROUPED` (below), otherwise `[name]`.
  - `tools.REGISTRY: dict[str, Tool]`, filled by `tools.register(tool) -> Tool`. A duplicate name raises `ValueError`.
  - `tools.GROUPED = ("jobs", "dashboard", "trade", "strategies", "brokers", "agents")`.
  - `tools.call(name: str, args: dict) -> dict` runs `REGISTRY[name].run(args)` and turns `AthenaError`, `ValueError` and `OSError` into `fail(str(exc), hint)`. Any other exception becomes `fail("internal error: <ClassName>", "run with --text for details")`. It never raises.
  - `tools.clean_symbol(text: str) -> str` strips and upper-cases the text, and raises `ValueError("not a symbol: ...")` unless it matches `^[A-Z0-9][A-Z0-9&.-]{0,19}$`.

- [ ] **Step 1: Write the failing tests** in `tests/test_agent_core.py`:
  - `test_ok_and_fail_shapes`: `ok({"a": 1})` has exactly the keys `ok, data, as_of`, and `as_of` parses with `datetime.fromisoformat`. `fail("x", "y") == {"ok": False, "error": "x", "hint": "y"}`.
  - `test_dumps_is_ascii_and_nan_safe`: `dumps(ok({"n": float("nan"), "s": "₹"}))` has no non-ASCII character and parses back with `n` equal to `None`.
  - `test_run_main_captures_stdout_and_exit`: a fake main that prints `{"x": 1}` and returns 0 gives `Captured(0, '{"x": 1}\n', "")`. A fake that raises `SystemExit(2)` gives code 2.
  - `test_as_data_json_or_text`.
  - `test_clean_symbol`: `" sbin "` gives `"SBIN"`. `"SBIN;rm"`, `""` and `"A"*21` each raise `ValueError`.
  - `test_call_never_raises`: a tool whose run raises `KeyError` gives `ok is False` and an error starting with `"internal error"`.
  - `test_register_refuses_duplicates`.
- [ ] **Step 2: Run the tests.** Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the three modules to the interfaces above.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(agent): JSON envelope, captured runs and the shared tool registry`.

### Task 2: The `athena` console command and `status`

**Files:**
- Create: `src/athena/agent/cli.py`, `src/athena/agent/__main__.py` (calls `cli.main`), `src/athena/agent/t_status.py`
- Modify: `pyproject.toml` (add `[project.scripts] athena = "athena.agent.cli:main"`)
- Test: `tests/test_agent_cli.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `cli.build_parser() -> argparse.ArgumentParser` builds one subparser per tool from `REGISTRY` (grouped tools nest: `athena trade preview`), with a global `--text` flag.
  - `cli.main(argv: Sequence[str] | None = None) -> int` prints `dumps(result)`, or the `--text` form, and returns 0 if `result["ok"]` and 1 otherwise. The `--text` form is `render_text(result) -> str`: for ok results, `data["text"]` if present, otherwise indented JSON; for failures, `error: ...` and `hint: ...` lines.
  - Importing `athena.agent.cli` imports the tool modules `t_status, t_research, t_backtest, t_jobs, t_dashboard, t_trade, t_agents` through one function, `athena.agent.tools.load_all() -> dict[str, Tool]`, which the MCP server also uses. Each later task adds its module to `load_all`.
  - Tool `status` (read-only). Its data is:
    - `{"dashboard": {"up": bool, "port": 8700}`, from GET `http://127.0.0.1:8700/api/status` with a 2 s timeout. "Not up" on any error.
    - `"jobs": [{"name", "level", "line"}]`, from `athena.ops.jobs.all_status()` and `athena.ops.cli.assess_job`.
    - `"data": [{"level", "line"}]`, from `athena.ops.gates`, the same checks `python -m athena.ops check` runs.
    - `"keys": {"OPENROUTER_API_KEY": "set"|"not set", "NVIDIA_API_KEY": ..., "OPENAI_API_KEY": ...}`, from `athena.llm.envfile.read_setting`. Only truthiness is used.
    - It also accepts `port`, an optional int, default 8700.

- [ ] **Step 1: Write the failing tests:**
  - `test_parser_has_a_subcommand_per_tool`: every `REGISTRY` tool parses from its `cli_path`.
  - `test_main_prints_one_json_object_and_exit_code`: with a fake registered tool, the output is exactly one JSON line, exit 0. The failing variant exits 1.
  - `test_text_flag_renders_text`.
  - `test_status_never_prints_key_values`: monkeypatch `read_setting` to return `"sk-secret"`. The output contains `"set"` and never contains `sk-secret`.
  - `test_status_dashboard_down_is_not_an_error`: an unreachable port gives `ok: true` and `dashboard.up: false`.
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement** `cli.py`, `__main__.py` and `t_status.py`, and add the console script.
- [ ] **Step 4: Run the tests.** Expected: PASS. Also run `python -m athena.agent status` once in the worktree. Expected: one JSON line, `ok: true`.
- [ ] **Step 5: Commit** `feat(agent): the athena command with JSON output, and status`.

### Task 3: Research tools

**Files:**
- Create: `src/athena/agent/t_research.py`
- Test: `tests/test_agent_research.py`

**Interfaces:**
- Consumes: Task 1 (`register`, `run_main`, `as_data`, `clean_symbol`).
- Produces these tools. All take `symbol` through `clean_symbol` unless noted.
  - `fundamentals` (read-only) runs `athena.fundamentals.page.main([symbol, *opts])` and returns its JSON. Options: `--basis` with choices `consolidated|standalone`.
  - `valuation` (read-only) runs `athena.valuation.page.main([symbol])` and returns its JSON.
  - `verdict` (read-only unless `fresh`). Without `--fresh` it returns `Warehouse(read_only).latest_verdict(symbol)`, or `fail("no verdict stored for SYM", "athena verdict SYM --fresh")`. With `--fresh` (`calls_model=True`) it runs `athena.verdicts.cli.main(["--symbol", symbol])` and then returns the stored verdict.
  - `research` (read-only) gives `{"fundamentals": ..., "valuation": ..., "verdict": ...}`, each part from the tools above. A part that fails becomes `{"error": ...}`, so one missing store does not hide the rest.
  - `analyse` (`calls_model=True`, not read-only, because it writes run logs) runs `athena.cli.main([symbol])` and returns `as_data(out)`. Its summary says "fresh analysis with the models; spends model calls".
  - `screen` (read-only) gives `Warehouse(read_only).screen_rows(kinds)`. `kinds` is optional and repeatable (`many=True`).
  - `search` (read-only) takes `text`, a free string of at most 80 characters, not passed through `clean_symbol`. It returns up to 10 candidates `{"symbol", "name", "exchange"}` from the instrument index that `python -m athena.cli` resolves with (`athena.resolver.InstrumentIndex` / `InstrumentResolver`; build it the way `athena.cli.live_sources` does).
- A missing store (`FileNotFoundError`, or the Warehouse saying the path does not exist) gives `fail("no data yet: <path>", "<the command that fills it>")`.

- [ ] **Step 1: Write the failing tests.** Fakes replace each called `main` and the `Warehouse`:
  - `test_fundamentals_returns_page_json`
  - `test_verdict_stored_and_missing`
  - `test_verdict_fresh_is_marked_model_calling` (checks `REGISTRY["verdict"].calls_model`, or that the fresh path calls the verdict CLI fake once)
  - `test_research_keeps_parts_when_one_fails`
  - `test_bad_symbol_refused_before_any_call`: `"SBIN;rm"` gives `ok: false`, and no fake was called.
  - `test_missing_store_gives_hint`
  - `test_search_limits_results_to_ten`
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(agent): research, analyse, verdict, valuation, fundamentals, screen and search tools`.

### Task 4: Backtest, strategies, jobs and dashboard tools

**Files:**
- Create: `src/athena/agent/t_backtest.py`, `src/athena/agent/t_jobs.py`, `src/athena/agent/t_dashboard.py`
- Test: `tests/test_agent_ops.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `backtest` (not read-only, because it refreshes reference data in the local store; the summary says so) takes `symbol`, `rule` (`trend|persona|both`), `preset`, `strategy` (a file path or JSON text) and `years` (int), and runs `athena.backtest.cli.main` with the flags it already has. Dates and several symbols come in agent-control step 3; this task keeps today's single-symbol form.
  - `strategies_list` (read-only) gives the names and one-line descriptions from `athena.strategies.presets.PRESETS`. `strategies_show` (read-only) takes `name`.
  - `jobs_list` (read-only) gives the same rows as `status.jobs`, plus the supervisor's job names and switches from `.athena/jobs.json` if it exists. Switching jobs on and off is agent-control step 4.
  - `dashboard_status` (read-only) gives the `status.dashboard` part.
  - `dashboard_start` (changes things) takes `fake` (bool) and `port` (int, default 8700).
    - If `dashboard_status` says up, it returns `ok` with `{"already_running": true}`.
    - If `terminal/target/release/athena-terminal(.exe)` is missing, it fails with the hint `cargo build --release --manifest-path terminal/Cargo.toml`.
    - Otherwise it starts the binary detached, with `--port`, `--web-dir terminal/web/dist`, plus `--fake` if asked, stdout and stderr to `logs/terminal-agent-<ts>.out/.err`, and the repo root as working directory. It writes `{"pid", "port", "started"}` to `.athena/terminal.pid.json` and returns it.
    - The process is started with `subprocess.Popen` (no shell). On Windows it uses `creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`.
  - `dashboard_stop` (changes things) stops only the PID in `.athena/terminal.pid.json`, and only if that process's image name is `athena-terminal`. Then it deletes the file. With no file, it fails with "not started by athena; stop it where it was started".

- [ ] **Step 1: Write the failing tests.** Fakes replace `subprocess.Popen`, the HTTP probe and the backtest main:
  - `test_backtest_passes_flags_through`
  - `test_strategies_list_names_presets`
  - `test_dashboard_start_when_running_starts_nothing`
  - `test_dashboard_start_missing_binary_hint`
  - `test_dashboard_start_writes_pid_file` (using `tmp_path` as the repo root)
  - `test_dashboard_stop_refuses_without_pid_file`
  - `test_dashboard_stop_checks_image_name`
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement.** Paths resolve from a `root: Path` parameter that defaults to the repo root (`Path(__file__).resolve().parents[3]`), so the tests can pass `tmp_path`.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(agent): backtest, strategies, jobs list and dashboard start/stop/status tools`.

### Task 5: Brokers and paper trade tools

**Files:**
- Create: `src/athena/agent/t_trade.py`
- Test: `tests/test_agent_trade.py`

**Interfaces:**
- Consumes: Task 1, and `athena.brokers.cli._desk() -> (Desk, broker)` (reuse it; do not build a second desk), `athena.brokers.registry.describe()`, `athena.brokers.safety.load_limits()`, and `athena.brokers.model.OrderRequest`.
- Produces:
  - `brokers_status` (read-only) gives `{"mode": limits.mode, "broker": limits.broker or "paper", "known": registry.describe()}`.
  - `trade_preview` (changes things: it writes a one-time token) takes `symbol`, `side` (`BUY|SELL`), `quantity` (int), `price` (float), `exchange` (default `NSE`) and `reason`. It runs `desk.preview(OrderRequest(...))` and gives `{"ok_to_send": view.ok, "lines": view.lines(), "token": <token or None>, "mode": limits.mode}`. In live mode the token is replaced by `None` and the data says `"confirm": "type python -m athena.brokers confirm TOKEN at a console"`. The token is shown on the console by the desk only, never returned.
  - `trade_confirm` (changes things) takes `token`. If `load_limits().mode == "live_delivery"`, it returns `fail("real orders are confirmed by a person at a console", "python -m athena.brokers confirm TOKEN")` without building a desk. Otherwise `desk.confirm(token)` gives the order as `order.to_dict()`.
  - `trade_book` (read-only) gives funds and holdings. `trade_orders` (read-only) gives the orders.
  - `trade_cancel` (changes things) takes `order_id`.
  - `trade_kill` (changes things) calls the same desk call `python -m athena.brokers kill` makes. Its summary says "switch trading off and cancel open orders; always safe".
  - No tool is registered for `resume`, `pin-limits`, `resolve`, `resolve-send` or `settle`.
- How the preview token is reached: read `Desk.preview` and the `ConfirmView` it returns, and use the field the existing `preview` command prints. Do not add a new token path.

- [ ] **Step 1: Write the failing tests.** A fake desk and fake limits:
  - `test_confirm_refused_in_live_mode_without_touching_the_desk`
  - `test_preview_in_live_mode_returns_no_token`
  - `test_preview_paper_returns_token_and_lines`
  - `test_confirm_paper_returns_order`
  - `test_reused_token_is_a_failure` (the fake desk raises `Refused` on the second confirm, which gives `ok: false`)
  - `test_no_tool_for_resume_pin_or_resolve`: none of `trade_resume`, `trade_pin_limits`, `trade_resolve`, `trade_resolve_send` or `trade_settle` is in `REGISTRY`.
  - `test_kill_is_registered_and_not_read_only`
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement.** `Refused`, `BrokerError`, `OrderError` and `BrokerApiError` become `fail(str(exc), hint)`.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(agent): brokers status and paper trade tools; real orders stay at the console`.

### Task 6: The MCP server

**Files:**
- Create: `src/athena/agent/mcp.py`
- Modify: `pyproject.toml` (dependency `mcp==<exact version>`), `ci/python-constraints.txt` (the same pin, in that file's format, with hashes if the file uses them), and `src/athena/agent/cli.py` (an `athena mcp` subcommand that calls `mcp.main()` and is not a registry tool)
- Test: `tests/test_agent_mcp.py`

**Interfaces:**
- Consumes: `tools.load_all()`, `tools.call`, `envelope.dumps`.
- Produces:
  - `mcp.build_server() -> <SDK server object>` registers one MCP tool per `REGISTRY` entry.
    - Name: `tool.name`.
    - Description: `tool.summary`, plus " Changes local state." when not read-only and " Spends model calls." when `calls_model`.
    - Input schema: from `tool.params` (string, integer, number, boolean, or arrays of them for `many`; `required` from `Param.required`; `enum` from `choices`).
    - Annotations: `readOnlyHint=tool.read_only`, `destructiveHint=False`, `openWorldHint=tool.calls_model`.
    - Each call runs `tools.call(name, args)` inside `contextlib.redirect_stdout(sys.stderr)` and returns one text content block, `dumps(result)`. `isError` is True when `result["ok"]` is False.
  - `mcp.main() -> int` runs the server over stdio.
  - `python -m athena.agent.mcp` calls `main()`, through `if __name__ == "__main__"` in `mcp.py`.
- Version: install the newest `mcp` release in the venv. Pin that exact version. Use the SDK's low-level `Server` API (the one that takes explicit tool schemas), not decorators that infer schemas from Python signatures, because the schemas come from the registry. Check the API against the installed version's own source.

- [ ] **Step 1: Write the failing tests.** Use the SDK's in-memory client/server session helper for the installed version:
  - `test_list_tools_matches_registry`: the names equal `sorted(REGISTRY)`; every read-only tool has `readOnlyHint` True; `trade_kill` and `dashboard_start` do not.
  - `test_call_status_returns_envelope` (with `status`'s probes faked)
  - `test_stray_print_does_not_corrupt_the_session`: register a fake tool whose run prints `"noise"` to stdout. Calling it returns a parseable envelope, and the session stays usable for a second call.
  - `test_failure_sets_is_error`
  - `test_no_tool_sends_a_real_order`: no tool name contains `confirm` except `trade_confirm`, and `trade_confirm` refuses in live mode (reuse Task 5's fake limits).
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement**, and add the pinned dependency to both files.
- [ ] **Step 4: Run the tests.** Expected: PASS. Then start `python -m athena.agent.mcp` with standard input closed. Expected: it exits cleanly with no traceback.
- [ ] **Step 5: Commit** `feat(agent): MCP server over stdio built from the same tool registry`.

### Task 7: Agent setup, `.mcp.json`, docs and counts

**Files:**
- Create: `src/athena/agent/t_agents.py`, `.mcp.json`, `docs/agents.md`
- Modify: `AGENTS.md` ("Run things": one row for `athena` and one for the MCP server, within 800 tokens), `src/athena/CONTEXT.md` (a row for `agent/`), `.agents/skills/athena-operate/SKILL.md` (prefer `athena <command>` where a tool exists), `ci/expected-counts.json`
- Test: `tests/test_agent_setup.py`; `tests/test_agent_layout.py` keeps passing

**Interfaces:**
- Produces:
  - `agents_setup` (read-only: it prints and writes nothing) takes `agent` (choices `claude-code|codex|gemini|cursor|other`) and gives `{"agent", "file", "snippet", "steps"}`. These are the MCP configuration snippet for that agent and where it goes. Claude Code uses `.mcp.json` in the repo (already committed). Codex uses `~/.codex/config.toml` `[mcp_servers.athena]`. Gemini uses `.gemini/settings.json` `mcpServers`. Cursor uses `.cursor/mcp.json`. Each snippet runs `python -m athena.agent.mcp` with the repo root as working directory.
  - `.mcp.json`: `{"mcpServers": {"athena": {"command": "python", "args": ["-m", "athena.agent.mcp"]}}}`.
  - `docs/agents.md` is for a person setting up any agent. It covers: install (`pip install -e .`), `athena status`, the tool list generated from the registry (one line per tool, marked read-only, changes state or spends model calls), the per-agent setup from `athena agents setup <agent>`, and the safety rules (paper default; real orders only at a console by a person).

- [ ] **Step 1: Write the failing tests:**
  - `test_setup_snippets_run_the_mcp_module`: every agent's snippet contains `athena.agent.mcp`.
  - `test_mcp_json_is_valid_and_points_at_the_module`
  - `test_docs_list_every_tool`: every `REGISTRY` name appears in `docs/agents.md`.
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement**, and update AGENTS.md, CONTEXT.md and the skill.
- [ ] **Step 4:** Run `tests/test_agent_*.py`. Expected: PASS. Set `python.passed` in `ci/expected-counts.json` to the current value plus the tests added in this branch, counted with `--collect-only -q` per new module. Show the arithmetic in the report.
- [ ] **Step 5: Commit** `docs(agents): athena agents setup, .mcp.json, docs/agents.md; ci counts`.
