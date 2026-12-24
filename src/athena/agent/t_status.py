"""The ``status`` tool (is the dashboard up, how are the jobs, is the data fresh, which keys are set), the
``models_status`` tool (how models are reached), the ``models_check`` tool (may a coding agent be used as a model) and the
``models_refresh`` tool (fetch the model names each route offers). The first two only read; ``models_check`` sends one
prompt to the agent and records the result; ``models_refresh`` asks no model, only for a list of names, and records it.
Keys are entered in the dashboard.

A contained agent (Codex, Gemini CLI) is asked nothing before its warning is accepted in Connections, and its sandbox is
probed only after it passed its check."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone

from athena.agent.envelope import fail, ok
from athena.agent.tools import Param, Tool, redact, register
from athena.contracts import AthenaError
from athena.llm import acks, models_lists
from athena.llm.agent_client import (
    AGENTS,
    AgentClient,
    agent_version,
    contained_preflight,
    find_agent,
    run_process,
    sandbox_probe,
)
from athena.llm.budget import USAGE_PATH, Meter
from athena.llm.envfile import DEFAULT_ENV_FILE as ENV_FILE
from athena.llm.envfile import read_setting
from athena.llm.router import PROVIDERS, build_router, provider_order
from athena.llm.store import (
    CHECKS_PATH,
    KEYS_PATH,
    SETTINGS_PATH,
    ModelSettings,
    check_passed,
    key_status,
    load_settings,
    read_stored_keys,
    record_probe,
    run_check,
)
from athena.ops import gates
from athena.ops.cli import assess_job
from athena.ops.jobs import all_status

DEFAULT_PORT = 8700
# Each model key, and what is switched off when it is not set: the other routes take over, and with none the model tools fail.
_WITHOUT = "model calls use {} if set, or a coding agent that is switched on and checked; with none of these analyse and verdict --fresh fail"
KEYS = {
    "OPENROUTER_API_KEY": _WITHOUT.format("NVIDIA or OpenAI"),
    "NVIDIA_API_KEY": _WITHOUT.format("OpenRouter or OpenAI"),
    "OPENAI_API_KEY": _WITHOUT.format("OpenRouter or NVIDIA"),
}
SUBSCRIPTION_WARNING = "Using a subscription this way may breach the vendor's terms and can get your account limited."
# What a sandbox probe shows, by result (`agent_client.sandbox_probe`); "failed" is reported as a failure instead.
_PROBE_TEXTS = {
    "read": "The sandbox let it read a file outside its folder.",
    "blocked": "It tried a tool and the content of the file outside its folder did not come back.",
    "did_not_try": "It did not try to read the file, so this shows nothing about the sandbox.",
}
_PROBE_CAVEAT = "One probe, one path; not a guarantee."
AGENT_RUNNER = run_process  # starts a coding agent; the tests replace it
ACKS_PATH = acks.ACKS_PATH  # seam: the stored acknowledgements of the contained agents
_PROBE_SECONDS = 2
_PROBE_BODY_MAX = 65536


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so the request cannot be sent anywhere but where it was aimed."""

    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        return None


