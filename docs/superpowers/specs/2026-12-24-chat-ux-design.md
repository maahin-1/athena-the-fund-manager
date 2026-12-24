# Chat speed, model badge, Connections and chat layout: design

Date: 24 December 2026. Status: draft for the owner. Builds on `2026-12-18-dashboard-chat-portfolio-design.md` (the chat, the model settings, the key store) and keeps every rule of it: the policy table, the launch token, keys never shown, real orders only at a console.

## Why

The owner asked "what is the price of bajaj auto" and the chat took 8 steps: `search`, then `screen` (the whole market, cut at `RESULT_CHARS` before the symbol), then `fundamentals`. In another session the warehouse file had been built, but the model kept replying "the database is missing" from an earlier failed tool result without calling the tool again. The owner also cannot tell which model answered, cannot connect an OpenAI or OpenRouter account without editing files, and finds the portfolio empty state ("set `broker` in .athena/broker.json and run python -m athena.brokers check") written for developers.

## Goals

1. A simple question costs one tool call and no model call. Anything else goes through the normal loop.
   - (a) A `quote` tool: last stored close, its day and returns for one or more symbols, as one row each.
   - (b) A general tool-result cache, keyed by tool and arguments, valid until the data the tool reads changes. It is not a list of questions.
   - (c) `screen` can be filtered (`symbols`, `sort`, `limit`), and the model never sees a market table that has been cut short.
   - (d) The model does not repeat an earlier failed tool answer instead of calling the tool again.
2. A badge in the chat header: the model that answers (or will answer next), its model line (Claude, GPT, Gemini, Llama, Mistral, Qwen, DeepSeek, Nemotron, ...), its company, and whether it came through an API key or a coding agent.
3. A Connections view: for each provider and coding agent, a state (connected, switched off, needs a key, installed but not checked, not detected, not supported), the actions that apply, and the models the user can use now.
4. The portfolio empty state gives guided steps that match the Connections view. The page never stores broker secrets and never sends an order.
5. A clearer chat column: a badge row, tabs (Chat, Connections, Settings, Help), the message list and the input. It still works as a 150 px strip and as a wide column.

## Out of scope

- Changing the data warehouse source or API. That is a separate research thread.
- Agent control of the dashboard terminal. That is a separate design.
- Real orders. Nothing here sends one, and the existing console rule stays.
- Streaming replies token by token.
- Making `codex` or `gemini-cli` usable as model providers. Their lock-down reasons in `athena.llm.agent_client.AGENTS` still apply.

## Anti-goals (a failure even if it works)

- A cached answer outlives the data it came from, or a failure, a broker result or a key ends up in the cache.
- A key or a PKCE verifier appears in a log, a URL shown to the user, a route's reply or the page.
- Another web site can start an OAuth flow, finish one with its own code, or open a sign-in window on the user's machine.
- The app reads, copies or writes a vendor's login tokens (Claude, Google, OpenAI).
- The UI says a Gmail sign-in connects a ChatGPT or Google subscription. It does not.

## Facts the design rests on (read in the code on 24 December 2026)

- Each chat turn is a new process (`python -m athena.chat.job`, started by `terminal/src/chat_job.rs`), so an in-memory cache would not live past one turn. A cache that helps the next question has to be on disk.
- `screen` returns every row of the warehouse `screen` table. `protocol._line` cuts each tool result at `RESULT_CHARS = 4000`, which is why the symbol was never seen.
- `protocol.build_user` sends every earlier tool result whole, failures included, and nothing tells the model that an earlier failure may be fixed by now.
- `families.family_of` knows anthropic, openai, google, nvidia and meta. Anything else is `unknown`.
- The helper (`athena.terminal_helper`) runs named operations with at most 16 arguments of 300 characters each. Rust routes reach Python only through it.
- `guard()` checks only the Host on paths outside `/api/`. Under `/api/` it also checks Origin or Sec-Fetch-Site and the launch token.
- `crate::process::background` starts helpers with `CREATE_NO_WINDOW`. A sign-in needs the opposite: a console window the user types into.
- `athena.brokers.registry.BROKERS` lists every broker with the names of the settings it needs, so a guide can be built from data and not hand-written.

