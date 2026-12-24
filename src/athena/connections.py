"""What the Connections view shows: each model provider and coding agent with its state, the models usable now, honest
notes, and the broker guide.

Nothing here starts a model, an agent, a login or a network call, except that a coding agent with a record of a passed
check is asked for ``--version`` (``store.check_passed``), through the ``AGENT_RUNNER`` seam. A key or a broker setting
is reported as set or not set, never its value.

Provider states: ``connected`` (key set and switched on), ``off`` (key set, switched off), ``needs_key``.
Agent states: ``not_supported``, ``not_detected`` (the command is not on PATH), ``needs_check`` (installed, no passed
check), ``ready`` (checked, not switched on or not chosen), ``connected`` (checked, switched on and chosen).
"""
from __future__ import annotations

import contextlib
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from athena.agent.envelope import dumps, fail, ok
from athena.agent.t_status import SUBSCRIPTION_WARNING
from athena.brokers import safety
from athena.brokers.registry import BROKERS
from athena.chat.history import SETTINGS_PATH as CHAT_SETTINGS_PATH
from athena.chat.history import load_chat_settings
from athena.contracts import AthenaError
from athena.llm import store
from athena.llm.agent_client import AGENTS, find_agent, launch_argv, reduced_environment, run_process
from athena.llm.envfile import DEFAULT_ENV_FILE as ENV_FILE
from athena.llm.envfile import PROJECT_ROOT
from athena.llm.families import badge_dict, describe
from athena.llm.router import PROVIDERS, TIERS, build_router, provider_order
from athena.llm.store import CHECKS_PATH, KEYS_PATH, SETTINGS_PATH, ModelSettings, check_passed, key_status, load_settings

LIMITS_PATH = PROJECT_ROOT / safety.LIMITS_PATH  # seam: the owner's broker limits, read only; anchored, not relative to the working directory
ENVIRON: dict[str, str] | None = None  # seam: None reads the process environment
AGENT_RUNNER = run_process  # seam: the only thing that starts an agent (for --version)

LABELS = {"openrouter": "OpenRouter", "openai": "OpenAI", "nvidia": "NVIDIA"}
AGENT_LABELS = {"claude-code": "Claude Code", "codex": "Codex", "gemini-cli": "Gemini CLI"}
CONNECT = {"openrouter": ["oauth", "key"], "openai": ["key"], "nvidia": ["key"]}

INSTALL: dict[str, str] = {
    "claude-code": "Install Claude Code (npm install -g @anthropic-ai/claude-code, see docs.anthropic.com/claude-code), then press Sign in.",
    "codex": "Athena cannot use Codex as a model, so there is nothing to install.",
    "gemini-cli": "Athena does not support Gemini CLI as a model yet, so there is nothing to install.",
}
KEY_HINTS: dict[str, str] = {
    "openrouter": "Press Connect to sign in at openrouter.ai, or create a key at openrouter.ai/keys and paste it here.",
    "openai": "Create a key at platform.openai.com/api-keys. It is billed per use and is separate from a ChatGPT subscription.",
    "nvidia": "Create a key at build.nvidia.com (open a model and choose Get API Key).",
}
CREATE_NEW_CONSOLE = 0x00000010
# Checked 24 Dec 2026 with Claude Code 2.1.196: `claude auth --help` lists the subcommands login, logout and status, so
# `claude auth login` exists. The sign-in is the vendor's own: Athena never reads a token.
LOGIN_ARGS: dict[str, tuple[str, ...]] = {"claude-code": ("auth", "login")}
LOGIN_GAP_SECONDS = 30.0
LOGIN_DIR_NAME = "login"  # one scratch folder under <per-user folder>/athena for every sign-in, reused
NO_SIGN_IN = "this agent cannot be signed in from here"
POPEN: Callable[..., Any] = subprocess.Popen  # seam: the only thing that starts a login (tests replace it)
CLOCK: Callable[[], float] = time.monotonic  # seam: the clock the 30 second limit reads
_LAST_LAUNCH: dict[str, float] = {}
OTHERS: tuple[dict[str, str], ...] = (
    {
        "name": "antigravity",
        "label": "Google Antigravity",
        "state": "not_supported",
        "reason": "an IDE, not a command-line agent Athena can run as a model. You can use Athena from Antigravity by adding "
                  "Athena's MCP server, if your Antigravity version supports MCP servers (docs/agents.md).",
    },
)
CUSTOM_TOOLS_NOTE = (
    "Not supported: Athena cannot check that such a tool's own tools (files, shell, network) are switched off. "
    "Use that vendor's API as an other API (OpenAI-compatible) instead, or use Athena from that tool through MCP (docs/agents.md)."
)
OTHER_TOOLS: dict[str, str] = {
    "name": "other-tools",
    "label": "Other coding tools (Codex, opencode, any command-line tool)",
    "state": "not_supported",
    "reason": CUSTOM_TOOLS_NOTE,
}
NOTES: tuple[str, ...] = (
    "Signing in with a Gmail or Google account connects OpenRouter only. A ChatGPT, Gemini or Google One subscription "
    "cannot be connected from this app: those vendors offer no sign-in for other apps.",
    "Codex cannot be used: its apply_patch tool cannot be switched off.",
)
BROKER_STEPS: tuple[str, ...] = (
    "1. Put the settings named below in your local settings file (this page never asks for them).",
    "2. In .athena/broker.json set broker to the broker's key; a person edits that file, the page does not.",
    "3. Press Refresh. Orders stay paper unless a person turns on live mode at a console.",
)