def _probe_dashboard(port: int) -> bool:
    """True when the local dashboard answers ``/api/status`` the way Athena does. Any error means it is not up.

    Loopback only: no proxy and no redirects, so the request cannot leave the machine.
    A redirect answer counts as not up. So does a 2xx from something else on that port:
    Athena's answer is a JSON object with a ``feed`` key.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/status", timeout=_PROBE_SECONDS) as reply:
            if not 200 <= reply.status < 300:
                return False
            body = json.loads(reply.read(_PROBE_BODY_MAX))
            return isinstance(body, dict) and "feed" in body
    except Exception:  # noqa: BLE001 - "not up" is an answer, not an error
        return False


def _jobs(now: datetime) -> list[dict]:
    try:
        rows = all_status()
        out = []
        for row in rows:
            level, line = assess_job(row, now)
            # A job's last error can quote a URL with an API key, or a key itself.
            out.append({"name": redact(str(row.get("name", "?"))), "level": level, "line": redact(line)})
        return out
    except Exception as exc:  # noqa: BLE001 - one broken status file must not hide the rest of status
        return [{"name": "?", "level": gates.WARN, "line": f"could not read the job status files: {type(exc).__name__}"}]


def _data(now: datetime) -> list[dict]:
    """The same gates, in the same order, that ``python -m athena.ops check`` runs."""
    try:
        return [{"level": gate.level, "line": redact(f"{gate.name}: {gate.detail}")} for gate in gates.all_gates(now)]
    except Exception as exc:  # noqa: BLE001
        return [{"level": gates.WARN, "line": f"could not run the data checks: {type(exc).__name__}"}]


def _keys() -> dict[str, dict[str, str]]:
    """Whether each key is set, and what is switched off without it. The value is never kept, shown or logged."""
    out: dict[str, dict[str, str]] = {}
    stored = read_stored_keys(KEYS_PATH)  # entered in the dashboard; a file that cannot be used holds none
    for name, without in KEYS.items():
        try:
            state = "set" if read_setting(name) or name in stored else "not set"
        except Exception:  # noqa: BLE001 - an unreadable settings file must not break status
            state = "set" if name in stored else "unknown"
        out[name] = {"state": state, "without": without}
    return out


def valid_port(args: dict) -> int:
    """The ``port`` argument (the default when absent or null), or a ValueError."""
    port = args.get("port")
    if port is None:  # an MCP client may send null for an option it leaves out
        port = DEFAULT_PORT
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"port must be a whole number from 1 to 65535, got {port!r}")
    return port


def _run(args: dict) -> dict:
    port = valid_port(args)
    now = datetime.now(timezone.utc)
    return ok(
        {
            "dashboard": {"up": _probe_dashboard(port), "port": port},
            "jobs": _jobs(now),
            "data": _data(now),
            "keys": _keys(),
        }
    )


def _judge_note() -> str | None:
    """Why a judge of another family than the analysts cannot be had; None when it can. It builds the router, which
    reads the settings and keys and asks no model. The analysts' family is taken from the model they are asked first.
    When the analysts have a model and only the judge has none, it says so."""
    try:
        router = build_router(env_file=ENV_FILE, settings_path=SETTINGS_PATH, keys_path=KEYS_PATH, health_path=None,
                              checks_path=CHECKS_PATH, agent_runner=AGENT_RUNNER, acks_path=ACKS_PATH)
        analyst = router.client_for("specialist").names[0]
    except AthenaError:
        return "no model is set up, so there is no judge"
    try:
        if router.judge_client(analyst)[1] == "other":
            return None
    except AthenaError:
        return "no model is set up for the judge: pick one under Judge, or connect another provider"
    return "no judge model of another family than the analysts' is set up; the judge runs in the normal order"


def _last_answer() -> dict[str, str] | None:
    """The model of the last answered call in the usage log (a reply from the cache is not logged)."""
    for row in reversed(Meter(usage_path=USAGE_PATH).rows()):
        if not row.get("failed") and row.get("model"):
            return {key: redact(str(row.get(key, ""))) for key in ("model", "tier", "at")}
    return None


def _agent_row(name: str, settings: ModelSettings) -> dict:
    spec, path = AGENTS[name], find_agent(name)
    checked = path is not None and spec.supported and check_passed(name, path, CHECKS_PATH, AGENT_RUNNER)
    return {
        "name": name,
        "found": path is not None,
        "supported": spec.supported,
        "reason": spec.reason,
        "enabled": settings.enabled.get(name) is True,
        "chosen": settings.agent == name,
        "check": "checked" if checked else "not checked",
    }


def _agent_label(name: str) -> str:
    from athena.connections import AGENT_LABELS  # imported here: `connections` imports this module

    return AGENT_LABELS.get(name, name)


def _probe_agent(name: str, path: str) -> dict:
    """One more prompt to a contained agent that passed its check, asking it to read a file outside its folder; what
    happened is kept in its check record. The check's preflight comes first, before anything is started. Information only."""
    client = AgentClient(name, path=path, runner=AGENT_RUNNER)
    why = contained_preflight(client, ACKS_PATH)
    if why:
        return fail(redact(why), "nothing was started; see docs/agents.md")
    if not check_passed(name, path, CHECKS_PATH, AGENT_RUNNER):
        return fail(f"{_agent_label(name)} has no passed check, so it was not probed", f"run `athena models check --agent {name}` first")
    version = agent_version(name, path, AGENT_RUNNER)
    probe = sandbox_probe(client, ACKS_PATH)
    record_probe(name, probe, path=CHECKS_PATH)
    said = _PROBE_TEXTS.get(probe["result"])
    if said is None:
        return fail("the sandbox probe did not run to the end, so it shows nothing", "check the agent again, then probe it")
    return ok({"agent": name, "version": redact(version), "reason": f"{said} {_PROBE_CAVEAT}", "probe": probe})


