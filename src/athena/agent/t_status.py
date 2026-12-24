"""The ``status`` tool (is the dashboard up, how are the jobs, is the data fresh, which keys are set), the
``models_status`` tool (how models are reached), the ``models_check`` tool (may a coding agent be used as a model) and the
``models_refresh`` tool (fetch the model names each route offers). The first two only read; ``models_check`` sends one
prompt to the agent and records the result; ``models_refresh`` asks no model, only for a list of names, and records it.
Keys are entered in the dashboard."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone

from athena.agent.envelope import fail, ok
from athena.agent.tools import Param, Tool, redact, register
from athena.contracts import AthenaError
from athena.llm import models_lists
from athena.llm.agent_client import AGENTS, find_agent, run_process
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
AGENT_RUNNER = run_process  # starts a coding agent; the tests replace it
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
    reads the settings and keys and asks no model. The analysts' family is taken from the model they are asked first."""
    try:
        router = build_router(env_file=ENV_FILE, settings_path=SETTINGS_PATH, keys_path=KEYS_PATH, health_path=None,
                              checks_path=CHECKS_PATH, agent_runner=AGENT_RUNNER)
        analyst = router.client_for("specialist").names[0]
        if router.judge_client(analyst)[1] == "other":
            return None
    except AthenaError:
        return "no model is set up, so there is no judge"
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


def _check_agent(args: dict) -> dict:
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
    path = find_agent(name)
    if path is None:
        return fail(f"the {spec.command} command was not found", "install the agent and sign in, then check it again")
    passed, reason, version = run_check(name, path, CHECKS_PATH, AGENT_RUNNER)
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
        summary="Check that a coding agent runs with its tools off and record the result; it runs the agent's --version and sends one small prompt on your subscription",
        params=(Param("agent", str, "the agent to check; the chosen one when left out", required=False, choices=tuple(AGENTS)),),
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