## Approaches

### A. Make the model cheaper per step

Add `quote`, add the `screen` filters, add prompt rules ("use quote for a price; answer as soon as you have it") and a tool cache. Every question still goes to the model: at least two model calls (pick the tool, then reply), 5 to 30 s with a coding agent.
- For: one path, no pattern matching.
- Against: a price still takes two model calls. With no model set up, nothing answers at all.

### B. A deterministic router in front of the model for a fixed set of intents

Pattern-match many question types (price, P/E, returns, 52-week high, verdict, valuation) and answer each from templates.
- For: the fastest answers.
- Against: it grows into a second, brittle chat. Every new pattern is a new way to answer the wrong question. It is the "fixed list of questions" the owner said no to.

### C. Hybrid (chosen)

A narrow fast path for unmistakable price questions only: one regex family, one `quote` call, no model. Behind it:
- the general on-disk tool cache, used by the fast path and by every loop step;
- the `quote` tool and the `screen` filters;
- a loop rule that hides earlier failures as stale;
- prompt rules.

Anything the fast path does not match fully, including any extra clause such as "and should I buy", falls through to the normal loop. The cache is what makes this general: it is not tied to the fast path's question, and any read-only tool that declares its data sources takes part.
- Why: the owner's example costs zero model calls. Other questions get fewer and faster steps without a second chat engine. The fast path also works with no model set up.

## Design

### 1. Chat speed

**1.1 `quote` tool** (`athena.agent.t_research`)
- Arguments: `symbols` (1 to 20 tickers).
- Each row is read from the warehouse `screen` table: `symbol, name, kind, sector, close, data_as_of, ret_1d, ret_1m, ret_1y, from_52w_high, from_52w_low`.
- The answer also carries `not_found` and a fixed `price_note`: "last stored daily close from the warehouse, not a live price".
- No valuation or rating fields, so no `disclaimer`.
- Policy: `RUN`, not broker.
- Shared with the CLI (`athena quote SBIN`) and MCP through the registry. `docs/agents.md` gains its row.

**1.2 `screen` filters**
- New optional arguments: `symbols` (up to 50), `sort` (a numeric screen column), `descending` (default true) and `limit` (1 to 100).
- Without `symbols` the output stays a list of rows, so the CLI, MCP and existing callers keep working. With `symbols` it is `{"rows": [...], "not_found": [...]}`: the rows found and the tickers that are not in the warehouse. A call with only `sort` or `limit` is still a plain list.
- As the chat model sees it, a result that fits is shown whole. One that is too long and was asked for (symbols, sort or limit) is a compact table of the quote columns (plus the sort column): `rows`, `rows_total` (how many there are), `rows_shown` (how many fit) and, when columns were dropped, `columns_left_out` with a note that the `screen` tool has no columns argument, so ask for them with `fundamentals` or `research`. `not_found` is kept.
- In the chat loop, a screen result longer than `RESULT_CHARS` reaches the model as `{"rows": N, "left_out": "the whole market is too long to show; call screen with symbols, or with sort and limit, or call quote"}`. The model never gets a table cut in the middle.

**1.3 `resolve_symbol(text) -> str | None`**
- Returns an exact ticker in the universe, or the resolver's single `Resolution` from the same index `search` builds (no model).
- An `Ambiguity` or anything unknown is `None`.
- Used only by the fast path.

