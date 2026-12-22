"""The jobs tools: ``jobs_list`` (the health rows, the supervisor's jobs and the switches) and the ones that change them: ``jobs_on``, ``jobs_off``, ``jobs_every``, ``jobs_run`` and ``jobs_schedule``.

The switches are written only by ``athena.ops.switches``, a job is started only by ``athena.ops.run_now`` and the operating-system task only by ``athena.ops.schedule``; these tools check
nothing of their own and pass the answer on. Text that leaves here about a job (its last error) was redacted and cut where the supervisor recorded it, and is passed through the same
redaction again.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from athena.agent import paths, t_status
from athena.agent.envelope import fail, ok
from athena.agent.tools import Param, Tool, register
from athena.ops import jobs, run_now, schedule, supervisor, switches
from athena.ops.cli import CHECKS_PATH, read_checks

SCHEDULE_CACHE_SECONDS = 60.0
SCHEDULE_FAILURE_SECONDS = 300.0  # an answer that is a problem (the scheduler is slow or missing) is not asked for again for this long
SCHEDULE_TIMEOUT_SECONDS = 8.0  # below the helper's own 15 second limit (`models::LIMIT` in terminal/src/models.rs), so a slow scheduler never gets the shared helper ended
_schedule_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_refreshing: set[str] = set()
_lock = threading.Lock()


def reset_schedule_cache() -> None:
    """Forget the schedule answers kept for a minute (after the schedule was changed, and in tests)."""
    with _lock:
        _schedule_cache.clear()
        _refreshing.clear()


def _ask_scheduler(root: Path) -> dict[str, Any]:
    try:
        return schedule.status(root, timeout=SCHEDULE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - never an error of the tool; a failed test guard is not an Exception and still gets through
        return {"registered": None, "problem": supervisor.clip(f"{type(exc).__name__}: {exc}")}


def _remember(key: str, answer: dict[str, Any]) -> None:
    with _lock:
        _schedule_cache[key] = (time.monotonic(), answer)
        _refreshing.discard(key)


def _fresh(held: tuple[float, dict[str, Any]]) -> bool:
    limit = SCHEDULE_FAILURE_SECONDS if held[1].get("problem") else SCHEDULE_CACHE_SECONDS
    return time.monotonic() - held[0] < limit


def _schedule(root: Path, background: bool = False) -> dict[str, Any]:
    """The schedule's state from the operating system's own scheduler, asked at most once a minute (a failure: once in five), each time for at most `SCHEDULE_TIMEOUT_SECONDS`.

    `background` is for a long-lived caller that others share (the dashboard's settings helper): it never waits for the scheduler. It answers at once with what it last knew (or `registered:
    None` and `pending: True` before the first answer) and asks in a thread of its own, so a slow scheduler costs nobody a deadline."""
    key = str(root)
    with _lock:
        held = _schedule_cache.get(key)
    if held is not None and _fresh(held):
        return held[1]
    if not background:
        answer = _ask_scheduler(root)
        _remember(key, answer)
        return answer
    with _lock:
        starting = key not in _refreshing
        _refreshing.add(key)
    if starting:
        threading.Thread(target=lambda: _remember(key, _ask_scheduler(root)), daemon=True, name="schedule-status").start()
    return held[1] if held is not None else {"registered": None, "problem": "", "pending": True}


def _text(value: Any) -> str:
    return supervisor.clip(value) if isinstance(value, str) and value else ""


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _due(task: Any, state: dict, config: dict, now: datetime) -> bool | None:
    try:
        return bool(supervisor.is_due(task, state, config, now))
    except Exception:  # noqa: BLE001 - a damaged row says "not known", not an error of the whole view
        return None


def _local(text: Any, root: Path) -> Any:
    """A text without this machine's folder names: the chat's model, which may be a third party's, is told paths relative to the project, never the user's name."""
    if not isinstance(text, str):
        return text
    for base in {str(root), str(Path(root).resolve()), Path(root).as_posix()}:
        text = text.replace(base, ".")
    return text


def _slim_schedule(answer: dict[str, Any], root: Path) -> dict[str, Any]:
    out = {key: _local(value, root) for key, value in answer.items()}
    command = out.get("command")
    if isinstance(command, str) and " -m " in command:
        program, rest = command.split(" -m ", 1)
        out["command"] = re.split(r"[\\/]", program.strip('"'))[-1] + " -m " + rest
    return out


def _tasks(config: dict, state: dict | None = None, now: datetime | None = None) -> list[dict]:
    """Every job the supervisor runs, with its gap, whether ``jobs.json`` switched it off, and what the supervisor's state says of its last run.

    The checks are the supervisor's own, so this shows what it will do: ``config`` is read the way the supervisor reads it (a wrong shape is ignored).
    """
    safe = supervisor.normalise_config(config)
    off = supervisor.disabled_names(safe)
    state = state or {}
    now = now or datetime.now(timezone.utc)
    held = state.get("tasks")
    held = held if isinstance(held, dict) else {}
    rows = []
    for task in supervisor.TASKS:
        row = held.get(task.name)
        row = row if isinstance(row, dict) else {}  # a hand-edited state file: one bad row must not blank the view
        running = row.get("running")
        running = {k: running.get(k) for k in ("pid", "since", "by")} if isinstance(running, dict) and supervisor._running_alive(running) else None
        rows.append(
            {
                "name": task.name,
                "enabled": task.name not in off,
                "every_hours": supervisor.gap_hours(task, safe),
                "default_every_hours": task.every_hours,
                "running": running,
                "last_start": row.get("last_start"),
                "last_end": row.get("last_end"),
                "last_ok": row.get("last_ok"),
                "last_exit": row.get("last_exit"),
                "last_reason": row.get("last_reason"),
                "last_error": _text(row.get("last_error")),
                "fail_streak": _count(row.get("fail_streak")),
                "next_due": row.get("next_due") if isinstance(row.get("next_due"), str) else None,
                "due_now": _due(task, state, safe, now),
            }
        )
    return rows


def _row(name: str, root: Path) -> dict:
    state = supervisor.load_state(root / supervisor.STATE_PATH)
    config = supervisor.load_config(root / supervisor.CONFIG_PATH)
    return next(row for row in _tasks(config, state) if row["name"] == name)


def jobs_list(root: Path | None = None, background: bool = False) -> dict:
    """The health rows ``status`` shows, the supervisor's jobs, the contents of ``.athena/jobs.json`` when it exists, the supervisor process, the operating-system schedule and the last checks."""
    root = Path(root or paths.ROOT)
    path = root / supervisor.CONFIG_PATH
    present = path.is_file()
    config = supervisor.load_config(path) if present else {}
    shown = {key: config[key] for key in ("disabled", "every_hours") if key in config}  # only the keys the supervisor reads
    state = supervisor.load_state(root / supervisor.STATE_PATH)
    pid = state.get("pid")
    pid = pid if isinstance(pid, int) and not isinstance(pid, bool) else 0
    return ok(
        {
            "jobs": t_status._jobs(datetime.now(timezone.utc)),
            "supervisor": _tasks(config, state),
            "supervisor_process": {"running": pid > 0 and jobs.pid_alive(pid), "pid": pid or None, "heartbeat": state.get("heartbeat")},
            "schedule": _slim_schedule(_schedule(root, background), root),
            "checks": read_checks(root / CHECKS_PATH),
            "switches": {"file": supervisor.CONFIG_PATH.as_posix(), "present": present, "config": shown, "problem": _local(switches.read_switches(path).problem, root) if present else ""},
        }
    )


def _change(name: str, change: Any) -> dict:
    root = Path(paths.ROOT)
    try:
        change(root / supervisor.CONFIG_PATH)
    except switches.SwitchesUnusable as exc:
        return fail(supervisor.clip(str(exc)), "fix the file by hand or delete it; the dashboard does not overwrite a file it cannot read")
    except ValueError as exc:
        return fail(supervisor.clip(str(exc)), f"the jobs are: {', '.join(switches.JOB_NAMES)}; hours are from {switches.MIN_HOURS:g} to {switches.MAX_HOURS}")
    except OSError as exc:  # the lock was held too long, the folder cannot be written
        return fail(f"the jobs file could not be changed: {type(exc).__name__}: {exc}"[:300], "try again in a moment")
    return ok({"job": _row(name, root)})


def jobs_set_enabled(name: str, enabled: bool) -> dict:
    return _change(name, lambda path: switches.set_enabled(name, enabled, path))


def jobs_set_every(name: str, hours: Any) -> dict:
    return _change(name, lambda path: switches.set_every(name, hours, path))


def jobs_run(name: str) -> dict:
    """Start the job now in the background, or say who holds a lock of it. Never waits for the job."""
    try:
        return ok(run_now.start(name, Path(paths.ROOT)))
    except ValueError as exc:
        return fail(supervisor.clip(str(exc)), f"the jobs are: {', '.join(switches.JOB_NAMES)}")
    except OSError as exc:
        return fail(f"the job could not be started: {type(exc).__name__}: {exc}"[:300], "check the python in use and the folder")


def jobs_schedule(action: str) -> dict:
    root = Path(paths.ROOT)
    reset_schedule_cache()
    call = {"on": schedule.enable, "off": schedule.disable, "status": schedule.status}.get(action)
    if call is None:
        return fail(f"unknown action: {action!r:.40}", "use on, off or status")
    result = call(root)
    reset_schedule_cache()
    if action != "status" and result.get("problem"):  # a registration or a removal that did not work is not a success
        return fail(result["problem"], "the answer's fields say what the scheduler reported; try `athena jobs schedule status`")
    return ok(result)


_NAME = Param("name", str, "the job", choices=switches.JOB_NAMES)

register(
    Tool(
        name="jobs_list",
        summary="How the background data jobs are doing, which the supervisor runs, how often, which are switched off, what is running, the last errors, the schedule and the last checks",
        params=(),
        run=lambda args: jobs_list(),
        read_only=True,
    )
)
register(
    Tool(
        name="jobs_on",
        summary="Switch a background data job on. Writes .athena/jobs.json; the supervisor reads it at its next step",
        params=(_NAME,),
        run=lambda args: jobs_set_enabled(args["name"], True),
        read_only=False,
    )
)
register(
    Tool(
        name="jobs_off",
        summary="Switch a background data job off. Writes .athena/jobs.json; the supervisor reads it at its next step (a run already going is not stopped)",
        params=(_NAME,),
        run=lambda args: jobs_set_enabled(args["name"], False),
        read_only=False,
    )
)
register(
    Tool(
        name="jobs_every",
        summary=f"Change how many hours a background data job waits after a good run ({switches.MIN_HOURS:g} to {switches.MAX_HOURS}); the job's default clears the change. Writes .athena/jobs.json",
        params=(_NAME, Param("hours", float, "hours between runs")),
        run=lambda args: jobs_set_every(args["name"], args["hours"]),
        read_only=False,
    )
)
register(
    Tool(
        name="jobs_run",
        summary="Start a background data job now, in the background, also when it is switched off. It uses the network and some jobs call a model; it is refused, naming the holder, while a lock of the job is held",
        params=(_NAME,),
        run=lambda args: jobs_run(args["name"]),
        read_only=False,
    )
)
register(
    Tool(
        name="jobs_schedule",
        summary="Register (on), remove (off) or look at (status) the operating-system task that runs the data jobs while the dashboard is closed; it is off unless asked for",
        params=(Param("action", str, "on, off or status", choices=("on", "off", "status")),),
        run=lambda args: jobs_schedule(args["action"]),
        read_only=False,
    )
)
