import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from athena.ops import detach, run_now

SRC = Path(__file__).resolve().parents[1] / "src"


class Spawn:
    def __init__(self, pid=9001):
        self.calls, self.pid = [], pid

    def __call__(self, argv, cwd, **kwargs):
        self.calls.append((list(argv), cwd, kwargs))
        return self.pid


def lock(root, name, pid, job):
    folder = root / ".athena" / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.lock").write_text(json.dumps({"pid": pid, "job": job, "since": "x"}), encoding="utf-8")


def test_run_now_starts_the_supervisors_own_command_detached_in_the_root(tmp_path):
    spawn = Spawn()
    got = run_now.start("prices", tmp_path, spawn=spawn, python="PY")
    assert got == {"started": True, "job": "prices", "pid": 9001}
    assert spawn.calls == [(["PY", "-m", "athena.ops.supervisor", "--run", "prices"], tmp_path, {"stderr": tmp_path / "logs" / "jobs" / "run-now-prices.err"})]  # a child that fails before its job starts leaves a trace


def test_run_now_refuses_with_the_holders_name_when_a_lock_is_held(tmp_path, monkeypatch):
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: pid == 4242)
    lock(tmp_path, "nse", 4242, "derivs")
    spawn = Spawn()
    got = run_now.start("prices", tmp_path, spawn=spawn)  # prices takes nse
    assert got == {"started": False, "refused": "nse is held by pid 4242 (derivs)", "lock": "nse", "holder_pid": 4242, "holder_job": "derivs"}
    assert spawn.calls == []
    lock(tmp_path, "writer_fundamentals.duckdb", 4242, "holdings")  # a lock the job's own process takes
    (tmp_path / ".athena" / "locks" / "nse.lock").unlink()
    refused = run_now.start("documents", tmp_path, spawn=spawn)
    assert refused["started"] is False and refused["lock"] == "writer:fundamentals.duckdb" and "holdings" in refused["refused"]
    assert spawn.calls == []


def test_run_now_ignores_a_lock_whose_holder_has_gone(tmp_path, monkeypatch):
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: False)
    lock(tmp_path, "nse", 4242, "derivs")
    assert run_now.start("prices", tmp_path, spawn=Spawn())["started"] is True


def test_run_now_refuses_a_job_that_is_already_running(tmp_path, monkeypatch):
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: pid == 777)
    state = tmp_path / ".athena" / "supervisor.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"tasks": {"ipo": {"running": {"pid": 777, "since": "t", "by": "run now"}}}}), encoding="utf-8")
    spawn = Spawn()
    got = run_now.start("ipo", tmp_path, spawn=spawn)
    assert got["started"] is False and got["refused"] == "ipo is already running (pid 777, started by run now)" and got["lock"] == "job:ipo" and got["holder_pid"] == 777
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: False)  # a row left by a process that is gone
    assert run_now.start("ipo", tmp_path, spawn=spawn)["started"] is True


def test_run_now_refuses_while_the_job_lock_is_held_and_names_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: pid == 55)
    lock(tmp_path, "job_checks", 55, "checks")
    got = run_now.start("checks", tmp_path, spawn=Spawn())
    assert got["refused"] == "checks is already running (pid 55)" and got["lock"] == "job:checks"


def test_run_now_runs_a_switched_off_job(tmp_path):
    (tmp_path / ".athena").mkdir()
    (tmp_path / ".athena" / "jobs.json").write_text(json.dumps({"disabled": ["annual_reports"]}), encoding="utf-8")
    spawn = Spawn()
    assert run_now.start("annual_reports", tmp_path, spawn=spawn)["started"] is True and len(spawn.calls) == 1


def test_an_unknown_job_is_refused_before_anything_starts(tmp_path):
    spawn = Spawn()
    for name in ("nope", "", "PRICES", "prices; rm -rf", None):
        with pytest.raises(ValueError, match="unknown job"):
            run_now.start(name, tmp_path, spawn=spawn)
    assert spawn.calls == [] and not (tmp_path / ".athena").exists()


def test_the_refusal_texts():
    assert run_now.Refused("nse", 1234, "prices").text == "nse is held by pid 1234 (prices)"
    assert run_now.Refused("job:prices", 1234, "prices", "run now").text == "prices is already running (pid 1234, started by run now)"


