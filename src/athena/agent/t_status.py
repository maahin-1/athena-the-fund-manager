"""The ``status`` tool: is the dashboard up, how are the jobs, is the data fresh, which keys are set."""
from __future__ import annotations

import urllib.request
from datetime import datetime, timezone

from athena.agent.envelope import ok
from athena.agent.tools import Param, Tool, register
from athena.llm.envfile import read_setting
from athena.ops import gates
from athena.ops.cli import assess_job
from athena.ops.jobs import all_status

DEFAULT_PORT = 8700
KEYS = ("OPENROUTER_API_KEY", "NVIDIA_API_KEY", "OPENAI_API_KEY")
_PROBE_SECONDS = 2


def _probe_dashboard(port: int) -> bool:
    """True when the local dashboard answers ``/api/status``. Any error means it is not up.

    Loopback only, and no proxy: a proxy setting must never carry this request out of the machine.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/status", timeout=_PROBE_SECONDS) as reply:
            return 200 <= reply.status < 300
    except Exception:  # noqa: BLE001 - "not up" is an answer, not an error
        return False


def _jobs(now: datetime) -> list[dict]:
    try:
        rows = all_status()
        out = []
        for row in rows:
            level, line = assess_job(row, now)
            out.append({"name": row.get("name", "?"), "level": level, "line": line})
        return out
    except Exception as exc:  # noqa: BLE001 - one broken status file must not hide the rest of status
        return [{"name": "?", "level": gates.WARN, "line": f"could not read the job status files: {type(exc).__name__}"}]


def _data(now: datetime) -> list[dict]:
    """The same gates, in the same order, that ``python -m athena.ops check`` runs."""
    try:
        return [{"level": gate.level, "line": f"{gate.name}: {gate.detail}"} for gate in gates.all_gates(now)]
    except Exception as exc:  # noqa: BLE001
        return [{"level": gates.WARN, "line": f"could not run the data checks: {type(exc).__name__}"}]


def _keys() -> dict[str, str]:
    """Only whether each key is set. The value is never kept, shown or logged."""
    return {name: "set" if read_setting(name) else "not set" for name in KEYS}


def _run(args: dict) -> dict:
    port = args.get("port", DEFAULT_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"port must be a whole number from 1 to 65535, got {port!r}")
    now = datetime.now(timezone.utc)
    return ok(
        {
            "dashboard": {"up": _probe_dashboard(port), "port": port},
            "jobs": _jobs(now),
            "data": _data(now),
            "keys": _keys(),
        }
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
