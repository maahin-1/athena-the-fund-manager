# Model picker and custom connections: design

Date: 24 December 2026. Branch `feat/model-picker` (worktree `D:\projects\learn-project\athena-modelpicker`), from `feat/chat-ux` fd7fa4f.
Status: design for review. The owner must decide the items marked **Owner decision** (listed again in section 11) before Task 5 and Task 10 of the plan start.

## 1. What the owner asked

> "Give me a small interface to choose different models from a family. Also let the user manually enter or configure other coding tools, like codex or opencode, or APIs from other model vendors. Users should be able to see, and choose manually, which models they want to use for the analysis: Opus or Sonnet (Claude family), or models from the OpenAI/codex family, whichever they choose."

In short, four things:

1. A small picker, grouped by model family, for the analysis models.
2. User-added API connections from other vendors.
3. User-added coding tools.
4. After a run, the person can see which models answered.

## 2. What exists and is kept

Read on this branch. Nothing here is re-derived.

| Piece | File | What it gives this feature |
|---|---|---|
| Badge | `src/athena/llm/families.py` | `describe(source)` returns provider, model, family, family name, line and route (`api`, `agent`, `unknown`). `family_of` follows the model id, not the provider. |
| Coding agents | `src/athena/llm/agent_client.py` | `AGENTS`: `claude-code` is supported, with tools locked off (flags plus a stream-json check). `codex` is not supported: its `apply_patch` tool cannot be removed. `gemini-cli` is not supported: its flags are unchecked. `AgentClient(provider, model)` checks `model` against `_MODEL_ID` = `[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}`. `default` sends no `--model`. `self_check` sends one prompt. |
| Router | `src/athena/llm/router.py` | `PROVIDERS` (nvidia, openrouter, openai). `TIERS`. `ROLE_TIERS`: specialist→mid, judge→judge, chat→mid, and others. `LEAD_ROLES` = specialist, judge, chat. `StaticRouter.client_for(role)`. `judge_client(analyst_source)` reorders the judge tier to avoid the analysts' family **only when `judge_other_family` is on**. `build_router` is the one builder every caller uses (`cli.live_sources`, chat, `t_status._judge_note`, `connections._chat_model`). |
| Settings | `src/athena/llm/store.py` | `.athena/models.json` holds `ModelSettings(enabled, order, agent, judge_other_family)`. `.athena/keys.json` holds keys, written owner-only, and no message ever holds one. `.athena/agent_checks.json` holds passed checks per executable and version. |
| Judge record | `src/athena/council/run.py` | `convene` records the judge's provider, model and family, plus `family_differs`, judged by who answered. |
| Run envelope | `src/athena/llm/envelope.py`, `budget.py`, `cache.py` | Every logical request is noted with `tier`, `responding_model`, attempts and origin (live or cache). The verdict payload carries it as `payload["run"]` (`verdicts/runner.py`). |
| Health | `src/athena/fallback.py` `HealthRegistry` | Any non-retryable error, a 401/403/404 among them, marks a model degraded for 6 hours. `degraded()` returns `{name: reason}`. |
| Helper protocol | `src/athena/terminal_helper.py` | At most **16 args of at most 300 characters** each, and unknown ops are refused. |
| Rust | `terminal/src/models.rs`, `server.rs`, `helper.rs` | `guard()`: Host, Origin or `Sec-Fetch-Site`, and the launch token for every `/api/` route. Bodies are read by hand, with a `DefaultBodyLimit` on each route (`KEY_BODY_MAX` 4 KiB, `SETTINGS_BODY_MAX` 8 KiB). `provider_ok`, `agent_ok` and `key_shape_ok` are validators. `ModelsAdmin::ask(HelperOp, args)`. |
| Web | `terminal/web/src/panels/settingsview.ts`, `connectionsview.ts`, `settings.ts`, `connections.ts` | Settings has the provider order, the judge switch and the chat options. Connections has the keys, the agent sign-in and check, and the broker guide. Everything is drawn with `textContent`. |

These rulings from the chat-ux ledger (`.superpowers/sdd/2026-12-24-chat-ux/progress.md`) still hold:

- Gemini CLI stays not supported.
- The OpenRouter connection stores only the key.
- The Codex "cannot be used" note stays.

## 3. Rulings

Each ruling is written as: **Ruling**, then why, then the cost if wrong.

### 3.1 Roles that can be picked (Q1)

**Ruling:** three roles can be picked: `specialist` (the analysts, and the debate, which uses the specialist client), `judge` and `chat`. Each is optional. "Automatic" means today's behaviour. The other roles keep their tiers: `resolver`, `reader`, `reader_retry` and the background roles.

- **Why:** these are the `LEAD_ROLES` the router already treats as interactive. One pick per analyst (seven analysts) would not be a "small interface".
- **Cost if wrong:** someone who wants a different model per analyst cannot have one. This can be added later without migration, because `picks` is a map.

### 3.2 Judge family rule (Q1)

The project enforces "judge of another family" only as an opt-in: `ModelSettings.judge_other_family`. When it is on, `judge_client` puts models of another family first. When it is off, there is no family rule.

**Ruling:**

