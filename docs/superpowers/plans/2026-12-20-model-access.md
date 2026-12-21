# Model access Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Users reach models with an API key or with an installed coding agent, and can ask that the judge come from another model family.

**Architecture:** Agent providers are a second kind of client beside `OpenAICompatibleClient`, with the same `complete`/`name` surface, so `FallbackLLM`, the meter and the cache work unchanged. A local settings file and key store sit under `.athena/` and are read by `build_router`. Without them behaviour is today's.

**Tech Stack:** Python 3.11+, `subprocess` (no shell), pytest with fake executables.

**Spec:** `docs/superpowers/specs/2026-12-18-dashboard-chat-portfolio-design.md`, sections 1 and "Decisions after the builder check", plus "Decision after the compliance review".

## Global Constraints

- Tests and CI never call a model or a real agent CLI.
- Environment files are off limits. Keys from the dashboard go to `.athena/keys.json`, never an environment file.
- A key is never returned, logged or put on a command line.
- Agent providers: prompt on standard input, no shell, empty scratch working directory, time limit 120 s, reduced environment, tools off. A CLI that cannot be locked down is "not supported".
- Agent providers are off until the user turns them on, with the warning: "Using a subscription this way may breach the vendor's terms and can get your account limited."
- `judge_other_family` is off by default. Without `.athena/models.json`, routing is exactly today's.
- Each change updates `ci/expected-counts.json` with the reason.

## Review Focus

- A corrupt, empty or hand-edited `models.json` or `keys.json`: clear message, today's defaults, no crash and no key in the message.
- An agent CLI that is missing, not signed in, hangs, or prints a banner around its JSON: a `ProviderError`, so the chain moves on.
- A prompt containing quotes, newlines or non-ASCII (rupee sign) reaching the CLI intact on Windows (`.cmd` shims).
- A timeout leaving child processes running.
- A cached reply hiding which family answered (`cache (<model>)` must still give the right family).

---

### Task 1: Model families

**Files:** Create `src/athena/llm/families.py`; Test `tests/test_llm_families.py`

**Interfaces:** Produces `family_of(source: str) -> str` returning `anthropic | openai | google | nvidia | meta | unknown`. Accepts `provider:model`, a bare model id, `cache (<source>)`, and agent names `claude-code`, `codex`, `gemini-cli`. Family follows the model id, not the provider (`nvidia:openai/gpt-oss-20b` is `openai`).

- [ ] Failing tests: every entry of `router.TIERS` maps to a family other than `unknown`; the four examples above; `""` is `unknown`.
- [ ] Implement; run; commit `feat(llm): model families`.

### Task 2: Settings file and key store

**Files:** Create `src/athena/llm/store.py`; Test `tests/test_llm_store.py`

**Interfaces:** Produces
`@dataclass(frozen=True) class ModelSettings: enabled: dict[str, bool]; order: tuple[str, ...]; agent: str | None; judge_other_family: bool; problem: str = ""`
`load_settings(path: Path = SETTINGS_PATH) -> ModelSettings | None` (None when there is no file)
`save_settings(settings: ModelSettings, path: Path = SETTINGS_PATH) -> None`
`read_stored_key(name: str, path: Path = KEYS_PATH) -> str`, `set_key(name: str, value: str, path=KEYS_PATH)`, `delete_key(name: str, path=KEYS_PATH)`, `key_status(env_file, environ) -> dict[str, bool]`
`name` is one of the three `ProviderSpec.key_name` values; anything else raises `ValueError`. Paths are under the project root's `.athena/`. Writes are atomic; `keys.json` is created owner-only where the OS allows.

- [ ] Failing tests: round trip; no file gives None; corrupt file gives defaults with `problem` set and no file content in it; unknown key name refused; `repr` of anything returned by `key_status` holds no key value.
- [ ] Implement; run; commit `feat(llm): model settings and local key store`.

### Task 3: Agent providers