def _provider_models(name: str) -> list[dict[str, str]]:
    """The models the tiers name for ``name``, each once, with its line and company."""
    seen: dict[str, dict[str, str]] = {}
    for entries in TIERS.values():
        for provider, model in entries:
            if provider == name and model not in seen:
                badge = describe(f"{provider}:{model}")
                seen[model] = {"model": model, "line": badge.line, "family": badge.family, "family_name": badge.family_name}
    return list(seen.values())


def _key_states() -> tuple[dict[str, bool], str | None]:
    """Which keys are set and, when the key store or settings file cannot be read, a fixed note (and no key counted as set)."""
    try:
        return key_status(ENV_FILE, ENVIRON, KEYS_PATH), None
    except (ValueError, OSError):  # one damaged file must not fail the whole page; its text may hold a key, so it is not repeated
        return {}, "a key or settings file cannot be read, so no provider is shown as connected"


def _providers(settings: ModelSettings, keys: dict[str, bool]) -> list[dict[str, Any]]:
    rows = []
    for name in provider_order(settings.order):
        if not keys.get(PROVIDERS[name].key_name):
            state = "needs_key"
        elif settings.enabled.get(name, True):
            state = "connected"
        else:
            state = "off"
        rows.append({
            "name": name, "label": LABELS[name], "state": state, "connect": list(CONNECT[name]), "key_hint": KEY_HINTS[name],
            "models": _provider_models(name) if state == "connected" else [],
        })
    return rows


def _agent_row(name: str, settings: ModelSettings, runner: Callable[..., Any] = AGENT_RUNNER) -> dict[str, Any]:
    spec, path = AGENTS[name], find_agent(name)
    enabled, chosen = settings.enabled.get(name) is True, settings.agent == name
    state = "not_supported"
    if spec.supported:
        if path is None:
            state = "not_detected"
        elif not check_passed(name, path, CHECKS_PATH, runner):
            state = "needs_check"
        else:
            state = "connected" if enabled and chosen else "ready"
    badge = describe(name)
    return {
        "name": name, "label": AGENT_LABELS.get(name, name), "state": state, "reason": spec.reason,
        "install": INSTALL.get(name, "") if state in ("not_detected", "not_supported") else "",
        "found": path is not None, "supported": spec.supported, "enabled": enabled, "chosen": chosen,
        "can_sign_in": spec.supported and name in LOGIN_ARGS,
        "models": [{"model": "default", "line": badge.line, "family": badge.family, "family_name": badge.family_name}] if state == "connected" else [],
    }


def _chat_model(runner: Callable[..., Any] = AGENT_RUNNER) -> dict[str, str] | None:
    """The first model the chat would ask, as ``t_status._judge_note`` builds the router: no model call. None when no model is set up."""
    chat, _ = load_chat_settings(CHAT_SETTINGS_PATH)
    try:
        router = build_router(env_file=ENV_FILE, environ=ENVIRON, settings_path=SETTINGS_PATH, keys_path=KEYS_PATH, health_path=None,
                              checks_path=CHECKS_PATH, agent_runner=runner, private=chat.broker_tools,
                              allow_free_private=chat.allow_free_private)
        names = router.client_for("chat").names
    except (AthenaError, ValueError, OSError):  # a damaged keys or settings file: no model to show, not a failed page
        return None
    return badge_dict(describe(names[0])) if names else None


def _once_per_call(runner: Callable[..., Any]) -> Callable[..., Any]:
    """``runner`` that answers a repeated command from the first answer, so one status never starts ``--version`` twice."""
    seen: dict[tuple[Any, ...], Any] = {}

    def run(argv: Sequence[str], stdin: bytes, *rest: Any, **kwargs: Any) -> Any:
        key = (tuple(argv), stdin)
        if key not in seen:
            seen[key] = runner(argv, stdin, *rest, **kwargs)
        return seen[key]

    return run


def status() -> dict[str, Any]:
    """Providers, agents, other tools, notes, the subscription warning and the chat model. No key value is in it."""
    runner = _once_per_call(AGENT_RUNNER)  # read now, so a replaced seam is honoured; the memo lives for this call only
    settings = load_settings(SETTINGS_PATH) or ModelSettings({}, (), None, False)
    keys, keys_problem = _key_states()
    return {
        "providers": _providers(settings, {} if keys_problem else keys),
        "agents": [_agent_row(name, settings, runner) for name in AGENTS],
        "others": [dict(row) for row in OTHERS],
        "other_tools": dict(OTHER_TOOLS),
        "notes": list(NOTES),
        "warning": SUBSCRIPTION_WARNING,
        "chat_model": _chat_model(runner),
        "settings_problem": settings.problem or keys_problem or None,
    }


