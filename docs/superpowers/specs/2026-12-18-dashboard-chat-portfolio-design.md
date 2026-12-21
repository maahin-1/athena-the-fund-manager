# Dashboard chat, portfolio column and model choice: design

Date: 2026-12-18. Status: approved by the owner on 2026-12-18. The repository stays private until the compliance review (PR 1) is done.
Builds on: `docs/superpowers/specs/2026-12-18-agent-control-design.md` (the agent-control spec). Needs its step 2, the `athena` command, to exist first.

## Why

The repository is going public. People who clone it will have different subscriptions: some have a paid model API key (OpenRouter, OpenAI, NVIDIA), and some have only a coding-agent subscription (Claude Code, Codex, Gemini CLI). Both groups should be able to use Athena from the dashboard itself, without leaving it:

- see their own broker portfolio (holdings and profit or loss) beside the charts;
- talk to a chat window that can run Athena (research, verdicts, backtests over chosen dates and symbols, jobs, paper orders);
- choose how models are reached, and have the judge come from a different model family than the analysts it grades, so it does not favour its own family's arguments.

## Goals

1. A portfolio column in the dashboard showing the connected broker's funds, holdings and profit or loss. It can be collapsed to a thin strip, and stays collapsed across reloads.
2. A chat window in the dashboard that can be collapsed the same way. It answers questions and runs Athena actions through the same `athena` command set that coding agents use (agent-control spec, step 2), so the dashboard, the chat and outside agents share one path.
3. A settings area in the chat window where a user enters an API key (OpenRouter first, OpenAI and NVIDIA too), or picks an installed coding agent as the model. Either one must work for the chat and for the analysts and judge.
4. A preference "judge from a different model family", off by default (see Decisions). With it on, the judge is the first usable judge candidate whose family differs from the family that served the analysts. If no such candidate is set up, the status says so, and the judge falls back to the normal order. The verdict records which family judged it.
5. First-run setup and help text written for a stranger: what Athena is, that it is not investment advice, that trading is paper by default, how to add a key or pick an agent, and what each setting does.

## Non-goals

- No hosted service and no accounts. Everything runs on the user's machine on 127.0.0.1.
- No new brokers here. The broker verification report is step 5 of the agent-control spec.
- No streaming token-by-token chat in the first version. A reply appears when it is complete, with a "working" state while it runs.
- No mobile layout work beyond the existing panel behaviour.

## Anti-goals (a failure even if it works)

- The chat sends a real order. The chat can place paper orders and preview live ones. Real orders keep the existing rule: live mode set by a person, a pinned limits file, and the order typed back at a console by that person.
- A key is shown back, logged, written into the repository, or sent anywhere but its own provider.
- Another web page the user visits can drive the chat or read the portfolio (cross-site requests to 127.0.0.1).
- A coding agent run as a model can edit files, run commands or trade on its own.
- Tests or CI call a real model or a real broker.

## Constraints

- Everything listens on 127.0.0.1 only.
- Tests and CI never call a model; the coding-agent providers are tested with fake executables.
- Environment files stay off limits to assistants (AGENTS.md access policy). Keys entered in the dashboard go to a separate local store (below), not to an environment file.
- The existing broker rules hold: `Broker` (`src/athena/brokers/model.py`) is delivery (CNC) and limit orders only; paper is the default.
- The page is the existing TypeScript/Vite page with dockview panels, served by the Rust server (`terminal/`), with Python workers behind it.

## Approaches considered

- **A. Coding agents become model providers inside Athena's router (chosen by the owner).** Add providers that run the user's installed agent headless (`claude -p`, `codex exec`, `gemini -p`) with its own tools turned off, next to the API-key providers. The chat, the analysts and the judge all go through the router, so one setting serves all three. Costs: an agent call is slower (about 5 to 30 seconds), each vendor's terms for headless use differ and must be stated, not promised.
- **B. The chat needs an API key; coding-agent users work from their own agent over MCP.** Simpler and no subprocesses, but the dashboard chat is dead without a key and the judge setting only covers key users. Rejected because the owner wants both kinds of user served in the dashboard.

