"""The dashboard tools: status, start and stop.

``dashboard_start`` runs the release build of the terminal as a detached background process
and remembers its process id in ``.athena/terminal.pid.json``. ``dashboard_stop`` stops only
that process, and only while it still is the terminal: a pid file left behind by an earlier
run can name a process id that something else now uses.

The page is given only to a browser that opened the launch link, so each start makes a new open
key, hands it to the terminal in its environment and has the terminal open the link itself
(``--open``), once it holds the port. Neither the key nor the link is in the answer (an agent
reads it), in the pid file or in the logs.
"""
from __future__ import annotations

import csv
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from athena.agent import paths, t_status
from athena.agent.envelope import fail, ok
from athena.agent.tools import Param, Tool, register
from athena.ops import detach

PID_FILE = Path(".athena") / "terminal.pid.json"
WEB_DIR = "terminal/web/dist"
IMAGE = "athena-terminal"
BUILD_HINT = "cargo build --release --manifest-path terminal/Cargo.toml"
OPEN_KEY_VAR = "ATHENA_OPEN_KEY"  # the terminal's own name for the key its launch link carries
_WINDOWS = sys.platform == "win32"
_CONNECT_SECONDS = 0.5
_QUERY_SECONDS = 10


def binary_path(root: Path) -> Path:
    return root / "terminal" / "target" / "release" / (IMAGE + (".exe" if _WINDOWS else ""))


def _flag(args: dict, name: str) -> bool:
    value = args.get(name)
    if value is None:  # an MCP client may send null for an option it leaves out
        return False
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false, got {value!r}")
    return value


def _port_taken(port: int) -> bool:
    """True when something accepts connections on 127.0.0.1:``port``."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=_CONNECT_SECONDS):
            return True
    except OSError:
        return False


def _parse_tasklist(text: str, pid: int) -> str | None:
    """The image name of process ``pid`` from ``tasklist /FO CSV /NH`` output, or None.

    A match is a CSV row ("image","pid",...) whose second field is exactly ``pid``; no match
    prints an INFO line, and any other row is not the process asked about.
    """
    for row in csv.reader(text.splitlines()):
        if len(row) >= 2 and row[1].strip() == str(pid):
            return row[0]
    return None


def _image_name(pid: int) -> str | None:
    """The image name of process ``pid``, or None when there is no such process.

    Raises OSError when the system cannot be asked. One small function so tests can fake it.
    """
    if _WINDOWS:
        done = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=_QUERY_SECONDS, check=False,
        )
        if done.returncode != 0:
            raise OSError(f"tasklist failed (exit code {done.returncode})")
        return _parse_tasklist(done.stdout, pid)
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        if Path("/proc/self").exists():  # Linux, and there is no such process
            return None
    except OSError:
        pass
    done = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=_QUERY_SECONDS, check=False)
    name = done.stdout.strip()
    return os.path.basename(name) if name else None


def _is_terminal(image: str | None) -> bool:
    return image is not None and image.lower().removesuffix(".exe") == IMAGE


def _terminate(pid: int) -> None:
    """End process ``pid`` and only it. Raises OSError if that did not work.

    No ``/T`` on Windows: the terminal's jobs supervisor exits by itself when its parent dies,
    and a tree kill would end it mid-job (and could follow a stale parent link to a stranger).
    """
    if _WINDOWS:
        done = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, timeout=_QUERY_SECONDS, check=False)
        if done.returncode != 0:
            raise OSError(f"taskkill failed (exit code {done.returncode})")
        return
    os.kill(pid, signal.SIGTERM)


def _read_pid_file(root: Path) -> dict | None:
    """The pid file's contents, None when there is no file, or a ValueError when it cannot be used."""
    path = root / PID_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{PID_FILE.as_posix()} is not valid JSON; delete it if no dashboard of yours is running") from exc
    pid = doc.get("pid") if isinstance(doc, dict) else None
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError(f"{PID_FILE.as_posix()} holds no process id; delete it if no dashboard of yours is running")
    return doc


def _write_pid_file(root: Path, doc: dict) -> None:
    path = root / PID_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    os.replace(tmp, path)


def dashboard_status(port: int) -> dict:
    return ok({"up": t_status._probe_dashboard(port), "port": port})


