# Connect an agent to Athena

Athena gives any coding agent the same tools in two forms: the `athena` command (one JSON object per command) and an MCP server (`python -m athena.agent.mcp`, also started by `athena mcp`). Both are built from one list of tools, so they cannot differ. Athena is research output, not investment advice.

## Install

From the repository root, in the Python you want the agent to use:

```
pip install -e .
athena status
```

`athena status` answers with JSON: whether the dashboard is up, how the background jobs are doing, whether the data is fresh and which keys are set (never their values), with what each key switches off when it is not set. If it prints `{"ok": true, ...}`, the install works. `athena tools` lists every tool, and `athena <command> --help` shows the arguments of one. Add `--text` to print for a person instead of JSON.

Every answer is one JSON object: `{ok, data, as_of}` when it worked (with a `disclaimer` as well from `verdict`, `research`, `analyse` and `backtest`, to be passed on with the rating), `{ok: false, error, hint}` when it did not. The command exits 0 on success, 1 on a failed tool and 2 on a usage mistake.

## The tools

| Tool | What it does | Kind |
|---|---|---|
| `agents_setup` | The MCP configuration for one agent client and where it goes; prints it and writes nothing | read-only |
| `analyse` | A fresh analysis with the models; spends model calls | changes state, spends model calls |
| `backtest` | Backtest the built-in rules, a ready-made strategy, a saved one or your own strategy on one or more stocks or ETFs, over all the history or between two dates. It fetches prices over the network and refreshes reference data in the local store | changes state |
| `brokers_portfolio` | Funds and holdings of the configured broker (read only) and of the paper book, with each holding's stored daily close | read-only |
| `brokers_status` | The trading mode (paper or live), the broker in use and the brokers Athena knows | read-only |
| `dashboard_start` | Start the dashboard in the background (the release build of the terminal), unless it is already up; with --jobs it also starts the background data jobs, which use the network and some call a model | changes state |
| `dashboard_status` | Is the dashboard up on the port | read-only |
| `dashboard_stop` | Stop the dashboard that `dashboard start` started; it never stops one started anywhere else | changes state |
| `fundamentals` | Key figures, quarters, annual statements, ratios and growth for one company, from the stored filings | read-only |
| `jobs_every` | Change how many hours a background data job waits after a good run (0.25 to 744); the job's default clears the change. Writes .athena/jobs.json | changes state |
| `jobs_list` | How the background data jobs are doing, which the supervisor runs, how often, which are switched off, what is running, the last errors, the schedule and the last checks | read-only |
| `jobs_off` | Switch a background data job off. Writes .athena/jobs.json; the supervisor reads it at its next step (a run already going is not stopped) | changes state |
| `jobs_on` | Switch a background data job on. Writes .athena/jobs.json; the supervisor reads it at its next step | changes state |
| `jobs_run` | Start a background data job now, in the background, also when it is switched off. It uses the network and some jobs call a model; it is refused, naming the holder, while a lock of the job is held | changes state |
| `jobs_schedule` | Register (on), remove (off) or look at (status) the operating-system task that runs the data jobs while the dashboard is closed; it is off unless asked for | changes state |
| `models_check` | Check that a coding agent can be used as a model (Claude Code with its tools off; Codex and Gemini CLI contained, after their warning is accepted in Connections) and record the result; it runs the agent's --version and sends one small prompt on your subscription | changes state, spends model calls |
| `models_refresh` | Fetch the model names each route offers (OpenRouter, OpenAI, NVIDIA, other APIs, Codex) and save them in .athena/model_lists.json; no prompt is sent, OpenRouter's list is fetched without a key, and a provider key goes only to its own address | changes state |
| `models_status` | How models are reached: which provider keys are set (never their values), the coding agents, the judge setting and the last model that answered | read-only |
| `quote` | The last stored daily close, its day and recent returns for 1 to 20 tickers; not a live price | read-only |
| `research` | Fundamentals, valuation and the stored verdict for one company in one answer; a part that fails is reported, not hidden | read-only |
| `screen` | The stored screen rows for every stock, or only the given kinds (stock, etf, ...) or symbols, optionally sorted by a column and limited | read-only |
| `search` | Find a ticker from part of a name, a ticker or an ISIN (up to 10 candidates) | read-only |
| `status` | Is the dashboard up, how are the background jobs, is the data fresh, which keys are set | read-only |
| `strategies_list` | The ready-made strategies and the saved ones, each with a one-line description, its kind (preset or saved) and whether it can run | read-only |
| `strategies_show` | One ready-made or saved strategy in words and as its JSON definition | read-only |
| `strategies_save` | Save a strategy under a name in the dashboard's saved strategies (checked by the backtest engine first), so that backtest can run it by name and the panel can open it | changes state |
| `tools` | List every tool: its name, what it does, whether it only reads and whether it calls a model | read-only |
| `trade_book` | Funds and holdings at the broker in use | read-only |
| `trade_cancel` | Cancel one open paper order (in live mode a person cancels at a console) | changes state |
| `trade_confirm` | Send the previewed order with its token (paper only; a real order is confirmed by a person at a console) | changes state |
| `trade_kill` | Kill switch: switch trading off. Paper mode also cancels open paper orders; in live mode it cancels no order at the broker (a person runs python -m athena.brokers kill at a console) | changes state |
| `trade_orders` | The orders the broker in use knows | read-only |
| `trade_preview` | Check an order against every limit and, in paper mode, get the one-time token that trade_confirm needs. It needs the dashboard running, for the live price. In live mode no token is returned: a person confirms at a console | changes state |
| `valuation` | Low, base and high value per share for one company, with the assumptions behind them | read-only |
| `verdict` | The stored verdict for one company; --fresh makes a new one with the models and spends model calls | changes state, spends model calls |