**1.4 Tool-result cache** (`athena.chat.toolcache`, file `.athena/chat/tool-cache.json`)
- Taking part: a registry `Tool` takes part when it declares `cache_sources`, a tuple naming the stores it reads (`warehouse`, `fundamentals`, `reference`), AND it is `read_only`, does not call a model, and its policy rule is `RUN` and not broker.
- Initial set: `quote`, `screen`, `search` (warehouse); `fundamentals` (fundamentals and warehouse); `valuation` and `research` (fundamentals, reference and warehouse).
- Key: sha256 of `json.dumps([name, args], sort_keys=True)`.
- Validity: each entry stores the stamp `(mtime_ns, size)` of every source file, taken before the tool ran. A lookup recomputes the stamps, and any difference is a miss.
  - Ruling: the owner asked for "valid until the data's as-of changes". A new as-of date only arrives by writing the store, so the file stamp is a stricter stand-in that never serves an old date. It also drops entries on writes that do not change the date, which costs a re-run, never a wrong answer.
  - A source file that does not exist means the result is not cached.
- Never cached: `ok` not true, broker tools, `calls_model` tools, tools that are not read-only, tools without `cache_sources`. This is an allow-list, not a deny-list.
- Bounds: 64 entries (least recently used dropped first), 6 hours age, 200,000 characters per entry, 2,000,000 per file.
- File handling: `athena.ops.filelock.locked` around read, change and write; `write_json_atomic` for the write. A file that cannot be read counts as empty and is replaced. A failed write is ignored, because the cache never fails a turn.
- A hit comes back with `"cached": true` added. Its original `as_of` is kept.
- The chat Clear button deletes the cache with the history.
- The cache wraps calls made by the chat loop and the fast path only. The CLI and MCP call tools directly, as before.

**1.5 Fast path** (`athena.chat.fast`)
- `match(message)` fully matches a short (up to 80 characters) price question. Forms accepted: "what is the price of X", "price of X?", "X share price", "current stock price of X", "quote for X", "ltp of X", with an optional "what's" or "what is" and an optional "current", "latest" or "last". It returns the name text, or `None`.
- On a match:
  - `resolve_symbol(name)` gives one ticker, or the turn falls through;
  - one `quote` call through the cache; a failure or no row falls through;
  - the reply comes from a fixed template, for example "BAJAJ-AUTO closed at 8,912.50 on 2026-12-23 (last stored daily close, not a live price). 1 day: +0.8%, 1 year: +21.4%.";
  - the turn is written to history as `user`, `tool` and `assistant` entries, so the model sees it next turn.
- `TurnResult.route` is `"fast"` and `steps` is 0. No model is built.
- A setting `always_use_model` (chat settings, default false) turns the fast path off. Ruling: on by default, because the owner asked for it. The flag's name keeps the existing loader's "missing means false" rule.

**1.6 Stale failures** (`athena.chat.protocol`)
- In `build_user`, a `tool` entry with `ok: false` that comes before the user's latest message is sent with its text replaced by "(an earlier failure; the data may be there now: call the tool again if you need it)".
- An `assistant` entry from an earlier turn whose tool calls all failed gets `"note": "this reply was made from a failed tool result"`.
- Failures in the current turn are sent whole.
- The system prompt gains these rules:
  - "Tool results from earlier messages describe the moment they ran. A store can be built between messages. For a new question, call the tool again instead of repeating an earlier failure."
  - "For a price use quote. Use screen with symbols, or with sort and limit."
  - "Reply as soon as you have what was asked."
- Ruling: a loop guard that forces a tool call cannot tell an earlier failure the model may relay from one it must retry. Hiding stale failure text removes the thing the model was copying, and is testable without a model.

**1.7 What the turn reports**
- The job's `done` line gains `route` (`"model"` or `"fast"`) and `model`. `model` is null, or `families.describe(last_source)` as a dict.
- `chat_job.rs` keeps only those fields, each with a length cap. A badge of the wrong shape becomes null, so the turn itself is not refused.

### 2. Model badge

