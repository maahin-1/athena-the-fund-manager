"""Keeps the data fresh while the software is on: runs each data job when it is due, one at a time, and stops when the software does.

    python -m athena.ops.supervisor [--parent-pid PID] [--once]     (the terminal starts this itself; running it by hand does the same)
    python -m athena.ops.supervisor --list                           the jobs, when each last ran and when it is next due, what is running and the last error
    python -m athena.ops.supervisor --run NAME                       run that one job now, also when it is switched off or not due; exits with the job's own code
    python -m athena.ops.supervisor --clear-unresolved LOCK          the operator's decision that the process behind an unresolved lock is gone (see below)

The operating system schedules nothing unless the person asks: the person starts the software, the software starts this, and this ends with it (`--parent-pid` is the process to follow). An optional operating-system task that runs `--once` while the software is closed exists, but it is registered only by `athena jobs schedule on` and is off by default. Every job it runs is
one of the resumable jobs in this repository, started as a child process with the same command a person would type, so a job that dies, is refused by the exchange, or finds the language model down
costs only its own turn. The jobs run sequentially, in the order below, which is the order they matter in; when one is not due the next is looked at.

How a job's end is read (its exit code):
    0   done; next run after `every_hours`
    3   the exchange stalled or refused; try again in 2 hours
    4   the language model did not answer; try again in 6 hours (only the jobs that need a model end this way)
    5   a store would not answer; try again in 30 minutes
    6   another job holds the lock (the person started one by hand); try again in 10 minutes
    124 ran past its time limit and was ended here; 130 stopped because the software closed (both are this supervisor's own codes)
    other   a failure; backs off 30 minutes, doubling per failure in a row, up to 6 hours
Every job also takes a lock of its own, `job:<name>`, so a job is never run twice at once (by the loop and by `--run`, or by two supervisors). A second supervisor waits for the first
as long as the software that started it (`--parent-pid`) lives; one started by a schedule (`--once`) gives up at once with exit 6 and says who holds the lock.
State is kept in `.athena/supervisor.json` (changed only through `update_state`, under a short file lock, so two processes lose nothing) so a restart of the software carries on where it
was. Each job's row also says what is running (`running`: pid, since, by), the last error (at most 300 characters, redacted) and the last line the job printed. `.athena/jobs.json` is written only by `athena.ops.switches` (the dashboard, `athena jobs on|off|every` and the chat; a hand edit is still read) and may hold
    {"disabled": ["annual_reports"], "every_hours": {"derivs": 24}}
to switch a job off or change its gap. The jobs that read the whole market go through the exchange, which is asked politely (the jobs keep their own spacing and share one lock)."""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from athena.ops import filelock, jobs
from athena.ops.jobs import LOCK_DIR, STATUS_DIR, Job, JobLocked, pid_alive

STATE_PATH = Path(".athena") / "supervisor.json"
CONFIG_PATH = Path(".athena") / "jobs.json"
LOG_DIR = Path("logs") / "jobs"
MAX_LOG_BYTES = 5_000_000
LOOP_SECONDS = 20.0
WAIT_FOR_OLD_ATTEMPTS = 13  # about a minute
BACKOFF_HOURS = {3: 2.0, 4: 6.0, 5: 0.5, 6: 10 / 60}
FAIL_BACKOFF_HOURS = 0.5
FAIL_BACKOFF_MAX_HOURS = 6.0
TERMINATE_WAIT = 20.0  # seconds a child is given to leave after terminate() before it is killed
KILL_WAIT = 10.0  # seconds it is given to be gone after kill() before its exit is called unconfirmed
TIMED_OUT, STOPPED = 124, 130  # exit codes this supervisor gives a job it ended itself (the job's own codes 3-6 are the exchange, model, store and lock)
ONCE_DEADLINE_HOURS = 22.5  # a scheduled `--once` run ends itself this long after it began: the system scheduler's own hard stop (23 h) would end it without the care `end_child` takes
WAIT_FOR_PARENT_SECONDS = 30.0  # a supervisor started by the software looks at the lock of the one before it this often, for as long as the software lives
ERROR_CHARS = 300  # what is kept of a job's last error and last output line
MAX_GAP_HOURS = 24 * 31  # the longest gap a job file can ask for; also what keeps `timedelta` from overflowing on a hand-written huge number
TAIL_BYTES = 8192  # how much of the end of a job's log is read to find its last line
EXIT_MEANING: dict[int, str] = {
    3: "the exchange stalled or refused",
    4: "the language model did not answer",
    5: "a store would not answer",
    6: "another job holds a lock it needs",
    TIMED_OUT: "ran past its time limit",
    STOPPED: "stopped because the software closed",
}


@dataclass(frozen=True)
class Task:
    name: str
    argv: tuple[str, ...]  # what follows `python -u -m`
    every_hours: float
    locks: tuple[str, ...] = ()  # taken by the supervisor for a job that does not take its own (the fundamentals jobs do)
    max_hours: float = 8.0  # a run longer than this is ended and counted as a failure
    own_locks: tuple[str, ...] = ()  # the locks the job's own process takes (run now reads this to refuse up front, with the holder's name); the supervisor never takes these