"Changes state" means the tool writes to local files, starts or stops a process, or places or cancels a paper order. No tool cancels a real order or sends one: in live mode `trade_cancel` refuses, and `trade_kill` switches trading off and leaves the open orders as they are. A person cancels at a console (`python -m athena.brokers cancel ORDER_ID`, or `python -m athena.brokers kill` for all of them). "Spends model calls" means it calls a language model and counts against the monthly request caps; run those only when a person asks for a fresh analysis or verdict. `backtest` also reaches the network for prices. It takes one to ten symbols and an optional `from` and `to` (written like 2024-01-31; with neither it is the long history as always); each symbol is tested on its own against its own buy and hold and the answer adds a comparison table, with the symbols that failed (and why) and those the time limit came before listed apart. Its `strategy` is the strategy as JSON text, or the path of a JSON file inside the Athena folder; a path anywhere else, in `.athena` or `logs`, or with an environment-file name is refused. `saved` runs a strategy saved by name. `strategies_save` writes to the saved strategies, the one file the dashboard's strategy builder shares (`.athena/terminal/lists/strategies.json`, kept by the terminal as the `strategies` list): a name uses letters, digits, spaces, `_` and `-` (up to 60 characters), a taken name needs `replace`, and an entry typed in the panel is never replaced by an agent. The `athena-backtest` skill (`.agents/skills/athena-backtest/SKILL.md`) says how to turn a plain request into a strategy.

The answer of `screen` depends on its arguments. With `symbols` it is `{"rows": [...], "not_found": [...]}`: the rows found and the tickers that are not in the warehouse. Without `symbols` it is a plain list of rows. In the chat, an answer too long to show whole reaches the model as a compact table with `rows`, `rows_total`, `rows_shown` and, when columns were dropped, `columns_left_out`.

`trade_preview` checks the limit price against a live price, and the only live price Athena has is the dashboard's own stream on port 8700. With the dashboard not running it answers `ok: false`, "no live price: the dashboard on port 8700 is not running", with the hint `athena dashboard start`; with it running but no price for the symbol it says so, and for a symbol that is not in the universe it points at `athena search SYMBOL`. `dashboard_start` starts the dashboard without its background data jobs (they use the network and some call a model); add `jobs` (`athena dashboard start --jobs`) to start them too.

The command names follow the tool names: `trade_preview` is `athena trade preview`, `jobs_list` is `athena jobs list`, `models_status` is `athena models status`, `models_check` is `athena models check`, `agents_setup` is `athena agents setup`; a tool with no underscore is `athena <name>`.

## How models are reached

`athena models status` shows it. No tool writes a key or a model setting: keys are entered in the dashboard only, and are stored in `.athena/keys.json`; a key in the environment settings wins over a stored one. `last_answer` comes from the usage log, so a reply served from the cache does not change it.

### A coding agent as the model

Using a subscription this way may breach the vendor's terms and can get your account limited.