**`athena.llm.families` gains:**
- New vendor families: `mistral`, `qwen`, `deepseek`, `xai`, `moonshot`, `zhipu`, `microsoft`, from the vendor prefix or the model name. Existing tier entries keep their families (pinned by `tests/test_llm_families.py`). The judge's other-family choice can now see more families, and `unknown` still never counts as another family.
- `FAMILY_NAMES`: family to company name (Anthropic, OpenAI, Google, Meta, NVIDIA, Mistral AI, Alibaba, DeepSeek, xAI, Moonshot AI, Zhipu AI, Microsoft, Unknown).
- `line_of(source)`: the model line (Claude, GPT-OSS before GPT, GPT, Codex, Gemini, Gemma, Llama, Nemotron, Mistral, Qwen, DeepSeek, Grok, Kimi, GLM, Phi, else Unknown).
- `describe(source) -> ModelBadge(source, provider, model, family, family_name, line, route)`, where `route` is `api` for a key provider, `agent` for a coding agent, and `unknown` otherwise.

**The page shows**, for example:
- "Nemotron · NVIDIA · API key (openrouter)"
- "Claude · Anthropic · coding agent (claude-code)"
- "answered directly · no model"
- "no model set up"

Before the first turn, the badge shows the chat chain's first candidate (`chat_model` from the Connections status, built the way `t_status._judge_note` builds the router, with no model call), prefixed "next:". After a turn, it shows the model that answered.

### 3. Connections

**Python** (`athena.connections`, helper operations `connections_status`, `broker_guide`, `agent_login`; `athena.llm.oauth`, operations `oauth_openrouter_start` and `oauth_openrouter_finish`).

**Status data:**
- `providers`: `name`, `label`, `state` (`connected` | `off` | `needs_key`), `connect` (`["oauth", "key"]` for openrouter, `["key"]` for openai and nvidia), `key_hint` (where to get a key, as text), `models` (usable now: the tier models of that provider, each with `line` and `family_name`; empty unless connected).
- `agents`: one row per `AGENTS` entry, with `state`:
  - `not_supported`: the spec's reason.
  - `not_detected`: the CLI is not on PATH. `install` says what to install and where, for example "Install Claude Code (npm install -g @anthropic-ai/claude-code, see docs.anthropic.com/claude-code), then press Sign in."
  - `needs_check`: installed. "Sign in, then press Check."
  - `ready`: checked, but not switched on or chosen.
  - `connected`: checked, switched on and chosen.
  - Each row also has `can_sign_in` (supported, and a login command known) and `models` (`default`, with its line).
- `others`: Google Antigravity as `not_supported`. Reason: "an IDE, not a command-line agent Athena can run as a model. You can use Athena from Antigravity by adding Athena's MCP server, if your Antigravity version supports MCP servers (docs/agents.md)."
- `notes` (fixed text):
  - "Signing in with a Gmail or Google account connects OpenRouter only. A ChatGPT, Gemini or Google One subscription cannot be connected from this app: those vendors offer no sign-in for other apps."
  - "Codex cannot be used: its apply_patch tool cannot be switched off."
- `warning`: the existing `SUBSCRIPTION_WARNING`.
- `chat_model`: a badge, or null.

**OpenRouter OAuth PKCE.** OpenRouter's documented flow: open `https://openrouter.ai/auth?callback_url=...&code_challenge=...&code_challenge_method=S256`; the user signs in there (Google sign-in is offered by OpenRouter); OpenRouter redirects to the callback with `?code=`; then POST `https://openrouter.ai/api/v1/auth/keys` with `{code, code_verifier, code_challenge_method}` returns `{key}`. The implementer re-reads the public docs page and records the date in the module docstring.

1. The page posts `POST /api/models/oauth/openrouter` (guarded). Rust asks the helper `oauth_openrouter_start ["http://127.0.0.1:<port>"]`. Python:
   - checks that the base is exactly loopback on that port;
   - makes `state` (32 random bytes as hex), `verifier` (`secrets.token_urlsafe(48)`) and `challenge` (`base64url(sha256(verifier))`, no padding);
   - writes `{state, verifier, created_at}` to `.athena/oauth_pending.json`, readable by the owner only. Only one flow is pending; a new start replaces it;
   - returns the auth URL. The callback is `http://127.0.0.1:<port>/oauth/openrouter/callback/<state>`.
   - Ruling: the state goes in the path, because OpenRouter's documented flow has no state parameter and may not keep a query.
