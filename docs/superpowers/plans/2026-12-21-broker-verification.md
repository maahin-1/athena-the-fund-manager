# Broker verification Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** A report, `docs/brokers/verification-2026-12.md`, says for Angel One, Zerodha, Groww, ICICI Direct and Upstox what the adapter implements, what was checked against the broker's current published API documentation (with URLs and dates, and what could not be checked), what offline tests cover, how the paper path relates to it, and what only a real account can prove; defects found on the way are fixed for every adapter at once; `trade_cancel` gets the paper-only guard `trade_confirm` has. Nothing here places, previews against or logs in to a real account.

**Architecture:** No new subsystem. One guard in `athena.agent.t_trade`, one shared offline contract suite that runs the same cases against all five adapters over fake transports (and the full desk path, preview to confirm to cancel, offline), web research by the implementer recorded in the report, fixes in `athena.brokers.live.base` where a defect is common and in the adapter where it is not, and a small test that keeps the report and the code from drifting. Everything that needs a real account goes to a list for the owner.

**Tech Stack:** Python 3.11+ (`athena.brokers`, `athena.agent`), pytest with fake transports, the web (public broker documentation pages only).

**Spec:** `docs/superpowers/specs/2026-12-18-agent-control-design.md`: Goal 7, anti-goal "an agent sends a real order on its own", Design section 3 ("there is no tool for real orders, the kill switch excepted"), section 7 (Broker verification), decision 1 of the builder check (paper by default; real orders confirmed by a person at a console), Order of work step 5. Carried item: `t_trade._cancel` has no paper-only guard like `_confirm` (the chat refuses a live cancel since `9349895`; the command and the MCP tool do not). Rules since 1 April 2026: the facts and sources in the owner's compliance review of 20 December 2026 (findings 11 and 12); that file is untracked, so the facts are re-read at their sources and cited from there, and `docs/compliance/` is not added to git.

**Branch:** `feat/broker-report`, from the head of the jobs branch (step 4) if it exists when this starts, else from `feat/backtests`. One pull request. Files shared with other plans: `ci/expected-counts.json`, `docs/agents.md`, `src/athena/agent/schema.py`; the later branch rebases.

## Global Constraints

