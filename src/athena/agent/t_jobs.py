"""The ``jobs_list`` tool: the background jobs' health rows plus the supervisor's switches."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from athena.agent import t_status
from athena.agent.envelope import ok
from athena.agent.tools import Tool, register
from athena.ops import supervisor

REPO_ROOT = Path(__file__).resolve().parents[3]


def _tasks(config: dict) -> list[dict]:
    """Every job the supervisor runs, with its gap and whether ``jobs.json`` switched it off.

    The checks are the supervisor's own, so this shows what it will do. A hand-written
    ``every_hours`` that is not a mapping is ignored the way a bad value is.
    """
    safe = config if isinstance(config.get("every_hours") or {}, dict) else {k: v for k, v in config.items() if k != "every_hours"}
    return [
        {
            "name": task.name,
            "enabled": task.name not in (safe.get("disabled") or []),
            "every_hours": supervisor.gap_hours(task, safe),
            "default_every_hours": task.every_hours,
        }
        for task in supervisor.TASKS
    ]


def jobs_list(root: Path = REPO_ROOT) -> dict:
    """The health rows ``status`` shows, the supervisor's jobs, and the contents of ``.athena/jobs.json`` when it exists."""
    path = root / supervisor.CONFIG_PATH
    present = path.is_file()
    config = supervisor.load_config(path) if present else {}
    shown = {key: config[key] for key in ("disabled", "every_hours") if key in config}  # only the keys the supervisor reads
    return ok(
        {
            "jobs": t_status._jobs(datetime.now(timezone.utc)),
            "supervisor": _tasks(config),
            "switches": {"file": supervisor.CONFIG_PATH.as_posix(), "present": present, "config": shown},
        }
    )


register(
    Tool(
        name="jobs_list",
        summary="How the background data jobs are doing, and which the supervisor runs, how often, and which are switched off",
        params=(),
        run=lambda args: jobs_list(REPO_ROOT),
        read_only=True,
    )
)
