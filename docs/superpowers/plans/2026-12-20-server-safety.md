# Server safety Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Another web page cannot drive the dashboard or read private data from it, and the dashboard can store and delete model keys and read how models are reached.

**Architecture:** The Rust server makes a random token at launch and writes it into the page it serves (`<meta name="athena-token">`). `guard()` in `terminal/src/server.rs` then requires it (header `X-Athena-Token`) on every `/api/*` route except three public reads, and checks `Host` on every path, so a page on a rebound host name cannot read the token from `/`. The page wraps `fetch` once, so every same-origin `/api/` call carries the token without touching the forty call sites. Keys go page → Rust → a dedicated warm Python helper (`settings_helper`) → `athena.llm.store.set_key`; Rust never keeps, logs or returns a key.

**Tech Stack:** Rust (axum 0.7, the existing `helper.rs`/`bounded.rs` pools, `getrandom` 0.2 already in `Cargo.lock`), Python 3.11+ (`athena.terminal_helper`, `athena.llm.store`, `athena.agent.tools`), TypeScript (vitest, jsdom).

**Spec:** `docs/superpowers/specs/2026-12-18-dashboard-chat-portfolio-design.md`: section 4 (cross-site protection), section 1 (keys entered in the dashboard), "Order change (owner, 2026-12-19)" (the token on `/api/portfolio`, which the portfolio PR left out: see its plan's Global Constraints), section 5 item 3.

**Branch:** `feat/server-safety`, from the head of `feat/model-access` (`c731b27`). One pull request. The chain below it (agent-control, agent-command, portfolio-column, compliance-notices, model-access) is unmerged; rebase if it changes.

## Global Constraints

- **Access policy.** Never read, search, edit, create, copy or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`) at any depth, nor credential values; never open `logs/**` or `.athena/**`. Every `rg` search carries `--glob '!**/.env*' --glob '!**/*.env' --glob '!**/.envrc'`. `docs/compliance/2026-12-compliance-review.md` stays untracked.
- **No real calls in tests.** Tests and CI never call a model or a broker. Rust route tests use closure stand-ins (as `PortfolioCache::new(source)` does) or the `.venv` Python stand-in scripts `helper.rs` tests use; Python tests use `tmp_path` stores. Everything listens on 127.0.0.1.
- **The token.** 32 bytes from the OS random source, written as 64 lowercase hex characters, made once per launch. Never printed, logged, put in a URL or returned by any `/api/*` route; compared in constant time. `getrandom = "0.2"` is a new direct dependency of a package already in `Cargo.lock` (0.2.17): update `Cargo.lock` in the same commit, because CI runs `cargo test --locked`.
- **Public routes, exact list:** GET (and HEAD) `/api/status` (the `athena status` probe and `athena.brokers.quotes`), `/api/derivs/*` (`scripts/derivs-market-check.py`), `/api/fund/:symbol/export` (a download link, which cannot carry a header). Every other `/api/*` route needs the token, whatever its method: a new route is private unless it is added to this list on purpose. `/ws` is unchanged (a good `Origin` is required; it carries quotes only and a browser cannot set headers on a WebSocket).
- **Host on every path.** `Host` must be `127.0.0.1:<port>` or `localhost:<port>` for the page, static files, `/ws` and `/api/*`. The existing `Origin` / `Sec-Fetch-Site` rule for `/ws` and `/api/*` is kept as it is.
- **Keys.** A key travels only in the body of `PUT /api/models/keys/:provider` and on the helper's standard input; it is written only by `athena.llm.store.set_key`; it is never in a process argument list, a log, `/api/work`, a work journal, an error text or any reply. The Python key operations use no `argparse` (it echoes arguments to stderr, which goes to `.athena/terminal/helper.log`).
- **Commits.** Author `maahin-1 <177068896+maahin-1@users.noreply.github.com>`, no AI attribution. Do not push.
- **Counts.** `ci/expected-counts.json` changes in this PR (Rust and Python), with the reason in the `note` in the existing style.
- **Commands.**
  - Python: `.venv/Scripts/python.exe -m pytest <files> -q`
  - Rust: `cargo test --locked --manifest-path terminal/Cargo.toml`
  - Web: `npm --prefix terminal/web test` and `npm --prefix terminal/web exec -- tsc --noEmit -p terminal/web`

## Review Focus

1. **DNS rebinding.** A page at another host name that resolves to 127.0.0.1 asks for `/`: 403, and the token is never in the body (Task 3).
2. **Cross-site requests without the token.** 403 on every private route, `/api/portfolio`, `/api/jobs`, `/api/backtest`, `/api/analyse`, `/api/verdict/:symbol`, `/api/work/resolve` and `/api/models/keys/*` included; a foreign `Origin` is refused even with the right token (Task 2).
3. **The token never goes to another origin.** Alert webhooks (`terminal/web/src/alerts/notify.ts`, absolute URLs) and any protocol-relative URL get no token header (Task 4).
4. **A key value** is not in any reply (status, set, delete, a refusal), not in `/api/work`, the work journal or `helper.log`; a bad value is refused with a message that does not quote it (Tasks 5 and 6).
5. **A restarted server** with the page still open: the page says to reload; it does not fail silently (Task 4).
6. **Redaction after a key is set:** the next error text in every warm Python process (portfolio helper, page helpers, analyse worker) hides the new key at once, not after `SECRET_CACHE_SECONDS` (Task 5).
7. **Existing consumers still work:** `athena status`, `athena.brokers.quotes` (`/api/status`, `/ws`), `scripts/derivs-market-check.py` and `scripts/terminal-market-check.py` (Task 2 public-route test).

## Decisions this plan assumes (recommended; the owner can overrule)

- **D1** `/api/portfolio` has no token today, although the spec's order change put it in the portfolio PR; this plan adds it.
- **D2** The token is required on every `/api/*` route but three public reads (deny by default), rather than on a hand-kept list of private routes; `/ws` stays Origin-only.
- **D3** `Host` is checked on every path, not only `/ws` and `/api/*`: the page now holds a secret, and a rebound host name could otherwise read it from `/`.
- **D4** The redaction cache is reset by the key operations and also read again whenever `keys.json` changes, because a reset reaches only the process that wrote the key.
- **D5** Keys go through a dedicated warm helper pool on its standard input, never a process argument, and the key operations use no `argparse`.

---

### Task 1: Launch token

**Files:** Create `terminal/src/launch_token.rs`; Modify `terminal/Cargo.toml`, `terminal/Cargo.lock`, `terminal/src/main.rs` (module, made before the listener is served), `terminal/src/server.rs` (`AppState.token`, and the test `start_all`)

**Interfaces:** Produces
`pub const TOKEN_HEADER: &str = "x-athena-token"`; `pub const TOKEN_META: &str = "athena-token"`
`pub struct LaunchToken(String)` with a hand-written `Debug` that prints `LaunchToken(<hidden>)` and no `Display`
`LaunchToken::generate() -> Result<LaunchToken, &'static str>`; `main` prints `error: no random source for the launch token` and exits 1 on `Err`
`#[cfg(test)] LaunchToken::fixed(value: &str) -> LaunchToken`
`LaunchToken::matches(&self, presented: Option<&str>) -> bool` (constant time over the whole value; `None`, empty or another length is false)
`LaunchToken::as_str(&self) -> &str` (used only by the page, Task 3)
`AppState.token: Arc<LaunchToken>`; the test `start_all` uses `LaunchToken::fixed(TEST_TOKEN)`.

- [ ] Failing tests in `launch_token.rs`: `a_token_is_64_hex_characters_and_two_launches_differ`; `matches_only_the_exact_token` (None, `""`, a prefix, token + `"x"`, the upper-case form: all false); `debug_output_never_shows_the_token`.
- [ ] Implement; run Rust; commit `feat(terminal): a launch token made at start`.

### Task 2: The guard needs the token on private routes and a good Host everywhere

**Files:** Modify `terminal/src/server.rs` (`guard`, `access`, the test module's helpers)

**Interfaces:** Produces `pub enum Access { Public, Private }` and `pub fn access(method: &axum::http::Method, path: &str) -> Access`: `Public` for GET or HEAD on the three public routes; `Private` for any other `/api/` path and method; paths outside `/api/` (`/`, static files, `/ws`) are `Public` for this check. `guard` order: Host (every path) → Origin / Sec-Fetch-Site (as now, `/ws` and `/api/*`) → token for `Private`. A missing or wrong token is `403 {"error": "launch token missing or wrong", "code": "token", "hint": "reload the page"}`; the other refusals keep their bare 403.

Test helpers: `const TEST_TOKEN: &str` and `fn with_token(r: reqwest::RequestBuilder) -> reqwest::RequestBuilder`. Every existing route test that expects an answer other than 403 adds the token; no assertion is weakened and no existing test is removed.

- [ ] Failing tests:
  - `access_table_has_three_public_reads_and_everything_else_private`: GET and HEAD `/api/status`, GET `/api/derivs/chain`, GET `/api/fund/SBIN/export` are Public; POST `/api/status`, GET `/api/statusx`, GET `/api/fund/SBIN`, GET `/api/fund/SBIN/export/x`, GET `/api/portfolio`, GET `/api/jobs`, GET `/api/layouts`, POST `/api/backtest`, PUT `/api/watchlists`, GET `/api/models/status` are Private.
  - `every_route_in_the_router_is_classified`: reads `include_str!("server.rs")`, collects each `.route("/api/...` path, and asserts the test's classification table names every one (a new route must be classified on purpose).
  - `private_routes_refuse_a_request_without_the_token_and_serve_one_with_it`: `/api/portfolio` (stand-in source), `/api/jobs`, PUT `/api/watchlists`, GET `/api/layouts`: no token → 403 with `code == "token"`; wrong token → 403; right token → not 403.
  - `portfolio_route_is_refused_without_the_token` (the route the spec's order change names).
  - `public_reads_need_no_token`: `/api/status` 200; `/api/derivs/underlyings` and `/api/fund/SBIN/export` not 403.
  - `a_foreign_host_is_refused_on_every_path`: `Host: evil.test:<port>` on `/`, `/assets/x.js`, `/api/status` and `/ws` → 403.
  - `a_foreign_origin_is_refused_even_with_the_token` (POST `/api/backtest`).
- [ ] Implement; update the existing tests with `with_token`; run Rust (the old passed count plus the new tests, nothing else changes); commit `feat(terminal): private routes need the launch token; Host checked on every path`.

### Task 3: The page carries the token

**Files:** Modify `terminal/src/server.rs` (page route, the test `start_all` takes a per-test `web_dir` holding a small `index.html`)

**Interfaces:** Produces `pub fn inject_token(html: &str, token: &LaunchToken) -> Option<String>` (one `<meta name="athena-token" content="...">` before the first `</head>`, any case; `None` without one) and `async fn index_page(State<AppState>) -> Response` on `/` and `/index.html`, ahead of the `ServeDir` fallback: reads `web_dir/index.html` on each request; `Cache-Control: no-store`, `Referrer-Policy: no-referrer`; no file → 404; no `</head>` → 500 `the page has no head element; rebuild it with npm --prefix terminal/web run build`.

- [ ] Failing tests: `inject_token_puts_one_meta_tag_before_the_head_end` (also `</HEAD>`; `None` without a head); `the_page_carries_the_launch_token_and_is_not_cached` (`/` and `/index.html`: the meta tag holds the state's token, `cache-control: no-store`); `the_page_is_refused_to_a_foreign_host_and_never_carries_the_token` (403, the token not in the body); `no_api_reply_contains_the_token` (`/api/status`, `/api/work` with the token sent: the body does not contain it).
- [ ] Implement; run Rust; commit `feat(terminal): the page carries the launch token`.

### Task 4: The web client sends the token

**Files:** Create `terminal/web/src/apitoken.ts`; Modify `terminal/web/src/main.ts` (install before any module fetches; the reload bar), `terminal/web/src/style.css`; Test `terminal/web/test/apitoken.test.ts` (`// @vitest-environment jsdom`)

**Interfaces:** Produces
`export const TOKEN_HEADER = 'X-Athena-Token'`; `export const RELOAD_TEXT = 'The terminal was restarted. Reload the page to reconnect.'`
`readToken(doc: Document): string` (`''` when there is no meta tag)
`isOwnApi(input: RequestInfo | URL, origin: string): boolean` (a relative `/api/...` path, or an absolute URL with the page's origin and a path starting `/api/`; false for other origins, `//host/api/...` and other paths)
`withToken(base: typeof fetch, token: string, origin: string, onRefused: () => void): typeof fetch` (adds the header only when `isOwnApi`, keeping the caller's headers, `Request` objects included; calls `onRefused` once for a 403 whose JSON has `code: "token"`)
`installApiToken(win: Window, onRefused: () => void): void` (replaces `win.fetch`; with no token it installs nothing and private routes refuse, which `terminal/web/CONTEXT.md` says for the Vite dev server)

The default fetchers in `indices.ts`, `forensic.ts`, `details/data.ts` and the others are `(...a) => fetch(...a)`, which reads the global at call time, so no call site changes.

- [ ] Failing tests: `adds the token to a relative /api call and keeps the caller's headers`; `adds the token to a Request object for an own /api path`; `never adds the token to another origin, a protocol-relative URL or a path outside /api` (including `https://hooks.example/api/x`, the shape `alerts/notify.ts` sends); `reads the token from the meta tag and gives empty when there is none`; `calls onRefused once for a 403 with code token and not for another 403`; `a fetcher that calls the global fetch late picks up the wrapper`.
- [ ] Implement; run the web tests and `tsc`; commit `feat(web): every own /api call carries the launch token`.

### Task 5: Key and status operations in Python

**Files:** Create `src/athena/terminal_models.py`; Modify `src/athena/terminal_helper.py` (three operations), `src/athena/agent/tools.py`; Test `tests/test_terminal_models.py` (new), `tests/test_agent_core.py`

**Interfaces:** Produces in `terminal_models.py`:
`PROVIDER_KEYS: dict[str, str]` (provider name → `router.PROVIDERS[name].key_name`; `openrouter`, `nvidia`, `openai`); `KEYS_PATH = store.KEYS_PATH` (a seam the tests replace)
`models_status(argv) -> int`: prints `dumps(tools.call("models_status", {}))`, with stray printing sent to stderr as `terminal_helper.portfolio` does
`key_set(argv) -> int`: `argv` is exactly `[provider, value]`; prints `dumps(ok({"provider": provider, "key": "set"}))` or `dumps(fail(<message without the value>, <hint>))`; calls `store.set_key(PROVIDER_KEYS[provider], value, KEYS_PATH)` then `tools.reset_secret_cache()`
`key_delete(argv) -> int`: `argv` is `[provider]`; data `{"provider", "key": "not set", "still_set_in_environment": bool}` (the environment settings are read by `store.environment_key`, as a boolean only)
`terminal_helper.operations()` gains `"models_status"`, `"models_key_set"`, `"models_key_delete"`.
In `tools.py`: `reset_secret_cache() -> None`; `_configured_secrets` also reads again when the `(st_mtime_ns, st_size)` of `KEYS_PATH` differs from the stamp it last read (a missing file is its own stamp), so every warm process sees a new key at once.

- [ ] Failing tests:
  - `test_key_set_stores_the_key_and_answers_without_it` (stdout has no value; `store.read_stored_key` gives it back from the tmp file)
  - `test_key_set_refuses_a_bad_value_without_quoting_it` (with white space, with `₹`, empty: a failed envelope; the value is in neither stdout nor stderr, by `capsys`)
  - `test_key_set_refuses_an_unknown_provider_and_a_wrong_argument_count`
  - `test_key_delete_forgets_the_key_and_says_when_the_environment_still_sets_it`
  - `test_models_status_op_prints_one_envelope_with_no_key_value`
  - `test_the_helper_lists_the_three_operations`
  - `test_a_failing_key_operation_reaches_the_server_only_as_its_class_name` (`terminal_helper.handle` with an op that raises `ValueError` holding the value: `error == "ValueError"`)
  - In `tests/test_agent_core.py`: `test_a_key_stored_while_running_is_redacted_at_once` (the clock not advanced) and `test_reset_secret_cache_reads_the_keys_again`
- [ ] Implement; run these files plus `tests/test_llm_store.py`, `tests/test_terminal_helper.py`, `tests/test_terminal_helper_portfolio.py`; commit `feat(llm): key and status operations for the dashboard`.

### Task 6: Model routes in the Rust server

**Files:** Create `terminal/src/models.rs`; Modify `terminal/src/helper.rs` (`HelperOp::ModelsStatus`, `ModelsKeySet`, `ModelsKeyDelete`; kinds `models_status`, `models_key_set`, `models_key_delete`; all idempotent), `terminal/src/main.rs` (a `settings_helper` pool: one worker, `--no-warm`, its journal, registered in `WorkRegistry`), `terminal/src/server.rs` (`AppState.models`, the routes, tests)

**Interfaces:** Produces in `models.rs`:
`pub type SettingsSource = Arc<dyn Fn(HelperOp, Vec<String>) -> Pin<Box<dyn Future<Output = HelperResult> + Send>> + Send + Sync>`
`pub struct ModelsAdmin`; `ModelsAdmin::new(source: SettingsSource) -> Arc<Self>`; `ModelsAdmin::standard(helpers: Arc<Helpers>) -> Arc<Self>`; helper time limit 15 s; no cache; like the portfolio, the route never runs the command itself when the helper cannot.
`pub fn provider_ok(name: &str) -> bool` (`openrouter`, `nvidia`, `openai`); `pub fn key_shape_ok(value: &str) -> bool` (1 to 256 characters, printable ASCII, no space)
Routes:
- `GET /api/models/status` → 200 the tool's `data` | 502 `{"error", "hint"}` | 503 `{"error": "model settings could not be read now", "reason"}`
- `PUT /api/models/keys/:provider` with `{"value": str}`, body limit 4 KiB → 204 | 400 `{"error"}` (provider, JSON or shape, or Python's own refusal, which never holds the value) | 503
- `DELETE /api/models/keys/:provider` → 200 `{"provider", "key": "not set", "still_set_in_environment"}` | 400 | 503

- [ ] Failing tests (server test module, stand-in `SettingsSource` that records its calls):
  - `models_status_route_serves_the_helper_data_and_needs_the_token`
  - `a_key_reaches_the_helper_and_never_comes_back` (value `sk-test-1234567890abcdef`: the source saw `[provider, value]`; the PUT reply, `/api/models/status` and `/api/work` do not contain it)
  - `a_bad_provider_or_a_badly_shaped_key_is_refused_before_the_helper` (a space, 300 characters, non-ASCII: 400 and the source not called)
  - `a_key_body_over_four_kilobytes_is_refused`
  - `delete_key_route_answers_with_the_state`
  - `models_routes_report_a_busy_helper_as_503`
  - `models_routes_refuse_a_foreign_origin_even_with_the_token`
  - In `helper.rs`, the op list of `a_failure_after_the_request_was_sent_allows_a_second_run_only_for_an_operation_known_to_be_safe_to_repeat` gains the three new ops.
- [ ] Implement; run Rust; commit `feat(terminal): routes to store and delete model keys and read model status`.

### Task 7: Docs and counts

**Files:** Modify `docs/agents.md` (a short "Dashboard safety" section: the launch token, the three public routes, the key routes, keys never shown back), `terminal/CONTEXT.md` (`launch_token.rs`, `models.rs`), `terminal/web/CONTEXT.md` (`apitoken.ts`; the dev server has no token), `ci/expected-counts.json`

- [ ] Count the tests this branch adds: Rust from the passed total against 429; Python modules with `--collect-only -q`. Save the collected IDs as `task-7-test-ids.txt` in the SDD workspace.
- [ ] Update the counts and the `note`; run `tests/test_agent_layout.py`, `tests/test_agent_setup.py`, the full Python suite, Rust and web.
- [ ] Commit `docs(server-safety): token and model routes documented; ci counts`.