def test_the_detached_child_outlives_its_parent_and_holds_no_pipe_of_it(tmp_path):
    child = tmp_path / "child.py"
    done = tmp_path / "done.txt"
    child.write_text(f"import time\ntime.sleep(4)\nopen({str(done)!r}, 'w').write('finished')\n", encoding="utf-8")
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "from pathlib import Path\n"
        "from athena.ops import detach\n"
        f"pid = detach.spawn_detached([sys.executable, {str(child)!r}], Path({str(tmp_path)!r}))\n"
        "print(pid, flush=True)\n",
        encoding="utf-8",
    )
    proc = subprocess.Popen([sys.executable, str(parent)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    proc.wait(timeout=30)
    ended = time.monotonic()
    out = proc.stdout.read()  # end of file only when every holder of the write end has gone
    err = proc.stderr.read()
    assert time.monotonic() - ended < 1.0, "the child holds the parent's pipe"
    assert int(out.strip()) > 0 and err == b""
    assert not done.exists()  # the child is still running (it sleeps four seconds) ...
    deadline = time.monotonic() + 30
    while not done.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert done.read_text(encoding="utf-8") == "finished"  # ... and finishes after its parent has gone


def test_spawn_detached_sends_output_to_the_given_files_or_nowhere(tmp_path):
    script = tmp_path / "talk.py"
    script.write_text("import sys\nprint('out line')\nprint('err line', file=sys.stderr)\n", encoding="utf-8")
    pid = detach.spawn_detached([sys.executable, str(script)], tmp_path, tmp_path / "logs" / "o.txt", tmp_path / "logs" / "e.txt")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not ((tmp_path / "logs" / "e.txt").exists() and (tmp_path / "logs" / "e.txt").stat().st_size):
        time.sleep(0.1)
    assert pid > 0 and "out line" in (tmp_path / "logs" / "o.txt").read_text() and "err line" in (tmp_path / "logs" / "e.txt").read_text()
    assert detach.spawn_detached([sys.executable, "-c", "print('nowhere')"], tmp_path) > 0  # no files: the null device, never the caller's own streams


def test_the_detached_spawn_uses_no_shell_and_close_fds(tmp_path, monkeypatch):
    seen = {}

    class Fake:
        pid = 31

        def __init__(self, argv, **kwargs):
            seen["argv"], seen["kwargs"] = argv, kwargs

    monkeypatch.setattr(subprocess, "Popen", Fake)
    assert detach.spawn_detached(["x", "y"], tmp_path) == 31
    kwargs = seen["kwargs"]
    assert seen["argv"] == ["x", "y"] and "shell" not in kwargs and kwargs["close_fds"] is True and kwargs["cwd"] == tmp_path
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    if sys.platform == "win32":
        assert kwargs["creationflags"] == 0x08 | 0x200 | 0x08000000 | 0x01000000  # with breakaway from the caller's job object first
    else:
        assert kwargs["start_new_session"] is True


def test_a_running_row_left_by_a_dead_process_is_cleared_and_does_not_refuse(tmp_path, monkeypatch):
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: False)
    state = tmp_path / ".athena" / "supervisor.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"tasks": {"ipo": {"running": {"pid": 777, "since": "t", "by": "run now"}, "last_exit": 0}}}), encoding="utf-8")
    assert run_now.start("ipo", tmp_path, spawn=Spawn())["started"] is True
    assert json.loads(state.read_text(encoding="utf-8"))["tasks"]["ipo"] == {"last_exit": 0}  # the stale note is gone, the rest kept


def test_a_job_started_beyond_the_callers_job_object_falls_back_when_breakaway_is_refused(tmp_path, monkeypatch):
    attempts = []

    class Fake:
        pid = 55

        def __init__(self, argv, **kwargs):
            attempts.append(kwargs["creationflags"])
            if len(attempts) == 1:
                error = OSError(13, "Access is denied")
                error.winerror = 5
                raise error

    monkeypatch.setattr(subprocess, "Popen", Fake)
    monkeypatch.setattr(detach, "_WINDOWS", True)
    assert detach.spawn_detached(["x"], tmp_path) == 55
    assert attempts == [0x08 | 0x200 | 0x08000000 | 0x01000000, 0x08 | 0x200 | 0x08000000]  # breakaway first, then the three flags only


def test_breakaway_is_tried_first_and_any_other_error_is_not_swallowed(tmp_path, monkeypatch):
    seen = []

    class Fine:
        pid = 8

        def __init__(self, argv, **kwargs):
            seen.append(kwargs["creationflags"])

    monkeypatch.setattr(subprocess, "Popen", Fine)
    monkeypatch.setattr(detach, "_WINDOWS", True)
    assert detach.spawn_detached(["x"], tmp_path) == 8 and seen == [0x08 | 0x200 | 0x08000000 | 0x01000000]

    class Broken:
        def __init__(self, argv, **kwargs):
            raise FileNotFoundError("no such program")

    monkeypatch.setattr(subprocess, "Popen", Broken)
    with pytest.raises(FileNotFoundError):
        detach.spawn_detached(["x"], tmp_path)
    error = OSError(13, "other")
    error.winerror = 87

    class Other:
        def __init__(self, argv, **kwargs):
            raise error

    monkeypatch.setattr(subprocess, "Popen", Other)
    with pytest.raises(OSError):
        detach.spawn_detached(["x"], tmp_path)