def broker_guide() -> dict[str, Any]:
    """Every broker in the registry with the names of its settings and whether each is set. No login, no network, no value."""
    try:
        limits = safety.load_limits(LIMITS_PATH)
        configured, mode = limits.broker or None, limits.mode
    except (safety.LimitsError, ValueError, OSError):
        configured, mode = None, "unknown"
    brokers = [
        {
            "key": b.key, "name": b.name,
            "settings": [{"name": n, "set": bool(store.environment_key(n, ENV_FILE, ENVIRON))} for n in b.settings],
            "docs_checked": b.docs_checked, "live_tested": b.live_tested, "notes": b.notes,
        }
        for b in BROKERS
    ]
    return {"configured": configured, "mode": mode, "brokers": brokers, "steps": list(BROKER_STEPS)}


def _per_user_base() -> Path:
    """The folder of this user's own files: LOCALAPPDATA on Windows, ``~/.cache`` elsewhere. Never the shared temp folder."""
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return Path.home() / ".cache"


LOGIN_BASE: Callable[[], Path] = _per_user_base  # seam: tests point it at a temporary folder


def _reparse_point(path: Path) -> bool:
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)  # a symlink, or a Windows junction


def _login_dir() -> Path:
    """The one reused scratch folder ``<per-user folder>/athena/login``, created if missing and emptied. Raises ``OSError`` for a
    folder that is a link or junction, or (where the OS says) belongs to someone else. Nothing is ever read from it."""
    base = Path(LOGIN_BASE()) / "athena"
    scratch = base / LOGIN_DIR_NAME
    scratch.mkdir(parents=True, exist_ok=True)
    for folder in (base, scratch):
        if _reparse_point(folder) or not folder.is_dir():
            raise OSError("not a plain folder")
        if hasattr(os, "getuid") and os.lstat(folder).st_uid != os.getuid():
            raise OSError("not owned by this user")
    for child in scratch.iterdir():  # whatever an earlier window left is removed, links removed as links
        if child.is_dir() and not _reparse_point(child):
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)
    return scratch


def agent_login(name: str, *, platform: str = sys.platform) -> dict[str, Any]:
    """Open the agent's own sign-in in a new, visible console window. An envelope.

    The command line is fixed (the program found on PATH plus ``LOGIN_ARGS``): no text from a caller is in it, no shell
    runs it, and the child gets the reduced environment (no API key) and an empty scratch folder in the user's own
    directory (``_login_dir``), not the shared temp folder. The window is
    visible on purpose, so the person sees and finishes the vendor's login; Athena never reads what it stores. At most
    one start per agent in ``LOGIN_GAP_SECONDS``.
    """
    spec = AGENTS.get(name) if isinstance(name, str) else None
    if spec is None or not spec.supported or name not in LOGIN_ARGS:
        return fail(NO_SIGN_IN)  # fixed text: whatever the caller sent is not repeated
    args = LOGIN_ARGS[name]
    path = find_agent(name)
    if path is None:
        return fail(f"{spec.command} was not found", INSTALL.get(name, ""))
    if platform != "win32":
        return fail(f"open a terminal and run: {spec.command} {' '.join(args)}", "")
    now = CLOCK()
    last = _LAST_LAUNCH.get(name)
    if last is not None and 0 <= now - last < LOGIN_GAP_SECONDS:
        return fail(f"a sign-in was started less than {LOGIN_GAP_SECONDS:g} seconds ago; finish it in the window that opened")
    try:
        argv = launch_argv(path) + list(args)
    except ValueError as exc:
        return fail(str(exc), INSTALL.get(name, ""))
    try:
        scratch = _login_dir()
    except OSError:
        return fail("the sign-in folder is not safe to use")
    try:
        POPEN(argv, cwd=str(scratch), env=reduced_environment(),
              creationflags=CREATE_NEW_CONSOLE, close_fds=True)  # not waited for
    except OSError as exc:
        return fail(f"could not start {spec.command} ({type(exc).__name__})")
    _LAST_LAUNCH[name] = now
    return ok({"agent": name, "started": True, "next": "Finish signing in in the window that opened, then press Check."})


def agent_login_op(argv: Sequence[str]) -> int:
    with contextlib.redirect_stdout(sys.stderr):
        result = agent_login(argv[0] if argv else "", platform=sys.platform)
    print(dumps(result))
    return 0


def _print(load: Any) -> int:
    with contextlib.redirect_stdout(sys.stderr):  # loading prints too: nothing may reach stdout but the reply
        data = load()
    print(dumps(ok(data)))
    return 0


def connections_status(argv: Sequence[str]) -> int:
    return _print(status)


def broker_guide_op(argv: Sequence[str]) -> int:
    return _print(broker_guide)
