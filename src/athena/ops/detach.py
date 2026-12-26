"""Start a program that outlives the process that started it, and holds nothing of it.

`spawn_detached(argv, cwd, stdout, stderr)` is what the dashboard start and run-now both use. The child gets no console, no shell and no standard input; its output goes to the files
given, or nowhere. It never inherits the caller's own standard output or error, which matters when the caller is a helper whose output is a pipe: a child holding the write end of that pipe
keeps the reader waiting for end-of-file until the child ends, which for a job is hours. On Windows `close_fds` leaves only the handles named for the child's three standard streams
inheritable, so naming all three (a file or the null device each) is what keeps the pipes out."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_WINDOWS = sys.platform == "win32"
# subprocess.DETACHED_PROCESS and friends exist only on Windows; these are their values.
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000  # leave the job object of the caller, if it allows that, so closing the caller's job does not end the child
_ACCESS_DENIED = 5


def spawn_detached(argv: list[str], cwd: Path, stdout: Path | None = None, stderr: Path | None = None, env: dict[str, str] | None = None) -> int:
    """Start `argv` in `cwd` detached from this process and return its pid. No shell. Output goes to the `stdout` and `stderr` files (appended; their folders are made) or to the
    null device when none is given. `env` is added to what the child inherits."""
    base = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    opened = []
    try:
        streams = []
        for path in (stdout, stderr):
            if path is None:
                streams.append(subprocess.DEVNULL)
            else:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                handle = open(path, "ab")
                opened.append(handle)
                streams.append(handle)
        def start(**kwargs: object) -> subprocess.Popen:
            if env is not None:
                kwargs["env"] = {**os.environ, **env}
            return subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=streams[0], stderr=streams[1], close_fds=True, **kwargs)

        if not _WINDOWS:
            proc = start(start_new_session=True)
        else:
            try:
                proc = start(creationflags=base | _CREATE_BREAKAWAY_FROM_JOB)
            except OSError as exc:  # the caller's job object does not allow breakaway: start without it, as the plan's three flags
                if getattr(exc, "winerror", None) != _ACCESS_DENIED:
                    raise
                proc = start(creationflags=base)
    finally:
        for handle in opened:
            handle.close()
    return proc.pid