- **Access policy.** Never read, search, edit, create, copy or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`) at any depth, nor credential values; never open `logs/**` or `.athena/**`. Setting names (`ANGEL_PUBLIC_IP`) may be written; values never. Every `rg` search carries `--glob '!**/.env*' --glob '!**/*.env' --glob '!**/.envrc'`. If a hook blocks a command, do not work around it (no wrapper scripts); use the Read and Grep tools on named files.
- **No live broker calls, no live orders.** No login, token exchange, funds read, order, cancel or `python -m athena.brokers check` against a real account, by the implementer or by a test. Tests use fake transports and fake desks. A step that needs a real account is written into the owner's list (Task 7) and not attempted.
- **No live model calls.** Nothing here calls a model.
- **Web research.** Public documentation pages only (developer docs, official SDK repositories, the brokers' own announcement and support pages, SEBI and exchange circulars). Send no personal data, account id, client code, key, IP address or e-mail in any request; do not sign in or fill a form. Record for every page: URL, date read, what it confirmed, and "could not read" with the reason when a page did not load (JavaScript-only pages included). A forum post or a search snippet is labelled as such, never as the documentation.
- **Fix the class, not the case.** A defect found in one adapter is looked for in all five, and fixed in `base.py` where the cause is shared. Each fix starts with a failing test in the contract suite or the adapter's test file.
- **The safety rules do not move.** Live mode, the pinned limits file, the console confirmation, the kill switch, the write-ahead ledger and the audit log are not loosened by any fix. `registry.py` never claims `live_tested=True`.
- **Commits.** Author `maahin-1 <177068896+maahin-1@users.noreply.github.com>`, no AI attribution. Do not push.
- **Counts.** `ci/expected-counts.json` changes in this PR with the reason per module; only modules not listed in `docs/audit-2026-11-12/git-prep/verify/python-exclusions.json` count (`tests/test_angel_login.py` and `tests/test_kite_login.py` are on it, so put new tests elsewhere).
- **Commands.**
  - Python: `.venv/Scripts/python.exe -m pytest <files> -q`; whole suite `.venv/Scripts/python.exe -m pytest -q`
  - Broker tests together: `.venv/Scripts/python.exe -m pytest -q -k "broker or brokers or live_base or agent_trade"`
  - Rust (unchanged by this plan, run once at the end): `cargo test --locked --manifest-path terminal/Cargo.toml`
  - Gates before the PR: `.venv/Scripts/python.exe scripts/check_all.py`

## Review Focus

1. **`trade_cancel` in live mode** from the `athena` command and the MCP server: refused before a desk is built or a broker is logged in to, with the console hint; refused too when the limits cannot be read, or the desk or the broker does not plainly say paper. `trade_kill` still works in every mode.
2. **The report says only what was seen.** Every "checked" line has a URL and a date; every page that did not load says so; nothing in it claims a real order, login or account read. The words "verified" and "live-tested" are not used for anything only read in documentation.
3. **The contract suite tests behaviour, not shapes copied from the adapter.** The fake transports answer in each broker's documented shape (with the doc URL in a comment), so a suite that only echoes the adapter's own assumptions is a finding, not coverage.
4. **Unknown outcomes.** A timeout, a lost answer or a reply without an order id on `place` is "outcome unknown" on every adapter, recorded in the ledger, and refuses a second send of the same client order id.
5. **Credentials in error text.** No key, token, session, PIN, TOTP secret or checksum appears in any error or report text, for every adapter, including errors raised while parsing a broker's error body.
6. **Static IP and algo rules.** The guides and the report state the rules in force since 1 April 2026 and what Athena does and does not do about them, without claiming Athena enforces something it does not.

## Decisions this plan assumes (recommended; the owner can overrule)

- **BR1 `trade_cancel` is paper only for agents.** The spec allows no tool for real orders except the kill switch. In live mode `trade_cancel` refuses and says a person cancels at the console (`python -m athena.brokers cancel ORDER_ID`) or uses the kill switch; `trade_kill` is unchanged. The chat's own refusal stays as a second guard.
- **BR2 "The paper path through it" is reported as it is.** In paper mode the desk uses `PaperBroker`; no live adapter is on the order path (`athena.brokers.cli._desk`). A live adapter is reached in paper mode only by read-only `brokers_portfolio` (funds and holdings) and by `python -m athena.brokers check --broker KEY` run by a person. The report says this, and the offline stand-in for a live path is the contract suite's desk test (Task 3), not a paper order.
- **BR3 Angel One's IP header.** Since 1 April 2026 Angel One accepts API orders only from the registered primary static IP, and the adapter sends the machine's local IP when `ANGEL_PUBLIC_IP` is not set. Recommended: in live mode, the Angel One adapter refuses to place an order without `ANGEL_PUBLIC_IP` set (reads keep working), with a message naming the setting. This changes a real-order path, so it is built only if the owner agrees; otherwise the report and guide state the risk and nothing changes in code.
- **BR4 No new broker.** Dhan stays "not built".
- **BR5 The report is dated and frozen.** `verification-2026-12.md` is a record of December 2026; the per-broker guides carry the current state and link to it.

---

### Task 1: `trade_cancel` refuses in live mode

**Files:** Modify `src/athena/agent/t_trade.py` (`_cancel`, the `trade_cancel` summary), `src/athena/agent/schema.py` (`ACTS_ON_BROKER_TOOLS` keeps `trade_kill` only), `docs/agents.md` (the `trade_cancel` row and the "In live mode" sentence); Test `tests/test_agent_trade.py`, `tests/test_agent_mcp.py`, `tests/test_chat_loop.py` (unchanged count, must stay green)

**Interfaces:** `_cancel(args)` mirrors `_confirm`: read `_limits()` first, `LIVE_MODE` gives `fail(REAL_ORDERS_AT_CONSOLE_CANCEL, CANCEL_AT_CONSOLE_HINT)` before `_desk()`; after `_desk()`, refuse unless `desk.limits.mode == PAPER_MODE` and `broker.live is False`. New constants `CANCEL_AT_CONSOLE_HINT = "a person runs python -m athena.brokers cancel ORDER_ID at a console, or trade_kill switches trading off and cancels every open order"` and the failure text. Summary: "Cancel one open paper order (in live mode a person cancels at a console; trade_kill is always available)". `chat.loop.CANCEL_AT_CONSOLE` stays.

- [ ] Failing tests: `test_cancel_refused_in_live_mode_without_touching_the_desk` (a `_desk` that raises if called); `test_cancel_refuses_when_the_desk_is_live_though_the_first_read_said_paper`; `test_cancel_is_refused_unless_the_desk_and_the_broker_both_say_paper` (parametrised: no limits, mode missing, `live` missing, `live=True`); `test_cancel_with_unreadable_limits_fails_without_touching_the_desk`; `test_cancel_in_paper_mode_still_cancels_one_order` (the existing `test_cancel_cancels_one_order`, kept); `test_kill_still_cancels_in_live_mode` (fake live desk); `test_trade_cancel_description_says_paper_only_and_names_the_kill_switch` (MCP description and `schema.describe`).
- [ ] Implement; run `tests/test_agent_trade.py`, `tests/test_agent_mcp.py`, `tests/test_chat_loop.py`, `tests/test_chat_policy.py`; commit `fix(agent): trade_cancel works on the paper desk only, as trade_confirm does`.

### Task 2: The facts from the code

**Files:** Create `docs/brokers/verification-2026-12.md` (skeleton: one section per broker with the headings of Task 8, and the "implements" part filled); Create `tests/test_broker_report.py`

**Interfaces:** For each adapter, from the code only: class and module, settings names (`registry.BROKERS[...].settings`), the five calls (`funds`, `holdings`, `orders`, `place`, `cancel`) with method and path as the adapter builds them, the order shape it sends (delivery, limit, day, long only), how it maps statuses (count of mapped strings, unknown raises), the client-order-id rule, what it skips (orders it did not write), time-zone handling, caches it keeps under `.athena/broker/` (names only, never opened), login and expiry handling.

- [ ] Failing tests: `test_the_report_has_a_section_for_every_adapter` (every key of `live.ADAPTERS`); `test_every_endpoint_the_report_lists_appears_in_that_adapters_source` (paths in backticks under "Implements" are found in the module's text); `test_every_settings_name_the_registry_lists_is_in_the_report_and_no_value_is`; `test_the_report_claims_no_live_order_login_or_account_read` (no "live-tested", "logged in to", "placed a real" outside the owner's list); `test_the_registry_marks_no_adapter_live_tested`; `test_every_checked_line_has_a_url_and_a_date` (a pattern over the "Checked" lists; filled in Task 5, so it is marked `xfail(strict=True)` here and the mark removed there).
- [ ] Implement; run; commit `docs(brokers): the verification report's skeleton from the code`.

### Task 3: One offline contract suite for all five adapters

**Files:** Create `tests/broker_fakes.py` (a scripted fake transport per broker answering in its documented shape, with the doc URL of each shape in a comment; reuses the shapes already in `tests/test_broker_*.py`), `tests/test_broker_contract.py`

**Interfaces:** `@dataclass class Script: funds; holdings; orders; place; cancel` (each a canned reply or an exception); `fake_broker(key: str, script: Script, tmp_path: Path) -> LiveBroker` (the real adapter class, its transport replaced, its caches and ledger under `tmp_path`, credentials made-up strings that the tests then search for). Parametrised over `sorted(live.ADAPTERS)`.

- [ ] Failing tests (each runs for every adapter): `test_funds_holdings_and_orders_map_to_the_shared_model`; `test_an_unknown_order_status_raises_and_is_never_read_as_filled`; `test_a_partly_filled_open_order_keeps_its_filled_quantity`; `test_a_complete_order_with_fewer_shares_filled_than_ordered_raises`; `test_place_sends_a_delivery_limit_day_order_and_nothing_else`; `test_the_client_order_id_fits_the_brokers_tag_rule_and_is_the_same_on_retry`; `test_a_timeout_or_a_reply_without_an_order_id_is_outcome_unknown_and_blocks_a_second_send`; `test_a_4xx_refusal_on_place_is_a_refusal_and_nothing_is_left_unknown`; `test_an_expired_token_or_session_says_so_and_names_the_daily_step`; `test_no_credential_appears_in_any_error_text` (every made-up credential searched for in every raised message, including errors from a broker's error body); `test_orders_athena_did_not_write_are_left_out_before_their_status_is_read`; `test_order_times_without_a_zone_are_india_time`; `test_cancel_of_an_order_the_broker_does_not_know_sends_nothing`; `test_the_desk_path_preview_confirm_and_cancel_runs_offline_through_each_adapter` (a real `Desk` in live mode over the fake adapter, a pinned-limits stand-in, a scripted console confirm, a fake quote: the order reaches the fake transport once, the audit log has preview, confirm and cancel lines).
- [ ] Run. Each failure is a finding: write it into the report's "Defects" list with the adapter and the test, then fix it in Task 6. Commit the suite with the failing cases marked `xfail(strict=True, reason="finding N, fixed in Task 6")`: `test(brokers): one contract suite for every adapter`.

### Task 4: The paper path, pinned

**Files:** Test `tests/test_brokers.py` (or a new `tests/test_broker_paper_path.py` if `test_brokers.py` has no fitting fixture)

**Interfaces:** None new. Pins decision BR2.

- [ ] Failing tests: `test_paper_mode_never_builds_a_live_adapter_whatever_broker_is_set` (`cli._desk` with `mode: paper` and `broker: zerodha`: a `live.build` that raises if called); `test_brokers_portfolio_reads_only_funds_and_holdings_of_the_live_adapter` (a fake adapter whose `place`, `cancel` and `orders` raise); `test_check_logs_in_and_reads_funds_and_places_nothing` (`python -m athena.brokers check --broker KEY` with a fake adapter).
- [ ] Implement only if one fails (then it is a finding for Task 6); commit `test(brokers): the paper path never reaches a live adapter's orders`.

### Task 5: Check each adapter against the current published documentation

**Files:** Modify `docs/brokers/verification-2026-12.md` (the "Checked" and "Could not be checked" parts); remove the `xfail` from `test_every_checked_line_has_a_url_and_a_date`

**Interfaces:** For each broker, re-read on the day (Global Constraints, Web research) at least: authentication and token expiry; funds; holdings; order book and its status list; place (body, product, validity, tag rules); cancel; error body and rate limits; the instruments or scrip master; the rules since 1 April 2026 (static IP, order rate threshold, algo id, market and IOC orders). Start from the pages the guides name:
- Angel One: `https://smartapi.angelone.in/docs` (JavaScript page; read the SDK `https://github.com/angel-one/smartapi-python` instead where it fails), `https://www.angelone.in/news/market-updates/what-s-changing-in-angel-one-s-smartapi-access-from-april-1-2026`
- Zerodha: `https://kite.trade/docs/connect/v3/` (orders, portfolio, user, exceptions), `https://kite.trade/terms` (s.2a, 2e, 4b), the Zerodha support article on static IP
- Groww: `https://groww.in/trade-api/docs/curl` and its orders, portfolio, margin, annexures and instruments pages
- ICICI Direct: `https://api.icicidirect.com/breezeapi/documents/index.html`, `https://github.com/Idirect-Tech/Breeze-Python-SDK`
- Upstox: `https://upstox.com/developer/api-documentation/` (v3 place and cancel, order book, holdings, funds, order-status appendix, rate limiting, the algo-trading circular page)
- SEBI: the 4 February 2025 retail algo circular and the 30 September 2025 extension to 1 April 2026 (`https://www.sebi.gov.in/legal/circulars/`)

For each item record: matches the adapter / differs (what, and the adapter line) / not stated / page could not be read. A difference becomes a finding for Task 6.

- [ ] Write the findings into the report; run `tests/test_broker_report.py`; commit `docs(brokers): what each broker's published documentation says today`.

### Task 6: Fix what was found, for every adapter

**Files:** `src/athena/brokers/live/base.py` and the adapters as the findings need; their tests (`tests/test_broker_contract.py` first, `tests/test_broker_<key>.py` for a broker-only rule); `src/athena/brokers/live/angelone.py` for BR3 only if the owner agreed

**Interfaces:** One finding, one cycle: the failing test (the strict `xfail` removed, or a new test for a documentation difference), the smallest fix, the same check on the other four adapters, a "Defects found and fixed" line in the report (finding, adapters affected, test name, commit). A documentation difference that cannot be settled without a real account (a field that may or may not be present) is not "fixed" by guessing: the adapter keeps failing closed (raise, send nothing) and the item goes to the owner's list. If BR3 is agreed: `AngelOneBroker.place` raises `BrokerApiError` naming `ANGEL_PUBLIC_IP` when it is not set, before anything is sent; reads are unchanged; tests `test_place_without_a_registered_public_ip_sends_nothing_and_names_the_setting` and `test_reads_work_without_a_public_ip`.

- [ ] Work through the findings in order of blast radius (money, unknown outcomes, wrong fills, credentials, then the rest); run the broker tests after each; commit each as `fix(brokers): <the defect class>`.

### Task 7: The rules since 1 April 2026 in the guides, and the owner's list

**Files:** Modify `docs/brokers/README.md` (a "Rules since 1 April 2026" box), `docs/brokers/angelone.md`, `zerodha.md` (also Kite terms s.2e on manual intervention), `groww.md`, `icici.md`, `upstox.md` (each: the box, a link to the report, its "Verified" and "NOT verified" lists updated from Task 5 with the new date); `src/athena/brokers/registry.py` (`notes` only, if a guide's one-line status changed)

**Interfaces:** The box says, from the sources read in Task 5: API orders only from a static IP registered with the broker; the order-rate threshold and what is above it; the algo id and market or IOC rules where they apply; that Athena sends delivery limit orders only, one at a time, each typed back by a person at a console, which keeps it far under the threshold; that a user may not run it for other people's accounts; what Athena does not check (it cannot know the registered IP).
The owner's list (in the report, Task 8) names, per broker, each step that needs a real account, in the order to do them, each with what it proves and how to undo it:
1. Register a static IP with the broker; set the IP setting where the adapter has one.
2. `python -m athena.brokers check --broker KEY` (login and funds; places nothing): proves the login, the token expiry message and the funds fields.
3. Read holdings and today's orders from the dashboard's portfolio column: proves the holdings fields (T1 quantity, pledged shares) and the order-book statuses seen.
4. With a pinned limits file allowing one cheap symbol and one order: preview and confirm at the console the smallest delivery limit buy priced well below the market, so it rests open; check it in the broker's own app; cancel it at the console. Proves place, the tag, the open status, cancel and the cancelled status.
5. Only if the owner wants a fill: one share at the market, then a sell the next day; proves the filled and settled path.
6. `python -m athena.brokers kill` with one resting order: proves the kill sweep against the real book.
Plus the questions only the broker can answer (the unpublished Angel One status strings, Groww's symbol form and paging, ICICI's funds fields and the API-order activation, Upstox's funds page and `X-Algo-Name`, each broker's data-redistribution terms).

- [ ] Write; `tests/test_broker_report.py` still passes; commit `docs(brokers): the rules since 1 April 2026 and what needs a real account`.

### Task 8: The report, finished

**Files:** Modify `docs/brokers/verification-2026-12.md`; `docs/brokers/README.md` (link it in the table)

**Interfaces:** Sections: Summary (one table: broker, adapter, documentation checked on, differences found, fixed, offline tests, live-tested: "no" for all five); then per broker: Implements (Task 2), Checked against the published documentation (Task 5, URL and date per line), Could not be checked (and why), Offline tests (module, number of tests, what they cover, and which contract cases apply), The paper path (BR2, the same paragraph adjusted per broker), Needs a real account (Task 7's list for that broker), Defects found and fixed (Task 6). Then: the agent guard (Task 1), what nobody has done (no real order through any adapter), the owner's checklist in order, and the date.

- [ ] Write; `test_broker_report.py` passes without `xfail`; commit `docs(brokers): verification report for the five adapters, December 2026`.

### Task 9: Counts and the whole run

**Files:** Modify `ci/expected-counts.json`

- [ ] Run the whole Python suite, the broker selection, the Rust tests and `scripts/check_all.py`. Save the collected pytest IDs beside the run (`--collect-only -q` output) so every count change can be traced; no test may be left `xfail` except one the owner accepted in writing in the report.
- [ ] Update `python.passed` with one sentence per module: new `tests/test_broker_contract.py` (cases × five adapters), `tests/test_broker_report.py`, any paper-path module; changed `tests/test_agent_trade.py`, `tests/test_agent_mcp.py`, the adapter modules that gained tests. `rust.passed` unchanged.
- [ ] Commit `ci: counts for the broker verification`. Do not push; give the owner the report's path and the owner's list.
