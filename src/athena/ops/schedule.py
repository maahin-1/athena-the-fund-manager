"""An optional operating-system task that runs the data jobs while the dashboard is closed. It is off unless a person asks for it (`athena jobs schedule on`).

The task runs `python -m athena.ops.supervisor --once` in the repository root (with `pythonw.exe` on Windows, so no console appears) and nothing listens on a port. `--once` runs what is due and
stops; if the dashboard's own supervisor is running, the scheduled one gives up at once (see `athena.ops.supervisor`), and if a scheduled run is going when the dashboard opens, the dashboard's
supervisor waits for it. No job runs twice at once either way: every run takes its `job:<name>` lock.

TIMES are local times, and the reasoning assumes the computer is on India time (IST) or west of it. 20:30 comes after the exchange's end-of-day files are out (19:00 IST, `athena.warehouse.ingest.READY_HOUR`), so the evening run loads the day that has just closed. 08:00
catches what the overnight feeds brought and retries what the evening run left (a refused or stalled job is tried again the next time).

The task's name carries a short hash of the checkout's folder, so two checkouts get two tasks and `off` removes only this checkout's. Windows uses Task Scheduler (`schtasks`, an XML definition
run as the signed-in user with no stored password); elsewhere one cron line per time, ending in a marker comment that names the checkout. `_run` is the only place `schtasks` or `crontab` is called."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from athena.ops.supervisor import clip

TIMES = ("08:00", "20:30")
ARGUMENTS = "-m athena.ops.supervisor --once"
NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
MARKER = "# athena-jobs"
TIMEOUT_SECONDS = 30


def _windows() -> bool:
    return sys.platform == "win32"


def _digest(root: Path) -> str:
    return hashlib.sha256(str(Path(root).resolve()).encode("utf-8")).hexdigest()[:8]


def task_name(root: Path) -> str:
    """`Athena data jobs <8 hex digits of the SHA-256 of the checkout's resolved folder>`: two checkouts, two names."""
    return f"Athena data jobs {_digest(root)}"


def program(python: str) -> str:
    """The program to run: on Windows `pythonw.exe` beside `python.exe` when there is one (no console window), else `python` as given."""
    path = Path(python)
    if _windows() and path.name.lower() == "python.exe":
        windowless = path.with_name("pythonw.exe")
        if windowless.exists():
            return str(windowless)
    return python


UNSAFE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")  # control characters (a line break, a carriage return, NUL, ...): in a crontab they end the line or the entry, in the XML they are not allowed


class UnsafePath(ValueError):
    """The folder or the Python path holds a control character, so no scheduler entry can carry it safely."""


def check_paths(root: Path, python: str) -> None:
    for what, text in (("the folder", str(root)), ("the Python path", python)):
        if UNSAFE.search(text):
            raise UnsafePath(f"{what} contains a line break or another control character; the scheduler cannot run it safely")


def _tag(name: str) -> str:
    return f"{{{NAMESPACE}}}{name}"


def windows_task_xml(root: Path, python: str, times: tuple[str, ...] = TIMES) -> str:
    """The Task Scheduler 1.2 definition: one daily trigger per time, run as the signed-in user (`InteractiveToken`, no password stored), started late if the computer was off
    (`StartWhenAvailable`), never twice at once (`IgnoreNew`), at most 23 hours."""
    check_paths(root, python)
    root = Path(root).resolve()
    ET.register_namespace("", NAMESPACE)
    task = ET.Element(_tag("Task"), {"version": "1.2"})
    triggers = ET.SubElement(task, _tag("Triggers"))
    for text in times:
        trigger = ET.SubElement(triggers, _tag("CalendarTrigger"))
        ET.SubElement(trigger, _tag("StartBoundary")).text = f"2026-01-01T{text}:00"
        ET.SubElement(trigger, _tag("Enabled")).text = "true"
        ET.SubElement(ET.SubElement(trigger, _tag("ScheduleByDay")), _tag("DaysInterval")).text = "1"
    principals = ET.SubElement(task, _tag("Principals"))
    principal = ET.SubElement(principals, _tag("Principal"), {"id": "Author"})
    ET.SubElement(principal, _tag("LogonType")).text = "InteractiveToken"
    ET.SubElement(principal, _tag("RunLevel")).text = "LeastPrivilege"
    settings = ET.SubElement(task, _tag("Settings"))
    for name, value in (("MultipleInstancesPolicy", "IgnoreNew"), ("DisallowStartIfOnBatteries", "false"), ("StopIfGoingOnBatteries", "false"), ("StartWhenAvailable", "true"),
                        ("ExecutionTimeLimit", "PT23H"), ("Enabled", "true")):
        ET.SubElement(settings, _tag(name)).text = value
    actions = ET.SubElement(task, _tag("Actions"), {"Context": "Author"})
    exec_ = ET.SubElement(actions, _tag("Exec"))
    ET.SubElement(exec_, _tag("Command")).text = program(python)
    ET.SubElement(exec_, _tag("Arguments")).text = ARGUMENTS
    ET.SubElement(exec_, _tag("WorkingDirectory")).text = str(root)
    return ET.tostring(task, encoding="unicode")


def _quote(text: str) -> str:
    """POSIX single quotes, with an embedded single quote closed, escaped and reopened."""
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def cron_lines(root: Path, python: str, times: tuple[str, ...] = TIMES) -> list[str]:
    """One cron line per time, each ending in this checkout's marker comment. A path with a line break or another control character is refused (`UnsafePath`): cron reads the file line
    by line, so it would start a new entry. A `%` is escaped as `\\%`, since cron turns an unescaped one into a line break."""
    check_paths(root, python)
    root = Path(root).resolve()
    lines = []
    for text in times:
        hour, minute = text.split(":")
        cd, program_quoted = _quote(str(root)).replace("%", "\\%"), _quote(python).replace("%", "\\%")  # built outside the f-string: Python 3.11 allows no backslash or repeated quote in one
        lines.append(f"{int(minute)} {int(hour)} * * * cd {cd} && {program_quoted} {ARGUMENTS} >/dev/null 2>&1 {MARKER} {_digest(root)}")
    return lines


def _run(argv: list[str], input: str | None = None, timeout: float = TIMEOUT_SECONDS) -> subprocess.CompletedProcess:  # noqa: A002
    """The only call of `schtasks` and `crontab`: no shell, a 30 second limit. Tests replace it; the test suite's guard makes it fail if one forgets to."""
    extra: dict[str, Any] = {"encoding": "oem", "creationflags": 0x08000000} if _windows() else {}  # the console's own code page; no console window flashing up
    return subprocess.run(argv, input=input, capture_output=True, text=True, errors="replace", timeout=timeout, shell=False, check=False, **extra)