**Files:** Create `src/athena/llm/agent_client.py`; Test `tests/test_llm_agent_client.py`

**Interfaces:** Produces `class AgentClient` with `provider`, `model`, `name`, `complete(system, user) -> str`, `last_usage`, `last_attempts` (same entry shape as `OpenAICompatibleClient`); `AGENTS: dict[str, AgentSpec]` for `claude-code`, `codex`, `gemini-cli`; `find_agent(name, path: str | None = None) -> str | None`; `self_check(client) -> tuple[bool, str]` (asks the agent to call a tool; False with the reason if it can).

Command lines are not fixed here: read each installed CLI's `--help` and current vendor documentation, turn off tools, MCP servers, hooks, memory and user config, and record the flags and their source in the module docstring. An agent whose tools cannot be turned off gets `supported=False` with the reason. Do not send a prompt to a real agent while doing this.

- [ ] Failing tests with a fake executable (a Python script): exact argv and environment; prompt arrives on stdin intact (quotes, newlines, `₹`); only the reply text is returned from the agent's JSON; non-zero exit, timeout, missing command, unparsable output each raise `ProviderError` with the right `retryable`; a timeout kills the whole process tree; an unsupported agent raises before starting a process; `self_check` is False for a fake that calls a tool.
- [ ] Implement; run; commit `feat(llm): coding agents as model providers`.

### Task 4: Router reads the settings

**Files:** Modify `src/athena/llm/router.py`; Test `tests/test_llm_store_routing.py`

**Interfaces:** Consumes Tasks 2 and 3. `build_router(..., settings_path: Path | str | None = SETTINGS_PATH, keys_path: Path | str | None = KEYS_PATH, agent_runner=None)`. Key lookup: environment settings first, then the key store. Disabled providers are skipped; `order` reorders providers within each tier; a chosen, switched-on agent is put first in every tier. The "no provider" error names both routes.

- [ ] Failing tests: no settings file gives the same client names per tier as before; stored key used when the environment has none; disabled provider absent; agent first; agent only (no keys) still builds every tier.
- [ ] Implement; run; commit `feat(llm): router reads model settings`.

### Task 5: Judge from another family

**Files:** Modify `src/athena/llm/router.py`, `src/athena/verdicts/cli.py`, `src/athena/verdicts/runner.py`; Test `tests/test_judge_family.py`

**Interfaces:** Consumes `family_of`. `FallbackLLM.complete` is unchanged; add `FallbackLLM.avoiding(family: str) -> FallbackLLM` (other families first, same order within each group, shared health) and `StaticRouter.judge_client(analyst_source: str) -> tuple[LLMClient, str]` returning the client and `"other"`, `"same"` or `"off"`. The stored council judge entry gains `provider`, `model`, `family`, `family_differs`. The judge tier gains one free non-NVIDIA OpenRouter model, chosen from OpenRouter's public model list on the day, with the date in a comment.

The analyst family is the family of the model that served the specialists, known only after they run, so the judge client is chosen when the council is convened, not when the runner is built.

- [ ] Failing tests with fake clients: off leaves order and client unchanged; on with an `nvidia` analyst puts a non-NVIDIA judge first; no other family falls back to the normal order and records `same`; a cached analyst source still yields its family; the record fields are stored and the CLI prints "judge family same as analysts" when it applies.
- [ ] Implement; run; commit `feat(llm): judge from another model family`.

### Task 6: Status and command line

**Files:** Modify `src/athena/agent/t_status.py`, `src/athena/agent/tools.py` (register), `docs/agents.md`; Test `tests/test_agent_ops.py`

**Interfaces:** Tool `models_status` (read-only): providers with key set or not set, enabled, order, agents found or not and supported or not with reason, `judge_other_family`, last answering model. No tool writes keys: keys are entered in the dashboard only.

- [ ] Failing tests: fields present; no key value anywhere in the JSON.
- [ ] Implement; run full Python suite; update `ci/expected-counts.json`; commit `feat(agent): models status`.