## Design

### 1. Model access: providers and settings

- The router (`src/athena/llm/router.py`) gains a second kind of provider next to `ProviderSpec`: an **agent provider** that runs a local command and reads its reply. Three are defined: `claude-code` (`claude -p --output-format json`, tools off), `codex` (`codex exec`, read-only sandbox, no network tools), `gemini-cli` (`gemini -p`). Each one: the command is found on PATH (or a path the user sets); the prompt goes in on standard input, never on the command line; a time limit (default 120 s); no shell; the working directory is an empty scratch folder, not the repository; the reply text is the only thing taken from it.
- Each provider and model has a **family** label (for example `anthropic`, `openai`, `google`, `nvidia`, `meta`). API models get it from a table in the router; agent providers have a fixed family.
- A **model settings file** `.athena/models.json` (local only; `.athena/` is never committed) holds: which providers are switched on, their order, the chosen agent (if any), and `judge_other_family: true|false`. The router reads it on top of its built-in `TIERS`. Without the file, today's behaviour is kept.
- **Keys entered in the dashboard** are stored in `.athena/keys.json`, written by the Python side only, with user-only file permissions where the OS allows. The router reads a key from there when the environment file does not have it. A key is never returned by any route; status says "set" or "not set" and which provider answered last. Deleting a key is a button.
- **Judge from another family:** after the analysts run, the router knows which family served them (`last_source`). The judge chain is reordered so candidates from other families come first. If none is usable, the judge runs as before and the verdict carries "judge family same as analysts". The verdict record stores the judge's provider, model and family.

### 2. The chat

- The chat panel posts a message to the Rust server, which hands it to a Python worker. The worker runs a **tool loop**: the model gets the user's message, a short system prompt and a list of tools; it answers with text or with a tool call; Athena runs the tool and feeds the result back; at most 8 steps per message.
- The tools are the `athena` command groups from step 2: status, research, verdict, backtest (dates and several symbols), jobs (list, switch on or off, run now), brokers (status, funds, holdings), trade (paper preview, paper place, orders, cancel; live preview only). Each tool is described once and shared with the MCP server.
- API-key models use their native tool calling where the provider supports it. Agent providers get the tool list in the prompt and must answer in a fixed JSON form; Athena parses it and runs the tool itself. The agent never runs a tool on its own.
- Actions that change things (place a paper order, switch a job, start a backtest that takes minutes) show a **confirm card** in the chat; the user clicks to run it. Read-only tools run straight away.
- The conversation is kept in `.athena/chat/` per day, locally, so a reload keeps it. A "clear" button deletes it.
- Fresh model calls happen only when the user sends a message; nothing in the chat calls a model by itself.

### 3. The portfolio column

- A collapsible column (a dockview panel docked at the right edge by default) shows: broker name and mode (paper or live), cash and available funds, a holdings table (symbol, quantity, average price, last price, value, profit or loss in rupees and percent), and totals. Last price comes from the live feed when on, otherwise the last stored close, labelled with its age.
- Data comes from a new read-only route `GET /api/portfolio` on the Rust server, which asks the Python broker desk for `funds()` and `holdings()` of the configured broker, cached for 30 seconds. With no broker set up, the column shows how to connect one and shows the paper account.
- Collapsed, the column is a strip with the total profit or loss. The collapsed state of the column and the chat is stored in the existing layout store.

### 4. Safety for a public repository

- **Cross-site protection:** every route that changes something or returns private data (chat, keys, portfolio, jobs, trade) requires a per-launch token that the server puts into the page it serves, and rejects requests whose `Origin` or `Host` is not `127.0.0.1:<port>` or `localhost:<port>`.
- The key store, chat history and model settings live under `.athena/`, which the repository policy already keeps out of git.
- First-run screen and help: shown when no model is set up. It says Athena is a research tool, not investment advice; trading is paper unless a person sets live mode; what a key or an agent costs and where it is stored. A short help page in `docs/` repeats it.
- Before the repository goes public, a compliance check (investment-advice rules and disclaimers) and a security check of these routes are run; their findings are fixed or written down for the owner.

