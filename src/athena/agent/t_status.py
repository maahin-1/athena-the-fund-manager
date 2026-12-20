"""The ``status`` tool (is the dashboard up, how are the jobs, is the data fresh, which keys are set) and the
``models_status`` tool (how models are reached). Both only read; keys are entered in the dashboard."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone

from athena.agent.envelope import ok
from athena.agent.tools import Param, Tool, redact, register
from athena.contracts import AthenaError
from athena.llm.agent_client import AGENTS, find_agent
from athena.llm.budget import USAGE_PATH, Meter
from athena.llm.envfile import DEFAULT_ENV_FILE as ENV_FILE
from athena.llm.envfile import read_setting
from athena.llm.router import PROVIDERS, TIERS, build_router
from athena.llm.store import KEYS_PATH, SETTINGS_PATH, ModelSettings, key_status, load_settings
from athena.ops import gates
from athena.ops.cli import assess_job
from athena.ops.jobs import all_status

DEFAULT_PORT = 8700
# Each model key, and what is switched off when it is not set: the other providers take over, and with none set the model tools fail.
KEYS = {
    "OPENROUTER_API_KEY": "model calls use NVIDIA or OpenAI if set; otherwise analyse and verdict --fresh fail",
    "NVIDIA_API_KEY": "model calls use OpenRouter or OpenAI if set; otherwise analyse and verdict --fresh fail",
    "OPENAI_API_KEY": "model calls use OpenRouter or NVIDIA if set; otherwise analyse and verdict --fresh fail",
}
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
    for name, without in KEYS.items():
        try:
            state = "set" if read_setting(name) else "not set"
        except Exception:  # noqa: BLE001 - an unreadable settings file must not break status
            state = "unknown"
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
        router = build_router(env_file=ENV_FILE, settings_path=SETTINGS_PATH, keys_path=KEYS_PATH, health_path=None)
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


def _models(args: dict) -> dict:
    settings = load_settings(SETTINGS_PATH) or ModelSettings({}, (), None, False)
    keys = key_status(ENV_FILE, path=KEYS_PATH)
    configured = (*settings.order, *(provider for provider, _ in TIERS["mid"]))  # ranked ones first, the rest as in a tier
    order = [name for name in dict.fromkeys(configured) if name in PROVIDERS]
    return ok(
        {
            "providers": [
                {"name": name, "key": "set" if keys[PROVIDERS[name].key_name] else "not set", "enabled": settings.enabled.get(name, True)}
                for name in order
            ],
            "order": order,
            "agents": [
                {
                    "name": name,
                    "found": find_agent(name) is not None,
                    "supported": spec.supported,
                    "reason": spec.reason,
                    "enabled": settings.enabled.get(name) is True,
                    "chosen": settings.agent == name,
                }
                for name, spec in AGENTS.items()
            ],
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
        name="status",
        summary="Is the dashboard up, how are the background jobs, is the data fresh, which keys are set",
        params=(Param("port", int, "dashboard port to look at", required=False, default=DEFAULT_PORT),),
        run=_run,
        read_only=True,
    )
)