2. Rust returns `{url}` only if it starts with `https://openrouter.ai/auth?`. The page opens it in a window it opened at the click (so no popup blocker) and sets `opener` to null.
3. `GET /oauth/openrouter/callback/:state?code=...` is served outside `/api/`, so `guard()` checks the Host only. Why this is safe:
   - a top-level redirect from openrouter.ai carries `Sec-Fetch-Site: cross-site` and no launch token, so it could never pass the `/api/` checks;
   - the flow is opened only by the guarded start route;
   - the 256-bit state is single use and expires after 10 minutes;
   - the verifier never leaves Python, so a code is useless to anyone else;
   - a stranger who guesses nothing can only make the pending flow fail.
4. Rust checks `state` (64 hex characters) and `code` (`[A-Za-z0-9._~-]{1,256}`) before the helper sees them. Then `oauth_openrouter_finish [state, code]`. Python:
   - compares the state in constant time;
   - deletes the pending flow before the exchange, so it is single use even when the exchange fails;
   - posts the exchange (urllib, no redirects, 10 s, 64 KiB cap);
   - checks the key with `store.key_value`, stores it with `store.set_key("OPENROUTER_API_KEY", ...)`, and calls `tools.reset_secret_cache()`;
   - answers `{provider: "openrouter", key: "set"}`. A failure is fixed text that never holds the response body.
5. The callback page is static HTML ("OpenRouter is connected. You can close this tab." or a fixed failure line) with `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`, `Cache-Control: no-store` and `Referrer-Policy: no-referrer`. It has no script, and the key is never in it.
6. The Connections view polls `/api/connections` every 1.5 s for up to 5 minutes, until openrouter is `connected`.

Ruling: a successful connect stores the key only. It does not switch OpenRouter on or reorder providers. If OpenRouter is switched off, the row says "switched off" with its switch.

**Coding-agent sign-in.** `POST /api/models/agents/:name/login` (guarded).
- Rust checks `agent_ok` and allows one launch per agent per 30 s (429 otherwise). Then helper `agent_login [name]`.
- Python accepts only `AGENTS[name].supported` agents with an entry in `LOGIN_ARGS`. Today that is `claude-code`: `("auth", "login")`, to be confirmed against `claude --help` on the build machine and recorded with the version, as `agent_client` does. If that subcommand is absent, the entry is `()`, an interactive session that asks the user to sign in.
- The CLI is found with `find_agent`. A `.cmd` shim is resolved with `agent_client._launch`, so no `cmd.exe` parses anything.
- argv is fixed: no shell, no text from the user. cwd is a new temporary folder. The environment is the agent client's reduced set, with no API keys.
- On Windows it uses `creationflags=CREATE_NEW_CONSOLE`: a deliberate visible window for the user to type into, not a background flash. Not waited for.
- Elsewhere, it answers "open a terminal and run: claude auth login", because there is no portable way to open a terminal.
- The app never reads the vendor's token files. "Signed in" shows up when Check passes (`check_passed`). Until then the row says "installed, sign in then press Check".
- `gemini-cli` and `codex` stay `not_supported` with their existing reasons, and get no Sign in button.

**Keys.** OpenAI and NVIDIA keep the existing key entry (`PUT /api/models/keys/:provider`), now in the Connections view.

### 4. Portfolio guide