### 5. Order of work

Each its own pull request, after agent-control step 2:
1. Compliance review (investment-advice rules, disclaimers, data sent to model providers). Its findings set the wording used later.
2. Router: agent providers, families, settings file, key store, judge-other-family. Fake-executable tests.
3. Server safety: launch token and origin checks on private routes.
4. Portfolio route and column.
5. Chat: tool loop, panel, confirm cards, history, first-run screen and help.
6. Security check of the finished routes, then fixes.

## Decisions after the builder check

Answered by the owner:
- **Portfolio shows the real broker's holdings.** The owner asked for "their stock dashboard, which will be from the broker". When a broker is connected, the column reads its funds and holdings through a read-only session. Order mode stays paper unless a person sets live mode, so reading holdings never enables live orders. A second tab shows the paper account. If several brokers are set up, the column shows the one marked active in `.athena/broker.json`, with a picker. Login or TOTP failures show as a state in the column ("not connected: <reason>"), never as empty holdings.

Controller's calls (the owner can overrule):
- **Agent providers are locked down or not offered.** Each runs with every flag its CLI has to turn off tools, MCP servers, hooks and user config (for example a separate empty config directory), in an empty scratch folder, with environment variables reduced to what it needs to sign in. On first use a self-check asks the agent to call a tool. If the agent can call one, the provider is refused and the reason is shown. A CLI that cannot be locked down is listed as "not supported", not shipped with a warning. The fake-executable tests check the exact command line and environment.
- **Chat tools grow with the steps.** The chat PR ships with the `athena` command groups that exist when it lands. Each later agent-control step (dated backtests, jobs, trade commands) adds its tool to the shared list. The trade commands are assigned to agent-control step 2 with the rest of the `athena` command.
- **Judge from another family is a preference, off by default.** That keeps today's verdicts and their calibration unchanged. When it is on, the "analyst family" is the family of the model that served the specialists (mid tier). Families are keyed by model id, not provider. The judge chain gains other-family candidates: the OpenAI judge already in the chain, plus one free non-NVIDIA OpenRouter model chosen when the step is built. Each verdict records the judge's family and whether it differed.
- **A chat turn is an asynchronous job.** Posting a message returns a job id; the page polls it; the "working" state shows the current tool step. This avoids long HTTP requests through the Rust server.
- **Confirm cards also cover fresh analyses and verdicts**, because they spend model calls. Paid API calls from the chat count against the monthly ceiling (`Meter`). Agent-provider calls are counted and shown, but not priced. Chat replies are never cached (`ReplyCache` is not used for chat).
- **Broker data in the chat is opt-in.** The broker and trade tools are off until the user turns them on. The switch shows a notice that holdings and orders will be sent to the chosen model provider. A live-order confirm token is never sent to the model and never saved in chat history; the chat shows only "type the confirm command at a console".
- **The compliance review moves first.** It runs before the chat PR, so the first-run text, the help page and any guardrails on chat output follow its findings. A last security check of the finished routes still runs at the end.

## Left to the builder

- Exact panel styling, inside the existing look.
- How the fake executables for agent-provider tests are written.
- Whether the tool list is generated from the `athena` command definitions or kept beside them, as long as there is one source.

## Order change (owner, 2026-12-19)

The portfolio column (PR 4 above) is built first, right after agent-control step 2, before the compliance review and the chat. Its PR includes the origin and launch-token check for `/api/portfolio`, because that route returns private data.

## Decision after the compliance review (owner, 2026-12-20)

Both model routes stay: API keys and coding-agent subscriptions. The review found the subscription route conflicts with vendor terms, so the settings screen and the help page say that using it may breach the vendor's terms and can get the account limited, and it is off until the user turns it on.

A chosen agent leads only interactive analysis (the `specialist` and `judge` roles, decided by role, not tier); background readers (`resolver`, `reader`, `reader_retry`) keep the API providers when any key exists, and an agent is used only after `athena models check` has passed for its program and version.