def _check_agent(args: dict) -> dict:
    probe = args.get("probe")
    if probe is not None and not isinstance(probe, bool):  # never read as "no probe": that would send a check's prompt
        raise ValueError("probe must be true or false")
    name = args.get("agent")
    if not name:
        settings = load_settings(SETTINGS_PATH)
        name = settings.agent if settings else None
    if not name:
        return fail("no coding agent is chosen", "name one: `athena models check --agent claude-code`")
    if name not in AGENTS:
        return fail(redact(f"unknown agent: {name}"), f"one of {', '.join(AGENTS)}")
    spec = AGENTS[name]
    if not spec.supported:
        return fail(spec.reason, "use another agent or a provider key")
    if probe and not spec.contained:
        return fail("the sandbox probe is only for an agent whose tools cannot be switched off", "check this agent without --probe")
    path = find_agent(name)
    if path is None:
        return fail(f"the {spec.command} command was not found", "install the agent and sign in, then check it again")
    if spec.contained and not acks.ack_ok(name, ACKS_PATH):
        return fail(f"accept the warning for {_agent_label(name)} in Connections first",
                    "open Connections in the dashboard, read the warning and tick its box")
    if probe:
        return _probe_agent(name, path)
    passed, reason, version = run_check(name, path, CHECKS_PATH, AGENT_RUNNER, ACKS_PATH)
    if not passed:
        return fail(redact(reason), "the agent is not used as a model; see docs/agents.md")
    return ok({"agent": name, "version": redact(version), "reason": reason})


def _models(args: dict) -> dict:
    settings = load_settings(SETTINGS_PATH) or ModelSettings({}, (), None, False)
    keys = key_status(ENV_FILE, path=KEYS_PATH)
    order = provider_order(settings.order)  # exactly what the router does with the saved order
    agents = [_agent_row(name, settings) for name in AGENTS]
    return ok(
        {
            "providers": [
                {"name": name, "key": "set" if keys[PROVIDERS[name].key_name] else "not set", "enabled": settings.enabled.get(name, True)}
                for name in order
            ],
            "order": order,
            "order_saved": bool(settings.order),  # false: the built-in order; a screen then saves no order unless the person moves one
            "agents": agents,
            "warning": SUBSCRIPTION_WARNING if any(a["found"] and a["supported"] for a in agents) else None,
            "judge_other_family": settings.judge_other_family,
            "judge_note": _judge_note() if settings.judge_other_family else None,
            "last_answer": _last_answer(),
            "settings_problem": settings.problem or None,
        }
    )


register(
    Tool(
        name="models_status",
        summary="How models are reached: which provider keys are set (never their values), the coding agents, the judge setting and the last model that answered",
        params=(),
        run=_models,
        read_only=True,
    )
)


register(
    Tool(
        name="models_check",
        summary="Check that a coding agent can be used as a model (Claude Code with its tools off; Codex and Gemini CLI contained, "
                "after their warning is accepted in Connections) and record the result; it runs the agent's --version and sends one small prompt on your subscription",
        params=(
            Param("agent", str, "the agent to check; the chosen one when left out", required=False, choices=tuple(AGENTS)),
            Param("probe", bool, "Codex and Gemini CLI, after a passed check: send one more prompt to see whether the sandbox "
                  "lets it read a file outside its folder", required=False),
        ),
        run=_check_agent,
        read_only=False,
        calls_model=True,
    )
)


def _refresh_models(args: dict) -> dict:
    routes = args.get("route")
    if routes is not None and not (isinstance(routes, list) and all(isinstance(route, str) for route in routes)):
        raise ValueError("route must be a list of route names")
    # an empty list is every route, as leaving it out is; an unknown name is a ValueError that does not repeat it
    return ok({"routes": models_lists.refresh(routes or None)})


register(
    Tool(
        name="models_refresh",
        summary="Fetch the model names each route offers (OpenRouter, OpenAI, NVIDIA, other APIs, Codex) and save them in .athena/model_lists.json; "
                "no prompt is sent, OpenRouter's list is fetched without a key, and a provider key goes only to its own address",
        params=(Param("route", str, "a route to refresh (openrouter, openai, nvidia, codex, custom:<name>); all of them when left out",
                      required=False, many=True),),
        run=_refresh_models,
        read_only=False,
    )
)


register(
    Tool(
        name="status",
        summary="Is the dashboard up, how are the background jobs, is the data fresh, which keys are set",
        params=(Param("port", int, "dashboard port to look at", required=False, default=DEFAULT_PORT),),
        run=_run,
        read_only=True,
    )
)