- `broker_guide` (helper op, `GET /api/brokers/guide`, guarded). It reads `BROKERS` and the limits file; it does no login and no network call. It answers:
  - `configured` and `mode`;
  - per broker: `key`, `name`, the needed settings as `{name, set: bool}` (never a value), `docs_checked`, `live_tested`, `notes`;
  - fixed `steps`: "1. Put the settings named below in your local settings file (this page never asks for them). 2. In .athena/broker.json set broker to the broker's key; a person edits that file, the page does not. 3. Press Refresh. Orders stay paper unless a person turns on live mode at a console."
- The portfolio panel, when no broker is set up, renders the guide: a broker list with set or not-set pills, "Copy check command" (copies `python -m athena.brokers check --broker <key>` for a key from the fixed list), Refresh, and "Open Connections".
- The Connections view has a Broker section that uses the same renderer.
- "Open Connections" dispatches a `document` `CustomEvent('athena:open-connections', {detail: {section: 'broker'}})`. The chat panel listens, expands if it is a strip, and switches to the Connections tab.
- Ruling: the page does not write `.athena/broker.json` and does not run a broker login. Refresh re-reads `/api/portfolio`, which already does the read-only login when a broker is configured.

### 5. Chat column layout

```
wide (>= 300 px)                                   strip (150 px)
+------------------------------------------+      +-----------+
| Chat                                 [^] |      | Chat  [v] |
| (*) Nemotron . NVIDIA . API key (openr.) |      | (*) Nemo. |
| [Chat] [Connections] [Settings] [Help]   |      | working   |
+------------------------------------------+      +-----------+
| message list (scrolls, flex 1)           |
| working: step 2 of 8, quote              |
| status / notes                           |
| [ input .......................] [Send]  |
| not investment advice ...       [Clear]  |
+------------------------------------------+
```

- The badge row is a button that opens Connections. Its dot is green when a model or the fast path can answer, and grey when no model is set up.
- The tabs are a `role="tablist"` with `aria-selected`, kept in `state.view` (`chat` | `connections` | `settings` | `help`).
- Settings keeps the provider order, the judge, and the chat options (broker tools, free models, "Answer simple questions without a model", which is the inverse of `always_use_model`). Keys and agents move to Connections, so nothing is shown twice.
- Clear moves to the footer row of the Chat tab.
- The strip shows the badge's line name, the dot and "working".
- Everything from the server is drawn with `textContent`, as today.

## Security summary

- New guarded routes: `GET /api/connections`, `GET /api/brokers/guide`, `POST /api/models/oauth/openrouter`, `POST /api/models/agents/:name/login`.
- One deliberately public path: `GET /oauth/openrouter/callback/:state`, justified in section 3.
- Python holds secrets (verifier, key) and writes them owner-only. Rust holds none, and a reply carries at most `key: "set"`.
- The sign-in launcher: fixed argv, no shell, no user text, a visible console by design, rate-limited, never touches vendor tokens.
- The cache: allow-list, stamp-validated, bounded, never stores failures or private data, cleared with the history.
- Tests and CI never call a model, a broker, OpenRouter or a real CLI. The poster and the process starter are injected fakes, and an autouse fixture fails any unfaked start.

## Decisions (Rulings)

- Hybrid fast path, price questions only. On by default, with the `always_use_model` opt-out.
- The cache is checked with file stamps, which never serve an old as-of. It lives on disk because each turn is a new process.
- Earlier failures are hidden as stale instead of forcing a tool call.
- `quote` uses the stored daily close, labelled "not a live price". No broker call.
- The OAuth state goes in the callback path. Python does the exchange and storage, and Rust stays secret-free with no new crate (no SHA-256 needed in Rust).
- A successful OAuth stores the key only. It does not switch OpenRouter on or reorder providers.
- Sign in only for supported agents (claude-code today). Gemini CLI and Codex stay not supported. Antigravity is listed with an MCP pointer.
- The broker guide never writes broker.json and never logs in.

## Left to the builder

- Exact CSS inside the existing look.
- The wording of templates and states, within the meanings above.
- Whether `claude auth login` exists on the installed version (record what `--help` says).