def _call(argv: list[str], input: str | None = None, timeout: float | None = None) -> subprocess.CompletedProcess:  # noqa: A002
    """`_run`, but a program that is missing or does not answer in time is a result (exit 127 with the reason), not an exception. `timeout` shortens the limit of one call."""
    try:
        return _run(argv, input=input) if timeout is None else _run(argv, input=input, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(argv, 127, "", f"could not be run: {type(exc).__name__}")


def _result(root: Path, registered: bool | None, times: tuple[str, ...], command: str, problem: str = "") -> dict[str, Any]:
    return {"registered": registered, "name": task_name(root), "times": list(times) if registered else [], "command": command if registered else "",
            "platform": "windows" if _windows() else "cron", "problem": problem}


def _failure(tool: str, done: subprocess.CompletedProcess) -> str:
    return clip(f"{tool} exited with {done.returncode}: {(done.stderr or done.stdout or '').strip()}")


def _missing(done: subprocess.CompletedProcess) -> bool:
    text = f"{done.stderr or ''} {done.stdout or ''}".lower()
    return "cannot find" in text or "does not exist" in text or "no crontab" in text


def _times_of_xml(text: str) -> tuple[list[str], str]:
    try:
        task = ET.fromstring(text.lstrip("\ufeff"))
    except ET.ParseError:
        return [], ""
    times = [(node.text or "")[11:16] for node in task.iter(_tag("StartBoundary"))]
    command = next((f"{(c.text or '')} {(a.text or '')}".strip() for c in task.iter(_tag("Command")) for a in task.iter(_tag("Arguments"))), "")
    return times, command


def _windows_call(args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    return _call(["schtasks", *args], timeout=timeout)


def _cron_table(timeout: float | None = None) -> tuple[list[str], str]:
    """`(lines of the user's crontab, a problem text)`. No table yet is an empty one, not an error."""
    done = _call(["crontab", "-l"], timeout=timeout)
    if done.returncode == 0:
        return (done.stdout or "").splitlines(), ""
    if _missing(done):
        return [], ""
    return [], _failure("crontab", done)


def _mine(line: str, root: Path) -> bool:
    return line.rstrip().endswith(f"{MARKER} {_digest(root)}")


def enable(root: Path, python: str = sys.executable) -> dict[str, Any]:
    """Register this checkout's task. Returns `{"registered", "name", "times", "command", "platform", "problem"}`."""
    command = f"{program(python)} {ARGUMENTS}"
    try:
        check_paths(root, python)  # before anything is run
    except UnsafePath as exc:
        return _result(root, False, TIMES, command, str(exc))
    root = Path(root).resolve()
    if _windows():
        handle, name = tempfile.mkstemp(suffix=".xml", prefix="athena-jobs-")
        os.close(handle)
        try:
            Path(name).write_text('<?xml version="1.0" encoding="UTF-16"?>\n' + windows_task_xml(root, python), encoding="utf-16")  # the encoding Task Scheduler expects of an XML file
            done = _windows_call(["/Create", "/TN", task_name(root), "/XML", name, "/F"])
        finally:
            Path(name).unlink(missing_ok=True)
        return _result(root, done.returncode == 0, TIMES, command, "" if done.returncode == 0 else _failure("schtasks", done))
    kept, problem = _cron_table()
    if problem:
        return _result(root, False, TIMES, command, problem)
    table = "\n".join([*(line for line in kept if not _mine(line, root)), *cron_lines(root, python)]) + "\n"
    done = _call(["crontab", "-"], input=table)
    return _result(root, done.returncode == 0, TIMES, command, "" if done.returncode == 0 else _failure("crontab", done))


def disable(root: Path) -> dict[str, Any]:
    """Remove this checkout's task and only it. A task that is not there is already off."""
    root = Path(root).resolve()
    if _windows():
        done = _windows_call(["/Delete", "/TN", task_name(root), "/F"])
        problem = "" if done.returncode == 0 or _missing(done) else _failure("schtasks", done)
        return _result(root, None if problem else False, TIMES, "", problem)  # None: not known
    kept, problem = _cron_table()
    if problem:
        return _result(root, None, TIMES, "", problem)
    remaining = [line for line in kept if not _mine(line, root)]
    if len(remaining) != len(kept):
        done = _call(["crontab", "-"], input="\n".join(remaining) + ("\n" if remaining else ""))
        if done.returncode != 0:
            return _result(root, None, TIMES, "", _failure("crontab", done))
    return _result(root, False, TIMES, "")


def status(root: Path, timeout: float | None = None) -> dict[str, Any]:
    """Whether this checkout's task is registered, and when and what it runs. `timeout` (seconds) shortens the limit of the one call it makes; a program that is too slow is a `problem`."""
    root = Path(root).resolve()
    if _windows():
        done = _windows_call(["/Query", "/TN", task_name(root), "/XML"], timeout)
        if done.returncode == 0:
            times, command = _times_of_xml(done.stdout or "")
            return _result(root, True, tuple(times), command)
        return _result(root, False, TIMES, "", "" if _missing(done) else _failure("schtasks", done))
    kept, problem = _cron_table(timeout)
    mine = [line for line in kept if _mine(line, root)]
    if not mine:
        return _result(root, False, TIMES, "", problem)
    try:
        times = tuple(f"{int(line.split()[1]):02d}:{int(line.split()[0]):02d}" for line in mine)
    except (ValueError, IndexError):  # a hand-edited line of this checkout: say so, do not fail
        return _result(root, True, (), "", "a cron line of this checkout could not be read (edited by hand?)")
    command = mine[0].split("&&", 1)[-1].split(">/dev/null")[0].strip()
    return _result(root, True, times, command)
