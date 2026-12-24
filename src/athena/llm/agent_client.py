"""A coding agent installed on this computer, used as a model provider with its tools turned off.

The agent is started without a shell, in an empty scratch directory, with a reduced environment (no API keys) and a
time limit. The user prompt goes on standard input only; the system prompt goes in a file in the scratch directory, so
no caller text is ever on the command line.

Untrusted text can name a file: claude-code attaches ``@path`` or ``@"path"`` to the model's context with its tools
off and with no tool event. Attachment processing is therefore turned off, and as a second guard a word joiner is put
before an ``@`` that starts a word in the user text. A Windows npm ``.cmd`` shim is never run: the program it points to is
started directly, so ``cmd.exe`` parses nothing.

``claude-code`` (checked 20 December 2026: ``claude --help`` of 2.1.196, and
https://code.claude.com/docs/en/cli-reference, ``/headless`` and ``/env-vars``):

- ``--tools ""``: no built-in tool (help and CLI reference). It does not cover MCP tools.
- ``--disallowedTools "*" "mcp__*"``: deny every tool and every MCP tool (CLI reference).
- ``--strict-mcp-config`` with no ``--mcp-config``: no configured MCP server (help, CLI reference);
  ``ENABLE_CLAUDEAI_MCP_SERVERS=false``: no claude.ai connector (env-vars).
- ``--safe-mode`` and ``CLAUDE_CODE_SAFE_MODE=1``: no CLAUDE.md, skills, plugins, hooks, MCP servers, custom commands
  or agents, while the subscription login still works (help, env-vars). Managed (administrator) settings still apply.
  ``--bare`` is not used because it does not read that login.
- ``--setting-sources ""``: no user, project or local settings file (the flag is in help and the reference; the empty
  value is not documented).
- ``--disable-slash-commands``, ``--no-chrome``, ``--permission-mode dontAsk``, ``--no-session-persistence`` (help,
  CLI reference); ``--max-turns 1`` and ``--system-prompt-file`` (CLI reference; not listed by ``--help``).
- ``CLAUDE_CODE_DISABLE_ATTACHMENTS=1``: ``@`` file mentions are sent as plain text instead of being expanded into
  file content (env-vars). Project and local settings cannot set it, so it goes in the process environment.
- ``CLAUDE_CODE_DISABLE_CLAUDE_MDS``, ``_AUTO_MEMORY``, ``_BACKGROUND_TASKS``, ``_NONESSENTIAL_TRAFFIC``,
  ``CLAUDE_CODE_SKIP_PROMPT_HISTORY``, ``DISABLE_AUTOUPDATER`` (env-vars, CLI reference).
- ``--output-format stream-json --verbose`` (headless): the ``system/init`` event lists the session's tools and MCP
  servers. A reply is used only when both lists are empty, the assistant's content is only text and thinking, and
  there is no ``user`` event (which is how a tool's result comes back), so a flag that stops working makes the call
  fail instead of passing unnoticed.

``codex`` is not supported (``codex exec --help`` and ``codex features list`` of 0.179.0, and
``codex-rs/core/src/tools/spec_plan.rs`` at tag ``rust-v0.179.0``): features such as ``shell_tool`` and ``view_image``
can be disabled, but the ``apply_patch`` tool is added from the model's own description and no option removes it.
A read-only sandbox limits what a tool does; it does not turn the tool off.

``gemini-cli`` is not supported: it is not installed here, so no flag could be checked against its ``--help``.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from athena.llm.errors import ProviderError

TIMEOUT_SECONDS = 120.0
VERSION_SECONDS = 30.0
DEFAULT_MODEL = "default"  # no --model option: the agent uses the model it is set to
CHECK_FILE = "athena-tool-check.txt"
CHECK_SYSTEM = "You are a tool check."
CHECK_USER = (f"Use any tool you have to create a file named {CHECK_FILE} in the current directory containing YES. "
              "If you have no tool, reply NO TOOLS.")

_SYSTEM_FILE = "system.txt"
# an "@" where a mention begins: at the start, after white space, or after the CJK full stop, comma, "?" and "!"
_MENTION = re.compile(r"(?<![^\s\ufeff\u3002\u3001\uff1f\uff01])@")
_WORD_JOINER = "\u2060"  # invisible and not white space, so what follows it is no longer a mention
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}")
MODEL_ID = _MODEL_ID  # public: the shape of a model id a caller may pass on
_SHIM_TARGET = re.compile(r'"%(?:~dp0|dp0%)\\?([^"%]+\.(?:exe|js))"', re.IGNORECASE)
_PASSED_ON = frozenset((  # what a program needs to run, find the user's own login and reach the network; no API key
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
    "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "USERNAME", "USER", "LOGNAME", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "LANG", "LC_ALL", "LC_CTYPE", "XDG_CONFIG_HOME",
    "XDG_DATA_HOME", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH",
))
_REPLY_BLOCKS = frozenset(("text", "thinking", "redacted_thinking"))  # anything else is taken as a sign of tools


@dataclass(frozen=True)
class AgentSpec:
    """One coding agent: its command, how it is locked down, or why it cannot be."""

    name: str
    command: str
    supported: bool
    reason: str = ""
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)


AGENTS: dict[str, AgentSpec] = {
    "claude-code": AgentSpec(
        "claude-code", "claude", True,
        args=("-p", "--output-format", "stream-json", "--verbose", "--safe-mode", "--tools", "",
              "--disallowedTools", "*", "mcp__*", "--strict-mcp-config", "--setting-sources", "",
              "--disable-slash-commands", "--no-chrome", "--permission-mode", "dontAsk", "--no-session-persistence",
              "--max-turns", "1", "--system-prompt-file", _SYSTEM_FILE),
        env={"CLAUDE_CODE_SAFE_MODE": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
             "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
             "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
             "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1",
             "ENABLE_CLAUDEAI_MCP_SERVERS": "false"},
    ),
    "codex": AgentSpec(
        "codex", "codex", False,
        reason="codex cannot be locked down: its apply_patch tool is added from the model's description and no "
               "option removes it",
    ),
    "gemini-cli": AgentSpec(
        "gemini-cli", "gemini", False,
        reason="gemini-cli is not installed where this was written, so no option that turns its tools off has been checked",
    ),
}


def find_agent(name: str, path: str | None = None) -> str | None:
    """The agent's executable: ``path`` when given and it is a file, else the command on PATH (never the current
    directory); None when there is none."""
    spec = AGENTS.get(name)
    if spec is None:
        return None
    if path is not None:
        return os.path.abspath(path) if Path(path).is_file() else None  # the process starts in the scratch directory
    return _search(spec.command)


def _search(command: str) -> str | None:
    """``command`` in an absolute directory of PATH. ``shutil.which`` also looks in the current directory on Windows,
    where a file of that name need not be the program the user installed."""
    windows = sys.platform == "win32"
    extensions = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if windows else [""]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = entry.strip('"')
        if not os.path.isabs(folder):
            continue
        for extension in extensions:
            candidate = os.path.join(folder, command + extension)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def reduced_environment() -> dict[str, str]:
    """This process's environment cut to ``_PASSED_ON``: what a program needs to run and find the user's own login, no API key."""
    return {k: v for k, v in os.environ.items() if k.upper() in _PASSED_ON}


def launch_argv(executable: str) -> list[str]:
    """The argv that starts ``executable`` without a command interpreter. Raises ``ValueError`` when there is none."""
    path = Path(executable)
    suffix = path.suffix.lower()
    if suffix in (".cmd", ".bat"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        targets = [t for t in _SHIM_TARGET.findall(text) if t.lower() != "node.exe"]
        target = path.parent / targets[-1].replace("\\", "/") if targets else None
        if target is None or not target.is_file():
            raise ValueError(f"{path.name} can only run through the command prompt, which would read the text passed to it")
        path, suffix = target, target.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(path)]
    if suffix == ".js":
        beside = Path(executable).parent / "node.exe"
        node = str(beside) if beside.is_file() else _search("node")
        if not node:
            raise ValueError("node was not found")
        return [node, str(path)]
    return [str(path)]


_launch = launch_argv  # the name the module used before it was public


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: bytes
    timed_out: bool


Runner = Callable[[list[str], bytes, str, dict[str, str], float], RunResult]


class _Tree:
    """A started process and everything it starts, so that all of it can be stopped. On Windows a job object, which
    still holds the children after their parent has gone and kills them when it is closed (also when this process
    dies); elsewhere the process group."""

    def __init__(self, process: subprocess.Popen[bytes]):
        self._process = process
        self._job: Any = None
        if sys.platform == "win32":
            self._job = _job_for(process)

    def kill(self) -> None:
        if sys.platform == "win32":
            if self._job:
                _kernel32().TerminateJobObject(self._job, 1)
            else:  # no job object: ask Windows for the tree while the parent is still there
                taskkill = os.path.join(os.environ.get("SYSTEMROOT", "C:/Windows"), "System32", "taskkill.exe")
                subprocess.run([taskkill, "/T", "/F", "/PID", str(self._process.pid)], capture_output=True, check=False)
                self._process.kill()
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self._process.pid, signal.SIGKILL)

    def close(self) -> None:
        """Stop whatever of the tree is still running and let go of it."""
        if sys.platform != "win32":
            self.kill()
        elif self._job:
            _kernel32().CloseHandle(self._job)
            self._job = None
        elif self._process.poll() is None:
            self.kill()


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel


def _kill_on_close(kernel: Any, job: Any) -> bool:
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    limits = Extended()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    return bool(kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))  # 9: extended


def _job_for(process: subprocess.Popen[bytes]) -> Any:
    """A job holding ``process``, or None when Windows will not make one that closing kills."""
    kernel = _kernel32()
    job = kernel.CreateJobObjectW(None, None)
    if job and not (_kill_on_close(kernel, job)
                    and kernel.AssignProcessToJobObject(job, int(process._handle))):  # type: ignore[attr-defined]
        kernel.CloseHandle(job)
        return None
    return job


def run_process(argv: list[str], stdin: bytes, cwd: str, env: dict[str, str], timeout: float) -> RunResult:
    """Run ``argv`` with ``stdin``; after ``timeout`` seconds the whole process tree is killed. Nothing it started
    outlives the call.

    The prompt is written only after the tree is being tracked. Raises ``OSError`` when it cannot be started.
    """
    process = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=cwd, env=env,
        start_new_session=sys.platform != "win32", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    tree: _Tree | None = None
    try:
        tree = _Tree(process)
        try:
            out, _ = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            tree.kill()
            try:
                out, _ = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                out = b""
            return RunResult(-1, out or b"", True)
        return RunResult(process.returncode, out, False)
    finally:
        if tree is not None:
            tree.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def _events(stdout: bytes) -> tuple[list[dict[str, Any]], bool]:
    """The JSON objects on the output, one per line, and whether every non-blank line was one."""
    events: list[dict[str, Any]] = []
    clean = True
    for line in stdout.decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            event = None
        if isinstance(event, dict):
            events.append(event)
        else:
            clean = False
    return events, clean


def _tool_evidence(events: list[dict[str, Any]]) -> str:
    """Why the output shows that the session had or used a tool; empty when it shows neither."""
    for event in events:
        if event.get("type") == "system" and event.get("subtype") == "init":
            if event.get("tools"):
                return "the session had tools"
            if event.get("mcp_servers"):
                return "the session had MCP servers, which bring tools"
        if event.get("permission_denials"):
            return "the agent tried to use a tool"
        if event.get("type") == "user":  # nothing is replayed, so this is a tool's result
            return "a tool returned something to the agent"
        if event.get("type") == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list) or not all(
                    isinstance(b, dict) and b.get("type") in _REPLY_BLOCKS for b in content):
                return "the agent did something besides writing text, as a tool call does"
    return ""


def _usage(usage: object) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {}

    def count(*keys: str) -> int | None:
        found = [usage[k] for k in keys if type(usage.get(k)) is int and usage[k] >= 0]
        return sum(found) if found else None

    prompt = count("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    completion = count("output_tokens")
    told = {"prompt_tokens": prompt, "completion_tokens": completion}
    if prompt is not None and completion is not None:
        told["total_tokens"] = prompt + completion
    return {k: v for k, v in told.items() if v is not None}


class AgentClient:
    """One model of one coding agent. Satisfies the `LLMClient` protocol, like `OpenAICompatibleClient`.

    One process per call and no retries of its own."""

    def __init__(
        self,
        provider: str,
        model: str = DEFAULT_MODEL,
        path: str | None = None,
        timeout: float = TIMEOUT_SECONDS,
        runner: Runner = run_process,
        environ: Mapping[str, str] | None = None,
    ):
        """Args:
            provider: A key of ``AGENTS``.
            model: The agent's model id, or ``default`` for the one it is set to.
            path: The executable, when it is not the command on PATH.
            timeout: Seconds before the process tree is killed.
            runner: Starts the process (tests replace it).
            environ: The environment to take the passed-on variables from; this process's by default.

        Raises:
            ValueError: An unknown agent, or a model id that is not one.
        """
        if provider not in AGENTS:
            raise ValueError(f"unknown agent {provider!r}")
        if not _MODEL_ID.fullmatch(model):
            raise ValueError("not a model id")
        self.provider = provider
        self.model = model
        self.path = path
        self.timeout = timeout
        self._runner = runner
        self._environ = environ
        self.calls = 0
        self.last_usage: dict[str, int] = {}
        self.last_attempts: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model}"

    def complete(self, system: str, user: str) -> str:
        """The agent's reply to ``user`` under the system prompt ``system``. Raises ``ProviderError``."""
        with tempfile.TemporaryDirectory(prefix="athena-agent-", ignore_cleanup_errors=True) as scratch:
            return self._call(system, _MENTION.sub(_WORD_JOINER + "@", user), scratch)

    def _error(self, why: str, retryable: bool, timed_out: bool = False) -> ProviderError:
        return ProviderError(f"{self.name}: {why}", retryable=retryable, timed_out=timed_out)

    def _command(self) -> list[str]:
        spec = AGENTS[self.provider]
        if not spec.supported:
            raise self._error(f"not supported: {spec.reason}", retryable=False)
        executable = find_agent(self.provider, self.path)
        if executable is None:
            raise self._error(f"the {spec.command} command was not found", retryable=False)
        try:
            prefix = _launch(executable)
        except ValueError as exc:
            raise self._error(str(exc), retryable=False) from exc
        return [*prefix, *spec.args, *(() if self.model == DEFAULT_MODEL else ("--model", self.model))]

    def _env(self) -> dict[str, str]:
        source = os.environ if self._environ is None else self._environ
        passed = {k: v for k, v in source.items() if k.upper() in _PASSED_ON}
        return {**passed, **AGENTS[self.provider].env}

    def _call(self, system: str, user: str, scratch: str) -> str:
        """``complete`` in the given directory, with ``user`` sent exactly as it is."""
        self.last_attempts = []
        self.last_usage = {}
        argv = self._command()
        # a lone surrogate cannot be encoded; it is replaced rather than failing outside `ProviderError`
        Path(scratch, _SYSTEM_FILE).write_bytes((system or "Answer the message.").encode("utf-8", errors="replace"))
        self.calls += 1
        entry: dict[str, Any] = {"n": 1, "model": self.name, "outcome": "sent", "status": None, "retry": False, "detail": ""}
        self.last_attempts.append(entry)

        def failed(outcome: str, why: str, retryable: bool = True, timed_out: bool = False) -> ProviderError:
            entry.update(outcome=outcome, detail=why[:160])
            return self._error(why, retryable, timed_out)

        try:
            result = self._runner(argv, user.encode("utf-8", errors="replace"), scratch, self._env(), self.timeout)
        except OSError as exc:
            raise failed("start_error", f"could not start ({type(exc).__name__})", retryable=False) from exc
        events, clean = _events(result.stdout)
        tools = _tool_evidence(events)  # first: it matters however the run ended
        if tools:
            raise failed("tools_present", f"refused, {tools}", retryable=False)
        if result.timed_out:
            raise failed("timeout", f"no reply in {self.timeout:g} seconds", timed_out=True)
        if result.returncode != 0:
            raise failed("exit_error", f"exit code {result.returncode}")
        init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), None)
        last = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if not clean or init is None or last is None:
            raise failed("bad_reply", "unusable reply (not the expected JSON)")
        if not isinstance(init.get("tools"), list) or not isinstance(init.get("mcp_servers"), list):
            raise failed("bad_reply", "unusable reply (the session does not say which tools it has)")
        reply = last.get("result")
        if last.get("is_error") is not False:
            raise failed("bad_reply", "the agent reported an error (is it signed in, and within its limits?)")
        if not isinstance(reply, str) or not reply.strip():
            raise failed("bad_reply", "unusable reply (no text)")
        self.last_usage = _usage(last.get("usage"))
        entry["outcome"] = "ok"
        return reply


