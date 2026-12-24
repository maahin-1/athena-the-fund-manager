"""Import-origin recorder for candidate verification. Imported automatically by every Python process whose PYTHONPATH contains this folder.

Two records per process go to ATHENA_ORIGIN_LOG (one JSON line each, same `proc` id):
  * `start`, written at interpreter start-up: the process id, its command line (first arguments only) and its executable. A process that is later KILLED (a deadline, a cancelled job, a timeout test) never
    runs its exit hook, so without this record it would be invisible and a test that starts and kills Python would look as if it never started it;
  * `exit`, written when the process ends normally: how many `athena` modules it loaded and every one that was loaded from outside ATHENA_EXPECT_ROOT (the candidate's `src`).
It changes no behaviour and never raises. A process started with -I or -S, or with another interpreter, does not run this file and is therefore not observed: that is a stated limit, not a pass.

Many processes append to the one log at the same time (cargo runs tests on parallel threads, and several of them start Python). On Windows, append mode is NOT atomic: the C runtime emulates
O_APPEND as "seek to the end, then write", so two processes can seek to the same end and the second overwrites the first. That tore records on CI (a short record written over the head of a
longer one, leaving the longer one's tail as a line that is not JSON) and silently lost others. Each append is therefore made under a cross-process lock (msvcrt.locking on one byte far past
any real end of the log, so the lock never covers a record); on POSIX one write() to an O_APPEND file is already appended whole."""
import atexit
import json
import os
import sys
import time
import uuid

try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

_root = os.environ.get("ATHENA_EXPECT_ROOT")
_log = os.environ.get("ATHENA_ORIGIN_LOG")
_LOCK_AT = 1 << 30   # the locked byte: past the end of any real log, so a reader or another writer never meets the locked range
_LOCK_WAIT_S = 20.0  # after this the record is written unlocked: a torn line then fails the reader loudly, which is safer than dropping the record


def _norm(p: str) -> str:
    return os.path.normcase(os.path.realpath(p))


def _append(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        locked = False
        if msvcrt is not None:
            deadline = time.monotonic() + _LOCK_WAIT_S
            while True:
                os.lseek(fd, _LOCK_AT, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)   # non-blocking, retried here: LK_LOCK would sleep a whole second per retry
                    locked = True
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        break
                    time.sleep(0.001)
        try:
            os.write(fd, data)   # one write of the whole record; O_APPEND puts it at the end, and under the lock no other writer can take the same end
        finally:
            if locked:
                os.lseek(fd, _LOCK_AT, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def _write(record: dict) -> None:
    try:
        _append(_log, (json.dumps(record) + "\n").encode("utf-8"))
    except Exception:  # a recorder must never break the process it observes
        pass


if _root and _log:
    _expected = _norm(_root).rstrip("\\/") + os.sep
    _proc = uuid.uuid4().hex
    _argv = [str(a)[:80] for a in sys.argv[:4]]
    _write({"event": "start", "proc": _proc, "pid": os.getpid(), "argv": _argv, "executable": sys.executable})

    def _report() -> None:
        try:
            modules, bad = 0, []
            for name, mod in list(sys.modules.items()):
                if name != "athena" and not name.startswith("athena."):
                    continue
                modules += 1
                places = []
                f = getattr(mod, "__file__", None)
                if f:
                    places.append(f)
                places += [p for p in (getattr(mod, "__path__", None) or [])]
                for p in places:
                    if not (_norm(p) + os.sep).startswith(_expected):
                        bad.append([name, p])
            _write({"event": "exit", "proc": _proc, "pid": os.getpid(), "argv": _argv, "executable": sys.executable, "athena_modules": modules, "violations": bad})
        except Exception:
            pass

    atexit.register(_report)