def dashboard_start(root: Path, fake: bool, port: int, jobs: bool = False) -> dict:
    """Start the terminal in the background unless one already answers or the port is taken.

    Without ``jobs`` the terminal is started with ``--no-jobs``: its supervisor of background data jobs
    uses the network and some jobs call a model, so it runs only when it is asked for.

    The terminal opens the page in the default browser; the answer says so and carries no link.
    """
    if t_status._probe_dashboard(port):
        return ok({"already_running": True, "note": "open it with the link it was started with; for a new link, stop it where it was started and start it again"})
    try:
        earlier = _read_pid_file(root)
    except ValueError:  # an unreadable file names no process; the new one overwrites it
        earlier = None
    if earlier is not None and _is_terminal(_image_name(earlier["pid"])):
        # started by us and alive, but not answering yet (or on another port): a second copy would fight it
        return fail(
            f"a dashboard started earlier (process {earlier['pid']}, port {earlier.get('port', '?')}) is still running but does not answer on port {port}",
            "check `athena dashboard status`, or end it with `athena dashboard stop`",
        )
    if _port_taken(port):  # not Athena (the probe did not see it), so do not start a second server beside it
        return fail(f"port {port} is in use", "something other than the Athena dashboard is listening there; stop it or pick another port with --port")
    binary = binary_path(root)
    if not binary.is_file():
        return fail(f"the terminal is not built: {binary.relative_to(root).as_posix()} is missing", BUILD_HINT)
    stamp = datetime.now(timezone.utc)
    name = stamp.strftime("%Y%m%d-%H%M%S")
    command = [str(binary), "--port", str(port), "--web-dir", WEB_DIR, "--open"]  # --open: the terminal opens the page, once it has the port
    if not jobs:
        command.append("--no-jobs")  # the terminal's own flag: no background data jobs
    if fake:
        command.append("--fake-feed")  # the binary's name for the fake feed; a plain --fake would be ignored
    key = secrets.token_hex(32)  # with a key handed to it, the terminal does not print one into its log
    pid = detach.spawn_detached(
        command, root, root / "logs" / f"terminal-agent-{name}.out", root / "logs" / f"terminal-agent-{name}.err", env={OPEN_KEY_VAR: key},
    )
    doc = {"pid": pid, "port": port, "started": stamp.isoformat()}
    try:
        _write_pid_file(root, doc)
    except OSError:
        try:
            _terminate(pid)  # a running dashboard that nothing can stop later is worse than none
        except (OSError, subprocess.SubprocessError):
            pass
        raise
    return ok({**doc, "note": "the page was opened in the default browser; for a new link, stop the dashboard and start it again"})


def dashboard_stop(root: Path) -> dict:
    """Stop the dashboard this tool started, and only that process."""
    doc = _read_pid_file(root)
    if doc is None:
        return fail("not started by athena; stop it where it was started", "`athena dashboard status` shows whether one is up")
    pid = doc["pid"]
    image = _image_name(pid)
    if image is None or not _is_terminal(image):
        (root / PID_FILE).unlink(missing_ok=True)  # the process it named is gone, so the file is stale
        if image is None:
            return ok({"stopped": False, "pid": pid, "note": "that process had already ended; removed the pid file"})
        return fail(f"process {pid} is {image}, not {IMAGE}, so it was not stopped; removed the stale pid file", "the dashboard it named has already ended")
    _terminate(pid)
    (root / PID_FILE).unlink(missing_ok=True)
    return ok({"stopped": True, "pid": pid, "port": doc.get("port")})


def _start(args: dict) -> dict:
    return dashboard_start(paths.ROOT, _flag(args, "fake"), t_status.valid_port(args), _flag(args, "jobs"))


register(
    Tool(
        name="dashboard_status",
        summary="Is the dashboard up on the port",
        params=(Param("port", int, "dashboard port to look at", required=False, default=t_status.DEFAULT_PORT),),
        run=lambda args: dashboard_status(t_status.valid_port(args)),
        read_only=True,
    )
)
register(
    Tool(
        name="dashboard_start",
        summary=(
            "Start the dashboard in the background (the release build of the terminal), unless it is already up; "
            "with --jobs it also starts the background data jobs, which use the network and some call a model"
        ),
        params=(
            Param("fake", bool, "use the fake price feed, to try the screen without a broker login", required=False),
            Param("port", int, "port to serve on", required=False, default=t_status.DEFAULT_PORT),
            Param("jobs", bool, "also start the background data jobs (network use; some call a model)", required=False),
        ),
        run=_start,
        read_only=False,
    )
)
register(
    Tool(
        name="dashboard_stop",
        summary="Stop the dashboard that `dashboard start` started; it never stops one started anywhere else",
        params=(),
        run=lambda args: dashboard_stop(paths.ROOT),
        read_only=False,
    )
)
