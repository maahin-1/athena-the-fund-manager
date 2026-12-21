import json
import multiprocessing
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from athena.ops import filelock

ROOT = Path(__file__).resolve().parents[1]


def _append_ids(path: str, start: int, count: int) -> None:
    target = Path(path)
    for i in range(start, start + count):
        with filelock.locked(target):
            ids = json.loads(target.read_text(encoding="utf-8"))
            time.sleep(0.001)  # widen the read-modify-write window
            ids.append(i)
            filelock.write_json_atomic(target, ids)


def test_locked_serialises_two_processes_doing_read_modify_write(tmp_path):
    target = tmp_path / "ids.json"
    target.write_text("[]", encoding="utf-8")
    ctx = multiprocessing.get_context("spawn")
    workers = [ctx.Process(target=_append_ids, args=(str(target), start, 50)) for start in (0, 1000)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(120)
        assert w.exitcode == 0
    ids = json.loads(target.read_text(encoding="utf-8"))
    assert len(ids) == 100 and len(set(ids)) == 100
    assert not list(tmp_path.glob("*.lock")) and not list(tmp_path.glob("*.tmp"))


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_a_lock_left_by_a_dead_process_is_taken_over(tmp_path):
    target = tmp_path / "state.json"
    (tmp_path / "state.json.lock").write_text(json.dumps({"pid": _dead_pid(), "since": "x"}), encoding="utf-8")
    started = time.monotonic()
    with filelock.locked(target, timeout=2.0):
        held = json.loads((tmp_path / "state.json.lock").read_text(encoding="utf-8"))
        assert held["pid"] == os.getpid()
    assert time.monotonic() - started < 2.0
    assert not (tmp_path / "state.json.lock").exists()


def test_a_live_holder_times_out_with_its_pid_named(tmp_path):
    target = tmp_path / "state.json"
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (tmp_path / "state.json.lock").write_text(json.dumps({"pid": holder.pid, "since": "x", "secret": "do-not-print"}), encoding="utf-8")
        with pytest.raises(filelock.LockTimeout) as err:
            with filelock.locked(target, timeout=0.3, poll=0.02):
                raise AssertionError("must not enter")
        assert str(holder.pid) in str(err.value) and "state.json.lock" in str(err.value) and "do-not-print" not in str(err.value)
        assert (tmp_path / "state.json.lock").exists()  # not the owner: not removed
    finally:
        holder.kill()
        holder.wait()


def test_write_json_atomic_keeps_the_old_file_and_no_temp_when_replace_keeps_failing(tmp_path, monkeypatch):
    target = tmp_path / "a.json"
    target.write_bytes(b'{"old": true}')
    calls = []

    def refuse(src, dst):
        calls.append(src)
        raise PermissionError(13, "sharing violation")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError):
        filelock.write_json_atomic(target, {"new": 1}, retries=4, pause=0)
    assert len(calls) == 4
    assert target.read_bytes() == b'{"old": true}'
    assert not list(tmp_path.glob("*.tmp"))


def test_write_json_atomic_retries_a_passing_sharing_violation(tmp_path, monkeypatch):
    target = tmp_path / "deep" / "a.json"
    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) <= 2:
            raise PermissionError(13, "sharing violation")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    filelock.write_json_atomic(target, {"new": 1}, pause=0)  # the parent folder is created
    assert len(calls) == 3 and json.loads(target.read_text(encoding="utf-8")) == {"new": 1}
    assert not list(target.parent.glob("*.tmp"))


def test_the_guard_refuses_the_projects_own_jobs_files():
    with pytest.raises(AssertionError):
        filelock.write_json_atomic(ROOT / ".athena" / "jobs.json", {})
    with pytest.raises(AssertionError):
        filelock.locked(ROOT / ".athena" / "supervisor.json")
    with pytest.raises(AssertionError):
        filelock.write_json_atomic(ROOT / ".athena" / "locks" / "nse.lock", {})