def job_lock(name: str) -> str:
    """The lock every run of the job `name` takes, so the job is never run twice at once."""
    return f"job:{name}"


TASKS: tuple[Task, ...] = (
    Task("prices", ("athena.warehouse.build", "--budget-minutes", "150"), 6, ("nse", "writer:warehouse.duckdb"), 3),
    Task("derivs", ("athena.derivs.ingest", "--since", "2020-01-01"), 6, ("nse", "writer:derivs.duckdb"), 3),
    Task("events", ("athena.warehouse.events",), 12, ("nse", "writer:warehouse.duckdb"), 1),
    Task("evidence", ("athena.evidence.collect",), 1, (), 0.3, ("writer:evidence.duckdb",)),  # takes its own writer lock
    Task("evidence_nse", ("athena.evidence.structured",), 1, (), 0.3),  # insider trades, FII/DII, board meetings; each only when due
    Task("ipo", ("athena.ipo.collect",), 2, (), 0.2),  # the IPO calendar, subscription, listings and SEBI drafts
    Task("evidence_claims", ("athena.evidence.verify",), 1, (), 0.3),  # read new items for claims and check them against our own data
    Task("index_members", ("athena.warehouse.members",), 24 * 7, ("nse", "writer:warehouse.duckdb"), 1),
    Task("fundamentals_ingest", ("athena.fundamentals.ingest", "--universe", "all", "--resume"), 24, (), 12, ("nse", "writer:fundamentals.duckdb")),
    Task("holdings", ("athena.fundamentals.holdings", "--universe", "all", "--resume"), 24, (), 12, ("nse", "writer:fundamentals.duckdb")),
    Task("documents", ("athena.fundamentals.documents", "--universe", "all", "--resume"), 24, (), 12, ("nse", "writer:fundamentals.duckdb")),
    Task("annual_reports", ("athena.fundamentals.annual_reports", "--universe", "nifty500", "--resume", "--back-to", "2016"), 24, (), 12, ("nse", "writer:fundamentals.duckdb")),
    Task("valuation_snapshot", ("athena.valuation", "snapshot"), 24, ("writer:valuation_ledger.duckdb",), 1),
    Task("checks", ("athena.ops", "check", "--record"), 6, (), 0.2),
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class StateUnreadable(OSError):
    """The state file exists but cannot be read as the supervisor's state. The text holds the path and none of the content."""


def load_state(path: Path = STATE_PATH) -> dict[str, Any]:
    """The state for reading: a missing or unusable file reads as empty. Never use this to write back; `update_state` refuses to."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"tasks": {}}
    return data if isinstance(data, dict) else {"tasks": {}}


def read_state(path: Path = STATE_PATH, tries: int = 3, pause: float = 0.05) -> dict[str, Any]:
    """The state for changing: `{"tasks": {}}` only when there is no file. A file that is there but cannot be read (a transient sharing error, a hand-made syntax error) is retried
    and then refused with `StateUnreadable`, so a write never replaces the recorded rows and unresolved-child records with an empty state. A byte-order mark is accepted."""
    path = Path(path)
    for attempt in range(max(1, tries)):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return {"tasks": {}}
        except OSError:
            if attempt + 1 < tries:
                time.sleep(pause)
                continue
            raise StateUnreadable(f"{path} could not be read; the supervisor's state is left as it is") from None
        try:
            data = json.loads(text)
        except ValueError:
            raise StateUnreadable(f"{path} is not a state file the supervisor can read; fix it or delete it (it holds the record of unresolved children)") from None
        if not isinstance(data, dict):
            raise StateUnreadable(f"{path} is not a state file the supervisor can read; fix it or delete it (it holds the record of unresolved children)")
        return data
    return {"tasks": {}}  # not reached


def save_state(state: dict[str, Any], path: Path = STATE_PATH) -> None:
    """Write the whole state at once. Anything that changes the state while another process may too goes through `update_state`, which does this under the file's lock."""
    filelock.write_json_atomic(Path(path), state)


def update_state(change: Callable[[dict[str, Any]], bool | None], path: Path = STATE_PATH) -> dict[str, Any]:
    """Load the state, let `change` alter it in place and save it, all under the state file's short lock, so a supervisor and a run-now process never lose each other's rows. `change`
    may return False to say it altered nothing (the file is then not written). Returns the state as it was left."""
    path = Path(path)
    with filelock.locked(path):
        state = read_state(path)
        if change(state) is not False:
            filelock.write_json_atomic(path, state)
    return state


def valid_gap(value: Any) -> bool:
    """Whether `value` can be a job's gap in hours: a real number (not a bool), finite, above zero and no more than `MAX_GAP_HOURS`."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 < value <= MAX_GAP_HOURS


def normalise_config(data: Any) -> dict[str, Any]:
    """The one reading of a jobs file, shared by the supervisor, the switches and the agent tools. A `disabled` that is not a list and an `every_hours` that is not an object are
    dropped (the file is then read as if it did not say that), `disabled` keeps only its strings, and `every_hours` keeps only the entries that are usable gaps. Other keys stay."""
    if not isinstance(data, dict):
        return {}
    config = {key: value for key, value in data.items() if key not in ("disabled", "every_hours")}
    if isinstance(data.get("disabled"), list):
        config["disabled"] = [item for item in data["disabled"] if isinstance(item, str)]
    if isinstance(data.get("every_hours"), dict):
        config["every_hours"] = {name: hours for name, hours in data["every_hours"].items() if isinstance(name, str) and valid_gap(hours)}
    return config


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    """The person's own file; a bad file is ignored (the jobs run with their defaults) rather than stopping the data from updating. Wrong shapes are normalised, never raised on."""
    try:
        return normalise_config(json.loads(Path(path).read_text(encoding="utf-8-sig")))  # utf-8-sig: Windows tools write a byte-order mark, which plain utf-8 reads as bad JSON
    except (OSError, ValueError):
        return {}


def disabled_names(config: dict[str, Any]) -> set[str]:
    """The jobs a config switches off (a config that was not normalised is read as safely)."""
    disabled = config.get("disabled")
    return {item for item in disabled if isinstance(item, str)} if isinstance(disabled, list) else set()


def gap_hours(task: Task, config: dict[str, Any]) -> float:
    every = config.get("every_hours")
    override = every.get(task.name) if isinstance(every, dict) else None
    return float(override) if valid_gap(override) else task.every_hours


def is_due(task: Task, state: dict[str, Any], config: dict[str, Any], now: datetime) -> bool:
    if task.name in disabled_names(config):
        return False
    row = state.get("tasks", {}).get(task.name)
    if not row:
        return True
    try:
        until = datetime.fromisoformat(row.get("next_due", ""))
    except ValueError:
        return True
    return now >= until


def after_run(task: Task, row: dict[str, Any], code: int, now: datetime, config: dict[str, Any]) -> dict[str, Any]:
    """The task's row after a run that ended with `code`: when it may run next, and how many failures in a row."""
    row = dict(row)
    row.update({"last_end": now.isoformat(timespec="seconds"), "last_exit": code})
    if code == 0:
        row.update({"last_ok": row["last_end"], "fail_streak": 0, "next_due": (now + timedelta(hours=gap_hours(task, config))).isoformat(timespec="seconds")})
    elif code in BACKOFF_HOURS:
        row["next_due"] = (now + timedelta(hours=BACKOFF_HOURS[code])).isoformat(timespec="seconds")
    else:
        streak = int(row.get("fail_streak", 0)) + 1
        wait = min(FAIL_BACKOFF_MAX_HOURS, FAIL_BACKOFF_HOURS * 2 ** (streak - 1))
        row.update({"fail_streak": streak, "next_due": (now + timedelta(hours=wait)).isoformat(timespec="seconds")})
    return row


# --- unresolved children: lifecycle state, kept apart from the per-attempt result of a run
# A task's row keeps `unconfirmed_child`: the newest child that was ended but not confirmed gone (pid, locks, handover), with `previous` holding older ones. A run that is refused, retried,
# fails or succeeds says nothing about such a child, so no run removes it. It leaves only when its exit is confirmed (a known pid that is no longer running) or an operator resolves its
# locks durably (`resolve_unresolved`). An unknown pid is never confirmed.
def unpack(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The unresolved-child records on a task row, newest first."""
    head = row.get("unconfirmed_child")
    if not isinstance(head, dict):
        return []
    return [{k: v for k, v in head.items() if k != "previous"}, *(dict(p) for p in head.get("previous") or [] if isinstance(p, dict))]


def pack(records: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    if not records:
        return None
    head, *rest = records
    return {**head, "previous": list(rest)} if rest else dict(head)


def is_open(record: dict[str, Any]) -> bool:
    """Whether a child record is still unresolved: its pid is unknown, or the process is still running."""
    pid = int(record.get("pid", 0) or 0)
    return pid <= 0 or jobs.pid_alive(pid)


def open_locks(state: dict[str, Any]) -> set[str]:
    """Every lock the durable state still lists as held by an unresolved child."""
    return {lock for row in (state.get("tasks") or {}).values() for record in unpack(row) if is_open(record) for lock in record.get("locks") or []}


def resolve_unresolved(lock: str, state_path: Path = STATE_PATH, lock_dir: Path = LOCK_DIR, now: datetime | None = None) -> dict[str, Any]:
    """The operator's decision that the writer behind `lock` is gone, applied durably: the lock is dropped from every unresolved-child record in the state file (a record left with
    no lock to guard is removed), an audit entry is added under `operator_resolutions`, and only then the lock record and any in-memory block are removed, so startup recovery cannot put
    it back. If saving the state fails this raises and the lock is left blocked. A running supervisor drops its own in-memory block for the lock at its next step."""
    touched: list[str] = []

    def change(state: dict[str, Any]) -> None:
        for name, row in (state.get("tasks") or {}).items():
            records, changed = unpack(row), False
            for record in records:
                if lock in (record.get("locks") or []):
                    record["locks"] = [item for item in record["locks"] if item != lock]
                    record["operator_cleared"] = [*record.get("operator_cleared", []), lock]
                    changed = True
            if not changed:
                continue
            packed = pack([r for r in records if r.get("locks") or "operator_cleared" not in r])  # a record whose only locks were cleared guards nothing
            if packed:
                row["unconfirmed_child"] = packed
            else:
                row.pop("unconfirmed_child", None)
            touched.append(name)
        state.setdefault("operator_resolutions", []).append({"lock": lock, "at": (now or _now()).isoformat(timespec="seconds"), "tasks": touched})

    update_state(change, state_path)
    removed = jobs.clear_unresolved(lock, lock_dir)
    return {"lock": lock, "tasks": touched, "lock_record_removed": removed}


def _exited(proc: subprocess.Popen, timeout: float) -> bool:
    """Whether `proc` has gone, waiting up to `timeout` seconds for it. Only a returned wait or a set return code counts; a timeout or an error is not confirmation."""
    try:
        proc.wait(timeout=timeout)
        return True
    except subprocess.TimeoutExpired:
        return proc.poll() is not None
    except OSError:
        return proc.poll() is not None


def _kill(proc: subprocess.Popen) -> None:
    """Kill the child and what it started. On Windows `Popen.kill` ends only the one process, so a real child is ended with its whole tree first (taskkill /T); a stand-in (a test's fake)
    is just killed."""
    if os.name == "nt" and isinstance(proc, subprocess.Popen) and proc.pid:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=15, check=False, creationflags=0x08000000)
        except (OSError, subprocess.SubprocessError):
            pass
    proc.kill()


def end_child(proc: subprocess.Popen, terminate_wait: float = TERMINATE_WAIT, kill_wait: float = KILL_WAIT) -> bool:
    """End a child job: terminate, wait a bounded time, kill if it is still there, wait again. True only when the child's exit is confirmed (never merely because a signal was sent).

    Used for both a job past its time and a job running when the software closes, so the two cannot drift apart. It ends the child process only: grandchildren it started
    are not tracked (no process group or job object is used), a known limit; every job here runs its own work in one process."""
    for send, wait in ((proc.terminate, terminate_wait), (lambda: _kill(proc), kill_wait)):
        try:
            send()
        except OSError:  # already gone (or not ours to signal): the wait below decides whether it really has exited
            pass
        if _exited(proc, wait):
            return True
    return False


def _log_path(name: str, log_dir: Path = LOG_DIR) -> Path:
    return Path(log_dir) / f"{name}.log"


def _log_file(name: str, log_dir: Path = LOG_DIR):  # noqa: ANN202
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    path = _log_path(name, log_dir)
    if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
        path.replace(path.with_suffix(".log.old"))
    fh = path.open("ab")
    fh.write(f"\n=== {_now().isoformat(timespec='seconds')} start ===\n".encode())
    fh.flush()
    return fh


def _clip(text: str) -> str:
    """Text about a job that leaves this process: redacted (a key or token in a job's output never reaches the state file, the panel or a reply), then cut to `ERROR_CHARS`. The
    redaction is on the whole text first, so a secret near the cut is not left half showing."""
    text = " ".join(str(text).split())
    try:
        from athena.agent.tools import redact

        text = redact(text)
    except Exception:  # noqa: BLE001 - if the text cannot be made safe, it is not shown
        return "(text withheld: it could not be checked for secrets)"
    return text[:ERROR_CHARS]


clip = _clip  # the public name: text about a job (or a command) that leaves this process is redacted and cut with this


def _last_line(path: Path, offset: int = 0) -> str:
    """The last non-empty line a run printed: the end of the log (at most `TAIL_BYTES`) after `offset`, where the run began. Undecodable bytes are replaced, never raised."""
    try:
        with Path(path).open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(max(offset, 0), size - TAIL_BYTES))
            data = fh.read()
    except OSError:
        return ""
    for line in reversed(data.decode("utf-8", errors="replace").splitlines()):
        if line.strip():
            return line.strip()
    return ""


def _running_alive(running: dict[str, Any], alive: Callable[[int], bool] | None = None) -> bool:
    """Whether the process a row says is running a job is still there (a pid that is not a number is not)."""
    try:
        pid = int(running.get("pid", 0) or 0)
    except (TypeError, ValueError):
        return False
    return pid > 0 and (alive or pid_alive)(pid)


class Supervisor:
    def __init__(
        self, tasks: Sequence[Task] = TASKS, parent_pid: int = 0, state_path: Path = STATE_PATH, config_path: Path = CONFIG_PATH,
        spawn: Callable[[Task], subprocess.Popen] | None = None, clock: Callable[[], datetime] = _now, sleep: Callable[[float], None] = time.sleep,
        alive: Callable[[int], bool] = pid_alive, status_dir: Path = STATUS_DIR, lock_dir: Path = LOCK_DIR, log_dir: Path = LOG_DIR, by: str = "supervisor",
        monotonic: Callable[[], float] = time.monotonic, deadline: float | None = None,
    ):
        self.tasks, self.parent_pid, self._state_path, self._config_path = tuple(tasks), parent_pid, Path(state_path), Path(config_path)
        self._status_dir, self._lock_dir, self._log_dir, self._by = Path(status_dir), Path(lock_dir), Path(log_dir), by
        self._deadline, self.hit_deadline = deadline, False  # `deadline` is a value of `monotonic`: a scheduled run's own end
        self._log_offset = 0  # where in the job's log the current run began
        self.refused_lock = ""  # the lock that was found held
        self.refused_clearable = False  # whether it is an unresolved record with no known process (the only kind an operator clears)
        self._held_back: dict[str, str] = {}  # job name -> when it is next due, kept in memory when its result could not be written, so a failed write never means "run it again at once"
        self.refused = ""  # why `_run` returned 6 without starting the job: the lock it found held, and by whom
        self.run_error = ""  # a note from `_run` about the run's end (a child whose exit could not be confirmed)
        self._spawn, self._clock, self._sleep, self._alive, self._monotonic = spawn or self._start, clock, sleep, alive, monotonic
        self._stop = False
        self.unconfirmed: dict[str, Any] | None = None  # set by `_run` when the last job's child could not be confirmed to have exited
        self.recovery_errors: list[str] = []  # locks `recover` could not put back (the block then holds in memory only)

    # --- one child job ---
    def _start(self, task: Task) -> subprocess.Popen:
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW: no console flashes up for a background job
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        log = _log_file(task.name, self._log_dir)
        self._log_offset = log.tell()  # just after the start marker: what the job prints begins here
        return subprocess.Popen([sys.executable, "-u", "-m", *task.argv], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags, env=env)

    def _snapshot(self) -> None:
        """Publish a snapshot generation of the warehouse as it is before a job that writes it begins, so charts and pages read a validated copy while the job holds the real file (see
        athena.ops.snapshot). The job about to hold the file is named in the manifest. A failed publication is recorded in the snapshot status and never stops the job."""
        from athena.ops import snapshot

        snapshot.refresh(snapshot.WAREHOUSE, getattr(self, "_snapshot_job", None))

    def parent_gone(self) -> bool:
        return self.parent_pid > 0 and not self._alive(self.parent_pid)

    def _run(self, task: Task, on_start: Callable[[], None] | None = None) -> int:
        """Run one job to its end and return its exit code. Ends the job (code 130) when the software that started this has gone, and (code 124) when it runs past `max_hours`.

        Every run takes the job's own lock `job:<name>` first (no status file is written for it), then the locks the task lists, so the job is never run twice at once. A refused lock
        returns 6 and leaves the reason in `self.refused`. `on_start` is called once the locks are held, before the job is started.

        Ending a job means terminate, wait, kill if needed, wait again (`end_child`), and the job's writer lock is released only after its exit is confirmed. If it cannot be confirmed
        the locks are handed over as `unresolved` records (`Job.hand_over`): in the child's pid when it is known, or quarantined until an operator clears them when it is not. A lock
        that cannot be written is still refused in this process, and the outcome is recorded in `self.unconfirmed`, the state file (so `recover` can reinstate it after a restart)
        and the job's status error. The exit code is still 124 or 130."""
        self.unconfirmed, self.refused, self.refused_lock, self.run_error, self.hit_deadline = None, "", "", "", False
        self.refused_clearable = False
        # The job's own lock is kept apart from the task's locks. The task's locks have a status file, which is the supervisor's own record of the job; the job lock writes none, so a job
        # that keeps its own status file is not overwritten. An unconfirmed child keeps the task's locks in its name, which already refuses a second run of the job; the job lock is handed
        # over as well only when the task has no lock, since it is then the only thing that does.
        guard = Job(task.name, locks=(job_lock(task.name),), status_dir=self._status_dir, lock_dir=self._lock_dir, write_status=False)
        locks = Job(task.name, locks=task.locks, status_dir=self._status_dir, lock_dir=self._lock_dir) if task.locks else None
        try:
            guard.__enter__()
        except JobLocked as exc:
            self.refused, self.refused_lock, self.refused_clearable = str(exc), exc.lock, exc.clearable
            return 6
        try:
            if locks:
                locks.__enter__()
        except JobLocked as exc:
            guard.__exit__(None, None, None)
            self.refused, self.refused_lock, self.refused_clearable = str(exc), exc.lock, exc.clearable
            return 6
        code = 1
        error = ""
        proc = None
        try:
            if on_start:
                on_start()
            if "writer:warehouse.duckdb" in task.locks:
                self._snapshot_job = task.name
                self._snapshot()
            log = _log_path(task.name, self._log_dir)
            self._log_offset = log.stat().st_size if log.exists() else 0  # a spawn that writes no start marker leaves this as where the run begins
            proc = self._spawn(task)
            started = self._monotonic()
            while True:
                try:
                    code = proc.poll()
                    if code is not None:
                        return code
                except KeyboardInterrupt:  # Ctrl+C in a console: the child has no console of its own, so it is ended here, with its locks still held, as when the software closes
                    code = None
                    self._stop = True
                stopping = self._stop or self.parent_gone()
                moment = self._monotonic()
                past_deadline = self._deadline is not None and moment >= self._deadline
                over_time = moment - started > task.max_hours * 3600
                if stopping or past_deadline or over_time:
                    code = STOPPED if stopping else TIMED_OUT
                    self.hit_deadline = past_deadline and not stopping and not over_time
                    # The writer lock stays held until the child's exit is confirmed (the `finally` below runs after this returns).
                    if not end_child(proc):
                        pid = int(getattr(proc, "pid", 0) or 0)
                        handover = (locks or guard).hand_over(pid)
                        self.unconfirmed = {
                            "pid": pid, "since": self._clock().isoformat(timespec="seconds"), "ended_because": "timeout" if code == TIMED_OUT else "software closed",
                            "locks": list(task.locks) if locks else [job_lock(task.name)], "handover": handover.as_dict(),
                        }
                        error = f"child pid {pid or 'unknown'} was terminated and killed but its exit was not confirmed"
                        error += "; its locks are held in its name" if handover.ok else f"; lock handover incomplete: {handover.describe()}"
                    return code
                try:
                    self._sleep(2.0)
                except KeyboardInterrupt:
                    self._stop = True
        except BaseException:
            try:
                running = proc is not None and proc.poll() is None
            except BaseException:  # the child cannot even be asked: it is treated as running
                running = proc is not None
            if running:  # anything else that ends the run early must not leave its child running unguarded
                end_child(proc)
            raise
        finally:
            self.run_error = error
            if locks:
                locks.finish("done" if code == 0 else "stopped" if code == STOPPED and not error else "failed", code, error)
                locks.__exit__(None, None, None)
            guard.__exit__(None, None, None)

    def recover(self) -> None:
        """At start, after a restart: a child recorded as unconfirmed in the state file may still be running, and the old supervisor ending says nothing about it. While its pid is alive
        (or unknown) the locks it was holding are put back as unresolved records, so no conflicting job is scheduled; once the pid is confirmed gone the record is dropped. Locks that
        cannot be written are listed in `recovery_errors` and in the state file, and are still refused in this process's memory."""
        warnings: list[str] = []

        def change(state: dict[str, Any]) -> bool:
            changed = False
            warnings.clear()
            for row in (state.get("tasks") or {}).values():  # a run that was killed leaves its `running` behind: it is cleared when its process is gone
                running = row.get("running") if isinstance(row, dict) else None
                if isinstance(running, dict) and not _running_alive(running, self._alive):
                    row.pop("running", None)
                    changed = True
            for task in self.tasks:
                row = (state.get("tasks") or {}).get(task.name) or {}
                records = unpack(row)
                if not records:
                    continue
                still_open = [record for record in records if is_open(record)]
                if len(still_open) != len(records):  # confirmed gone; the lock record, if any, frees itself on the next take
                    packed = pack(still_open)
                    if packed:
                        row["unconfirmed_child"] = packed
                    else:
                        row.pop("unconfirmed_child", None)
                    changed = True
                for record in still_open:
                    pid = int(record.get("pid", 0) or 0)
                    held = record["locks"] if "locks" in record else list(task.locks)  # an emptied list (operator-cleared) reinstates nothing; only a record with no list at all falls back
                    outcome = jobs.reinstate(held, pid, task.name, self._lock_dir)
                    for name, error in outcome.failed:
                        warnings.append(f"{task.name}: lock {name} could not be reinstated ({error})")
            if warnings or changed:
                state["recovery_warnings"] = list(warnings)
                return True
            return False

        self._record(change)
        self.recovery_errors = list(warnings)

    def _record(self, change: Callable[[dict[str, Any]], bool | None]) -> bool:
        """`update_state` for the supervisor's own bookkeeping: a state file that is locked for too long or cannot be read costs this step its record and says so on one line, and never
        ends the loop (nothing restarts a supervisor that has died). True when the change was written."""
        try:
            update_state(change, self._state_path)
            return True
        except OSError as exc:
            print(f"supervisor: could not record state: {exc}", file=sys.stderr)
            return False

    # --- one run, recorded ---
    def _explain(self, task: Task, code: int, line: str) -> str:
        """The last error for a run that ended with `code` (not 0): what the code means, and the last line the job printed."""
        if code == 6 and self.refused:
            text = self.refused
            if self.refused_clearable:  # an unresolved record with no known process: nothing is running that could be waited for, only an operator can free it
                text += f"; no process is known to hold it: clear it with python -m athena.ops.supervisor --clear-unresolved {self.refused_lock}"
        elif code == TIMED_OUT and self.hit_deadline:
            text = f"still running when this scheduled run's {ONCE_DEADLINE_HOURS:g} h ended it; the next run starts it again"
        elif code == TIMED_OUT:
            text = f"ran past its {task.max_hours:g} h limit"
        else:
            text = EXIT_MEANING.get(code, f"exited with code {code}")
        if line:
            text += f"; last output: {line}"
        if self.run_error:
            text += f"; {self.run_error}"
        return _clip(text)

    def _execute(self, task: Task, config: dict[str, Any], in_loop: bool) -> int:
        """Run `task` once through `_run` and record the result with `after_run`. The row says it is running (pid, since, by) from the moment its locks are held until the run ends; a run
        refused at its locks never says so, since it would hide the run that holds them. `in_loop` is the supervisor's own loop: only that sets the top-level pid, heartbeat and running."""
        begun = self._clock()
        marker = begun.isoformat(timespec="seconds")
        started = False
        computed_due: list[str | None] = []  # what `finish` worked out for the next run, kept here in case its write fails

        def loop_begins(state: dict[str, Any]) -> None:
            state.update({"pid": os.getpid(), "heartbeat": marker, "running": task.name})

        def job_begins(state: dict[str, Any]) -> None:
            row = dict(state.setdefault("tasks", {}).get(task.name) or {})
            row.update({"last_start": marker, "running": {"pid": os.getpid(), "since": marker, "by": self._by}})
            state["tasks"][task.name] = row

        def on_start() -> None:
            nonlocal started
            started = self._record(job_begins)

        def clear_running(state: dict[str, Any]) -> None:
            ((state.get("tasks") or {}).get(task.name) or {}).pop("running", None)

        if in_loop:
            self._record(loop_begins)
        try:
            code = self._run(task, on_start)
        except BaseException:  # the job could not even be started: it is not running, whatever the row said
            if started:
                self._record(clear_running)
            raise
        end = self._clock()
        refused = code == 6 and bool(self.refused)
        line = _clip(_last_line(_log_path(task.name, self._log_dir), self._log_offset)) if not refused else ""  # redacted and cut

        def finish(state: dict[str, Any]) -> None:
            row = state.setdefault("tasks", {}).get(task.name) or {}
            holder = row.get("running")
            if refused and not started and isinstance(holder, dict) and _running_alive(holder, self._alive):
                # Another process is running this very job (a run now, or another supervisor): its row speaks for it. Nothing of what it wrote is touched; the loop only waits the usual
                # ten minutes before it looks again.
                if in_loop:
                    row["next_due"] = after_run(task, {}, 6, end, config)["next_due"]
                    state["tasks"][task.name] = row
                    state.update({"running": "", "heartbeat": end.isoformat(timespec="seconds")})
                return
            if refused and not in_loop:
                # Refused at its locks: whoever holds them is running the job, and its row speaks for it. Only the reason is recorded; its times, exit and next run are not touched.
                row["last_error"] = self._explain(task, code, line)
                state["tasks"][task.name] = row
                return
            if started:
                row.pop("running", None)
            if refused:
                row["last_start"] = marker
            if code == STOPPED:  # the software was closed: nothing about the job's health is learned from that
                row = {**row, "last_exit": STOPPED, "next_due": end.isoformat(timespec="seconds"), "last_output": line}
            else:
                row = after_run(task, row, code, end, config)
                computed_due[:] = [row.get("next_due")]
                row["last_output"] = line
                if code == 0:
                    row["last_error"] = ""
                    row.pop("last_reason", None)
                else:
                    row["last_error"] = self._explain(task, code, line)
                if code == TIMED_OUT:  # ended by this supervisor for running past max_hours: the job's fault, not an exchange (3), model (4), store (5) or lock (6) answer
                    row["last_reason"] = "deadline" if self.hit_deadline else "timeout"
            state["tasks"][task.name] = row
            # Children still unresolved from earlier attempts stay on the row whatever this attempt did: a refused retry (6) launched nothing, so it proves nothing about them.
            # Only a confirmed exit (or an operator's durable resolution, `resolve_unresolved`) removes one. This attempt's own unresolved child, if any, goes in front.
            older = [r for r in unpack(row) if is_open(r) and r.get("pid") != (self.unconfirmed or {}).get("pid")]
            packed = pack([*([self.unconfirmed] if self.unconfirmed else []), *older])
            if packed:
                row["unconfirmed_child"] = packed
            else:
                row.pop("unconfirmed_child", None)
            if in_loop:
                state.update({"running": "", "heartbeat": end.isoformat(timespec="seconds")})

        if self._record(finish):
            self._held_back.pop(task.name, None)
        elif code != STOPPED:
            # The result could not be written, so the file still says this job is due. Remember when it is next due here, so the loop does not start it again at once (an exit 3 would be
            # run again and again, with no two hour wait); the next write that works carries the real row.
            due = computed_due[0] if computed_due else after_run(task, {}, code, end, config)["next_due"]
            if due:
                self._held_back[task.name] = due
        return code

    def _held(self, task: Task, now: datetime) -> bool:
        """Whether this job's last result could not be written and it is not yet due by the time worked out then."""
        due = self._held_back.get(task.name)
        if not due:
            return False
        try:
            return now < datetime.fromisoformat(due)
        except ValueError:
            self._held_back.pop(task.name, None)
            return False

    # --- the loop ---
    def step(self) -> str | None:
        """Run the first due job, if any. Returns its name, or None when nothing was due."""
        try:
            state = read_state(self._state_path)  # strict: a state file that cannot be read must not look empty, or every job would be due at once
        except OSError as exc:
            print(f"supervisor: nothing run this step: {exc}", file=sys.stderr)
            return None
        config, now = load_config(self._config_path), self._clock()
        jobs.sync_quarantine(open_locks(state), self._lock_dir)  # an in-memory block follows the durable state, e.g. an operator's clear made by another process
        for task in self.tasks:
            if not is_due(task, state, config, now) or self._held(task, now):
                continue
            self._execute(task, config, in_loop=True)
            return task.name

        def idle(current: dict[str, Any]) -> None:
            current["heartbeat"] = now.isoformat(timespec="seconds")
            current.update({"pid": os.getpid(), "running": ""})

        self._record(idle)
        return None

    def run_task(self, name: str, config: dict[str, Any] | None = None) -> int:
        """Run the job `name` once now, whether or not it is switched off or due, and record the result. An unknown name raises `ValueError` before anything starts."""
        task = next((t for t in self.tasks if t.name == name), None)
        if task is None:
            raise ValueError(f"unknown job: {name}; the jobs are: {', '.join(t.name for t in self.tasks)}")
        return self._execute(task, load_config(self._config_path) if config is None else config, in_loop=False)

    def run(self, once: bool = False) -> None:
        self.recover()  # before anything is scheduled
        while not self._stop and not self.parent_gone():
            if self._deadline is not None and self._monotonic() >= self._deadline:
                return  # a scheduled run does not start anything after its own end
            ran = self.step()
            if once and ran is None:
                return
            if ran is None:
                for _ in range(int(LOOP_SECONDS)):
                    if self._stop or self.parent_gone():
                        return
                    self._sleep(1.0)

    def stop(self) -> None:
        self._stop = True


def run_one(name: str, by: str = "run now", **supervisor_kwargs: Any) -> int:
    """Run the job `name` once now, through the same `_run` as the loop (the same command, locks and timeout handling), also when it is switched off or not due, and record the result
    with `after_run`. Returns the job's exit code (6 when a lock is held: nothing was started). An unknown name raises `ValueError`. `by` is shown on the job's row while it runs."""
    return Supervisor(by=by, **supervisor_kwargs).run_task(name)


def describe(state: dict[str, Any], config: dict[str, Any], now: datetime, tasks: Sequence[Task] = TASKS) -> list[str]:
    lines = []
    for task in tasks:
        row = (state.get("tasks") or {}).get(task.name) or {}
        if task.name in disabled_names(config):
            lines.append(f"{task.name:<22} switched off in {CONFIG_PATH}")
        else:
            due = "due now" if is_due(task, state, config, now) else f"next {row.get('next_due', '?')}"
            ok = row.get("last_ok", "never")
            extra = f", {row['fail_streak']} failure(s) in a row" if row.get("fail_streak") else ""
            lines.append(f"{task.name:<22} last ok {ok}; last exit {row.get('last_exit', '-')}{extra}; {due}")
        running = row.get("running")
        if isinstance(running, dict) and _running_alive(running):
            lines.append(f"{'':<22} running: pid {running.get('pid', '?')} since {running.get('since', '?')}, started by {running.get('by', '?')}")
        if row.get("last_error"):
            lines.append(f"{'':<22} last error: {row['last_error']}")
        for record in unpack(row):
            lines.append(f"{'':<22} unresolved child: pid {record.get('pid') or 'unknown'} since {record.get('since', '?')}, holds {', '.join(record.get('locks') or []) or 'no lock'} ({record.get('ended_because', '?')})")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--parent-pid", type=int, default=0, help="end when this process ends (the terminal passes its own)")
    parser.add_argument("--once", action="store_true", help="run what is due now and stop")
    parser.add_argument("--list", action="store_true", help="show the jobs, when each is next due, what is running and the last error")
    parser.add_argument("--run", metavar="NAME", help="run that one job now, also when it is switched off or not due; exits with the job's own code")
    parser.add_argument("--clear-unresolved", metavar="LOCK", help="the operator's decision that the process behind an unresolved lock (e.g. writer:warehouse.duckdb) is gone: clears the lock and the saved recovery record")
    args = parser.parse_args(argv)
    if args.list:
        print("\n".join(describe(load_state(), load_config(), _now())))
        return 0
    if args.clear_unresolved:
        result = resolve_unresolved(args.clear_unresolved)
        print(f"{result['lock']}: lock record {'removed' if result['lock_record_removed'] else 'was not there'}; recovery record updated for {', '.join(result['tasks']) or 'no task'}")
        return 0
    if args.run:
        try:
            code = run_one(args.run, by="run now")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"{args.run}: exit {code}" + (f" ({EXIT_MEANING[code]})" if code in EXIT_MEANING else ""))
        return code
    attempt = 0
    while True:
        try:
            with Job("supervisor", locks=("supervisor",)):
                Supervisor(parent_pid=args.parent_pid, by="schedule" if args.once else "supervisor",
                           deadline=time.monotonic() + ONCE_DEADLINE_HOURS * 3600 if args.once else None).run(once=args.once)
            return 0
        except JobLocked as exc:
            attempt += 1
            if args.once:  # started by a schedule: the software's own supervisor is running, or another scheduled one; this one has nothing to wait for
                print(f"another supervisor is already running: {exc}", file=sys.stderr)
                return 6
            if args.parent_pid > 0:  # started by the software: wait for the one before it for as long as the software lives, so the software is never left without a supervisor
                if not pid_alive(args.parent_pid):
                    print(f"the software that started this has ended while waiting for another supervisor: {exc}", file=sys.stderr)
                    return 6
                if attempt == 1:
                    print(f"waiting for the supervisor that holds the lock: {exc}", file=sys.stderr)
                time.sleep(WAIT_FOR_PARENT_SECONDS)
                continue
            # the software was restarted while the old supervisor was still ending its job: wait for it to go, then take over
            if attempt >= WAIT_FOR_OLD_ATTEMPTS:
                print(f"another supervisor is already running: {exc}", file=sys.stderr)
                return 6
            time.sleep(5.0)


if __name__ == "__main__":
    raise SystemExit(main())