- **When `judge_other_family` is on**, a save is refused if the judge pick has the same family as the specialists' family. The specialists' family is that of the specialist pick, or, when that role is Automatic, that of the first model of the specialist chain, the same rule `t_status._judge_note` uses.
- **The page refuses first, and Python decides.** The picker greys out same-family judge options and shows the conflict text. Python refuses the save with the same text.
- **Turning the rule on later is checked too.** Switching `judge_other_family` on while the saved picks conflict is refused the same way (in `terminal_chat.models_settings_save`).
- **When the rule is off**, a same-family pick is allowed. The badge row shows the note "judge and analysts are both <Family>".
- **Unknown family:** a family of `unknown` (an unrecognised custom model id) never counts as a conflict, but the note says "family not known".

- **Why:** this keeps the existing opt-in meaning. It does not invent a stricter rule the owner never set. It closes the obvious bypass (pick first, switch on later).
- **Cost if wrong:** if the owner wants the rule to be always on, the change is one default (`judge_other_family=True`) plus a migration note.

### 3.3 Where model lists come from (Q2)

**Ruling:**

- **One curated list:** a single module, `src/athena/llm/catalogue.py`, holds the curated entries per route. No live list is fetched in this release. Each entry is `CatalogueEntry(model, label, cost)`, where `cost` is one of `free`, `paid`, `subscription`, `local` or `unknown`. Family and line come from `families.describe`, never typed twice.
- **Claude Code:** the aliases `default`, `opus`, `sonnet` and `haiku` (Claude Code's `--model` takes these aliases), plus pinned ids.
- **OpenAI key:** `gpt-5.4`, `gpt-5.4-mini` and `gpt-5.4-nano` (already in `TIERS`).
- **NVIDIA:** the NVIDIA models in `TIERS`.
- **OpenRouter:** the models in `TIERS`, plus Anthropic and OpenAI entries under their OpenRouter ids.
- **No invented ids:** every id that is not already in `TIERS` is copied from the vendor's own page on the day of implementation. The module docstring records the URL and date, as `agent_client.py` does. The implementer must not write an id from memory.
- **Free text:** a field for any other model id, checked by the existing `_MODEL_ID` pattern, which becomes public as `agent_client.MODEL_ID`.

- **Why:** tests never call out, and a fetch would add an outbound route and a parser for a third-party listing.
- **Cost if wrong:** the list goes stale. The free-text field and 404 reporting (3.4) cover new and removed ids.

**Owner decision (D3):** a user-pressed "Refresh list" for OpenRouter's public model list could come later, as a manual action with an injected seam and no test calling out. It is not in this release.

### 3.4 A model id the vendor removed (Q2)

**Ruling:**

- **At save:** an id is checked only for shape, never against the vendor.
- **At run time:** a 404, 401 or 403 is a non-retryable `ProviderError`. `FallbackLLM` marks the model degraded in `.athena/llm_health.json`. That already happens today.
- **The picker shows it:** `models_picker` reads `HealthRegistry(HEALTH_PATH).degraded()` for each picked `route:model`. When the model is listed, the pick carries an `issue`: "OpenRouter refused anthropic/x (HTTP 404) at 14:02; it may have been removed. Pick another model." The reason text is the health entry, which is already scrubbed (the client's `_scrub`) and is cut to 160 characters again.
- **The run continues if allowed:** if `fallback` is on for that pick, the run continues on the tier chain, and the models-used line (3.9) marks it "fallback answered".
- **Fallback off:** the role fails with that message instead of answering with a model the person did not choose.

- **Cost if wrong:** a degraded entry expires after 6 hours, so an issue can disappear before the person looks. That is accepted: the run record (3.9) keeps it permanently.

### 3.5 Fallback when a pick fails (Q5)

**Ruling:**

- **Each pick has a `fallback` flag, default `true`.** With fallback on, the chain is the picked client first, then that role's usual tier chain. With fallback off, the chain is the picked client alone.
- **An unusable pick:**
  - With fallback on, the role uses its usual chain and the picker shows why.
  - With fallback off, `client_for(role)` raises `AthenaError`, and the user sees "Your <role> pick is not usable: <reason>. Pick another model or turn fallback on."
  - Unusable means, for example, an agent with no passed check, a custom connection that was deleted, or a route switched off.

- **Why:** a run that fails outright on a removed id is worse for most users than a clearly labelled fallback.
- **Cost if wrong:** a person may believe Opus answered when Nemotron did. The models-used line shows "asked Opus, answered Nemotron (fallback)" in the warning style, and the envelope keeps it.

**Owner decision (D2):** confirm the default (`true`).

### 3.6 Custom OpenAI-compatible API (Q3a)

**Ruling:** a user can add up to **4** connections. Each has:

- an id: 1 to 24 characters, `[a-z][a-z0-9-]{0,23}`, not a built-in provider or agent name;
- a label;
- a base URL;
- 1 to 8 model ids;
- an optional key.

These connections are used **only when picked**. They never join a tier chain.

Base URL rules, checked in Python (authoritative) and as shape in Rust:

1. ASCII, at most 200 characters, no white space or control characters.
2. Scheme `https`, or `http` only when the host is exactly `127.0.0.1` or `localhost`.
3. No user name or password (`@`), query (`?`) or fragment (`#`) in the URL. A key goes in the key field.
4. No IPv6 literal (`[`) in this release.
5. An IPv4 literal is refused when it is private, loopback (other than `127.0.0.1`), link-local, multicast, reserved or unspecified (Python `ipaddress` properties).
6. A host name ending in `.localhost`, `.local`, `.internal`, `.lan`, `.home.arpa` or `.intranet` is refused, and so is `localhost` with anything before it.
7. **At call time**, a custom client resolves the host through an injected resolver (`socket.getaddrinfo` by default):
   - for any host other than `127.0.0.1` or `localhost`, every address must be `is_global`;
   - for `localhost`, every address must be loopback.
   - Otherwise the call fails with "this address now resolves to a private network; not sent".
   - This is best effort against DNS rebinding, because `requests` resolves again. The spec says so; it is not claimed as complete.
8. Redirects are never followed (`allow_redirects=False`). A 3xx answer is a non-retryable `ProviderError`, so the key is never sent to a second host.
9. The URL is stored without a trailing `/`. The client appends `/chat/completions`, as `OpenAICompatibleClient` does.

The key:

- **Where it is stored:** in `.athena/keys.json` (the same store, written owner-only by `store.write_private`), under the name `CUSTOM_<ID>_API_KEY`. `<ID>` is the id in upper case, with `-` turned into `_`. The id has no `_`, so two ids never give the same name.
- **Where it is read from:** only the store. A custom key is never read from the environment settings, so no environment file is consulted for it.
- **What the page and logs see:** the page only ever sees `"key": "set"` or `"key": "not set"`. No reply, log line, error, envelope or health entry holds it. `OpenAICompatibleClient._scrub` already replaces the key in error text.
- **Each key goes to its own URL only.** A built-in key (NVIDIA, OpenRouter, OpenAI) is never sent to a custom base URL. Each custom client is built with its own key alone.
- **A connection with no key** sends no `Authorization` header. This is a small change in `client.py`: the header is omitted when the key is empty.

Private calls (chat with broker tools on):

- A custom connection whose host is `127.0.0.1` or `localhost` counts as a private route.
- A remote custom connection does not.
- With a remote custom chat pick and broker tools on, the chat falls back to the usual private-eligible chain. The Settings note lists who would receive the data (`brokerDataRecipients` gains the custom routes).

- **Why:** this keeps the existing data-policy promise: broker data does not go to an endpoint whose retention is unknown.
- **Cost if wrong:** someone with a trusted remote endpoint cannot use it for broker-data chat.

**Owner decision (D4):** confirm.

### 3.7 Custom coding tools such as Codex, opencode or any CLI (Q3b)

The project's rule is that an agent is usable only if its tools can be switched off and `self_check` passes.

**What is safe today:**

- argv only, with no shell, and no caller text on the command line;
- the prompt on stdin;
- a reduced environment and an empty scratch directory;
- a job object that kills the whole process tree;
- `.cmd` shims resolved to the real program.

All of this is in `agent_client.py`.

**What is not safe, and cannot be made safe for an unknown CLI:**

1. **Knowing its tools are off.** The flags that switch tools off differ per program. If the user types them, typed text decides the tool policy. One wrong flag, such as `--dangerously-skip-permissions` or a missing `--tools ""`, turns a model call into an agent that can write files, run commands or reach the network.
2. **Checking it.** `self_check` depends on Claude Code's `stream-json` events (the `init` tool list, tool-use blocks and `user` events). For an unknown CLI that prints plain text, a "pass" only proves that it did not write the canary file into its own working directory. It could still write elsewhere, read files or send data out. A passed check would be false assurance.
3. **Choosing the program from a file picker.** This does not remove (1) or (2), and it adds the risk of the wrong executable.

Options weighed:

| Option | Safety | Verdict |
|---|---|---|
| (a) Refuse to run user-added tools at all | Nothing new runs | **Recommended** |
| (b) Run after a user-pressed self-check passes | The check is not meaningful for an unknown CLI (point 2) | Rejected: gives false assurance |
| (c) Run with a warning and an acknowledgement box | The person accepts a risk they cannot see | Rejected for the analysis. The existing acknowledgement covers vendor terms, not tool safety |

**Ruling (recommended, Owner decision D1):** option (a).

- **What the Connections view shows:** an "Other coding tools (Codex, opencode, any command-line tool)" row with the reason and the two routes that do work:
  - that vendor's API as a custom OpenAI-compatible connection (3.6), for example OpenAI's own API for the GPT and Codex family, or a local server at `127.0.0.1`;
  - using Athena **from** that tool through Athena's MCP server (`docs/agents.md`).
- **How support is added later:** a new tool gets a reviewed `AgentSpec` in code, as `claude-code` has, with its flags checked against that tool's `--help` and an output check written for its own format. It is never added from typed text.
- **What the page cannot do:** no field, route or operation in this release accepts a program path, argv or flags from the page.

- **Cost if wrong:** the owner wanted "manually enter ... codex or opencode". Under (a) this is not delivered as asked. The OpenAI family is still reachable through the OpenAI key, OpenRouter or a custom endpoint, and Codex itself stays "not supported" with its reason.

### 3.8 How a pick reaches the router (Q5)

**Ruling:** `build_router` reads `settings.picks` and `settings.custom`. For each role with a usable pick, it builds a **role chain**:

- `route` = a provider (`openrouter`, `nvidia` or `openai`) with a key that is switched on: an `OpenAICompatibleClient` for that model. The private-call filters apply as now (free models and NVIDIA are left out of private calls).
- `route` = `claude-code`: `AgentClient("claude-code", model=<pick>)`, only when `_chosen_agent` would accept the agent (chosen, switched on, found, checked). The check record is per executable and version and does not depend on the model. The flags that lock tools off do not change with `--model`.
- `route` = `custom:<id>`: an `OpenAICompatibleClient(provider="custom:<id>", base_url, key or "", post=guarded_post(...))`.
- Fallback on: `[pick, *tier chain clients without a duplicate of the pick]`. Fallback off: `[pick]`.

How the router uses it:

- `StaticRouter` gains `role_chains: Mapping[str, FallbackLLM]`. `client_for(role)` returns the role chain when there is one.
- Wrapping keeps the role's tier for the meter (the monthly ceiling still applies). The **cache scope** is the role chain's names, so a cached reply made by another model is never served for a pick.
- `judge_client(analyst_source)` with a judge pick:
  - returns the judge role chain;
  - when `judge_other_family` is on and fallback is on, the fallback part is ordered by `avoiding(family)` behind the pick;
  - the choice value is `"other"` or `"same"`, from the pick's family against the analysts' family, or `"off"` when the rule is off. `convene` then rewrites it by who answered, as now.
- **Picks win over `settings.agent` for the roles they name.** A role with no pick behaves exactly as today. That includes the chosen agent leading the `LEAD_ROLES`.

This reaches every caller:

- `athena analyse`, verdict runs and the chat's analyse tool, all through `cli.live_sources`;
- the chat, through its own `build_router` call.

No caller changes.

- **Cost if wrong:** a role chain built for a role that a caller asks under another name (for example `reader_retry`) would not apply. Tests pin the three role names.

### 3.9 Recording and showing which models answered (Q5)

**Ruling:**

- **The envelope gains two fields per call:** `role` (the role name `client_for` was asked with) and `asked` (the first name of the chain, which is the pick when there is one). `MeteredLLM` and `CachedLLM` take `role: str = ""` and pass both to `envelope.note_call`. `responding_model` stays as it is, so the existing record is kept.
- **`picks.models_used(calls)`** turns the calls into a list. There is one row per role in the order specialist, judge, chat, then any other role:

  ```json
  {"role": "specialist", "asked": "claude-code:sonnet", "answered": ["claude-code:sonnet"], "fallback": false,
   "from_cache": 0, "badge": {...describe(asked)...}, "answered_badges": [...]}
  ```

  `fallback` is true when any answered source (with `cache (...)` unwrapped) differs from `asked`.
- **The verdict payload** gains `payload["models_used"]`.
- **The Verdict panel** shows one line: "Models: analysts Claude · Anthropic · agent (sonnet) · judge GPT · OpenAI · api (gpt-5.4)". A fallback row shows "asked X, answered Y (fallback)" in the warning style.
- **The chat's analyse tool result** carries the same list, and the chat card prints the line.
- **Answers today keep their badge.** The chat's per-answer route badge from chat-ux stays as it is.

### 3.10 Where the picker lives (Q1)

**Ruling:**

- **Settings view:** a new section, "Models for the analysis", between Providers and Judge.
- **Connections view:** a new section for adding custom APIs, and the "Other coding tools" row.
- **Why:** the order and the judge rule are already in Settings, and keys are already in Connections.

## 4. Wireframes (text)

### 4.1 Settings → "Models for the analysis"

```
Models for the analysis
  Pick a model for each role, or leave Automatic (the provider order above).

  Analysts   [ Claude Sonnet (sonnet) · via Claude Code              v ]  [x] fall back if it fails
             Claude · Anthropic · agent   claude-code:sonnet   subscription
  Judge      [ GPT-5.4 · via OpenAI key                              v ]  [x] fall back if it fails
             GPT · OpenAI · api           openai:gpt-5.4       paid
  Chat       [ Automatic                                             v ]

  (!) OpenRouter refused anthropic/x (HTTP 404) at 14:02; it may have been removed. Pick another model.
  (!) While "Judge from another family" is on, the judge must come from another family than the analysts:
      both picks are Anthropic. Pick a judge of another family, or switch that setting off.

  [ Save ]    (disabled while nothing changed or while the conflict above stands)

  Not available here: Codex (its apply_patch tool cannot be switched off) · Gemini CLI (its flags are not checked).
```

Inside each select, one `<optgroup>` per (family, route), each option showing its cost:

```
  Automatic
  -- Anthropic · via Claude Code --        Claude Opus (opus) | Claude Sonnet (sonnet) | Claude Haiku (haiku) | <pinned ids>
  -- Anthropic · via OpenRouter --         <OpenRouter Anthropic ids>                    paid
  -- OpenAI · via OpenAI key --            GPT-5.4 | GPT-5.4 mini | GPT-5.4 nano         paid
  -- OpenAI · via OpenRouter --            <OpenRouter OpenAI ids>                       paid
  -- NVIDIA · via OpenRouter --            Nemotron 3 Super (free) | ...                 free
  -- Meta · via Ollama on this PC --       llama3.1:8b                                   local
  Other model id...                        -> shows [route v] [model id text] beside the select
```

- In the judge select, while the rule is on, same-family options are `disabled` and carry the suffix "(same family as the analysts)".
- **Empty state:** when no route is usable (no key set and no checked agent), the section shows "Connect a provider or coding agent first" with an "Open Connections" button. Every select and Save is disabled, and nothing is fetched beyond `/api/models/picker`.

### 4.2 Connections → "Other APIs (OpenAI-compatible)"

```
Other APIs (OpenAI-compatible)
  For another vendor's API, or a model server on this computer (Ollama, LM Studio, llama.cpp).
  Ollama on this PC   http://127.0.0.1:11434/v1   key not set   llama3.1:8b, qwen2.5:14b   [Edit] [Set key] [Delete]
  + Add
    Name      [ollama        ]  (a-z, 0-9, -, up to 24)
    Label     [Ollama on this PC]
    Base URL  [http://127.0.0.1:11434/v1]
    Model ids [llama3.1:8b, qwen2.5:14b]   (comma separated, 1 to 8)
    [ Save ]       Key: [password field] [Set key] [Delete key]
  (!) <error text from section 6>

Other coding tools (Codex, opencode, any command-line tool)
  Not supported: Athena cannot check that such a tool's own tools (files, shell, network) are switched off.
  Use that vendor's API above instead, or use Athena from that tool through MCP (docs/agents.md).
```

The key field is a password input. It is never filled from anything the server sent, and it is cleared after each request.

## 5. API and persistence (Q4)

### 5.1 Persistence (`.athena/models.json`, no secrets)

```json
{"enabled": {...}, "order": [...], "agent": "claude-code", "judge_other_family": true,
 "picks": {"specialist": {"route": "claude-code", "model": "sonnet", "fallback": true},
           "judge": {"route": "openai", "model": "gpt-5.4", "fallback": true}},
 "custom": [{"id": "ollama", "label": "Ollama on this PC", "base_url": "http://127.0.0.1:11434/v1", "models": ["llama3.1:8b"]}]}
```

- `ModelSettings` gains `picks: dict[str, Pick]` and `custom: tuple[CustomConnection, ...]`, both empty by default.
- An old file with neither key loads as today.
- A malformed `picks` or `custom` keeps the rest of the file. It sets `problem`, using fixed text that never repeats a value, and that part is treated as empty.
- A pick whose route names a custom id that does not exist is dropped on load and sets `problem`.
- Keys go in `.athena/keys.json` as in 3.6.

### 5.2 Limits (written once; Python and Rust constants must equal these)

| Item | Rule | Python constant | Rust constant |
|---|---|---|---|
| Role | `specialist`, `judge`, `chat` | `picks.ROLES` | `models::PICK_ROLES` |
| Route | `openrouter`, `nvidia`, `openai`, `claude-code`, or `custom:<id>` | `picks.route_ok` | `models::route_ok` |
| Custom id | `^[a-z][a-z0-9-]{0,23}$`, not a provider or agent name | `custom.CUSTOM_ID_MAX = 24` | `CUSTOM_ID_MAX = 24` |
| Label | 1 to 40 characters, no control character | `custom.LABEL_MAX = 40` | `LABEL_MAX = 40` |
| Base URL | 1 to 200 ASCII graphic characters, plus the rules in 3.6 | `custom.BASE_URL_MAX = 200` | `BASE_URL_MAX = 200` |
| Model ids per connection | 1 to 8 | `custom.MODELS_MAX = 8` | `CUSTOM_MODELS_MAX = 8` |
| Custom connections | at most 4 | `custom.CONNECTIONS_MAX = 4` | (Python only: needs the store) |
| Model id | `^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}$` (100 characters) | `agent_client.MODEL_ID` | `MODEL_ID_MAX = 100`, plus the same character set in `model_id_ok` |
| Key | 1 to 256 printable ASCII characters, no space | `store.key_value` | `key_shape_ok` (exists) |
| Body: picks and custom PUT | 8 KiB | n/a | `SETTINGS_BODY_MAX` (exists) |
| Body: custom key PUT | 4 KiB | n/a | `KEY_BODY_MAX` (exists) |
| Helper args | at most 16 args of at most 300 characters | `terminal_helper.MAX_ARGS`, `MAX_ARG` | (pool) |

What each side checks:

- **Rust checks shape:** length, character set, scheme prefix, and no `@`, `?`, `#`, `[` or `\`.
- **Python checks everything:** the full URL rules, IP ranges, built-in name clashes, the connection count, the family rule, and whether the route is usable.
- **A test keeps the two in step:** `tests/test_model_picker_limits.py` reads `terminal/src/models.rs` and asserts that each Rust constant equals its Python twin.

### 5.3 Helper operations (Python, `terminal_models.py`, registered in `terminal_helper.py`)

| Op | Args | Idempotent | Answer `data` |
|---|---|---|---|
| `models_picker` | none | yes | the picker view (5.4) |
| `models_picks_save` | `<role>.route=<route or none>`, `<role>.model=<id>`, `<role>.fallback=true\|false`, for each of the 3 roles (9 args at most) | no | `{"picks": {...}}`, the same shape as in the view |
| `models_custom_save` | `id=<id>`, `label=<text>`, `base_url=<url>`, `model=<id>` ×1 to 8 (11 args at most) | no | `{"id", "label", "base_url", "models", "key": "set"\|"not set"}` |
| `models_custom_delete` | `id=<id>` | no | `{"id", "deleted": true, "picks_cleared": ["judge", ...]}` (its key is deleted too) |
| `models_custom_key_set` | `id=<id>`, `<value>` | no | `{"id", "key": "set"}` |
| `models_custom_key_delete` | `id=<id>` | no | `{"id", "key": "not set"}` |

Rules shared by every op:

- Every refusal is `fail(<fixed text from section 6>, hint)`. A store failure adds `"fault": "store"`, as `terminal_models._store_fault` does.
- No answer repeats an argument value except the validated id, label, base URL and model ids. A key is never repeated.
- Saving picks replaces all three roles. A role sent as `route=none` is Automatic.

### 5.4 `models_picker` view (and `GET /api/models/picker`)

```json
{"roles": ["specialist", "judge", "chat"],
 "routes": [
   {"route": "openrouter", "label": "OpenRouter", "kind": "api", "usable": true, "state": "connected", "reason": "",
    "models": [{"model": "nvidia/nemotron-3-super-120b-a12b:free", "label": "Nemotron 3 Super", "cost": "free",
                "family": "nvidia", "family_name": "NVIDIA", "line": "Nemotron"}]},
   {"route": "claude-code", "label": "Claude Code", "kind": "agent", "usable": true, "state": "connected", "reason": "", "models": [...]},
   {"route": "codex", "label": "Codex", "kind": "agent", "usable": false, "state": "not_supported", "reason": "<AGENTS reason>", "models": []},
   {"route": "custom:ollama", "label": "Ollama on this PC", "kind": "custom", "usable": true, "state": "connected",
    "base_url": "http://127.0.0.1:11434/v1", "key": "not set", "private_ok": true, "models": [...]}],
 "picks": {"specialist": {"route": "claude-code", "model": "sonnet", "fallback": true,
                          "badge": {...badge_dict...}, "cost": "subscription", "issue": null},
           "judge": null, "chat": null},
 "judge_other_family": true, "analyst_family": "anthropic", "conflict": null,
 "custom_tools_note": "<3.7 text>", "problem": null}
```

- Route states reuse `connections.py`: `connected`, `off`, `needs_key`, `not_supported`, `not_detected`, `needs_check` and `ready`.
- `usable` is true only for `connected`.
- A custom connection is `connected` once it is saved. A key is not required.
- Nothing in this view starts a model, a network call or an agent. The one exception is the `--version` call that `check_passed` already makes, through `connections.AGENT_RUNNER`.

### 5.5 Rust routes (`server.rs`, all under `guard()`, all private: launch token)

| Method and path | Body limit | Body | Helper op | Success |
|---|---|---|---|---|
| `GET /api/models/picker` | n/a | none | `ModelsPicker` | 200, the view |
| `PUT /api/models/picks` | `SETTINGS_BODY_MAX` | `{"specialist": P\|null, "judge": P\|null, "chat": P\|null}`, where P = `{"route", "model", "fallback": bool}`. All three keys are required. | `ModelsPicksSave` | 200, `{"picks"}` |
| `PUT /api/models/custom/:id` | `SETTINGS_BODY_MAX` | `{"label", "base_url", "models": [..]}` | `ModelsCustomSave` | 200 |
| `DELETE /api/models/custom/:id` | n/a | none | `ModelsCustomDelete` | 200 |
| `PUT /api/models/custom/:id/key` | `KEY_BODY_MAX` | `{"value"}` | `ModelsCustomKeySet` | 204 |
| `DELETE /api/models/custom/:id/key` | n/a | none | `ModelsCustomKeyDelete` | 200 |

How bodies, refusals and the guard work:

- Bodies are read by hand with `json_object`, never a JSON extractor, because an extractor's refusal can quote a key.
- A malformed body gets a 400 with fixed text, before the helper is asked.
- A helper refusal answers 400 with `{error, hint}` (`chat_fault(fault, BAD_REQUEST)`). A store fault answers 500. An unavailable helper answers 503.
- The POST, PUT and DELETE routes pass the same `guard()` as the others: Host, Origin or `Sec-Fetch-Site`, and the launch token. No route is added to the public list in `access()`.
- The new paths are added to the `ROUTES` table test (`server.rs` around line 2967) and the private-method table (around line 3983).

## 6. Messages shown to the user

| Case | Text |
|---|---|
| Base URL scheme | "A base URL starts with https://, or http://127.0.0.1 or http://localhost for a program on this computer." |
| URL holds credentials, a query or a fragment | "A base URL cannot hold a user name, password, ?query or #fragment. Put the key in the key field." |
| Private target | "This address is on a private network. Use this computer (127.0.0.1 or localhost) or a public https address." |
| IPv6 literal | "An IPv6 address cannot be used yet; use a host name." |
| URL too long or not ASCII | "A base URL is at most 200 ASCII characters with no spaces." |
| Bad custom id | "A name is 1 to 24 lowercase letters, digits and -, starting with a letter." |
| Name clash | "That name belongs to a built-in provider or coding agent." |
| Label | "A label is 1 to 40 characters with no control characters." |
| Model id | "A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit." |
| Model count | "A connection lists 1 to 8 model ids." |
| Connection count | "At most 4 other APIs can be added." |
| Unknown route | "That route is not one this program knows." |
| Route not usable | "<Label> is not connected: <state reason>. Connect it in the Connections tab or pick another." |
| Model not in route list and not free text | (none: any id of the right shape is accepted for a usable route) |
| Judge family conflict | "While \"Judge from another family\" is on, the judge must come from another family than the analysts: both are <Family>. Pick a judge of another family, or switch that setting off." |
| Degraded pick | "<Label> refused <model> (<reason>) at <HH:MM>; it may have been removed. Pick another model." |
| Unusable pick, fallback off (run time) | "Your <role> pick is not usable: <reason>. Pick another model or turn fallback on." |
| Private address at call time | "This address now resolves to a private network; nothing was sent." |
| Redirect answered | "<Label> answered with a redirect; Athena does not follow redirects, so nothing more was sent." |
| Custom tool row | (the 3.7 text) |

## 7. Tests (Q6)

These rules hold for every test below:

- No test makes a network or model call.
- Python tests inject `post=`, `resolver=` and `connections.AGENT_RUNNER`.
- Each new Python module gets an autouse fixture that makes `requests.post` and `socket.getaddrinfo` fail the test if they are reached unfaked.
- Rust tests use the stand-in helper (`SettingsSource`).
- Web tests fake `fetch`.

### 7.1 Python

| File | Test | Asserts |
|---|---|---|
| `tests/test_llm_catalogue.py` | `test_every_entry_has_a_valid_model_id` | each id fullmatches `MODEL_ID` |
| | `test_families_come_from_describe_not_typed` | an entry has no family field; the view derives one |
| | `test_claude_code_aliases_present` | `opus`, `sonnet`, `haiku` and `default` |
| | `test_tier_models_are_in_the_catalogue` | every `TIERS` (provider, model) appears |
| | `test_codex_and_gemini_have_no_entries` | unsupported agents list nothing |
| `tests/test_llm_custom.py` | `test_base_url_rules` (parametrised) | https ok; `http://127.0.0.1:11434/v1` ok; `http://example.com` refused; `https://u:p@h` refused; `?`, `#`, `[::1]`, `10.0.0.1`, `192.168.1.1`, `169.254.169.254`, `0.0.0.0`, `printer.local` and `127.0.0.2` refused; 201 characters refused; each with its section 6 text |
| | `test_refusal_never_repeats_the_url` | the message holds no part of the bad URL |
| | `test_custom_id_rules_and_name_clash` | `openai`, `claude-code`, `A`, `a_b`, `-a` and 25 characters are refused |
| | `test_key_name_is_injective` | `CUSTOM_MY_LLM_API_KEY` for `my-llm` |
| | `test_guarded_post_refuses_private_resolution` | a fake resolver returning 10.0.0.5 raises `ProviderError`; the fake post is never called |
| | `test_guarded_post_does_not_follow_redirects` | the fake post receives `allow_redirects=False`; a 302 gives a non-retryable error |
| | `test_localhost_must_resolve_to_loopback` | `localhost` resolving to 192.168.x is refused |
| `tests/test_llm_store_picks.py` | `test_old_settings_file_loads_with_no_picks` | |
| | `test_picks_and_custom_round_trip` | save then load gives equal objects |
| | `test_malformed_picks_keep_the_rest` | `enabled` is kept; `problem` is set; no value appears in `problem` |
| | `test_pick_of_deleted_custom_is_dropped_on_load` | |
| | `test_custom_key_set_and_delete_in_keys_store` | the file is owner-only (`write_private`); `key_status` of the built-ins is unchanged |
| | `test_custom_key_never_read_from_environment` | a fake environ holding `CUSTOM_X_API_KEY` is ignored |
| `tests/test_llm_picks.py` | `test_judge_conflict_refused_when_rule_on` | sonnet against opus gives the section 6 text |
| | `test_judge_conflict_allowed_when_rule_off_with_note` | |
| | `test_unknown_family_is_not_a_conflict` | |
| | `test_conflict_uses_specialist_chain_when_automatic` | |
| | `test_models_used_marks_fallback` | asked `openrouter:a`, answered `nvidia:b` gives `fallback: true` |
| | `test_models_used_unwraps_cache` | `cache (openai:gpt-5.4)` with the same asked model gives `fallback: false`, `from_cache: 1` |
| `tests/test_router_picks.py` | `test_specialist_pick_leads_the_specialist_chain` | `client_for("specialist").names[0] == "openrouter:x"` |
| | `test_fallback_off_is_pick_alone` | |
| | `test_unusable_pick_with_fallback_off_raises_with_message` | |
| | `test_claude_code_pick_needs_passed_check` | no check record means the pick is ignored (fallback on) or raises (fallback off) |
| | `test_claude_code_pick_passes_model_flag` | the argv of the fake runner ends with `--model sonnet` |
| | `test_pick_wins_over_chosen_agent_for_its_role_only` | |
| | `test_cached_reply_of_another_model_is_not_served_for_a_pick` | a cache primed under the tier scope misses for the pick |
| | `test_builtin_keys_never_sent_to_custom_base_url` | fake post headers for the custom URL hold no built-in key |
| | `test_custom_without_key_sends_no_authorization_header` | |
| | `test_remote_custom_excluded_from_private_calls` | localhost custom included |
| | `test_judge_pick_with_rule_on_orders_fallback_away_from_family` | |
| | `test_envelope_records_role_and_asked` | inside `record_run`, the calls carry `role` and `asked` |
| `tests/test_terminal_models_picker.py` | `test_picker_view_shape` | the keys of 5.4; every route row has `usable` |
| | `test_picker_disabled_when_nothing_connected` | every `usable` is false and `picks` are all null |
| | `test_picker_shows_degraded_pick_issue` | a seeded health file with a 404 gives the issue text |
| | `test_picks_save_round_trip` | |
| | `test_picks_save_refuses_unknown_role_route_and_bad_id` | |
| | `test_custom_save_delete_clears_picks` | |
| | `test_no_key_in_any_reply_or_log` | the fake key is absent from capsys, caplog and every envelope, across all six ops |
| | `test_picker_makes_no_network_call` | a socket and `requests` guard is in place; the view builds |
| `tests/test_terminal_chat.py` (add) | `test_turning_judge_rule_on_with_conflicting_picks_is_refused` | |
| `tests/test_terminal_helper.py` (add) | `test_picker_operations_registered` | the six op names are in `operations()` |
| `tests/test_model_picker_limits.py` | `test_rust_limits_equal_python` | reads `terminal/src/models.rs` and compares the constants |
| `tests/test_verdict_models_used.py` | `test_verdict_payload_carries_models_used` | with fake router clients, `payload["models_used"]` rows are for specialist and judge |
| `tests/test_llm_families.py` (add) | `test_custom_provider_source_parses` | `custom:ollama:llama3.1:8b` gives provider `custom:ollama`, model `llama3.1:8b`, family `meta`, route `api` |

### 7.2 Rust (`terminal/src/models.rs`, `server.rs`, `helper.rs`)

| Test | Asserts |
|---|---|
| `models::tests::route_and_model_id_shapes` | the good and bad tables, including the 100 and 101 character ids, `custom:`, `custom:A` and `codex` (allowed as a route name; Python refuses because it is unusable) |
| `models::tests::custom_id_label_and_base_url_shapes` | `http://10.0.0.1` passes the Rust shape check (Python refuses it); `https://a@b`, `?`, `#`, `[` and 201 characters fail; `http://example.com` fails |
| `helper::tests::picker_ops_kinds_and_idempotence` | `ModelsPicker` is idempotent; the other five are not; kind strings are as in 5.3 |
| `server::tests::picker_routes_need_token_and_same_origin` | 403 without the token; 403 with cross-site `Sec-Fetch-Site`; 403 with a foreign Origin |
| `server::tests::picks_put_refuses_bad_bodies_before_the_helper` | for each bad body, 400 and a stand-in helper call count of 0 |
| `server::tests::picks_put_passes_words_in_fixed_order` | the stand-in receives exactly 9 words |
| `server::tests::custom_key_put_is_204_and_never_echoed` | the reply body and the pool status hold no key |
| `server::tests::custom_put_body_over_limit_is_413` | |
| `server::tests::picker_route_table` | the new paths are in `ROUTES` as private |

### 7.3 Web (vitest, jsdom)

| File | Test |
|---|---|
| `terminal/web/test/modelpicker.test.ts` | `readPicker rejects malformed views` · `options grouped by family and route` · `same-family judge options disabled when rule on` · `picksBody sends all three roles` · `other model id validated by the same pattern` · `conflict text blocks save` |
| `terminal/web/test/picker-panel.test.ts` | `disabled state when nothing connected shows Open Connections` · `badge row shows family, line, route and cost` · `issue text drawn with textContent` · `save PUTs /api/models/picks and repaints` |
| `terminal/web/test/connections-panel.test.ts` (add) | `custom API form PUTs and clears the key field` · `key never filled from server data` · `other coding tools row shows reason, no input for a program` |
| `terminal/web/test/verdict-models.test.ts` | `models used line marks fallback` |

## 8. Non-goals

- Running any user-added command, program path or flags (3.7).
- Codex or Gemini CLI support.
- A live model-list fetch, or checking an id against a vendor at save time.
- One pick per analyst, or a pick for `resolver` or `reader`.
- IPv6 literal hosts.
- Several keys per provider.
- Editing `TIERS` from the page.
- Cost estimates.
- A per-run model choice from the chat text or the CLI (`athena analyse --model`).
- Any change to the monthly ceiling, the cache lifetime or the health expiry.

## 9. Review focus (five failure modes most likely to bite a user)

| # | Failure | Test that guards it |
|---|---|---|
| 1 | A key (built-in or custom) leaks into a reply, log, envelope or health entry, or a built-in key is sent to a custom URL | `test_no_key_in_any_reply_or_log`, `test_builtin_keys_never_sent_to_custom_base_url`, `custom_key_put_is_204_and_never_echoed` |
| 2 | The person picks Opus, but another model answers without them knowing (a cache hit from another model, the chosen agent overriding the pick, or a silent fallback) | `test_cached_reply_of_another_model_is_not_served_for_a_pick`, `test_pick_wins_over_chosen_agent_for_its_role_only`, `test_models_used_marks_fallback` |
| 3 | The judge-family rule is bypassed (switched on after picking, or the specialist role left Automatic) | `test_turning_judge_rule_on_with_conflicting_picks_is_refused`, `test_conflict_uses_specialist_chain_when_automatic` |
| 4 | A custom URL sends prompts or the key to a private network or a second host (a redirect, a private IP, or DNS) | `test_guarded_post_does_not_follow_redirects`, `test_guarded_post_refuses_private_resolution`, `test_base_url_rules` |
| 5 | A removed model id breaks the analysis with no visible reason | `test_picker_shows_degraded_pick_issue`, `test_unusable_pick_with_fallback_off_raises_with_message` |

## 10. Security notes

- No new outbound host is contacted by the server or the helper except a custom base URL the person typed, and only when a model call is made for a picked role.
- No new process is started.
- Values that reach Python from the page pass two validators (Rust shape, Python semantics). A value is never put on a command line; it reaches the helper only as a JSON argument on its stdin.

## 11. Questions for the owner

1. **D1:** Custom coding tools are refused (option a, recommended). Or do you want option (b) or (c), knowing the self-check cannot vouch for an unknown CLI?
2. **D2:** Fallback when a pick fails: default **on**, with a visible "fallback answered"? Or default off (the run fails)?
3. **D3:** A user-pressed "Refresh list" for OpenRouter's public model list in a later release?
4. **D4:** Remote custom APIs are excluded from broker-data (private) chat, and local ones are allowed. Confirm?
5. **D5:** Should the judge-family rule become always on, now that the judge can be picked by hand? The recommendation keeps it opt-in.
6. **D6:** The help paragraph "Coding agents as models" (`docs/help.md`) is pinned wording. May it be amended to describe the picker and the "other coding tools" rule (Task 12)?
