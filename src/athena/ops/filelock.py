"""A short file lock and an atomic JSON write, for the small files more than one process changes (`.athena/jobs.json`, `.athena/supervisor.json`).

`locked(path)` is held for a read, a change and a write, a few milliseconds: not for a job's run (that is `athena.ops.jobs.Job`). The lock is the file `<path>.lock`, made with
`O_CREAT | O_EXCL` and holding `{"pid", "since"}`. A lock whose process is not running is taken over; only its owner removes it. The one gap: two processes that both find the same dead
holder at the same moment can both clear it; the second clear is guarded by reading the file again first, and the window is the few microseconds between that read and the unlink.

`write_json_atomic(path, data)` writes a temporary file beside the target and swaps it in with `os.replace`, so a reader sees the old file or the new one, never half of one. On Windows
`os.replace` fails with a sharing violation while another process has the target open for a moment; that is retried, then reported."""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from athena.ops import jobs

UNREADABLE_LOCK_SECONDS = jobs.UNREADABLE_LOCK_SECONDS  # a lock file with no readable record this old was left by a process that died between creating and filling it
MAX_HOLD_SECONDS = 60.0  # the lock is held for milliseconds; a record older than this is a leftover, whatever its pid says (a pid can be reused by an unrelated process)
_HELD: set[str] = set()  # the `since` tokens of the locks this process holds now: a record naming this pid with any other token was left by an earlier process that had the pid
_STALE_RECORD = {"pid": 0, "since": "1970-01-01T00:00:00+00:00"}  # what a lock that could not be removed is overwritten with: already stale


class LockTimeout(OSError):
    """The lock stayed held past the timeout. The text names the lock file and the holder's pid, never any file content."""


def _lock_file(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def _read_holder(lock: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _holder_pid(holder: dict[str, Any] | None) -> int:
    try:
        return int((holder or {}).get("pid", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _stale(lock: Path, holder: dict[str, Any] | None) -> bool:
    """Whether the lock's holder is gone: a record far older than any hold, a known pid that is not running, a record naming this process that it does not hold, or a record that never
    became readable and has sat there a while."""
    since = (holder or {}).get("since")
    if isinstance(since, str):
        try:
            if (datetime.now(timezone.utc) - datetime.fromisoformat(since)).total_seconds() > MAX_HOLD_SECONDS:
                return True
        except (TypeError, ValueError):
            pass
    pid = _holder_pid(holder)
    if pid > 0:
        if pid == os.getpid():
            return since not in _HELD
        return not jobs.pid_alive(pid)
    try:
        return time.time() - lock.stat().st_mtime > UNREADABLE_LOCK_SECONDS
    except OSError:
        return False  # gone already: the next attempt takes it


def _clear_stale(lock: Path, seen: dict[str, Any] | None) -> None:
    """Remove a dead holder's lock, unless the file changed since it was judged dead (checked again before every retry of the removal)."""
    def unchanged() -> bool:
        return _read_holder(lock) == seen

    if unchanged():
        jobs.unlink_retry(lock, still=unchanged)


@contextmanager
def locked(path: Path, timeout: float = 5.0, poll: float = 0.05) -> Iterator[None]:
    """Hold `<path>.lock` while the body runs. Raises `LockTimeout` if a live process keeps it past `timeout` seconds."""
    lock = _lock_file(Path(path))
    lock.parent.mkdir(parents=True, exist_ok=True)
    mine = {"pid": os.getpid(), "since": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _read_holder(lock)
            if _stale(lock, holder):
                _clear_stale(lock, holder)
                continue
            if time.monotonic() >= deadline:
                pid = _holder_pid(holder)
                raise LockTimeout(f"{lock} is held by pid {pid or 'unknown'}; gave up after {timeout:g} s") from None
            time.sleep(poll)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(mine))
        break
    _HELD.add(mine["since"])
    try:
        yield
    finally:
        _HELD.discard(mine["since"])
        if _read_holder(lock) == mine:  # only the owner removes it
            if not jobs.unlink_retry(lock):  # could not be removed: leave a record that is already stale, so no one waits on a live pid for nothing
                try:
                    lock.write_text(json.dumps(_STALE_RECORD), encoding="utf-8")
                except OSError:
                    pass


def write_json_atomic(path: Path, data: Any, retries: int = 5, pause: float = 0.1, default: Callable[[Any], Any] | None = None) -> None:
    """Write `data` as JSON to `path` so no reader ever sees a partial file. A sharing violation (`PermissionError`) is retried `retries` times in all, `pause` seconds apart, and the
    last one is raised. The temporary file `<name>.<pid>.tmp` is removed on any failure. The parent folder is created."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(data, indent=1, allow_nan=False, default=default))
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(max(1, retries)):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt >= max(1, retries) - 1:
                    raise
                time.sleep(pause)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
