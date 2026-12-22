"""The jobs panel's operations for the terminal helper: the view, a switch or a gap changed, and a job run now. Each prints one envelope. Arguments are short ``name=value`` words (the
helper allows 16 of 300 characters). Everything goes through the same functions the ``athena jobs`` commands use (``athena.ops.switches``, ``athena.ops.run_now``), so the dashboard, the
commands and the chat cannot disagree; the Rust server only checks a request against fixed lists and passes it on. A refusal (an unknown job, a bad value, a jobs file that cannot be used) is
an answer with ``ok`` false; a fault of the store (the folder cannot be written, the file's lock stays held) carries ``"fault": "store"``. No answer holds a file's content or a key."""
from __future__ import annotations

import contextlib
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from athena.agent import paths, t_jobs, tools
from athena.agent.envelope import dumps, fail
from athena.ops import run_now, supervisor, switches
from athena.terminal_chat import _flag, _pairs

_BAD = "name=<job> with enabled=true|false and/or every_hours=<hours>"


def _print(result: dict) -> int:
    print(dumps(result))
    return 0


def _fault(error: str, hint: str) -> int:
    return _print({**fail(error, hint), "fault": "store"})


def jobs_view(argv: Sequence[str]) -> int:
    """The ``jobs_list`` tool's envelope. Whatever a library prints while it is read goes to stderr, not into the reply."""
    if argv:
        return _print(fail("jobs_view takes no arguments", ""))
    with contextlib.redirect_stdout(sys.stderr):
        tools.load_all()
        result = t_jobs.jobs_list(background=True)  # the helper is shared and long-lived: the scheduler is never waited for here
    return _print(result)


def jobs_set(argv: Sequence[str]) -> int:
    """``name=<job>`` with ``enabled=true|false`` and/or ``every_hours=<hours>``: change it through the one writer and answer with the job's row."""
    found = _pairs(argv, ("name", "enabled", "every_hours"))
    if found is None or "name" not in found or not ({"enabled", "every_hours"} & set(found)):
        return _print(fail("jobs_set needs words it knows, each once", _BAD))
    enabled = _flag(found.get("enabled"))
    if "enabled" in found and enabled is None:
        return _print(fail("enabled must be true or false", _BAD))
    hours = None
    if "every_hours" in found:
        text = found["every_hours"][0]
        try:
            if not re.fullmatch(r"[0-9]+(\.[0-9]+)?", text):  # the form the server writes: plain digits, no sign, exponent, spaces, underscores or words
                raise ValueError(text)
            hours = float(text)
        except ValueError:
            return _print(fail("every_hours must be a number of hours", f"from {switches.MIN_HOURS:g} to {switches.MAX_HOURS}"))
    name, root = found["name"][0], Path(paths.ROOT)
    path = root / supervisor.CONFIG_PATH
    try:
        switches.set_job(name, enabled, hours, path)  # both values checked first, written together: a refusal changes nothing
    except switches.SwitchesUnusable as exc:
        return _print(fail(str(exc), "fix the file by hand or delete it; it is not overwritten"))
    except ValueError as exc:
        return _print(fail(str(exc)[:300], f"the jobs are: {', '.join(switches.JOB_NAMES)}; hours are from {switches.MIN_HOURS:g} to {switches.MAX_HOURS}"))
    except OSError as exc:
        return _fault(f"the jobs file could not be changed ({type(exc).__name__})", "check that .athena can be written, then try again")
    return _print({"ok": True, "data": {"job": t_jobs._row(name, root)}})


def jobs_run(argv: Sequence[str]) -> int:
    """``name=<job>``: start the job now in the background, or say who holds a lock of it. Answers at once."""
    found = _pairs(argv, ("name",))
    if found is None or "name" not in found:
        return _print(fail("jobs_run needs name=<job>", _BAD))
    try:
        result = run_now.start(found["name"][0], Path(paths.ROOT))
    except ValueError as exc:
        return _print(fail(str(exc)[:300], f"the jobs are: {', '.join(switches.JOB_NAMES)}"))
    except OSError as exc:
        return _fault(f"the job could not be started ({type(exc).__name__})", "check the folder and the python in use")
    return _print({"ok": True, "data": result})
