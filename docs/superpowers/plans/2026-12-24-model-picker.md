# Model picker and custom connections: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development.
>
> - One Sonnet implementer per task. A fresh Opus reviewer checks each task, or one batch reviewer checks a group of parallel tasks. The reviewer is never the implementer.
> - Each step that adds behaviour writes the failing test first, runs it red, implements, then runs it green.

**Goal:** Let the person pick a model per role (analysts, judge, chat) from family-grouped lists, add OpenAI-compatible APIs of their own, and see after each analysis which models answered. Coding tools the user adds are refused, with the reason and the alternatives shown.

**Spec:** `docs/superpowers/specs/2026-12-24-model-picker-design.md`. Section numbers below (§) refer to it.

**Branch:** `feat/model-picker` in `D:\projects\learn-project\athena-modelpicker`, from `feat/chat-ux` fd7fa4f. Do not push.

**Owner gates:**

- Tasks 5 and 10 assume the recommended answers to D1, D2 and D4 (§11). If the owner rules otherwise, stop and re-plan those tasks.
- Task 12 edits the pinned help paragraph only if D6 is yes.

## Global constraints (every task)

- **Access policy (binding).**
  - Never read, search within, edit, create, delete, copy or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`) at any depth, nor credential values.
  - Use Read and Glob on named paths only.
  - A hook blocks Bash, Grep and PowerShell commands that name env files, wildcards, grep, rg or Select-String. If one blocks you, stop and report. Never work around it.
  - Never open `logs/**` or `.athena/**` in `D:\projects\learn-project\athena-the-fund-manager`.
  - Never stop or restart anything on port 8700.
- **No real calls.**
  - No test calls a model, a vendor, OpenRouter, DNS or a real CLI.
  - Every outbound seam is injected: `custom.guarded_post(resolver=..., post=...)`, `connections.AGENT_RUNNER` and `AgentClient(runner=...)`.
  - Each new Python test module has an autouse fixture that makes `requests.post` and `socket.getaddrinfo` fail the test if they are reached unfaked.
  - Everything binds to 127.0.0.1.
- **Secrets.**
  - A key is never in a log, an envelope, a reply, a route answer, the health file or the page.
  - Every test that handles a key asserts that its fake value is absent from capsys, caplog and the reply.
- **Commands.**
  - Python, one file per run, in PowerShell:
    ```
    $env:PYTHONPATH='D:\projects\learn-project\athena-modelpicker\src;D:\projects\learn-project\athena-modelpicker\tests'
    & 'D:\projects\learn-project\athena-the-fund-manager\.venv\Scripts\python.exe' -m pytest <ONE test file> -q -p no:cacheprovider
    ```
    Below, this is written `PYTEST <file>`.
  - Lint: `ruff check <files>` and `mypy <files>`, if the repository config runs them.
  - Web:
    - `npm --prefix terminal/web test`
    - `npm --prefix terminal/web exec -- tsc --noEmit -p terminal/web`
    - `npm --prefix terminal/web run build`
  - Rust:
    - `cargo test --manifest-path terminal/Cargo.toml`, with a private target dir: `--target-dir D:\projects\learn-project\athena-modelpicker-target`. A shared target dir gave stale binaries before.
    - If the crate cache is offline, run `cargo check --offline`, and say in the commit body that the count is expected, not measured.
- **Counts (CI pins).**
  - Parallel tasks do NOT edit `ci/expected-counts.json`. The controller reconciles it in Task 12.
  - Each task reports its exact `+N` per test file.
  - Save the collected ids (`--collect-only -q`) in the scratchpad.
  - A new Rust test that starts Python is added to `docs/audit-2026-11-12/git-prep/verify/rust-python-tests.json`.
- **Commits.**
  - One commit per task: `git -c user.name=maahin-1 -c user.email=177068896+maahin-1@users.noreply.github.com commit -m "<type>(<scope>): <what>"`.
  - No `Co-Authored-By`, no attribution lines.
  - Commit source files only. No `__pycache__`.
- **Policy table.** A new registry tool needs an entry in `athena.chat.policy.RULES`. This plan adds none: the picker is helper operations, not registry tools.

## Dependency map

```
T1 catalogue+families ─┐
T2 custom.py ──────────┼─> T3 store ─> T4 picks ─> T5 router+envelope ─> T7 verdict models_used ─> T11 web verdict line
                       │                      └──> T6 helper ops ─────────┘
T8 Rust (contract §5) ── independent of T1-T7 (stand-in helper)
T9 web picker (contract §5.4) ── independent
T10 web custom APIs + tools row (contract §5.5) ── independent
T12 docs + counts + full gate ── after all
```

- **Parallel batch A:** T1, T2, T8, T9 and T10, each in its own worktree.
- **Then in order:** T3, T4, then T5 and T6 (in parallel; both depend on T3 and T4, and T5 and T6 touch different files), then T7, then T11, then T12.

---

## Task 1: Catalogue and custom-provider badges (independent)

**Files:**

- Create `src/athena/llm/catalogue.py`.
- Modify `src/athena/llm/agent_client.py`: rename nothing. Add the public alias `MODEL_ID = _MODEL_ID`.
- Modify `src/athena/llm/families.py`.
- Tests: create `tests/test_llm_catalogue.py`; add to `tests/test_llm_families.py`.

**Signatures:**

```python
# catalogue.py
Cost = Literal["free", "paid", "subscription", "local", "unknown"]
@dataclass(frozen=True)
class CatalogueEntry: model: str; label: str; cost: Cost
CATALOGUE: dict[str, tuple[CatalogueEntry, ...]]   # keys: "openrouter", "nvidia", "openai", "claude-code"
def entries_for(route: str) -> tuple[CatalogueEntry, ...]          # () for unknown or unsupported routes
def entry_view(route: str, entry: CatalogueEntry) -> dict[str, str] # model, label, cost + family, family_name, line from describe(f"{route}:{model}")
def cost_of(route: str, model: str) -> Cost                          # ":free" suffix or nvidia -> free; claude-code -> subscription; listed -> its cost; else unknown
```

`families.py`:

- `_parse`: when the head is `custom` and there is a second `:`, the provider is `custom:<id>` and the model is the rest.
- `describe` gives the route `api` for a `custom:` provider.

**Content rule:**

- Every model in `router.TIERS` is listed.
- Claude Code lists `default`, `opus`, `sonnet` and `haiku`.
- Every id not already in `TIERS` is copied from the vendor page, with the URL and date in the module docstring:
  - pinned Claude ids from `https://code.claude.com/docs/en/model-config`;
  - OpenRouter Anthropic and OpenAI ids from `https://openrouter.ai/models`.
- If a page cannot be read, leave that group out and say so in the commit body. **Never write an id from memory.**

**Tests:** `tests/test_llm_catalogue.py`:

- `test_every_entry_has_a_valid_model_id`
- `test_families_come_from_describe_not_typed`
- `test_claude_code_aliases_present`
- `test_tier_models_are_in_the_catalogue`
- `test_codex_and_gemini_have_no_entries`
- `test_cost_of_free_suffix_and_nvidia`

`tests/test_llm_families.py`: `test_custom_provider_source_parses`.

**Done:** `PYTEST tests/test_llm_catalogue.py` and `PYTEST tests/test_llm_families.py` are green. Commit `feat(llm): curated model catalogue and custom provider badges`.

## Task 2: Custom connection rules and guarded transport (independent)

**Files:** create `src/athena/llm/custom.py` and `tests/test_llm_custom.py`.

**Signatures:**

```python
CUSTOM_ID_MAX = 24; LABEL_MAX = 40; BASE_URL_MAX = 200; MODELS_MAX = 8; CONNECTIONS_MAX = 4
RESERVED_NAMES: frozenset[str]          # PROVIDER_NAMES | AGENTS keys
@dataclass(frozen=True)
class CustomConnection: id: str; label: str; base_url: str; models: tuple[str, ...]
def check_id(value: str) -> str                 # ValueError(fixed §6 text)
def check_label(value: str) -> str
def check_base_url(value: str) -> str           # §3.6 rules 1-6, 9; returns normalised (no trailing /); message never holds the value
def check_models(values: Sequence[str]) -> tuple[str, ...]   # 1..8, each MODEL_ID, duplicates removed in order
def key_name(conn_id: str) -> str               # "CUSTOM_" + id.upper().replace("-", "_") + "_API_KEY"
def is_local(base_url: str) -> bool             # host is exactly 127.0.0.1 or localhost
Resolver = Callable[[str], list[str]]           # host -> IP strings
def default_resolver(host: str) -> list[str]    # socket.getaddrinfo; never called in tests
def guarded_post(base_url: str, resolver: Resolver = default_resolver, post: Callable[..., Any] = requests.post) -> Callable[..., Any]
    # returns post-like fn: resolve host (rule 7) else raise ProviderError(non-retryable, §6 text); call post(..., allow_redirects=False);
    # a 3xx response -> raise ProviderError(non-retryable, §6 redirect text)
```

**Tests** (`tests/test_llm_custom.py`, with the autouse no-network fixture):

- `test_base_url_rules` (parametrised over §7.1)
- `test_refusal_never_repeats_the_url`
- `test_custom_id_rules_and_name_clash`
- `test_label_rules`
- `test_models_rules_count_and_pattern`
- `test_key_name_is_injective`
- `test_guarded_post_refuses_private_resolution`
- `test_guarded_post_does_not_follow_redirects`
- `test_localhost_must_resolve_to_loopback`
- `test_global_address_passes_and_post_called_once`

**Done:** green, plus ruff. Commit `feat(llm): custom OpenAI-compatible connection rules and guarded transport`.

## Task 3: Persist picks, custom connections and custom keys (depends on T2)

**Files:**

- Modify `src/athena/llm/store.py`.
- Create `tests/test_llm_store_picks.py`.

**Signatures:**

```python
@dataclass(frozen=True)
class Pick: route: str; model: str; fallback: bool = True
ModelSettings(enabled, order, agent, judge_other_family, problem: str = "", picks: dict[str, Pick] = field(default_factory=dict), custom: tuple[CustomConnection, ...] = ())
    # new fields go AFTER `problem`, with defaults, so every positional call (including `ModelSettings({}, (), None, False, problem=...)`) keeps working
def _parse_picks(data: object, custom_ids: set[str]) -> tuple[dict[str, Pick], bool]     # (picks, had_problem)
def _parse_custom(data: object) -> tuple[tuple[CustomConnection, ...], bool]
def set_custom_key(conn_id: str, value: str, path: Path = KEYS_PATH) -> None   # key_value() rules; write_private
def delete_custom_key(conn_id: str, path: Path = KEYS_PATH) -> None
def custom_key(conn_id: str, path: Path = KEYS_PATH) -> str                    # store only, never environment
def custom_key_set(conn_id: str, path: Path = KEYS_PATH) -> bool
```

Rules:

- `_check_name` accepts `KEY_NAMES` or a name `custom.key_name(id)` would produce.
- `save_settings` writes `picks` as plain dicts and `custom` as a list of dicts.
- `load_settings` follows the §5.1 behaviour. A malformed part sets the fixed text "<file> holds a model pick or other API that cannot be used; it is left out".
- **Construction order:** every existing `ModelSettings({}, (), None, False)` call keeps working, because the new fields have defaults. Check `router.py`, `connections.py`, `terminal_chat.py` and `t_status.py` with Read, not search.

**Tests:**

- `test_old_settings_file_loads_with_no_picks`
- `test_picks_and_custom_round_trip`
- `test_malformed_picks_keep_the_rest`
- `test_pick_of_deleted_custom_is_dropped_on_load`
- `test_custom_key_set_and_delete_in_keys_store`
- `test_custom_key_never_read_from_environment`
- `test_custom_key_value_never_in_errors`

**Done:** green. `PYTEST tests/test_llm_store.py` (existing) is still green. Commit `feat(llm): store model picks, other APIs and their keys`.

## Task 4: Pick validation, the judge-family rule and models used (depends on T1, T3)

**Files:** create `src/athena/llm/picks.py` and `tests/test_llm_picks.py`.

**Signatures:**

```python
ROLES = ("specialist", "judge", "chat")
def route_ok(route: str, custom_ids: Collection[str]) -> bool
def family_conflict(analyst_family: str, judge_pick: Pick | None, rule_on: bool) -> str | None   # §6 text or None; unknown never conflicts
def conflict_note(analyst_family: str, judge_pick: Pick | None) -> str | None                   # rule off: "judge and analysts are both <Family>" / "family not known"
def analyst_family(settings: ModelSettings, specialist_chain_first: str | None) -> str           # pick family, else chain-first family, else "unknown"
def validate(picks: Mapping[str, Pick | None], settings: ModelSettings, usable: Mapping[str, tuple[bool, str]], specialist_chain_first: str | None) -> str | None
    # first refusal text (§6) or None: unknown role/route, bad model id, route not usable (label + reason), judge conflict
def models_used(calls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]   # §3.9 shape
```

**Tests:**

- `test_judge_conflict_refused_when_rule_on`
- `test_judge_conflict_allowed_when_rule_off_with_note`
- `test_unknown_family_is_not_a_conflict`
- `test_conflict_uses_specialist_chain_when_automatic`
- `test_validate_refuses_unknown_role_route_bad_id_and_unusable_route`
- `test_models_used_marks_fallback`
- `test_models_used_unwraps_cache`
- `test_models_used_orders_roles`

**Done:** green. Commit `feat(llm): validate model picks and summarise the models a run used`.

## Task 5: Router role chains and envelope fields (depends on T2, T3, T4; owner D2 and D4)

**Files:**

- Modify:
  - `src/athena/llm/router.py`
  - `src/athena/llm/client.py` (omit `Authorization` when the key is empty)
  - `src/athena/llm/budget.py` (`MeteredLLM(..., role: str = "")`)
  - `src/athena/llm/cache.py` (`CachedLLM(..., role: str = "")`)
- Create `tests/test_router_picks.py`.

**Signatures:**

```python
# router.py
StaticRouter.__init__(..., role_chains: Mapping[str, FallbackLLM] | None = None, role_scopes: Mapping[str, str] | None = None, unusable: Mapping[str, str] | None = None)
    # the meter tier of a role chain is ROLE_TIERS[role]; `unusable` = role -> why, for picks with fallback off that could not be built
StaticRouter.client_for(role)     # role chain if present, wrapped with tier of the role, scope = role_scopes[role], role=role
StaticRouter.judge_client(src)    # §3.8 with a judge pick
def _pick_client(pick: Pick, settings: ModelSettings, keys: Mapping[str, str], agent: tuple[str, str] | None, private: bool, allow_free_private: bool,
                 runner: Runner, keys_path: Path | None, resolver: custom.Resolver, client_options: Mapping[str, object]) -> tuple[ChatClient | None, str]   # (client, why-unusable)
build_router(..., resolver: custom.Resolver = custom.default_resolver, ...)   # new keyword, default real; tests inject
class PickUnusable(AthenaError)   # raised by client_for when fallback is off and the pick is unusable; message §6
```

The envelope:

- `MeteredLLM` and `CachedLLM` record `role=self._role` and `asked=(getattr(inner, "names", None) or [""])[0]` in each `note_call`.

**Tests:**

- every test listed for `tests/test_router_picks.py` in §7.1;
- `test_existing_router_tests_unchanged`: run `PYTEST tests/test_llm_router.py`, which must stay green with no edits.

**Done:** green, plus `PYTEST` on the existing router, budget, cache and council test files (find them by Glob `tests/test_llm_*.py` and `tests/test_council*.py`). Commit `feat(llm): picked models lead their role, and runs record role and asked model`.

## Task 6: Helper operations and the settings-save family check (depends on T3, T4)

**Files:**

- Modify:
  - `src/athena/terminal_models.py`
  - `src/athena/terminal_helper.py`
  - `src/athena/terminal_chat.py` (`models_settings_save` refuses switching the judge rule on when it conflicts)
  - `src/athena/connections.py` (add `CUSTOM_TOOLS_NOTE`, plus an `other_tools` row in `status()`)
- Create `tests/test_terminal_models_picker.py`.
- Add to `tests/test_terminal_chat.py`, `tests/test_terminal_helper.py` and `tests/test_connections.py`.

**Signatures:**

```python
# terminal_models.py
HEALTH_PATH = router.HEALTH_PATH            # seam
def picker_view() -> dict[str, Any]         # §5.4; routes from connections._providers/_agent_row states + settings.custom
def models_picker(argv) -> int
def picks_save(argv) -> int                 # words §5.3; picks.validate; store.save_settings
def custom_save(argv) -> int                # custom.check_*; CONNECTIONS_MAX; replace by id
def custom_delete(argv) -> int              # removes connection, its key, picks naming it
def custom_key_set(argv) -> int             # [id=<id>, value]
def custom_key_delete(argv) -> int
# terminal_helper.py
PICKER_OPERATIONS = ("models_picker", "models_picks_save", "models_custom_save", "models_custom_delete", "models_custom_key_set", "models_custom_key_delete")
```

**Tests:**

- every test listed for `tests/test_terminal_models_picker.py` in §7.1;
- `test_turning_judge_rule_on_with_conflicting_picks_is_refused`;
- `test_picker_operations_registered`;
- `test_connections_status_has_other_tools_row_without_inputs`.

**Done:** green. Commit `feat(models): picker, picks, other APIs and keys as helper operations`.

## Task 7: Models used in the verdict and the chat's analyse result (depends on T4, T5)

**Files:**

- Modify:
  - `src/athena/verdicts/runner.py`: `payload["models_used"] = picks.models_used(run.calls)`, set next to `payload["run"]`.
  - The chat analyse tool's result builder: find it by reading `src/athena/agent/t_research.py` and `src/athena/chat/loop.py`. Add `models_used` from the verdict payload when present.
- Create `tests/test_verdict_models_used.py`.

**Tests:**

- `test_verdict_payload_carries_models_used`
- `test_models_used_absent_calls_gives_empty_list`
- `test_chat_analyse_result_carries_models_used`

**Done:** green, and the existing verdict runner tests are green. Commit `feat(verdicts): record which models answered each role`.

## Task 8: Rust routes and validators (independent: contract §5.2, §5.3, §5.5)

**Files:**

- Modify `terminal/src/models.rs`, `terminal/src/helper.rs` and `terminal/src/server.rs`.
- If the new tests start Python, update `docs/audit-2026-11-12/git-prep/verify/rust-python-tests.json`.

**Signatures:**

```rust
// models.rs
pub const PICK_ROLES: [&str; 3] = ["specialist", "judge", "chat"];
pub const CUSTOM_ID_MAX: usize = 24; pub const LABEL_MAX: usize = 40; pub const BASE_URL_MAX: usize = 200;
pub const CUSTOM_MODELS_MAX: usize = 8; pub const MODEL_ID_MAX: usize = 100;
pub fn custom_id_ok(s: &str) -> bool          // ^[a-z][a-z0-9-]{0,23}$ and !provider_ok && !agent_ok
pub fn route_ok(s: &str) -> bool              // provider_ok || s == "claude-code" || agent_ok || ("custom:" + custom_id_ok)
pub fn model_id_ok(s: &str) -> bool           // first [A-Za-z0-9], rest [A-Za-z0-9._:/\[\]-], len 1..=100
pub fn label_ok(s: &str) -> bool              // 1..=40 chars, no char::is_control
pub fn base_url_shape_ok(s: &str) -> bool     // §5.2 Rust shape
// helper.rs: HelperOp::{ModelsPicker, ModelsPicksSave, ModelsCustomSave, ModelsCustomDelete, ModelsCustomKeySet, ModelsCustomKeyDelete}; kind strings §5.3; idempotent: only ModelsPicker
// server.rs
fn picks_args(body: &[u8]) -> Result<Vec<String>, &'static str>          // 9 words, fixed order specialist, judge, chat
fn custom_args(id: &str, body: &[u8]) -> Result<Vec<String>, &'static str>
async fn models_picker_get(...); async fn models_picks_put(...); async fn models_custom_put(...); async fn models_custom_delete(...);
async fn models_custom_key_put(...); async fn models_custom_key_delete(...);
```

Routes are as in §5.5, with the body limits shown there. Add them to the `ROUTES` and private-method test tables.

**Tests:** all of §7.2.

**Done:** `cargo test` green, or `cargo check --offline` with the note. Commit `feat(terminal): routes for the model picker and other APIs`.

## Task 9: Web model picker in Settings (independent: contract §5.4, §5.5)

**Files:**

- Create:
  - `terminal/web/src/modelpicker.ts` (pure)
  - `terminal/web/src/panels/pickerview.ts`
- Modify:
  - `terminal/web/src/panels/settingsview.ts`: mount `PickerView` between Providers and Judge.
  - `terminal/web/src/style.css`: minimal classes `picker-*`.
- Tests: `terminal/web/test/modelpicker.test.ts`, `terminal/web/test/picker-panel.test.ts`.

**Signatures:**

```ts
export interface PickerModel { model: string; label: string; cost: string; family: string; familyName: string; line: string }
export interface PickerRoute { route: string; label: string; kind: 'api' | 'agent' | 'custom'; usable: boolean; state: string; reason: string; models: PickerModel[] }
export interface Pick { route: string; model: string; fallback: boolean }
export interface PickerView { roles: string[]; routes: PickerRoute[]; picks: Record<string, (Pick & { badge: Record<string,string>; cost: string; issue: string | null }) | null>;
  judgeOtherFamily: boolean; analystFamily: string; conflict: string | null; customToolsNote: string; problem: string | null }
export const MODEL_ID: RegExp                                        // same as Python MODEL_ID
export function readPicker(body: unknown): PickerView | null
export function optionGroups(v: PickerView, role: string): { label: string; options: { value: string; text: string; disabled: boolean }[] }[]
export function judgeConflict(v: PickerView, picks: Record<string, Pick | null>): string | null
export function picksBody(picks: Record<string, Pick | null>): { specialist: Pick | null; judge: Pick | null; chat: Pick | null }
// panels/pickerview.ts (the class is PickerPanel: the data type above is PickerView)
export class PickerPanel { readonly element: HTMLElement; constructor(opts?: { openConnections?: () => void }); refresh(): Promise<void>; dispose(): void }
```

**Tests:** §7.3 for `modelpicker.test.ts` and `picker-panel.test.ts`. All text is drawn with `textContent`. There is a test that a server string with `<img>` stays text.

**Done:** web test, tsc and build all green. Commit `feat(web): model picker for analysts, judge and chat`.

## Task 10: Web "Other APIs" and the "Other coding tools" row (independent: contract §5.5; owner D1)

**Files:**

- Modify `terminal/web/src/panels/connectionsview.ts` and `terminal/web/src/connections.ts` (reader for `other_tools` and the custom rows from `/api/models/picker`).
- Tests: add to `terminal/web/test/connections-panel.test.ts`.

**Signatures:**

```ts
export interface CustomConn { id: string; label: string; baseUrl: string; models: string[]; key: 'set' | 'not set' }
export function readCustomConns(view: unknown): CustomConn[]
export function customBody(label: string, baseUrl: string, modelsText: string): { label: string; base_url: string; models: string[] } | string  // string = local refusal text §6
```

**Tests:**

- `custom API form PUTs and clears the key field`
- `key never filled from server data`
- `other coding tools row shows reason, no input for a program`
- `delete asks the server and repaints`
- `local refusal for http non-local url matches section 6 text`

**Done:** web test, tsc and build green. Commit `feat(web): add other OpenAI-compatible APIs; explain why other coding tools are not run`.

## Task 11: Web models-used line on the Verdict panel and chat card (depends on T7)

**Files:**

- Modify `terminal/web/src/panels/verdict.ts` and the chat card renderer in `terminal/web/src/chat.ts` and `panels/chat.ts`.
- Create `terminal/web/test/verdict-models.test.ts`.

**Signatures:**

```ts
export interface ModelUsed { role: string; asked: string; answered: string[]; fallback: boolean; fromCache: number; badge: Record<string, string> }
export function readModelsUsed(v: unknown): ModelUsed[]
export function modelsUsedText(rows: ModelUsed[]): { text: string; warn: boolean }[]
```

**Tests:**

- `models used line marks fallback`
- `cache hit shown as from cache`
- `absent field draws nothing`

**Done:** green. Commit `feat(web): show which models answered an analysis`.

## Task 12: Docs, counts and the full gate (after all tasks; controller)

**Files:**

- `docs/help.md`: the picker paragraph. The "Coding agents as models" paragraph only if D6 is yes.
- `docs/agents.md`: "Other coding tools" (§3.7) and other APIs (§3.6).
- `ci/expected-counts.json`: Python and Rust deltas, plus a note sentence per module.

**Steps:**

1. Run the full Python gate once on the final tree and save the collected ids.
2. Run `cargo test` with the private target dir.
3. Run the web test, tsc and build.
4. Update the pins.
5. Run `PYTEST tests/test_help_text.py`, if the help text is pinned.

**Review:** one Opus whole-branch review against the §9 Review Focus table, then one fix wave.

**Done:** all gates green. Commit `docs(models): model picker and other APIs; counts`.
