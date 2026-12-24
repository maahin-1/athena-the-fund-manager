# More coding agents and auto-detected model lists: implementation plan

**Spec:** `docs/superpowers/specs/2026-12-24-more-coding-agents-design.md`. Section numbers below refer to it.
**Branch:** `feat/more-agents` (from `feat/model-picker` ff35b92).
**Method:** one Sonnet implementer per task, each in its own worktree for tasks marked *independent*. Then one Opus reviewer for the batch, and a `security-auditor` pass on A1, A3, A4, A8, A9 and B1. Implementers do not edit `ci/expected-counts.json` or `rust-python-tests.json`; the controller sets them at the end.

## Rules every implementer prompt must repeat

- Do not read, search within, edit, create, delete, copy or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`) at any depth, or any exported credential value. If a hook blocks a command, do not work around it; use Read on named files and Glob.
- Never open the owner's real `logs/**` or `.athena/**` in `D:\projects\learn-project\athena-the-fund-manager`.
- **No model call and no network.** Do not run `codex exec`, `gemini`, `athena models check`, `codex debug models` without `--bundled`, or any self-check. Tests use fake executables, `Recorder`, an injected `get` and a fake `AGENT_RUNNER`.
- Test first: write the named tests, see them fail, then implement.
- Test commands:
  - Python: `.venv\Scripts\python -m pytest <files> -q`
  - Rust (private target dir): `cargo test --manifest-path terminal/Cargo.toml --target-dir ..\athena-agents2-target <filter>`
  - Web: `npm --prefix terminal/web run test -- <file>`, plus `npm --prefix terminal/web run typecheck`
- Commits: `git -c user.name=maahin-1 -c user.email=177068896+maahin-1@users.noreply.github.com commit`, with no Co-Authored-By and no Claude or Anthropic lines.

## Order

| Wave | Tasks | Note |
|---|---|---|
| 1 (parallel) | A1, A2, A3, B1, B2 | No shared files. |
| 2 (parallel) | A4 (after A1, A3), A5 (after A1), B3 (after B1, B2), A9 (Rust; after A3's constants) | A9 and B6 both edit `models.rs` and `server.rs`: run them in sequence, or merge them by hand. |
| 3 | A6 (after A1, A3, A5), A7 (after A3, A5), B4 (after B3, A2), B5 (after B3) | A7 and B5 both edit `terminal_models.py`: merge by hand. |
| 4 | A8 (after A4, A7), B6 (after B3, A9), A10 and B7 (web; after A7, B5) | A10 and B7 both edit `pickerview.ts`: merge by hand. |
| 5 | A11 and B8 (docs and help; one implementer for both), then review, then the live check (spec 13), run by the controller | |

---

## Part A

### A1. Contained `AgentSpec`, argv and parsers (*independent*)

**Files:** `src/athena/llm/agent_client.py`, new `tests/test_llm_agent_contained.py`.

**New fields and constants:**

- `AgentSpec.contained: bool = False`.
- `AGENTS["codex"]` and `["gemini-cli"]` are `supported=True, contained=True`, with new `reason` texts (3.1).
- `CODEX_DISABLED_FEATURES: tuple[str, ...]` (3.3).
- `TOOLS_OBSERVED_MAX = 8`, `TOOL_NAME_MAX = 40`.
- `_CODEX_EVENTS`, `_CODEX_ITEMS_OK`, `_GEMINI_EVENTS`.
- Add `"CODEX_HOME"` to `_PASSED_ON`.

**Functions:**

- `def contained_argv(name: str, model: str, scratch: str) -> list[str]` returns the args after the launcher (5.3, 5.4). For gemini-cli it also writes `athena-deny.toml` into `scratch`.
- `def delimited_prompt(system: str, user: str) -> str` (5.2).
- `def _codex_reply(stdout: bytes) -> tuple[str, dict[str, int], list[str], str]`, giving `(reply, usage, tools_observed, problem)`.
- `def _gemini_reply(stdout: bytes) -> tuple[str, dict[str, int], list[str], str]`.
- `def _vendor_error(text: str) -> tuple[str, bool]`: fixed text and retryable (the 5.3 table).
- `def profile_digest(name: str) -> str`: 16 hex characters (4.6).
- `AgentClient._call` branches on `spec.contained`: no system file, the delimited stdin, and the parser by name. The attempt gains `contained`, `sandbox` and `tools_observed` (4.7). The Claude Code path is unchanged.

**Tests:** every row of spec 11.1 for `tests/test_llm_agent_contained.py`. Plus re-run `tests/test_llm_agent_client.py` unchanged; it must still pass.

### A2. Catalogue entries for codex and gemini-cli (*independent*)

**Files:** `src/athena/llm/catalogue.py`, `tests/test_llm_catalogue.py`.

- Add `CATALOGUE["codex"]` (`default` and the 12 slugs of spec 9.1, `cost="subscription"`).
- Add `CATALOGUE["gemini-cli"]` (`default`, `auto`, `pro`, `flash`, `flash-lite`).
- Update the docstring sources: `codex debug models --bundled` of 0.179.0 read 24 Dec 2026, and github.com/google-gemini/gemini-cli `docs/cli/cli-reference.md` "Model aliases" read 24 Dec 2026.
- `cost_of` returns `subscription` for any `AGENTS` route.

**Tests:**

- `test_codex_and_gemini_have_no_entries` is replaced by `test_codex_and_gemini_entries_are_sourced` (ids pinned).
- Add `test_cost_of_agent_routes_is_subscription`.

### A3. Acknowledgements module (*independent*)

**Files:** new `src/athena/llm/acks.py`, new `tests/test_llm_acks.py`.

- `ACKS_PATH = PROJECT_ROOT / ".athena" / "agent_acks.json"`
- `ACK_VERSIONS: dict[str, str]`
- `ACK_TEXTS: dict[str, str]`: the 3.4 texts, verbatim.
- `def ack_ok(name: str, path: Path = ACKS_PATH) -> bool`: an unreadable file means False.
- `def record_ack(name: str, version: str, path: Path = ACKS_PATH) -> None`: raises `ValueError` (fixed text) for an unknown agent or version. It uses `store.write_private`.
- `def forget_ack(name: str, path: Path = ACKS_PATH) -> None`: raises `ValueError` when the file is unreadable (fail closed).

**Tests:** spec 11.1, the `test_llm_acks.py` rows, except the revoke test, which is in A7.

### A4. Contained check and probe (depends on A1, A3)

**Files:** `src/athena/llm/agent_client.py` (functions only), `src/athena/llm/store.py`, new `tests/test_llm_contained_check.py`.

**`agent_client.py`:**

- `def contained_check(client: AgentClient, acks_path: Path) -> tuple[bool, str]` (6.1).
- `def sandbox_probe(client: AgentClient) -> dict[str, str]` returns `{"result": "read"|"blocked"|"did_not_try"|"failed", "at": iso}` (6.2).
- `self_check(client, acks_path=ACKS_PATH)` dispatches on `contained`.

**`store.py`:**

- `record_check(..., profile: str)` and `check_passed(...)` require an equal `profile`. An old record without one does not pass.
- `def record_probe(name: str, probe: dict[str, str], path: Path = CHECKS_PATH) -> None`
- `run_check(..., acks_path=ACKS_PATH)`

**Tests:** spec 11.1, the `test_llm_contained_check.py` rows. Plus `tests/test_llm_store*.py` updated for the profile field.

### A5. Connections rows, sign-in state, Codex login (depends on A1)

**Files:** `src/athena/connections.py`, new `tests/test_connections_agents.py`.

- `LOGIN_ARGS["codex"] = ("login",)`. `agent_login` passes `reduced_environment()` plus `CODEX_HOME` for codex.
- `def _signed_in(name: str, path: str, runner) -> bool | None` (5.5). Codex only; gemini-cli gives `None`; claude-code gives `None` (unchanged UI).
- `_agent_row` adds `contained`, `acknowledged`, `ack_text`, `ack_version`, `signed_in`, `probe` and `version`, and the state order of spec 7, with the `needs_ack` state.
- `INSTALL`, `NOTES` and `OTHER_TOOLS` change as in 4.2.

**Tests:** spec 11.1, the `test_connections_agents.py` rows. Plus re-run `tests/test_connections*.py`.

### A6. `models_check` tool: ack gate and `--probe` (depends on A1, A3, A5)

**Files:** `src/athena/agent/t_status.py`, `src/athena/agent/cli.py` (the `models check` argument `--probe`), `tests/test_agent_models_check.py` (new or add).

- `_check_agent(args)`:
  - refuses a contained agent without `ack_ok`, with "accept the warning for <Label> in Connections first";
  - with `probe=True` (contained only, after a passed check) calls `sandbox_probe` and `record_probe`.
- `Param("probe", bool, required=False)`.

**Tests:**

- `test_check_contained_without_ack_refused_no_runner_call`
- `test_probe_requires_passed_check`
- `test_probe_result_recorded`

### A7. Helper ops: ack set/delete, settings, picker usability (depends on A3, A5)

**Files:** `src/athena/terminal_models.py`, `src/athena/terminal_chat.py`, `src/athena/terminal_helper.py`, `src/athena/llm/picks.py`, `tests/test_terminal_models_picker.py`, `tests/test_terminal_chat.py`, `tests/test_terminal_helper.py`, `tests/test_llm_acks.py` (the revoke test).

**`terminal_models.py`:**

- `def agent_ack_set(argv: Sequence[str]) -> int` takes `[name, version]`.
- `def agent_ack_delete(argv: Sequence[str]) -> int` takes `[name]`. It forgets the ack first, then disables the agent, forgets the check and clears its picks.
- `_STATE_REASONS["needs_ack"]`.
- `_route_rows` makes a contained route usable only when `connected`.

**`terminal_helper.py`:**

- `ACK_OPERATIONS = ("agent_ack_set", "agent_ack_delete")`, registered.

**`terminal_chat.py`, `models_settings_save`:**

- `enable=<contained>` needs `ack_ok`;
- `agent=<contained>` is refused (4.1 text).

**`picks.py`:**

- `route_ok` accepts every `AGENTS` key;
- `ROUTE_LABELS` adds `codex` and `gemini-cli`.

**Tests:**

- `test_enable_contained_needs_stored_ack`
- `test_agent_cannot_be_contained`
- `test_ack_operations_registered`
- `test_revoke_disables_forgets_check_clears_picks_ack_first`
- `test_contained_route_usable_only_when_connected`

### A8. Router (depends on A4, A7)

**Files:** `src/athena/llm/router.py`, `src/athena/llm/picks.py` (`models_used` gains `contained`), new `tests/test_router_contained.py`.

- `def _contained_agent(route: str, settings: ModelSettings, checks_path: Path | None, acks_path: Path | None, runner: Runner) -> tuple[str | None, str]` returns the path or the fixed reason.
- `_pick_client(..., acks_path)` uses it for contained routes. With `private` it refuses (4.4).
- `_chosen_agent` ignores a contained `settings.agent`.
- `build_router(..., acks_path: Path | str | None = ACKS_PATH)`.
- Callers keep their defaults: `connections._chat_model`, `t_status._judge_note` and `terminal_models.specialist_first` are not edited, except to pass nothing new.

**Tests:** spec 11.1, the `test_router_contained.py` rows. Plus re-run `tests/test_router_picks.py`.

### A9. Rust: ack routes and gates (depends on A3's version strings only)

**Files:** `terminal/src/models.rs`, `terminal/src/server.rs`, `terminal/src/helper.rs`, `tests/test_model_picker_limits.py`.

**`models.rs`:**

- `pub const CONTAINED_AGENTS: [&str; 2]`
- `pub const ACK_VERSIONS: [(&str, &str); 2]`
- `pub const ACK_BODY_MAX: usize = 1024`
- `pub fn contained_ok(name: &str) -> bool`
- `pub fn ack_version_ok(name: &str, v: &str) -> bool`
- `ModelsCheck::standard` passes `--probe` when the start asks for it, via `pub fn start_with(&self, agent: &str, probe: bool)`.

**`helper.rs`:**

- `HelperOp::AgentAckSet`, `HelperOp::AgentAckDelete` (not idempotent).

**`server.rs`:**

- `PUT /api/models/agents/:name/ack` and `DELETE` (private; `ACK_BODY_MAX`).
- `models_check_post`: for a contained agent, require the status row's `acknowledged == true` (the body's `acknowledged` is ignored for those); accept `probe: bool`.
- `models_settings_args` / `models_settings_put`: when `enabled` turns a contained agent on, read the status first and refuse with 400 if it is not acknowledged.
- `ROUTES` and private-method tables updated.

**Tests:** spec 11.3, the A rows. `test_model_picker_limits.py` adds `test_ack_versions_and_contained_agents_equal_python`.

### A10. Web: Connections rows and picker labels (depends on A7)

**Files:** `terminal/web/src/connections.ts`, `terminal/web/src/panels/connectionsview.ts`, `terminal/web/src/panels/pickerview.ts` (the contained route note only), `terminal/web/src/settings.ts` (`brokerDataRecipients` never lists contained agents), `terminal/web/test/connections-panel.test.ts`, `picker-panel.test.ts`.

- `readConnections` accepts the new row fields. Any wrong type gives the existing "cannot read" path.
- `agentRow` draws the ack box (`textContent`), Withdraw, Check (with the plan label), Probe and the probe line.

**Tests:** spec 11.4, the Connections rows, plus `contained route note in models line`.

### A11. Help and docs (depends on A5 to A10; one implementer with B8)

**Files:** `docs/help.md`, `terminal/web/src/helptext.ts`, `tests/test_help_text.py`, `docs/agents.md`.

- Apply spec section 8.
- `REVIEWED_HELP` "Coding agents as models" gets the A2 wording. The comment says it awaits the owner's review.
- Update the word lists.
- `docs/agents.md` gets a section per agent: argv, layers, what stays open, live-check status.

**Tests:** `tests/test_help_text.py` (all).

---

## Part B

### B1. Guarded GET for other APIs (*independent*)

**Files:** `src/athena/llm/custom.py`, `tests/test_llm_custom.py`.

- `def guarded_get(base_url: str, resolver: Resolver, *, get: Callable[..., Any] | None = None, label: str = "") -> Callable[..., Any]` uses the same `_checked_addresses`, `pinned_session` and redirect refusal as `guarded_post`.

**Tests:**

- `test_guarded_get_refuses_private_resolution`
- `test_guarded_get_no_redirects`
- `test_guarded_get_trust_env_false`

### B2. List parsing, grouping and cache (*independent*)

**Files:** new `src/athena/llm/models_lists.py`, new `tests/test_models_lists.py` (parsing and cache rows).

- Constants of spec 10 (Part B).
- `LISTS_PATH = PROJECT_ROOT / ".athena" / "model_lists.json"`
- `def parse_openai_style(body: bytes, route: str) -> tuple[list[dict[str, str]], int]` gives `(models, total)` with filter, de-duplication, cap and `group`.
- `def parse_codex_catalogue(stdout: bytes) -> tuple[list[dict[str, str]], int]`
- `def group_of(route: str, model: str, entry: Mapping[str, Any]) -> str`
- `def load_lists(path: Path = LISTS_PATH) -> dict[str, dict[str, Any]]`
- `def save_list(route: str, record: Mapping[str, Any], path: Path = LISTS_PATH) -> None`
- `def stale(record: Mapping[str, Any] | None, now: float) -> bool`

**Tests:** spec 11.2:

- `test_ids_filtered_deduped_capped`
- `test_grouping_heuristics`
- `test_codex_list_from_debug_models_fixture`. The fixture is trimmed from the scratchpad dump: slug, visibility and display_name only, no `base_instructions`.
- `test_cache_owner_only_no_key`
- `test_failed_refresh_keeps_old_list`
- `test_custom_list_ignored_when_base_url_changes`

### B3. Refresh (depends on B1, B2)

**Files:** `src/athena/llm/models_lists.py`, `src/athena/agent/cli.py` (`models refresh [--route R]...`), `src/athena/agent/t_status.py` (a `models_refresh` tool: `read_only=False`, `calls_model=False`), `tests/test_models_lists.py`.

**Seams:**

- `GET: Callable[..., Any] = requests.get`
- `RUNNER = run_process`

**Functions:**

- `def refresh(routes: Sequence[str] | None = None, *, now: float | None = None) -> dict[str, dict[str, Any]]`: per-route `{source, shown, total, error}`.
- `def _fetch_http(route: str, url: str, key: str) -> bytes`: fixed URLs; no key for openrouter; `allow_redirects=False`; streaming with `LIST_BODY_MAX`; `LIST_TIMEOUT`.
- `def _fetch_codex(path: str) -> bytes`: argv `[*launch_argv(path), "debug", "models"]`, then `--bundled` on failure.

**Tests:** spec 11.2:

- `test_openrouter_sends_no_key`
- `test_openai_and_nvidia_key_to_own_url_only`
- `test_custom_uses_guarded_get`
- `test_body_over_limit_stops`
- `test_errors_are_fixed_texts`
- `test_codex_falls_back_to_bundled`
- `test_never_reads_agent_folders`

### B4. Catalogue merge (depends on B3, A2)

**Files:** `src/athena/llm/catalogue.py`, `tests/test_llm_catalogue.py`.

- `def models_for(route: str, detected: Mapping[str, Any] | None) -> tuple[list[dict[str, str]], dict[str, Any]]` gives the model rows (with `source`, `group` and catalogue labels where ids match) and the `list` block of 9.6.

**Tests:**

- `test_detected_wins_and_keeps_catalogue_labels`
- `test_built_in_when_not_detectable`
- `test_bundled_label`

### B5. Picker view uses lists (depends on B3; merge with A7)

**Files:** `src/athena/terminal_models.py` (`_route_rows`, `_issue`), `tests/test_terminal_models_picker.py`.

- `_route_rows` reads `models_lists.load_lists()` once per view.
- `_issue` adds the "no longer lists" text.
- `LISTS_PATH` seam.

**Tests:**

- `test_picker_uses_detected_list_and_marks_source`
- `test_picker_stale_flag_after_24h`
- `test_picker_flags_pick_missing_from_fresh_list`
- `test_picker_view_never_fetches`

### B6. Rust: refresh job and routes (depends on B3; sequential with A9)

**Files:** `terminal/src/models.rs`, `terminal/src/server.rs`, `tests/test_model_picker_limits.py`.

**`models.rs`:**

- `pub struct ModelsRefresh` (like `ModelsCheck`).
- `pub const REFRESH_LIMIT: Duration = Duration::from_secs(90)`
- `pub const REFRESH_ROUTES_MAX: usize = 12`
- `pub fn read_refresh(out: &[u8]) -> Result<Value, String>`: keeps per-route `route`, `source`, `shown` and `error` only, each text at most 400 characters.

**`server.rs`:**

- `POST` and `GET /api/models/refresh`.

**Tests:** spec 11.3, the refresh rows. Plus the limits test for `REFRESH_*`.

### B7. Web: picker lists and refresh (depends on B5, B6; merge with A10)

**Files:** `terminal/web/src/modelpicker.ts`, `terminal/web/src/panels/pickerview.ts`, `terminal/web/src/panels/settingsview.ts` (open-time refresh), and the tests.

- `readPicker` accepts the `list` block.
- The panel shows "detected <relative time>", "built-in list", the folded Other group and the Refresh models button.
- Stale on open means one POST, then polling of the job state (the poll pattern of `connectionsview.pollCheck`).

**Tests:** spec 11.4, the picker rows.

### B8. Help (with A11)

- `docs/help.md` "The lists." uses the 9.7 wording, mirrored in `helptext.ts`.
- `test_help_explains_connections_and_simple_answers` word list adds "Refresh models" and "built-in".

---

## Finish

1. **Whole gate**, with collected test ids saved beside the run:
   - Python full suite;
   - cargo whole test count;
   - web suite, `tsc` and build.
2. **Pins:** the controller sets `ci/expected-counts.json` and the rust-python manifest.
3. **Reviews:**
   - one Opus whole-branch review;
   - a `security-auditor` pass on the contained run path, the ack gate (Python and Rust), the list fetch (keys and URLs) and the `codex login status` handling;
   - one fix wave.
4. **Live check:** spec section 13, run by the controller. One prompt; event type names only.
5. **PR:** the body lists the owner questions (spec 12), says Gemini CLI was never run, and flags the amended pinned help paragraph for review.