Every agent is off until you turn it on. There are two kinds. `claude-code` runs with its own tools switched off. `codex` and `gemini-cli` are *contained*: their tools cannot be switched off, so Athena restricts them as far as each allows and refuses any reply in which one was used. Other coding tools cannot be added (see [Other coding tools](#other-coding-tools)). `athena models status` shows whether each is found, switched on and checked; the Connections tab also shows whether a contained agent's warning is accepted.

A pass of `athena models check` (the MCP tool `models_check`) is recorded in `.athena/agent_checks.json` for that program, its version and a digest of the options Athena starts it with. Athena does not use an agent without a matching record, so run the check again after the agent updates or after Athena changes those options. **After upgrading to this version every check passed earlier, Claude Code included, must be run once again**: the older records hold no digest. A check is not counted against the monthly request caps.

#### Claude Code

1. Install it and sign in (`claude auth login`, or Sign in in the Connections tab).
2. Switch it on in the Connections tab, or write `.athena/models.json` yourself (no registry tool writes it). Both fields are needed: `enabled` switches the agent on, `agent` chooses it.

   ```json
   {"enabled": {"claude-code": true}, "agent": "claude-code"}
   ```

3. Run `athena models check`. It runs `claude --version`, then sends one small prompt on your subscription to see that the agent has no tools and attaches no file.
4. `athena models status` shows the agent as `checked`.

A checked and chosen Claude Code answers first for the analysts and the judge (`analyse`, `verdict --fresh`, and the other work that asks as a specialist). The background readers of filings and documents keep using the API providers whenever any provider key is set, and use the agent only when there is no key. A model picked for a role (next section) wins over this for that role only.

#### Contained agents: what Codex and Gemini CLI share

- **Picks only.** A contained agent answers only where you pick it, for `specialist`, `judge` or `chat`. It never leads the tiers, never serves the background roles and is never `agent` in `models.json` (a hand-written one is ignored with a log line).
- **Warning first.** Its row in Connections shows a warning; ticking "I have read this" stores the version of that text in `.athena/agent_acks.json`. Without it the agent cannot be switched on, checked or used, whatever `models.json` says. "Withdraw" removes the acceptance first, then switches the agent off, forgets its check and clears the picks that name it.
- **Check.** `athena models check --agent codex` (or `gemini-cli`) sends one prompt asking the agent to repeat a random token. It passes only if the reply holds the token, no tool event was seen and the scratch folder holds only what Athena put there.
- **Broker data.** With broker tools on, a contained agent is not used; the chat uses its usual models, or fails the turn when the pick has fallback off.
- **What stays open.** Athena can refuse only the tool use the agent reports in its output. Gemini CLI may load its own env files, settings, hooks and extensions from its home folder. Only what Athena reads from the broker is kept back: broker data the person types or pastes into chat is not filtered. Codex's web search is switched off by argument.
- **Each run.** A new empty scratch folder, an environment cut to what the program needs to run and find its own login (no API key; proxy and certificate variables are passed on), a 120 second limit with the whole process tree killed, and the prompt on standard input only. The system prompt travels in the same input between fixed delimiters.
- **Fail closed.** The reply is read from the agent's JSON events against a short allowlist. A tool, or an event or item of an unknown kind, refuses the reply; it is not retried and that model is skipped for 6 hours. Only the names of the event or item types are recorded, never their content.
- **Sandbox probe (optional).** After a passed check, "Probe the sandbox" (`athena models check --agent codex --probe`) sends one more prompt asking the agent to read a random token from a file outside its scratch folder. The result is `read`, `blocked` (it tried a tool and the token did not come back) or `did_not_try`; a run that did not finish is reported as a failure. It gates nothing. One probe of one path is not a guarantee.

#### Codex

Sign in with `codex login` (the Connections tab's Sign in button runs it in a new window), where a ChatGPT sign-in can be used. The row's "signed in" comes from `codex login status`, of which only the exit code and the opening words are read.

Athena starts it as:

```
codex exec --json --color never --sandbox read-only --ephemeral --skip-git-repo-check
      --ignore-user-config --ignore-rules --no-subagents -C <scratch>
      -c web_search=disabled
      --disable <feature> ... [-m <model>] -
```

- The disabled features are `shell_tool`, `unified_exec`, `unified_exec_tty`, `view_image`, `apps`, `plugins`, `remote_plugin`, `browser_use`, `browser_use_external`, `browser_use_full_cdp_access`, `computer_use`, `in_app_browser`, `in_app_local_automation`, `image_generation`, `memories`, `hooks`, `multi_agent`, `multi_agent_v2`, `goals`, `tool_suggest`, `skill_mcp_dependency_install`, `workspace_dependencies`, `shell_snapshot`, `sleep_tool` and `daemon_auto_start`. `code_mode_host` stays on. `--search` is never passed, and `-c web_search=disabled` switches off the web search that Codex otherwise has by default. `CODEX_HOME` is passed on so that Codex finds its own login.
- **What stays open.** `apply_patch` and code mode cannot be removed. Whether the read-only sandbox blocks reading files on Windows is not established, and Athena assumes it does not. Whatever a tool reads has reached OpenAI before Athena can refuse the reply.
- **Live check.** The automated tests use fake programs and send nothing to Codex. Running Check in Connections is what shows that Codex works with these options on your computer.
- **Checked once, 24 December 2026.** Codex 0.179.0 passed with one prompt on the owner's account. The events seen were `thread.started`, `turn.started`, `item.completed` and `turn.completed`, the only item was `agent_message`, and the scratch folder stayed empty. Codex counted 10,309 input tokens (6,016 of them cached) for that one-line prompt, so expect each call to use a noticeable part of your plan's allowance. Gemini CLI was not run.

#### Gemini CLI

There is no Sign in button: run `gemini` once in your own terminal and choose Sign in with Google. Athena passes it no Gemini or Google API key, and cannot tell whether it is signed in until Check.

Athena starts it as:

```
gemini --output-format stream-json --approval-mode default
       --admin-policy <scratch>/athena-deny.toml --allowed-mcp-server-names athena-none
       [-m <model>] -p "Reply to the message above."
```

- `athena-deny.toml` holds two rules that deny every tool and every MCP tool. No MCP server has the name `athena-none`, so none is started.
- **What stays open.** Extensions and your own Gemini settings may still load. The sandbox option is not used (it needs Docker or Podman). Whatever a tool reads has reached Google before Athena can refuse the reply.
- **Live check: none. Gemini CLI was never run with Athena.** Every option above and the event names are taken from its documentation and are not verified against the program. If an option is wrong, the run is expected to fail rather than give a reply.

### Choosing models

In the dashboard, Settings has "Models for the analysis": one menu for each of three roles, `specialist` (the analysts), `judge` and `chat`. Automatic is today's behaviour: the provider order, with a chosen and checked agent leading. The other roles (`resolver`, `reader`, `reader_retry` and the background roles) cannot be picked and keep their tiers.

- **The lists.** Where a route can list its models without a model call, the menu shows the detected list (next section). Otherwise it shows the built-in list of `src/athena/llm/catalogue.py`: the models of `TIERS` for OpenRouter, NVIDIA and OpenAI, some OpenRouter ids of Anthropic and OpenAI models, for Claude Code the aliases `default`, `opus`, `sonnet` and `haiku` and three pinned ids, for Codex `default` and twelve ids, and for Gemini CLI `default`, `auto`, `pro`, `flash` and `flash-lite`; an other API with no detected list shows the ids you typed. "Other model id" takes any id that fits `agent_client.MODEL_ID` (1 to 100 characters: letters, digits and `. _ : / [ ] -`, starting with a letter or digit). Athena never asks the vendor at save time whether the id exists.
- **What is saved.** `picks` in `.athena/models.json`: `{"specialist": {"route": "claude-code", "model": "sonnet", "fallback": true}, ...}`. A `route` is `openrouter`, `nvidia`, `openai`, `claude-code`, `codex`, `gemini-cli` or `custom:<id>`. No registry tool writes it, so neither the chat's model nor an MCP agent can change a pick. A pick on a route that is not usable (a key not set or the provider switched off, an agent not checked, a deleted connection) is refused when saved from the dashboard.
- **How a pick is used.** The picked model is asked first. With `fallback` true, the role's usual models follow it; with `fallback` false the pick is the whole chain, and a pick that cannot be used makes the role fail with "Your <role> pick is not usable: <reason>. Pick another model or turn fallback on." A reply cached for one chain is not served for another chain. A reply that a fallback model gave is not stored under the pick.
- **A model the vendor removed.** The model is marked degraded for 6 hours after a refusal that is not retryable (a 404, 401 or 403 among them), and the picker shows the reason beside the pick.
- **Judge from another family.** When it is on, a judge pick of the same family as the analysts' is refused, both when the judge is picked and when the setting is switched on later while the picks conflict. When the analysts are on Automatic, their family is that of the first model of their usual chain. A family that is not known never counts as a conflict.
- **Which models answered.** Every model call is noted with its role and the first model asked. `payload["models_used"]` of a verdict, and the same list first in the result of the chat's analyse tool, has one row per role (`specialist`, `judge`, then others): `asked`, `answered`, `fallback` (true when a model other than the one asked answered, a `cache (...)` label unwrapped), `from_cache` and a badge. The dashboard prints it as a "Models:" line, and a fallback row as "asked X, answered Y (fallback)". A verdict stored before this existed has no `models_used`.

Routes, all needing the launch token (Dashboard safety, below):

| Route | Does | Answers |
|---|---|---|
| `GET /api/models/picker` | the picker's view: each route with its state and models, the picks, the judge rule and the conflict | 200 with the view |
| `PUT /api/models/picks` with `{"specialist": P or null, "judge": P or null, "chat": P or null}`, P being `{"route", "model", "fallback"}` | replaces all three picks; null is Automatic | 200 with `picks`; 413 for a body over 8 KiB |
| `PUT /api/models/custom/:id` with `{"label", "base_url", "models": [...]}`, `DELETE /api/models/custom/:id` | save or delete an other API | 200; 413 for a body over 8 KiB |
| `PUT /api/models/custom/:id/key` with `{"value"}`, `DELETE /api/models/custom/:id/key` | set or forget its key | 204 for the set, 200 for the delete; 413 for a body over 4 KiB |

A malformed body or a refusal answers 400 with `error` and `hint` (a bad body is refused before Python is asked), a key or settings file that cannot be written answers 500, and a helper that cannot answer gives 503 with `reason`. No route returns a key.

### Detected model lists

`athena models refresh` (the MCP tool `models_refresh`; `--route R`, repeated, for some routes only) asks each route for its models and saves ids, groups, times and fixed error texts in `.athena/model_lists.json`. No prompt is sent and the file holds no key.

| Route | Where the list comes from | Key sent |
|---|---|---|
| `openrouter` | `https://openrouter.ai/api/v1/models` | none (the list is public) |
| `openai` | `https://api.openai.com/v1/models` | `OPENAI_API_KEY`, to that address only |
| `nvidia` | `https://integrate.api.nvidia.com/v1/models` | `NVIDIA_API_KEY`, to that address only |
| `custom:<id>` | `<base_url>/models` | that connection's own stored key, if set |
| `codex` | `codex debug models`, and `codex debug models --bundled` if that fails | none from Athena |
| `claude-code`, `gemini-cli` | not detectable: the built-in list | none |

- The HTTP lists use no proxy and no `.netrc`, follow no redirect, are read up to 2 MiB within 15 seconds, and connect only to addresses checked at that moment. A host that resolves to a private address is refused, built-in providers included (an other API at `127.0.0.1` or `localhost` must resolve to this computer). This applies to the list fetches, not to the Codex list, which Codex reads itself.
- At most 500 ids are kept for a route, each of the shape of a model id. A failed fetch keeps the older list and records why in fixed words. An agent's own folder (`~/.codex`, `~/.claude`, `~/.gemini`) is never opened.
- A list is old after 24 hours. The dashboard asks again when a connection changes, when Settings or Connections opens with an old or missing list, and on "Refresh models". Opening the menus only reads the file.

### Other OpenAI-compatible APIs

An other API is another vendor's OpenAI-compatible API, or a model server on this computer (Ollama, LM Studio, llama.cpp). Up to 4 can be added in the dashboard's Connections tab ("Other APIs (OpenAI-compatible)"). Each has:

- a name of 1 to 24 characters (`[a-z][a-z0-9-]{0,23}`) that is not a built-in provider or agent name;
- a label of 1 to 40 characters;
- a base URL of at most 200 ASCII characters, without a trailing `/` (Athena adds `/chat/completions`);
- 1 to 8 model ids;
- an optional key.

It is used only when a role is picked on it (route `custom:<name>`); it never joins a tier chain.

The base URL must start with `https://`, or with `http://` when the host is exactly `127.0.0.1` or `localhost`. It cannot hold a user name, password, `?query` or `#fragment`, or an IPv6 literal. An IPv4 literal that is private, loopback (other than `127.0.0.1`), link-local, multicast, reserved or unspecified is refused, and so is a host name ending in `.localhost`, `.local`, `.internal`, `.lan`, `.home.arpa` or `.intranet`. Python checks all of this; the Rust server checks only the shape of the value before asking Python.

At each call Athena looks the host up and checks every address it gets: for `localhost` all must be loopback, for any other host all must be global. It connects to those checked addresses, reads no proxy variable and no `.netrc`, and follows no redirect (a 3xx answer is an error, so the key never goes to a second host). A call that fails a check sends nothing. An injected `post` in a test is used as given.

The key is stored in `.athena/keys.json` under `CUSTOM_<NAME>_API_KEY` (the name in upper case, `-` as `_`), is read only from that store and never from the environment settings, and is sent only to its own base URL. A built-in key is never sent to an other API. The dashboard is told only "set" or "not set". A connection with no key sends no `Authorization` header. Deleting a connection deletes its key first and clears any pick on it.

Broker data: with broker tools on, a chat turn counts as private. A connection on `127.0.0.1` or `localhost` can serve it; any other connection is not used for it, and the chat uses its usual models instead when the pick has fallback on (the page saves a chat pick with fallback on; a `fallback: false` written by hand in the settings file is kept, and the chat row has no box to change it). The Settings notice names who would receive broker data. Free tiers are left out as before.

### Other coding tools

opencode or any other command-line tool cannot be added as a model, and no field, route or helper operation accepts a program path, arguments or flags from the page. Athena runs a coding agent only when the code holds a reviewed entry for it, with its tools switched off (Claude Code) or contained behind a warning (Codex, Gemini CLI), and a check has passed. For an unknown tool, flags typed by a person would decide the tool policy, and a check of a tool whose output Athena cannot read would show only that no file was written in its own folder, which is not proof that its tools are off. The Connections tab lists the row "Other coding tools (opencode, any command-line tool)" as not supported, with the two ways that do work:

1. Use that vendor's API as an other API (above): for example OpenAI's own API for the GPT family, or a local server at `127.0.0.1`.
2. Use Athena from that tool through the MCP server ([Set up an agent](#set-up-an-agent)).

Support for a new tool needs a reviewed entry in `agent_client.AGENTS` in code, with its flags checked against that tool's own `--help` and a check written for its output. It is never added from typed text.

## The portfolio in the dashboard

`brokers_portfolio` is also served to the dashboard as `GET /api/portfolio`, and the terminal shows it as the portfolio column on the right edge. The route and the column only read: they call `funds()` and `holdings()` and nothing else, so they can never place, cancel or kill an order. The terminal asks the helper for the answer and keeps it for 30 seconds; the column asks again every 30 seconds, and not at all while its browser tab is hidden (it asks once when the tab is shown again, no sooner than 30 seconds after the last ask). The broker login is kept by the warm helper for the whole India-time day, so a refresh does not log in again; a new login is made only when the broker refuses the token, and once more at the next India-time day. Reading the paper book comes first: if it cannot be read the broker is not asked.

What the route answers: 200 with the funds, holdings, closes and `fetched_at` (the time the broker was read); 502 when the read itself failed (`error` and `hint`); 503 when the helper could not give an answer (`reason` is `queue_full`, `held`, `deadline`, `helper_failed`, `bad_reply`, `shutting_down`, `cancel_unconfirmed` or `may_have_run`). Every answer of a call that reached the helper is kept for 30 seconds, a 502 and a 503 included (`deadline`, `helper_failed`, `bad_reply`, `may_have_run`), so a broker that is down is asked once in 30 seconds however many pages are open; a refusal before the helper (`queue_full`, `held`, `shutting_down`, `cancel_unconfirmed`) is not kept, because nothing was asked.

The column has two tabs. Broker is the configured broker's funds and holdings (read in paper mode too, since you may hold real shares); Paper is the paper book. Each holding is priced in one of three ways, and the label beside the price says which: a live quote (at most a minute old) is labelled `live`; with none, the stored daily close, labelled with its day (`close 2026-12-18`); with no stored close, the last quote that did arrive, labelled with its age (`5m old`), and never `live`. A holding with none of the three shows no profit or loss. A broker symbol with a cash-market series suffix (`SBIN-EQ`, `-BE`, `-BZ`, `-SM`, `-ST`) is priced under its plain name (`SBIN`); names such as `BAJAJ-AUTO` are left as they are. The age shown after a failed refresh counts from the time the broker was last read. When the broker cannot be read, for example a failed login, the Broker tab says `not connected: <reason>` instead of showing an empty book, and the Paper tab still works. The column shrinks to a strip that keeps the profit or loss of the open tab in view.

## Dashboard safety

The page opens only from the launcher's link. `scripts\terminal.ps1` opens your browser with a single-use code and prints a link with this run's open key; either one sets an `HttpOnly` cookie, and without that cookie the page is refused. An old bookmark stops working after a restart. The agent's `dashboard start` opens the browser and returns no link. Browsers do not separate cookies by port, so another server on `127.0.0.1` could receive this one.

Each start of the terminal makes a new random launch token. It is kept in memory only and is put in the page the server hands out (`/` and `/index.html`); the page sends it back with every call to `/api/`. Every `/api/` route needs it, whatever the method, except `GET` and `HEAD` of three public reads: `/api/status`, `/api/derivs/*` and `/api/fund/:symbol/export`. A request without it gets 403 with `code` `token`; reload the page, for instance after the terminal was restarted. `GET /api/derivs/quotes` without the token answers only the quotes already held: it subscribes nothing on the broker's stream (`scripts/derivs-market-check.py` takes the token from the page). The page itself is given to a navigation, to a program that is not a browser and to the page's own requests, not to another site's `fetch`, image or script tag; its Content-Security-Policy allows only the terminal's own scripts and socket, the chart library's one stylesheet, and `http`/`https` requests, which a price alert's webhook needs. The Host header is checked on every path, and the Origin on `/api/` and `/ws`. The token stops other web pages. Neither the token nor the open key is a boundary against another program running as you, which can read the console or the server's memory.

The terminal's routes for models all need the token. Status and keys are below; the picker's routes are under [Choosing models](#choosing-models), and the rest are with the chat's. A warm helper of its own does the work.

| Route | Does | Answers |
|---|---|---|
| `GET /api/models/status` | what `models_status` reports | 200 with the data; 502 with `error` and `hint`; 503 with `reason` |
| `PUT /api/models/keys/:provider` with `{"value": "..."}` | stores the key of `openrouter`, `nvidia` or `openai` | 204; 400 with `error` (unknown provider, or a value that is not one word of 1 to 256 ASCII characters); 413 for a body over 4 KiB; 500 with `error` and `hint` (the key store could not be read or written); 503 with `reason` |
| `DELETE /api/models/keys/:provider` | forgets the stored key | 200 with `provider`, `key` and `still_set_in_environment` (`null` when the environment settings could not be read); 400 (unknown provider); 500 with `error` and `hint` (the key store could not be read or written); 503 with `reason` |

A 503 with `reason` `may_have_run` on a store or a delete means the change may have happened: it is not run a second time, so read the status. A key is never shown back: no route returns it, the work status records only the name of the operation, and it is not put on a command line or in a log. A stored key is hidden from error text in every running helper as soon as the key file changes. Deleting a stored key does not remove one set in the environment settings, which wins over a stored one.

## Chat in the dashboard

The dashboard has a chat column at the right edge. It starts as a strip; the arrow opens it. It answers questions and runs Athena through the same tool registry the `athena` command and the MCP server use, with a policy table (`src/athena/chat/policy.py`) that decides what it may do.

- **What it can run.** Reads run at once: `status`, `models_status`, `jobs_list`, `dashboard_status`, `strategies_list`, `strategies_show`, `fundamentals`, `valuation`, `research`, `screen`, `search`, and a stored `verdict`. Switching a data job on or off, changing how often it runs and running it now are cards that wait for a click; `jobs_schedule` is never offered (a person sets the operating-system task from a console or their own agent). Nothing runs from text: a tool runs only when the model's step names it in the one JSON form and the policy allows it. At most 8 steps per message.
- **Cards.** Anything that changes state or spends model calls (`analyse`, `backtest`, `strategies_save`, a fresh `verdict`, and with broker tools on `trade_cancel` and `trade_kill`, and placing a paper order) ends the turn with a confirm card. **Run** continues within the steps left; **Dismiss** calls no model. A card can be clicked only while the server says it is open (it lasts 15 minutes). `trade_confirm`, the dashboard switches, `models_check` and `agents_setup` are never offered to the model. A paper order token is kept only in `.athena/chat/pending.json`; it is in no prompt, no history line and no reply. In live mode there is no token: the chat says to confirm at a console.
- **Broker tools are opt-in.** Off by default. Switching them on (settings, Chat) shows the notice that funds, holdings and orders go to the model provider you chose, and names the providers that would receive them. These broker tools run **without a click** once switched on: `brokers_status` (reads the limits, no login), `brokers_portfolio` (logs in to the broker and reads funds and holdings), `trade_book`, `trade_orders` and `trade_preview` (writes a paper token and an audit line; placing the order is a card). `trade_cancel` and `trade_kill` are cards. In live mode the chat cancels no order (live preview only): `trade_cancel` is refused and says to use a console; `trade_kill` stays allowed, but it only switches trading off.
- **Private data and free tiers.** With broker tools on, a turn counts as private: OpenRouter requests carry the no-training / zero-retention preferences, and the free tiers are left out unless you allow free models in settings. Free tiers here are OpenRouter's `:free` models and NVIDIA's API catalogue (its terms allow NVIDIA to use prompts, and it is meant for evaluation). With both left out and no OpenAI key or coding agent, the chat answers that no model is set up and says why.
- **Settings.** The settings area keeps keys (shown only as "set" or "not set"), the provider order, the coding agent, the model picks for the analysts, the judge and the chat (see [Choosing models](#choosing-models)), the judge preference and the broker tools switch. Claude Code is switched on only with the vendor-terms warning acknowledged (Python checks this, not only the page). Its Check sends one prompt on your own subscription, so it needs the warning accepted too, unless the agent is already switched on (the route checks this: `acknowledged` in the request). Codex and Gemini CLI need their own stored acceptance instead, to be switched on or checked; `acknowledged` in a request does not count for them (Python and the server both check). Model and chat settings are written by helper operations, never by a registry tool, so neither the chat's model nor an MCP agent can change them.
- **History** is one file per India day in `.athena/chat/YYYY-MM-DD.jsonl`, written by Python only, with every text redacted first. Clear deletes the day files and any waiting card. Replies are never cached and paid calls go through the meter and the monthly ceiling.
- **Wording.** Everything a model, a tool or a card says is drawn as plain text (no markdown, no images, no links). A reply that relays a rating shows the verdict notice under it. The footer reads "Answers are written by a language model and can be wrong. Not investment advice." The first-run screen and the help page ([help.md](help.md)) use the compliance review's wording; `terminal/web/src/helptext.ts` carries the same text and `tests/test_help_text.py` keeps the two equal.

Routes (all need the launch token; the page sends it):

| Route | Does |
|---|---|
| `POST /api/chat` `{"text"}` | starts a turn: 202 `{"job"}`, 400, or 409 while a turn runs |
| `GET /api/chat/job` | the running or last turn: `state` (`idle`, `running`, `done`, `failed`), `step`, `reply`, `card`, `disclaimer`, `steps`, `error` |
| `POST /api/chat/confirm` `{"action","decision"}` | Run or Dismiss a card (`run` or `dismiss`) |
| `GET /api/chat/history`, `DELETE /api/chat/history` | today's entries (a card carries `id`, `kind`, `title`, `lines`, `open`); clear (409 while a turn runs) |
| `GET /api/chat/settings`, `PUT /api/chat/settings` | `broker_tools`, `allow_free_private` |
| `PUT /api/models/settings` | enabled providers and agents, order, agent, judge, `acknowledged` |
| `POST /api/models/check` `{"agent","acknowledged","probe"?}`, `GET /api/models/check` | check a coding agent (one at a time; for Claude Code 400 without `acknowledged` unless it is switched on; for Codex and Gemini CLI 400 without the stored acceptance), or with `probe` run the sandbox probe, and read the result |
| `PUT /api/models/agents/:name/ack` `{"version"}`, `DELETE /api/models/agents/:name/ack` | accept or withdraw the warning of `codex` or `gemini-cli` (body at most 1 KiB; the version must be the one in the code) |
| `POST /api/models/agents/:name/login` | open the agent's own sign-in window (Claude Code and Codex; once in 30 seconds) |
| `POST /api/models/refresh` `{"routes"}`, `GET /api/models/refresh` | fetch the model lists of `"all"` or of 1 to 12 routes (202, or 409 while a refresh runs), and read the result |
| `GET /api/setup` | `model_ready`, `broker`, `mode` (the first-run screen reads it) |
| `GET /api/jobs/table` | the Jobs panel's view: each job's switch, gap, last run, next run and last error, the supervisor, the schedule (`pending` until it has been read) and the last checks; 502 with `error` and `hint`; 503 with `reason` |
| `PUT /api/jobs/:name` `{"enabled"?, "every_hours"?}` | switch a job or change its gap (0.25 to 744) through the one writer of the jobs file: 200 with `job`; 400 (unknown job, a bad body, a jobs file that cannot be used); 500 (the file could not be written); 503 with `reason` and `may_have_run` |
| `POST /api/jobs/:name/run` | start the job now in the background: 202 `{"started", "pid"}`; 409 with `error`, `lock`, `holder_pid`, `holder_job` while a lock is held; 503 with `reason` and `may_have_run` (the job may have started: look before asking again) |

## Set up an agent

`athena agents setup <agent>` prints the MCP configuration for one agent and where it goes. It writes nothing: you copy the snippet. Every snippet runs `python -m athena.agent.mcp` with the repository root as the working directory. `python` must be the interpreter where `pip install -e .` was run.

| Agent | Command | Where the snippet goes |
|---|---|---|
| Claude Code | `athena agents setup claude-code` | `.mcp.json` in the repository root (already committed; approve the server when Claude Code asks) |
| Codex | `athena agents setup codex` | `~/.codex/config.toml`, under `[mcp_servers.athena]` |
| Gemini CLI | `athena agents setup gemini` | `.gemini/settings.json`, under `mcpServers` |
| Cursor | `athena agents setup cursor` | `.cursor/mcp.json` |
| Any other client | `athena agents setup other` | the MCP configuration of your client |

For example, `athena agents setup codex` gives a block like this (the path is your repository root):

```
[mcp_servers.athena]
command = "python"
args = ["-m", "athena.agent.mcp"]
cwd = "D:/path/to/athena"
```

An agent with no MCP support can run `athena <command>` in a shell instead.

Google Antigravity is an editor, not a command-line agent, so Athena cannot run it as a model (the dashboard's Connections tab lists it as not supported). You can use Athena from Antigravity by adding Athena's MCP server (`athena agents setup other` prints the snippet), if your Antigravity version supports MCP servers.

## Safety rules

- Paper mode is the default. `trade_preview` and `trade_confirm` work on the paper desk.
- No agent sends a real order. Real orders need live mode set by a person, a pinned limits file and the order typed back at a console by that person. In live mode `trade_preview` returns no token, `trade_confirm` and `trade_cancel` refuse, and `trade_kill` cancels nothing: a person confirms or cancels at a console (`python -m athena.brokers cancel ORDER_ID`).
- `trade_kill` switches trading off. In paper mode it also cancels the open paper orders. In live mode, or when the limits file cannot be read, it only writes the kill switch and says that the open orders were not cancelled: a person runs `python -m athena.brokers kill` at a console (with a broken limits file that command refuses too, so cancel at the broker). The signed `kill` line still goes into the audit log, saying that no order was cancelled; if it cannot be written, the switch stays on and the answer says the line is missing. In paper mode, if the order desk cannot be built, the switch is written the same way but with no audit line. Neither case waits for an order already being sent.
- MCP calls run one at a time, so `trade_kill` waits behind a running `backtest` or `analyse`. For an urgent stop use `python -m athena.brokers kill` at a console.
- The `athena` command and the MCP server move to the repository root when they start, because every store is a path relative to it; a relative `--strategy` path is read as typed.
- Never print keys or tokens. Error text from every tool is scrubbed of key values, and `status` shows which keys are set, not what they are.
- Do not read, search within, edit or print environment files (`.env`, `.env.*`, `*.env`, `.envrc`) at any depth. See `AGENTS.md` for the full access policy.
- Everything binds to `127.0.0.1`.
- A fix applies to every symbol, never to one ticker.
