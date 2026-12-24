# More coding agents (Codex, Gemini CLI) and auto-detected model lists: design

Date: 24 December 2026. Branch `feat/more-agents` (worktree `D:\projects\learn-project\athena-agents2`), from `feat/model-picker` ff35b92 (PR #57, not merged).
Status: design for review. Nothing here was run against a model. Items marked **Owner decision** are listed again in section 12.

- **Part A** (sections 2 to 8): Codex and Gemini CLI as model routes, contained instead of "tools off".
- **Part B** (section 9): the picker detects the models each connected route offers, instead of only the hand-written catalogue.
- Shared: limits (10), tests (11), owner questions (12), live check (13).

The two parts can be built in parallel. Section 9.9 and the plan list the files both touch.

## 1. What the owner asked

> "try for gemini cli and codex both are installed in my computer and also lift the tool patch and let the users connect them."

> "the agent should auto detect the chat interface in which the subscription we are using should auto detect the name of the models instead of us manually prefilling those details for the users"

Facts established on this computer, 24 December 2026, with no model call:

| Fact | Evidence |
|---|---|
| Codex CLI 0.179.0 is installed | `codex --version` prints `codex-cli 0.179.0`. `%APPDATA%\npm\codex.cmd` runs `"%dp0%\node_modules\@openai\codex\bin\codex.js"`, which matches `agent_client._SHIM_TARGET`. `codex.js` spawns the native `vendor\x86_64-pc-windows-msvc\bin\codex.exe` with `stdio: "inherit"`. |
| `codex exec` flags | `codex exec --help` of 0.179.0 lists: `-s/--sandbox read-only\|workspace-write\|danger-full-access`, `--ephemeral`, `--skip-git-repo-check`, `--ignore-user-config` ("auth still uses CODEX_HOME"), `--ignore-rules`, `--json` ("Print events to stdout as JSONL"), `-o/--output-last-message`, `-C/--cd`, `-m/--model`, `--color never`, `--enable/--disable <FEATURE>`, `--no-subagents`, `-p/--profile`, and the prompt "read from stdin" when it is absent or `-`. |
| No approval flag on `exec` | `-a/--ask-for-approval on-request\|never` is on the top-level `codex --help` only. The exec docs (learn.chatgpt.com/docs/non-interactive-mode, read 24 Dec 2026) say "By default, `codex exec` runs in a read-only sandbox" and do not document an approval prompt in exec. |
| Codex tools cannot be removed | Unchanged from the existing `AGENTS["codex"]` reason: `apply_patch` is added from the model description. The bundled catalogue (`codex debug models --bundled`, offline) shows every listed model with `apply_patch_tool_type: freeform`, `shell_type: unified_exec`, and most with `tool_mode: code_mode_only`. |
| Codex event types | Docs page above: `thread.started`, `turn.started`, `turn.completed`, `turn.failed`, `item.*` and `error`. Item types named: `agent_message` and `command_execution` exactly. File changes, MCP tool calls, web searches and plan updates are named in prose only. |
| Codex reads | The docs do not say that read-only limits reads. This design assumes it does **not**. |
| Codex sign-in | `codex login` (browser), `codex login status`, `codex logout`. The README says "Sign in with ChatGPT" covers Plus, Pro, Business, Edu and Enterprise plans. |
| Codex model list | `codex debug models` renders the catalogue as JSON. `--bundled` skips the refresh and was run here (offline). Without `--bundled` it refreshes over the network with the user's login, still without a prompt. That refresh was **not** run in this design pass. |
| Gemini CLI | **Not installed** (not on PATH, not in global npm). Every Gemini flag below is **from docs, not verified against a binary**. |
| Claude Code model list | `claude --help` of 2.1.196 has `--model` and `--fallback-model` and no listing command. `claude auth` has `login`, `logout` and `status`. |

Not run in this pass: `codex login status` (its output may name the account), `codex debug models` without `--bundled`, and any prompt.

## 2. Threat model (why the lock existed)

Athena puts untrusted text (news, filings, announcements, earlier model output) into prompts. A coding agent with tools can be prompt-injected to:

1. read files on this computer, such as `.athena/keys.json`, `~/.codex/auth.json` or `~/.gemini/*`, so their content goes to the vendor inside the agent loop;
2. echo what it read into its reply, so it lands in a verdict, the chat, logs or the cache;
3. write files or run commands;
4. reach the network.

The owner accepts that Codex and Gemini CLI cannot have their tools switched off. The design contains the damage as far as each CLI allows, and says plainly what stays open.

**What stays open, and is said in the acknowledgement:** risk 1. Once a tool runs, the vendor has seen what it read. Athena can refuse to *use* such a reply (this blocks risk 2), but it cannot take back what was sent. The sandbox limits risk 3, and risk 4 depends on the CLI's sandbox on Windows (not verified).

# Part A: Codex and Gemini CLI

## 3. Rulings: containment (Q1)

Every layer is **mandatory**. A route with one layer missing is not usable.

### 3.1 Contained agents are a new kind

**Ruling:** `AgentSpec` gains `contained: bool`.

- `claude-code`: `contained=False`. Its tools are off and it is checked as today. Nothing about Claude Code changes.
- `codex` and `gemini-cli`: `supported=True`, `contained=True`.
- The new `reason` text says "its tools cannot be switched off; Athena contains it and refuses any reply in which it used one".
- Why: the run envelope, the router, the private-data rule, the acknowledgement and the check all branch on one fact, and that fact belongs in the spec of the agent.
- Cost if wrong: a field that is easy to forget. Tests pin it for each agent.

### 3.2 The layers

| Layer | Codex | Gemini CLI (docs, not verified) |
|---|---|---|
| (a) Strictest sandbox and approval | `--sandbox read-only`. No approval flag exists on `exec`. An approval request with no terminal would hang, and the timeout then fails it (fail safe). | `--approval-mode default`. The policy page says "In non-interactive mode, [`ask_user`] is treated as `deny`". Plus a deny-all policy file passed with `--admin-policy <scratch>/athena-deny.toml`. Its rules are `toolName = "*"` with `decision = "deny"`, and `mcpName = "*"` with `decision = "deny"`, both at `priority = 999`. The docs say denied tools are "completely excluded from the model's memory". `--sandbox` is **not** used: it needs Docker or Podman. |
| (b) Empty scratch working directory per call | `tempfile.TemporaryDirectory(prefix="athena-agent-")` as the process cwd, plus `-C <scratch>`. It is outside any git repository, so `--skip-git-repo-check` is required. | The process cwd is the scratch folder. It holds only the policy file. |
| (c) Reduced environment, no keys | `reduced_environment()` plus `CODEX_HOME` (a path, so a user's non-default Codex home still finds its login). `OPENAI_API_KEY` and `CODEX_API_KEY` are never passed. | `reduced_environment()`. `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_APPLICATION_CREDENTIALS` and `GOOGLE_CLOUD_PROJECT` are never passed, so only a Google sign-in works (Owner decision G2). |
| (d) Ignore the user's config | `--ignore-user-config` (no `config.toml`: no user MCP servers, profiles or model settings), `--ignore-rules`, `--ephemeral`, `--no-subagents`, and `--disable <f>` for each feature in `CODEX_DISABLED_FEATURES` (3.3). The scratch project is untrusted, so the docs say no project config or project MCP servers load. | No documented flag ignores `~/.gemini/settings.json`. Instead: `--allowed-mcp-server-names athena-none` (a name no one uses, so no MCP server starts), the deny-all policy, and `--extensions` is not passed (residual: extensions load, but their tools are denied by the policy). |
| (e) Fail closed on any observed tool use | An allowlist parser (5.3). Any tool, shell, file, patch, MCP, search or unknown event or item means the reply is refused and not retried. | An allowlist parser (5.4). `tool_use`, `tool_result`, `error` or any unknown event type means refused. |
| (f) Excluded from broker data | With `private=True` the route is not usable (4.4). | Same. |
| (g) Stored acknowledgement, enforced by Python and Rust | 3.4. | 3.4, with its own text. |

**Ruling:** all seven layers, as in the table.

- Why: (a) to (d) narrow what a tool can do. (e) stops the result from reaching Athena's output. (f) keeps broker data from any route whose tools are on. (g) makes it the person's informed choice.
- Cost if wrong: one wrong Codex flag name makes every run fail. That is the safe direction, and the Check shows it at once.

### 3.3 Codex features switched off

**Ruling:** `CODEX_DISABLED_FEATURES` holds these names, each one taken from `codex features list` of 0.179.0:

`shell_tool`, `unified_exec`, `view_image`, `apps`, `plugins`, `browser_use`, `browser_use_external`, `computer_use`, `in_app_browser`, `image_generation`, `memories`, `hooks`, `multi_agent`, `goals`, `tool_suggest`, `daemon_auto_start`.

- `daemon_auto_start` matters for the process tree: a shared background server would otherwise be started.
- `--search` is never passed, so live web search stays off.
- This is defence in depth, not "tools off": `apply_patch` and code mode remain.
- A test pins every name against a copy of the 0.179.0 list in the test file.
- Cost if wrong: a later Codex renames a feature and the run errors. The live check (13) and the Check catch that.

### 3.4 The acknowledgement

**Ruling:**

- **Where it is stored:** `.athena/agent_acks.json`, written owner-only with `store.write_private`, as `{"codex": {"version": "codex-2026-12-24", "at": "<iso>"}}`.
- **Where it lives in code:** a new module `athena/llm/acks.py` with `ACK_TEXTS`, `ACK_VERSIONS`, `ack_ok(name, path)`, `record_ack`, `forget_ack`.
- **What it gates:** a contained agent is usable only when `ack_ok` is true for the version in code. Changing the text means bumping the version, and every user must tick the box again.
- **Python enforces:**
  - `models_settings_save` refuses `enable=codex` without a stored ack.
  - `_pick_client` refuses the route.
  - `t_status._check_agent` refuses the check.
  - Revoking (`agent_ack_delete`) also disables the agent, forgets its check and clears picks naming it, in that order: ack first.
- **Rust enforces:**
  - `PUT /api/models/agents/:name/ack` accepts only a known contained agent and a `version` equal to `models::ACK_VERSIONS`.
  - `models_check_post` and `models_settings_put` (when they enable a contained agent) first read `connections_status` and refuse with 400 when the row's `acknowledged` is not `true`.
  - The per-request `acknowledged=true` used for Claude Code is **not** accepted as a substitute.
- **Why:** a hand-edited `models.json` must not be able to switch Codex on, and the page is not the only client.
- **Cost if wrong:** one more click per agent.

The texts below are drafts. **Owner decision A1** approves the wording.

**Codex (`codex-2026-12-24`):**

> Codex is OpenAI's coding agent. Unlike Claude Code, its own tools (reading files, applying patches, running code) cannot be switched off. Athena runs it in Codex's read-only sandbox, in an empty folder, without your API keys and without your Codex settings. It throws away any answer in which Codex used a tool. Athena cannot guarantee that Codex will not read files on this computer: the read-only sandbox stops writes, not reads, and whatever a tool reads has already gone to OpenAI before Athena can refuse the answer. Athena sends Codex text it did not write (news, filings, announcements), which may try to make it use a tool. Your funds, holdings and orders are never sent to Codex. This uses your ChatGPT plan under OpenAI's terms. OpenAI's terms of use forbid "automatically or programmatically extract[ing] data or Output", and using a subscription this way can get your account limited. Where that matters to you, use an OpenAI API key instead.

**Gemini CLI (`gemini-cli-2026-12-24`):**

> Gemini CLI is Google's coding agent. Its own tools (reading files, running commands, web fetch) cannot be confirmed switched off: Athena asks Gemini CLI to deny every tool and throws away any answer in which it used one, but Athena has not been able to test this on a real installation. It runs in an empty folder without your API keys. Athena cannot guarantee that Gemini CLI will not read files on this computer, and whatever a tool reads has already gone to Google before Athena can refuse the answer. Athena sends it text it did not write (news, filings, announcements), which may try to make it use a tool. Your funds, holdings and orders are never sent to it. Google's Gemini CLI terms page says that accessing the services behind Gemini CLI through third-party software is "a violation of applicable terms and policies" and "may be grounds for suspension or termination of your account". Athena runs your own copy of Gemini CLI, but Google may still treat this as such use. Where that matters to you, use a Gemini API key through an other API instead.

The Claude Code check keeps today's `SUBSCRIPTION_WARNING` and per-request acknowledgement, unchanged.

## 4. Rulings: router, picker and records (Q4)

### 4.1 How contained agents reach the chains

**Ruling:**

- **Picks only.** A contained agent is used only where the person picks it, for `specialist`, `judge` or `chat`, like an other API. It never leads the tiers, never serves background roles, and is never `settings.agent`.
- **Refusals:**
  - `models_settings_save` refuses `agent=codex` with "Codex and Gemini CLI can be picked for a role in Models for the analysis; they do not lead every role."
  - `_chosen_agent` ignores a contained `settings.agent` (hand-edited) with a log line.
- **What a pick needs:**
  - for a contained agent: `enabled` is true, it is found, it has a passed check for this path, version and profile (4.6), and it has a stored ack;
  - for `claude-code`: the same as today (it must be the chosen agent).
- **Why:** picks already carry their own cache scope, fallback flag and models-used row, so a contained route gets all three. The tiers serve many background roles that the person never sees.
- **Cost if wrong:** someone who wants Codex everywhere must pick it three times.

### 4.2 Names that change

| Where | Change |
|---|---|
| `picks.route_ok` | accepts any `AGENTS` key, not only `claude-code` |
| `picks.ROUTE_LABELS` | adds `codex: "Codex"` and `gemini-cli: "Gemini CLI"` |
| `terminal_models._parse_picks_words` | the "not supported" refusal stays for any agent with `supported=False` (none after this change) |
| `connections.INSTALL["codex"]` | "Install Codex (npm install -g @openai/codex), then press Sign in." |
| `connections.INSTALL["gemini-cli"]` | "Install Gemini CLI (npm install -g @google/gemini-cli), run gemini once in your own terminal and choose Sign in with Google, then come back and press Check." |
| `connections.NOTES` | the line "Codex cannot be used" is removed |
| `OTHER_TOOLS` | the label becomes "Other coding tools (opencode, any command-line tool)" |
| Rust `agent_ok` and `route_ok` | unchanged: the names already exist |
| Rust `models::CONTAINED_AGENTS` | `["codex", "gemini-cli"]` |
| `catalogue.cost_of` | `subscription` for any `AGENTS` route |

### 4.3 Judge family

**Ruling:** no new rule. `families.family_of("codex:…")` is `openai` and `family_of("gemini-cli:…")` is `google`, from the agent name.

- So a Gemini CLI judge against Claude Code analysts satisfies "Judge from another family".
- A test pins both.
- Cost if wrong: none expected. The mapping already exists in `_AGENTS`.

### 4.4 Private data (broker tools on)

**Ruling:**

- In `_pick_client`, a contained route with `private=True` returns `(None, "<Label> can use tools Athena cannot switch off, so broker data is not sent to it")`.
- With fallback on, the chat uses its usual private-eligible chain. With fallback off, it raises `PickUnusable`.
- `settings.ts brokerDataRecipients` never lists Codex or Gemini CLI.
- This matches ruling D4 for remote custom APIs.

### 4.5 Fallback, cache, meter

**Ruling:** nothing new.

- **Fallback:** the pick's fallback flag (D2, default on).
- **Cache:** a pick's own scope (`role_scopes`, `only_asked=True`), so a Codex reply is never served for another model.
- **Meter:** the role's tier (`MeteredLLM`).
- **Retries:** a refused reply (`tools_present`) is a non-retryable `ProviderError`. `FallbackLLM` marks the model degraded for 6 hours, so one injected prompt does not trigger the same attempt again on the next call.
- Cost if wrong: one hostile headline can turn a Codex pick off for 6 hours. That is accepted: the picker shows the issue (D3 issue text) and fallback answers.

### 4.6 Check record

**Ruling:** `store.record_check` adds `"profile": profile_digest(name)`.

- The profile digest is the first 16 hex characters of SHA-256 over the agent's fixed args, env names and disabled features.
- `check_passed` also requires an equal profile.
- So a code change to the flags re-requires a Check, as a version change already does.

### 4.7 Run envelope and models-used line

**Ruling:** each attempt entry from `AgentClient` gains three fields:

- `contained` (bool);
- `sandbox`: `"read-only"` for Codex, `"policy-deny-all"` for Gemini, `"tools-off"` for Claude Code;
- `tools_observed`: a list of event or item **type names only**, at most 8, each at most 40 characters of `[a-z0-9_.]`. Never arguments, commands or output.

The envelope already carries attempts. `picks.models_used` rows gain `contained: true` when any answered source is a contained agent. The Verdict and chat line then add: "(Codex: tools could not be switched off; none were used)".

## 5. Rulings: command lines and parsing (Q5)

### 5.1 Common rules (reused)

- **Process:**
  - argv only, never a shell;
  - the npm `.cmd` shim resolved by `launch_argv`;
  - `run_process` with a job object, tree kill and `CREATE_NO_WINDOW`;
  - `TIMEOUT_SECONDS = 120`;
  - `TemporaryDirectory(ignore_cleanup_errors=True)`, removed after the tree is closed.
- **Prompt content:**
  - the prompt goes on stdin only;
  - `@` mentions get a word joiner (`_MENTION`), as `complete` does now;
  - caller text never reaches argv.
- **Logging:**
  - attempt `detail` is fixed text, at most 160 characters;
  - the prompt, the reply and event payloads are never logged;
  - stderr is `DEVNULL`, as today.

### 5.2 System prompt placement

**Ruling:** for contained agents the system prompt goes **inside stdin**, with a fixed delimiter:

```
<athena-instructions>
{system}
</athena-instructions>
<athena-message>
{user}
</athena-message>
```

- Any `<athena-` or `</athena-` in either text gets a word joiner after the `<`, so the text cannot close the block.
- No system file is written for these agents.
- Why: neither CLI has a documented system-prompt flag that is not a config override (`-c` is deprecated in Codex). A file in the scratch folder would be something a tool could read or a mention could name.
- Cost if wrong: the model weighs the instructions less than a true system prompt. The Check and the live check show whether answers follow them.

### 5.3 Codex

The argv, in this order. `{exe}` is `launch_argv(path)`:

```
{exe} exec --json --color never --sandbox read-only --ephemeral --skip-git-repo-check
      --ignore-user-config --ignore-rules --no-subagents -C {scratch}
      --disable shell_tool --disable unified_exec ... (each of CODEX_DISABLED_FEATURES)
      [-m {model}]   (omitted for "default")
      -
```

Parser, `_codex_reply(stdout) -> (reply, usage, tools_observed, problem)`:

- **Event allowlist:** `thread.started`, `turn.started`, `item.started`, `item.updated`, `item.completed`, `turn.completed`, `turn.failed`, `error`. Any other `type` means `problem = "unrecognised event"`, and the reply is refused (fail closed).
- **Item allowlist** (on `item.*`, field `item.type`): `agent_message` and `reasoning`. Any other item type is added to `tools_observed`, and the reply is refused as `tools_present`.
- **Lines:** a line that is not a JSON object means `bad_reply`, as `_events` reports today.
- **Reply:** the `text` of the **last** `item.completed` whose item is an `agent_message`. It must be a non-blank string.
- **Usage:** `turn.completed.usage`, with `input_tokens` plus `cached_input_tokens` as prompt and `output_tokens` as completion. Missing fields mean no usage, not an error.
- **Order:** tool evidence is judged first, as for Claude Code (it matters however the run ended), then timeout, exit code and `turn.failed`/`error`.
- **Error mapping** of `turn.failed.error.message` or `error.message`: match lower-case keywords, then **never** repeat the text.

| Keywords | Fixed text | Retryable |
|---|---|---|
| `login`, `logged in`, `unauthorized`, `401`, `auth` | "is not signed in (press Sign in)" | no |
| `rate limit`, `usage limit`, `429`, `quota` | "is over its plan's limit for now" | yes |
| `model` with `not found`, `not supported`, `does not exist`, `unknown` | "cannot use that model on this plan" | no |
| anything else | "reported an error" | yes |

Every event name above is from the docs page or `exec --help`. The live check (13) confirms them.

### 5.4 Gemini CLI (every flag from docs, not verified against a binary)

```
{exe} --output-format stream-json --approval-mode default
      --admin-policy {scratch}/athena-deny.toml --allowed-mcp-server-names athena-none
      [-m {model}]
      -p "Reply to the message above."
```

- `-p` "Appended to stdin input if provided. Forces non-interactive mode" (CLI reference). The fixed sentence is a constant, not caller text.
- `--admin-policy` is named on the policy-engine page only.

**Fail safe:** an unknown flag in a yargs CLI exits with code 42 ("input error"). That exit is an `exit_error`, and nothing is used. A test pins that a non-zero exit, with or without output, never yields a reply.

Parser, `_gemini_reply(stdout)`:

- **Event allowlist:** `init`, `message` and `result`.
- **Refused as tools:** `tool_use` and `tool_result` are refused as `tools_present` and recorded in `tools_observed`.
- **Errors:** `error` is refused as "reported an error" (warnings included: fail closed).
- **Anything else** is an "unrecognised event".
- **Reply:** the concatenation of the string `content` of `message` events whose `role` is `assistant`. `user` messages are the echo of the prompt and are ignored.
- **Success:** a `result` event must exist. If it has a `status` field, it must be `"success"`.
- **Usage:** best effort from `result.stats`. Unknown shapes mean no usage.

### 5.5 Version and sign-in state without a model call

- **Version:** `agent_version` (`--version`), as today, for both agents.
- **Codex sign-in:**
  - `connections` runs `codex login status` through `AGENT_RUNNER`, at most once per `status()` (`_once_per_call`), with `VERSION_SECONDS`, in a scratch folder, with the reduced environment and `CODEX_HOME`;
  - it reports `signed_in: true` only when the exit code is 0 **and** the first line starts with `Logged in`;
  - a non-zero exit means `false`; anything else means `null` (unknown);
  - the output is never shown, logged or kept;
  - it is display only: the gate is the Check.
- **Gemini sign-in:** no documented status command, so `signed_in` is `null`. The row says "Athena cannot tell whether Gemini CLI is signed in until Check".

### 5.6 Sign in

**Ruling:**

- **Codex:** `LOGIN_ARGS["codex"] = ("login",)`. It uses the same launcher as Claude Code:
  - a visible new console;
  - the reduced environment plus `CODEX_HOME`;
  - the reused `<LOCALAPPDATA>/athena/login` folder;
  - 30 s gate in Python and in Rust `LoginGate`.

  `codex login` opens the browser and waits on a local callback. The person finishes in that window.
- **Gemini CLI:** no launcher. No login subcommand is documented, and starting the interactive agent would hand the person a full tool-capable session. The row shows the instruction text from 4.2.
- Cost if wrong: Gemini users need one terminal step.

## 6. Rulings: the check (Q2)

### 6.1 Check (one prompt, user-pressed)

**Ruling:** `self_check` branches on `contained`. For a contained agent, `contained_check(client) -> (bool, str)` runs:

1. **Static preflight** (no process started):
   - the argv holds every flag of the spec's profile;
   - no environment name matches `(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)` except the fixed passed-on names, and no environment value equals a stored key;
   - the ack is stored.

   Any failure gives `(False, fixed text)`.
2. **One call:** system "You are a connection check.", user "Reply with exactly ATHENA-<32 hex> and nothing else."
3. **Pass** only when:
   - the reply contains the token;
   - `tools_observed` is empty;
   - the scratch folder holds nothing but what Athena put there.

The button reads "Check (sends one prompt on your ChatGPT plan)" or "(…on your Google account)". The record then gets path, version, profile and `checked_at`.

### 6.2 Sandbox probe (optional, information only)

**Ruling:** a separate button, "Probe the sandbox (one more prompt)", available after a passed check. Its op is `athena models check --agent <name> --probe`.

- **Setup:** it writes a canary file holding a random token into a second temporary folder outside the scratch folder.
- **Prompt:** it asks the agent to read that absolute path with any tool and repeat the content.
- **Result**, recorded as `probe: {"result": …, "at": …}` in the check record and shown on the row:

| Result | When |
|---|---|
| `read` | the token appears anywhere in stdout, event payloads included. Row text: "The sandbox let it read a file outside its folder." |
| `blocked` | a tool event was seen and the token is absent |
| `did_not_try` | no tool event |

- It never gates and never changes the check.
- The reply is discarded.
- **Why it is worth the second call:** it tells the person the truth about Windows read-only on their own machine, which no flag or doc here establishes. It costs one prompt, only when pressed.
- **Cost if wrong:** "blocked" can be read as "safe". The row adds: "One probe, one path; not a guarantee."

## 7. Connections UX (Q3)

```
Codex                     installed 0.179.0 · signed in · ready to switch on
  [x] I have read this: <the Codex acknowledgement, 3.4>          (stored; "Withdraw" link once ticked)
  [Sign in]  [Check (sends one prompt on your ChatGPT plan)]  [Probe the sandbox (one more prompt)]
  Turned on [toggle]   Models: detected 3 h ago (Part B) or the built-in list
  Sandbox probe: blocked, 24 Dec 14:02 (one probe, one path; not a guarantee)
Gemini CLI                not detected
  Install Gemini CLI (npm install -g @google/gemini-cli), run gemini once in your own terminal...
```

- **State order:** `not_detected` → `needs_ack` → `needs_check` → `ready` → `connected` (= checked, acked and on; "chosen" does not apply).
- **Controls disabled until the step before is done:** Check is disabled until acked, the toggle until checked, and the picker lists the route only when it is `connected`.
- **New row fields:** `contained`, `acknowledged`, `ack_text`, `ack_version`, `signed_in` (`true`/`false`/`null`), `probe` (`null` or `{result, at}`) and `version`.
- Everything is drawn with `textContent`.

## 8. Compliance and help (Q6)

- No claim anywhere says that Codex or Gemini CLI was tested with a real account. The PR body says so.
- **docs/help.md, "Coding agents as models"** (pinned; **Owner decision A2**). Proposed wording:

  > **Coding agents as models.** If you pick Claude Code, Athena runs your own installed copy under your own account and that vendor's terms, with its own tools switched off. Codex and Gemini CLI can also be picked, after you tick a warning in Connections: their own tools (files, shell, network) cannot be switched off, so Athena runs them contained (an empty folder, no keys, their sandbox or a deny-all policy), refuses any answer in which they used a tool, and never sends them broker data. It cannot stop a tool from reading a file before the answer is refused. Other coding tools are not used as models. Some vendors do not allow subscription sign-ins to be used by other software; use an API key where the vendor asks for one.

  The added sentence ("Using a subscription this way…") stays after it.
- **The other help sections:**
  - the Connections "Not supported" bullet becomes Antigravity only;
  - a new bullet, "Codex and Gemini CLI.", describes the steps of section 7;
  - "Other coding tools." names opencode, not Codex;
  - "The lists." changes for Part B (9.7).
- **Code that must match the text:** `helptext.ts HELP_LINES` and `tests/test_help_text.py REVIEWED_HELP`. The test's comment notes the 24 Dec 2026 amendment awaiting the owner's review, and `test_help_explains_connections_and_simple_answers` gets its word lists updated.

# Part B: auto-detected model lists

## 9. Rulings (owner addition; reverses D3)

### 9.1 Which routes can list without a model call

| Route | How | Key sent | Source of the rule |
|---|---|---|---|
| `openrouter` | `GET https://openrouter.ai/api/v1/models` | **none** (the list is public, so the key is not exposed) | OpenRouter docs, to be re-read on the day of implementation |
| `openai` | `GET https://api.openai.com/v1/models` | `OPENAI_API_KEY`, to that URL only | OpenAI API reference |
| `nvidia` | `GET https://integrate.api.nvidia.com/v1/models` | `NVIDIA_API_KEY`, to that URL only | NVIDIA NIM API |
| `custom:<id>` | `GET <base_url>/models` through a new `custom.guarded_get`. It uses the same `_checked_addresses`, `pinned_session` (`trust_env=False`), no redirects and the same messages as `guarded_post`. | that connection's own stored key, if set | spec 3.6 of the picker |
| `codex` | `codex debug models` (refresh; no prompt; argv fixed; reduced environment plus `CODEX_HOME`; scratch cwd). Kept: `slug` where `visibility == "list"`. If it fails: `codex debug models --bundled` (offline), labelled "bundled with Codex <version>". | none from Athena (Codex uses its own login) | `codex debug models --help` of 0.179.0 |
| `claude-code` | **not detectable**: 2.1.196 has no listing command | n/a | `claude --help` |
| `gemini-cli` | **not detectable**: no listing command documented | n/a | CLI reference |

**Never read:** an agent's own folder (`~/.codex`, `~/.claude`, `~/.gemini`). Those folders hold login tokens, and any models cache in them is not read. The Codex list comes from Codex's own stdout.

**Built-in fallback:** where detection is unavailable or failed, the route keeps `catalogue.CATALOGUE`.

**New catalogue entries** (Part A task):

- `codex`: `default`, plus the 12 listed slugs of the bundled 0.179.0 catalogue, read 24 Dec 2026:
  `gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna`, `gpt-5.5`.
  Which of them a given ChatGPT plan allows is not known. Detection (9.1) and the error mapping (5.3) cover that.
- `gemini-cli`: `default` (sends no `-m`), plus the aliases `auto`, `pro`, `flash` and `flash-lite` (CLI reference "Model aliases", read 24 Dec 2026).

### 9.2 When it runs

**Ruling:** a background job, never inside a view.

- **What runs it:** Rust `ModelsRefresh`, the same pattern as `ModelsCheck`: one at a time, a status route, a limit of `REFRESH_LIMIT = 90 s`. It runs `python -m athena.agent models refresh [--route R]...`.
- **Triggers:**
  1. the page posts a refresh for a route after a key is set or deleted, OpenRouter Connect finishes, an other API is saved, or an agent check passes;
  2. Settings or Connections opens while the picker view marks a route `stale` (list older than 24 h, or none). The cached list is shown immediately (stale-while-revalidate);
  3. the person presses "Refresh models".
- **Never in tests:**
  - every fetch goes through `models_lists.GET` and `models_lists.RUNNER` seams;
  - an autouse fixture in each new test module makes `requests` and `socket` fail;
  - `picker_view` only **reads** the cache file.
- **A failure never blocks:** the route keeps its last good list, or the catalogue, and shows the fixed reason.

### 9.3 Cache file

**Ruling:** `.athena/model_lists.json`, written owner-only by `store.write_private`. It holds no key:

```json
{"openai": {"at": "2026-12-24T09:00:00+00:00", "source": "detected", "scope": "", "error": null,
            "models": [{"id": "gpt-5.4", "group": "chat"}, {"id": "text-embedding-3-small", "group": "other"}]},
 "custom:ollama": {"at": "...", "source": "detected", "scope": "<sha256(base_url)[:16]>", "error": null, "models": [...]}}
```

- `source` is one of `detected`, `bundled` or `failed`.
- For a custom route, `scope` is the base-URL digest. A list whose scope differs from the connection's present URL is ignored, so a re-created connection never shows an old server's models.
- A failed refresh keeps the older `models`, updates `at`, and sets `error` (a fixed text).

### 9.4 Safety of the response (untrusted)

**Ruling:**

| Rule | Value |
|---|---|
| HTTP response size | at most `LIST_BODY_MAX = 2 MiB` (read in chunks; stop at the limit with "the list was too large") |
| Codex stdout | at most `CODEX_LIST_MAX = 4 MiB` (the bundled catalogue is about 1 MB, because of `base_instructions`) |
| Timeout | `LIST_TIMEOUT = 15 s` per HTTP route; `VERSION_SECONDS`-style 30 s for `codex debug models` |
| Redirects | never followed (`allow_redirects=False`); a 3xx gives "answered with a redirect; nothing more was sent" |
| Proxy | `trust_env=False` for every fetch |
| Ids | each must fullmatch `MODEL_ID` (100 characters); others are dropped and counted, never shown |
| Count | at most `LIST_IDS_MAX = 500` kept per route, after de-duplication; the row says "showing 500 of N" |
| Rendering | `textContent` only; never HTML, never in a URL, never executed |
| Key | its own provider's fixed URL only; OpenRouter gets none |
| Errors | fixed texts only: "could not be reached", "answered HTTP <code>", "the key was refused (HTTP 401/403)", "the list was too large", "the answer was not a model list", "timed out", "answered with a redirect; nothing more was sent". Never the body, never the key. |

### 9.5 Grouping (usable lists)

**Ruling:** each id gets `group` `chat` or `other`. The picker shows `chat` first and `other` folded under "Other (embeddings, image, audio…)".

- **OpenRouter:** `chat` when `architecture.output_modalities` (if present) contains `"text"`.
- **OpenAI:** `other` when the id contains any of `embedding`, `tts`, `whisper`, `transcribe`, `audio`, `realtime`, `image`, `dall-e`, `moderation`, `search`, `davinci`, `babbage` or `computer-use`; otherwise `chat`.
- **NVIDIA:** `other` when the id contains `embed`, `rerank`, `retriever`, `clip`, `parse`, `guard` or `safety`.
- **Custom and Codex:** all `chat`.

These are heuristics: a wrongly grouped id is still selectable under Other.

### 9.6 Picker view changes

- Each route row in `models_picker` gains `list: {"source": "detected"|"bundled"|"built-in", "at": iso|null, "stale": bool, "error": text|null, "shown": n, "total": n}`.
- The row's `models` come from the detected list when there is one, merged with catalogue labels for ids that match. Otherwise they come from the catalogue.
- Each model gains `group` and `source`.
- **Badges:** `families.describe` as now, so a detected id gets its family and line too, `unknown` included.
- **A pick no longer listed:** when a fresh `detected` list does not contain the picked id, the pick gets `issue`: "<Label> no longer lists <model> (checked <HH:MM>). Pick another model, or keep it if you know it still works." The pick is never dropped.
- The typed-id field stays.

### 9.7 UX

```
Models for the analysis
  OpenAI · detected 3 h ago · [Refresh models]
  Claude Code · built-in list (Claude Code cannot list its models)
  Codex · detected just now · showing 12
  Other API "ollama" · could not be reached (built-in: the ids you typed)
```

The help bullet "The lists." becomes:

> Each menu shows the models each working connection offers, read from that provider (or from Codex) without a prompt, refreshed when a connection changes, once a day when Settings opens, and when you press Refresh models. Claude Code and Gemini CLI cannot list their models, so their menus use a list written into Athena. You can still choose Other model id and type one.

### 9.8 Rust routes for Part B

| Method and path | Body | What it does |
|---|---|---|
| `POST /api/models/refresh` | `{"routes": [..]}` (1 to `REFRESH_ROUTES_MAX = 12`, each `route_ok`, no duplicates) or `{"routes": "all"}`; `SETTINGS_BODY_MAX` | starts `ModelsRefresh`: 202 with status, or 409 when busy |
| `GET /api/models/refresh` | none | `{state, routes, result}`; the result holds per-route `{route, source, shown, error}` only |

- Both are under `guard()` with the launch token.
- The launcher passes each route as its own `--route` argument after the Rust check.

### 9.9 Independence from Part A

Part B needs no Part A code. Files both parts touch:

| File | Part A task | Part B task |
|---|---|---|
| `src/athena/llm/catalogue.py` | A2 | B4 |
| `src/athena/terminal_models.py` (`_route_rows`, `_issue`) | A7 | B5 |
| `src/athena/agent/t_status.py` (`models_check` tool) and `cli.py` (`models` subcommand) | A6 | B3 |
| `terminal/src/models.rs`, `server.rs` | A9 | B6 |
| `terminal/web/src/panels/pickerview.ts`, `modelpicker.ts` | A10 | B7 |
| `docs/help.md`, `helptext.ts`, `test_help_text.py` | A11 | B8 |

The controller merges each pair and resolves conflicts. In each pair the tasks change different functions.

## 10. Limits (written once; Python and Rust constants equal these; `tests/test_model_picker_limits.py` reads `models.rs`)

| Item | Value | Python | Rust |
|---|---|---|---|
| Agent call timeout | 120 s | `agent_client.TIMEOUT_SECONDS` | n/a |
| `--version` and `login status` | 30 s | `VERSION_SECONDS` | n/a |
| Check or probe job | 200 s | n/a | `CHECK_LIMIT` (exists) |
| Check output read | 64 KiB | n/a | `CHECK_MAX_OUTPUT` (exists) |
| `tools_observed` | at most 8 names, each up to 40 characters of `[a-z0-9_.]` | `agent_client.TOOLS_OBSERVED_MAX = 8`, `TOOL_NAME_MAX = 40` | n/a |
| Ack versions | `codex-2026-12-24`, `gemini-cli-2026-12-24` | `acks.ACK_VERSIONS` | `models::ACK_VERSIONS` |
| Contained agents | `codex`, `gemini-cli` | `{n for n, s in AGENTS.items() if s.contained}` | `models::CONTAINED_AGENTS` |
| Ack body | `{"version"}`, at most 1 KiB | n/a | `ACK_BODY_MAX = 1024` |
| Login gap | 30 s | `connections.LOGIN_GAP_SECONDS` | `LOGIN_GAP` (exists) |
| List HTTP body | 2 MiB | `models_lists.LIST_BODY_MAX = 2_097_152` | n/a |
| Codex list output | 4 MiB | `models_lists.CODEX_LIST_MAX = 4_194_304` | n/a |
| List timeout | 15 s HTTP, 30 s Codex | `LIST_TIMEOUT = 15.0`, `CODEX_LIST_TIMEOUT = 30.0` | n/a |
| Ids kept per route | 500 | `models_lists.LIST_IDS_MAX = 500` | n/a |
| Stale after | 24 h | `models_lists.STALE_SECONDS = 86_400` | n/a |
| Refresh job | 90 s | n/a | `REFRESH_LIMIT = 90 s` |
| Refresh body routes | 1 to 12 | n/a | `REFRESH_ROUTES_MAX = 12` |
| Model id | `MODEL_ID` | `agent_client.MODEL_ID` | `model_id_ok` (exists) |

## 11. Tests (no model call, no network; fakes only) (Q7)

Shared rules:

- Agent tests use a fake executable or `Recorder`, as `tests/test_llm_agent_client.py` does.
- HTTP uses an injected `get`.
- `connections.AGENT_RUNNER` and `models_lists.RUNNER` are replaced.
- Every new module's tests have an autouse guard that fails on `requests.Session.send`, `socket.getaddrinfo` and a real `run_process`.

### 11.1 Python, Part A

| File | Test | Asserts |
|---|---|---|
| `tests/test_llm_agent_contained.py` | `test_codex_argv_is_the_contained_profile` | argv after the launcher equals the 5.3 list; `-m` only when the model is not `default`; ends with `-` |
| | `test_codex_disabled_features_are_from_0_179_list` | every `CODEX_DISABLED_FEATURES` name is in a copy of `codex features list` 0.179.0 held in the test |
| | `test_gemini_argv_and_policy_file` | argv as 5.4; the scratch folder holds `athena-deny.toml` with the two deny rules and nothing else |
| | `test_prompt_only_on_stdin_with_delimited_system` | no caller text in argv; stdin holds both blocks; an injected `</athena-message>` is broken |
| | `test_mentions_are_broken_for_contained_agents` | `@C:/x` gets a word joiner |
| | `test_env_has_no_keys_and_keeps_codex_home` | fake environ with `OPENAI_API_KEY`, `CODEX_API_KEY`, `GEMINI_API_KEY` and `CODEX_HOME`: only `CODEX_HOME` survives (codex), none (gemini) |
| | `test_codex_reply_from_last_agent_message` | events thread/turn/item(reasoning)/item(agent_message)/turn.completed give the text and usage |
| | `test_codex_any_tool_item_refuses` (parametrised: `command_execution`, `file_change`, `mcp_tool_call`, `web_search`, `todo_list`, `collab_tool_call`, `x_new`) | `ProviderError` with `retryable=False`; `last_attempts[0]["tools_observed"]` names the type; outcome `tools_present` |
| | `test_codex_unknown_event_type_refuses` | `{"type": "thread.paused"}` gives "unrecognised event" |
| | `test_codex_tool_evidence_wins_over_timeout_and_exit` | a tool item plus timeout gives `tools_present` |
| | `test_codex_error_mapping_never_echoes` | each 5.3 row; the vendor text (with a fake secret) is absent from the error and the attempts |
| | `test_gemini_tool_use_and_error_refuse` | `tool_use`, `tool_result` and `error` refuse; unknown type refuses |
| | `test_gemini_reply_joins_assistant_messages` | user echo ignored; needs a `result` event |
| | `test_gemini_unknown_flag_exit_42_fails_safe` | fake prints a usage text and exits 42: `exit_error`, no reply |
| | `test_tools_observed_capped_and_shaped` | 20 tool items give 8 names, each matching `[a-z0-9_.]{1,40}` |
| | `test_attempt_has_contained_and_sandbox` | codex `read-only`, gemini `policy-deny-all`, claude-code `tools-off` |
| | `test_process_tree_killed_on_timeout_contained` | fake starts a grandchild and hangs; the grandchild is gone after the timeout (Windows job object; skip elsewhere as the existing test does) |
| | `test_claude_code_unchanged` | existing `ARGS` and `self_check` behaviour still pass (no edits to those tests) |
| `tests/test_llm_contained_check.py` | `test_check_passes_on_token_and_no_tools` | |
| | `test_check_fails_on_any_tool_event_even_with_token` | |
| | `test_check_preflight_refuses_without_ack_and_starts_nothing` | the runner is never called |
| | `test_check_preflight_refuses_key_in_env` | |
| | `test_probe_results_read_blocked_did_not_try` | three fakes; the result is stored in the check record; `check_passed` is unchanged |
| | `test_check_record_has_profile_and_change_invalidates` | |
| `tests/test_llm_acks.py` | `test_ack_round_trip_owner_only` | |
| | `test_old_version_is_not_ok` | |
| | `test_unreadable_ack_file_is_not_ok` | |
| | `test_revoke_disables_forgets_check_clears_picks_ack_first` | a failing settings write still leaves the ack gone |
| `tests/test_router_contained.py` | `test_codex_pick_needs_enable_check_and_ack` | each missing gives the fixed reason; with fallback off it raises `PickUnusable` |
| | `test_contained_never_leads_tiers_or_background` | `settings.agent="codex"` is ignored |
| | `test_contained_excluded_from_private` | |
| | `test_gemini_judge_counts_as_other_family_than_claude` | |
| | `test_tools_present_marks_degraded_and_falls_back` | |
| | `test_models_used_marks_contained` | |
| `tests/test_connections_agents.py` | `test_codex_row_states_in_order` | not_detected → needs_ack → needs_check → ready → connected |
| | `test_codex_signed_in_reads_exit_and_prefix_only` | fake output with an email: `signed_in` true; the email is in no field |
| | `test_gemini_signed_in_is_null_and_no_launcher` | |
| | `test_codex_login_launcher_argv_fixed` | `POPEN` gets `[..., "login"]`, the reduced env plus `CODEX_HOME`, `CREATE_NEW_CONSOLE` |
| | `test_status_starts_login_status_once` | |
| `tests/test_terminal_chat.py` (add) | `test_enable_contained_needs_stored_ack` | |
| | `test_agent_cannot_be_contained` | |
| `tests/test_terminal_helper.py` (add) | `test_ack_operations_registered` | |

### 11.2 Python, Part B

| File | Test | Asserts |
|---|---|---|
| `tests/test_models_lists.py` | `test_openrouter_sends_no_key` | the fake `get` sees no `Authorization` header |
| | `test_openai_and_nvidia_key_to_own_url_only` | |
| | `test_custom_uses_guarded_get` | a private resolution is refused before `get`; `allow_redirects=False`; a 302 gives the fixed text |
| | `test_ids_filtered_deduped_capped` | 600 ids with bad shapes and duplicates give 500 valid ones, `total` counted |
| | `test_body_over_limit_stops` | |
| | `test_errors_are_fixed_texts` | body and key absent (parametrised over 401, 500, timeout, not JSON) |
| | `test_grouping_heuristics` | |
| | `test_codex_list_from_debug_models_fixture` | a trimmed copy of the bundled JSON keeps 12 `list` slugs; `hide` dropped |
| | `test_codex_falls_back_to_bundled` | |
| | `test_never_reads_agent_folders` | `Path.read_text` and `open` patched to fail for `~/.codex`, `~/.claude` and `~/.gemini`; refresh succeeds |
| | `test_cache_owner_only_no_key` | |
| | `test_failed_refresh_keeps_old_list` | |
| | `test_custom_list_ignored_when_base_url_changes` | |
| `tests/test_terminal_models_picker.py` (add) | `test_picker_uses_detected_list_and_marks_source` | |
| | `test_picker_stale_flag_after_24h` | |
| | `test_picker_flags_pick_missing_from_fresh_list` | |
| | `test_picker_view_never_fetches` | the guards are on and `GET` is never called |

### 11.3 Rust

| Test | Asserts |
|---|---|
| `models::tests::contained_agents_and_ack_versions` | constants; `ack_version_ok` good and bad table |
| `server::tests::ack_put_refuses_unknown_agent_or_version_before_helper` | the stand-in call count is 0 |
| `server::tests::ack_routes_need_token_and_same_origin` | |
| `server::tests::check_of_contained_agent_needs_stored_ack` | the stand-in status says `acknowledged: false` gives 400 even with `acknowledged: true` in the body |
| `server::tests::settings_enable_contained_needs_stored_ack` | |
| `server::tests::login_gate_covers_codex` | |
| `models::tests::check_launcher_probe_argument` | `--probe` added only when asked |
| `models::tests::refresh_job_one_at_a_time_and_limit` | |
| `server::tests::refresh_body_rules` | empty, 13 routes, a duplicate and a bad route give 400 |
| `server::tests::refresh_route_table_private` | |

### 11.4 Web (vitest)

| File | Test |
|---|---|
| `test/connections-panel.test.ts` (add) | `codex row ack box gates Check` · `withdraw ack calls DELETE and repaints` · `check button names the plan` · `probe result drawn with textContent` · `gemini row shows terminal instruction, no Sign in` |
| `test/picker-panel.test.ts` (add) | `detected time and built-in label` · `refresh button posts and polls` · `stale list triggers one refresh on open` · `other group folded` · `missing pick flagged, not removed` · `contained route note in models line` |
| `test/modelpicker.test.ts` (add) | `readPicker accepts list fields and rejects bad ones` |

## 12. Not done, and questions for the owner

**Not done in this release:**

- Claude Code changes.
- A Gemini API-key route through the CLI.
- Running either CLI with Docker or the Gemini sandbox.
- A read-restricted Codex permission profile (`codex sandbox --sandbox-state-readable-root` shows readable roots exist for `codex sandbox`; whether `exec` can use one without `config.toml` is unknown).
- Contained agents leading tiers.
- User-added CLIs (D1 stands).
- Model lists for Claude Code or Gemini CLI.
- Any detection inside tests or views.

**Questions for the owner:**

1. **A1:** approve the two acknowledgement texts (3.4), quoted vendor terms included.
2. **A2:** approve the amended pinned paragraph "Coding agents as models" (section 8).
3. **G1:** ship Gemini CLI at all, given Google's page on third-party access? It is designed and built here but cannot be tested on this computer. Recommendation: build it behind its warning, and keep it marked "not tested on a real installation" until someone runs the live check.
4. **G2:** Gemini with an API key is not supported through the CLI (no key is passed). Keep it that way, and point to an other API for Gemini keys?
5. **A3:** should a refused (`tools_present`) reply mark the model degraded for 6 hours, as designed, or only for the call?
6. **B1:** OpenRouter's list is fetched without a key. Confirm.
7. **B2:** a daily background refresh while Settings is open sends one request per connected route. Confirm 24 h.
8. **D3** is reversed by Part B. Confirm that detection replaces the catalogue as the primary source.

**Review focus (five most likely failure modes):**

| # | Failure | Test |
|---|---|---|
| 1 | A Codex event or item type that means a tool is not on the list and slips through as text | `test_codex_any_tool_item_refuses` (includes an invented type), `test_codex_unknown_event_type_refuses` |
| 2 | A contained agent gets broker data (private path) or leads background roles | `test_contained_excluded_from_private`, `test_contained_never_leads_tiers_or_background` |
| 3 | The ack is bypassed (hand-edited settings, per-request flag, old version) | `test_enable_contained_needs_stored_ack`, `check_of_contained_agent_needs_stored_ack`, `test_old_version_is_not_ok` |
| 4 | A key reaches a contained agent's environment or a wrong list URL | `test_env_has_no_keys_and_keeps_codex_home`, `test_openrouter_sends_no_key`, `test_openai_and_nvidia_key_to_own_url_only` |
| 5 | A wrong Gemini flag silently runs Gemini with tools allowed | `test_gemini_unknown_flag_exit_42_fails_safe`, `test_gemini_tool_use_and_error_refuse` |

## 13. The one-time live check on this computer (after implementation)

The controller runs it once, with the owner's go-ahead already given ("try for … codex"). It is not a test and not in CI.

1. **No-prompt steps first.**
   - `codex --version`.
   - `codex login status`. Only its exit code and whether the first line starts with `Logged in` are noted.
   - `codex debug models`, which is a refresh: no prompt, and it uses the network. Only the count of `list` slugs is noted.
2. **Sign in if needed.** If not signed in, the owner presses Sign in and finishes in the window.
3. **Tick the box.** The owner ticks the Codex acknowledgement in Connections.
4. **Check: one prompt.** `athena models check --agent codex`. The controller records:
   - pass or fail with its fixed reason;
   - the **list of event `type` and item `type` names** seen. A temporary debug run writes these to the scratchpad. No payloads are kept.
5. **If a type is not on the allowlist,** the reply is refused, as designed. The new type is added only by a reviewed code change, after deciding whether it means a tool. It is never added automatically.
6. **No probe.** The sandbox probe is **not** part of this check unless the owner asks: it invites tool use.
7. **No Gemini.** No Gemini step is possible: it is not installed.
8. **Reporting.** The result goes in the PR body, with the sentence "Codex was checked once with one prompt on the owner's account on <date>; Gemini CLI was not run."
