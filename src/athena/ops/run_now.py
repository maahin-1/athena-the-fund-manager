"""Run one data job now, in the background, under the same locks as the supervisor's own run.

`start(name, root)` checks, in order, that the name is a job; that the job is not already running (the `running` field of its row in the supervisor's state, when that process is alive);
and that none of its locks is held: the lock every run of it takes (`job:<name>`), the locks the supervisor holds for it, and the locks its own process takes. A held lock is a refusal
that names who holds it. Otherwise it starts `python -m athena.ops.supervisor --run NAME` as a detached child (see `athena.ops.detach`) and returns at once, without waiting. The job runs
even when it is switched off. The check is a courtesy to the person; the locks the child itself takes remain the final arbiter, and a race ends as that run's exit 6, recorded as its last
error."""
from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from athena.ops import detach, jobs, supervisor
from athena.ops.switches import JOB_NAMES


@dataclass(frozen=True)
class Refused:
    """Why a job was not started: the lock found held, the pid holding it and the job that holds it (or, for the job's own lock, who started the run that is going)."""

    lock: str
    pid: int
    job: str
    by: str = ""

    @property
    def text(self) -> str:
        if self.lock.startswith("job:"):
            started = f", started by {self.by}" if self.by else ""
            return f"{self.job} is already running (pid {self.pid}{started})"
        return f"{self.lock} is held by pid {self.pid} ({self.job})"


def _clear_running(name: str, root: Path, judged: dict[str, Any]) -> None:
    """Remove the `running` note that was judged dead, and only that one: a run that started since (the loop's, or another run now) has written its own, which stays."""
    def change(state: dict[str, Any]) -> bool:
        row = (state.get("tasks") or {}).get(name)
        if not isinstance(row, dict) or row.get("running") != judged:
            return False
        row.pop("running")
        return True

    try:
        supervisor.update_state(change, root / supervisor.STATE_PATH)
    except OSError:  # the row is only a note; the locks decide
        pass


def _refusal(name: str, root: Path) -> Refused | None:
    task = next(t for t in supervisor.TASKS if t.name == name)
    row = (supervisor.load_state(root / supervisor.STATE_PATH).get("tasks") or {}).get(name) or {}
    running = row.get("running") if isinstance(row, dict) else None
    if isinstance(running, dict):
        try:
            pid = int(running.get("pid", 0) or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid > 0 and jobs.pid_alive(pid):
            return Refused(supervisor.job_lock(name), pid, name, str(running.get("by", "")))
        _clear_running(name, root, running)  # a row left by a process that is gone says nothing about now
    for lock in dict.fromkeys((supervisor.job_lock(name), *task.locks, *task.own_locks)):
        held = jobs.holder(lock, root / jobs.LOCK_DIR)
        if held is not None:
            return Refused(lock, held[0], held[1])
    return None


def start(name: str, root: Path, spawn: Callable[..., int] = detach.spawn_detached, python: str = sys.executable) -> dict[str, Any]:
    """Start the job `name` now. Returns `{"started": True, "job", "pid"}`, or `{"started": False, "refused", "lock", "holder_pid", "holder_job"}`. An unknown name raises `ValueError`."""
    if name not in JOB_NAMES:
        raise ValueError(f"unknown job: {name!r:.40}; the jobs are: {', '.join(JOB_NAMES)}")
    root = Path(root)
    refused = _refusal(name, root)
    if refused is not None:
        return {"started": False, "refused": refused.text, "lock": refused.lock, "holder_pid": refused.pid, "holder_job": refused.job}
    pid = spawn([python, "-m", "athena.ops.supervisor", "--run", name], root, stderr=root / "logs" / "jobs" / f"run-now-{name}.err")
    return {"started": True, "job": name, "pid": pid}