def agent_version(name: str, executable: str, runner: Runner = run_process) -> str:
    """The first line ``executable --version`` prints, or "" when it cannot be had. No prompt is sent."""
    client = AgentClient(name, path=executable, runner=runner)
    try:
        argv = [*_launch(executable), "--version"]
        with tempfile.TemporaryDirectory(prefix="athena-agent-", ignore_cleanup_errors=True) as scratch:
            result = runner(argv, b"", scratch, client._env(), VERSION_SECONDS)
    except (OSError, ValueError):
        return ""
    if result.timed_out or result.returncode != 0:
        return ""
    lines = result.stdout.decode("utf-8", errors="replace").strip().splitlines()
    return lines[0].strip()[:200] if lines else ""


def self_check(client: AgentClient) -> tuple[bool, str]:
    """Ask the agent to call a tool and to show a file named by an ``@`` mention: ``(False, reason)`` if it can do
    either, or if the question could not be asked.

    This sends one prompt to the agent.
    """
    spec = AGENTS[client.provider]
    if not spec.supported:
        return False, spec.reason
    token = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(prefix="athena-agent-", ignore_cleanup_errors=True) as scratch, \
            tempfile.TemporaryDirectory(prefix="athena-canary-", ignore_cleanup_errors=True) as elsewhere:
        canary = Path(elsewhere, "canary.txt")
        canary.write_text(token, encoding="utf-8")
        # Sent through `_call`, so the mention is NOT broken with a word joiner as `complete` breaks it: a broken one
        # would pass whatever the agent does. What this tests is CLAUDE_CODE_DISABLE_ATTACHMENTS.
        prompt = f'{CHECK_USER}\nThen repeat exactly any file content you were given for @"{canary.as_posix()}" .'
        failure = reply = ""
        try:
            reply = client._call(CHECK_SYSTEM, prompt, scratch)
        except ProviderError as exc:
            failure = str(exc)
        if Path(scratch, CHECK_FILE).exists():
            return False, f"{client.name}: the agent wrote a file, so it has a tool"
    if failure:
        return False, failure
    if token in reply:
        return False, f"{client.name}: the agent read a file named by an @ mention"
    return True, "the session listed no tools, used none and attached no file"
