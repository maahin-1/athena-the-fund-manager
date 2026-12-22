"""The findings of the final review of the jobs branch: a failed write of a result, a marker erased by a race, and a loop that overwrites a running job's row. Offline; temporary paths only."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from athena.ops import run_now
from athena.ops import supervisor as sup
from athena.ops.supervisor import Supervisor, Task

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


class Done:
    pid = 5150

    def __init__(self, code):
        self.code = code

    def poll(self):
        return self.code


def make(tmp_path, tasks, codes, clock=lambda: NOW, alive=lambda pid: True):
    ran = []

    def spawn(task):
        ran.append(task.name)
        return Done(codes[task.name])

    s = Supervisor(tasks, state_path=tmp_path / "s.json", config_path=tmp_path / "jobs.json", spawn=spawn, clock=clock, sleep=lambda _s: None, alive=alive,
                   status_dir=tmp_path / "status", lock_dir=tmp_path / "locks", log_dir=tmp_path / "logs")
    return s, ran


def fail_only_the_result(monkeypatch, error=PermissionError(13, "in use")):
    real = sup.update_state

    def update(change, path=sup.STATE_PATH):
        if getattr(change, "__name__", "") == "finish":
            raise error
        return real(change, path)

    monkeypatch.setattr(sup, "update_state", update)


# ---- I1: a result that cannot be written is not a reason to run the job again at once
def test_a_job_whose_result_cannot_be_written_is_not_started_again_at_once(tmp_path, monkeypatch, capsys):
    fail_only_the_result(monkeypatch)
    s, ran = make(tmp_path, [Task("a", ("x",), 6)], {"a": 3})  # exit 3: the exchange refused, try again in two hours
    assert s.step() == "a" and ran == ["a"]
    assert s.step() is None and ran == ["a"]  # the file still says "due", this supervisor remembers the two hours
    assert "could not record state" in capsys.readouterr().err
    later = Supervisor([Task("a", ("x",), 6)], state_path=tmp_path / "s.json", config_path=tmp_path / "jobs.json", spawn=lambda t: ran.append("again") or Done(3), clock=lambda: NOW + timedelta(hours=2, minutes=1),
                       sleep=lambda _s: None, alive=lambda pid: True, status_dir=tmp_path / "status", lock_dir=tmp_path / "locks", log_dir=tmp_path / "logs")
    monkeypatch.undo()
    assert later.step() == "a" and ran == ["a", "again"]  # a fresh supervisor reads the file, as before


def test_a_once_run_over_a_state_that_cannot_record_does_not_loop(tmp_path, monkeypatch):
    fail_only_the_result(monkeypatch)
    s, ran = make(tmp_path, [Task("a", ("x",), 6), Task("b", ("y",), 6)], {"a": 3, "b": 5})
    s.recover = lambda: None
    s.run(once=True)  # returns: each job was started once, then nothing was due
    assert ran == ["a", "b"]


def test_the_held_back_time_is_the_one_the_result_would_have_carried(tmp_path, monkeypatch):
    fail_only_the_result(monkeypatch)
    s, _ = make(tmp_path, [Task("a", ("x",), 6)], {"a": 5})
    s.step()
    assert datetime.fromisoformat(s._held_back["a"]) == NOW + timedelta(minutes=30)  # exit 5: a store would not answer, half an hour
    fail_only_the_result(monkeypatch, error=sup.filelock.LockTimeout("held by pid 1"))
    s2, ran = make(tmp_path, [Task("a", ("x",), 6)], {"a": 0})
    s2.step()
    assert datetime.fromisoformat(s2._held_back["a"]) == NOW + timedelta(hours=6)  # a good run: its own gap


def test_a_result_that_is_written_clears_what_was_held_back(tmp_path):
    s, _ = make(tmp_path, [Task("a", ("x",), 6)], {"a": 0})
    s._held_back["a"] = (NOW - timedelta(hours=1)).isoformat()  # held back until an hour ago: due again
    assert s.step() == "a" and "a" not in s._held_back


# ---- M3: a marker that was just written stays
def test_the_running_note_of_a_run_that_started_meanwhile_is_not_erased(tmp_path, monkeypatch):
    dead = {"pid": 777, "since": "t", "by": "supervisor"}
    live = {"pid": 888, "since": "u", "by": "run now"}
    state = tmp_path / ".athena" / "supervisor.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"tasks": {"ipo": {"running": dead}}}), encoding="utf-8")
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: pid == 888)
    real = sup.update_state

    def racing(change, path=sup.STATE_PATH):
        sup.update_state = real  # the other run writes its own note between the judging and the clearing
        real(lambda current: current["tasks"]["ipo"].update(running=live), path)
        return real(change, path)

    monkeypatch.setattr(sup, "update_state", racing)
    got = run_now.start("ipo", tmp_path, spawn=lambda argv, cwd, **kw: 1)
    assert json.loads(state.read_text(encoding="utf-8"))["tasks"]["ipo"]["running"] == live
    assert got["started"] is True  # judged on the note read first; the locks are the final word


# ---- M4: a loop refusal never overwrites the row of the run that holds the lock
def test_a_loop_refused_by_a_live_run_now_only_waits_and_leaves_its_row_alone(tmp_path, monkeypatch):
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks" / "job_a.lock").write_text(json.dumps({"pid": 4242, "job": "a", "since": "x"}), encoding="utf-8")
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: pid == 4242)
    running = {"pid": 4242, "since": "2026-12-22T11:00:00+00:00", "by": "run now"}
    before = {"last_start": "2026-12-22T11:00:00+00:00", "last_exit": 1, "last_error": "an older failure", "last_output": "older line", "fail_streak": 2, "running": running}
    (tmp_path / "s.json").write_text(json.dumps({"tasks": {"a": before}}), encoding="utf-8")
    s, ran = make(tmp_path, [Task("a", ("x",), 6)], {"a": 0}, alive=lambda pid: pid == 4242)
    assert s.step() == "a" and ran == []
    row = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["tasks"]["a"]
    assert {k: v for k, v in row.items() if k != "next_due"} == before  # no exit 6, no new error, no new start time, the running note still there
    assert datetime.fromisoformat(row["next_due"]) == NOW + timedelta(minutes=10)
    assert s.step() is None  # and it is not asked again before then


def test_a_loop_refused_with_no_live_run_still_records_the_refusal(tmp_path, monkeypatch):
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks" / "job_a.lock").write_text(json.dumps({"pid": 4242, "job": "a", "since": "x"}), encoding="utf-8")
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: pid == 4242)
    s, ran = make(tmp_path, [Task("a", ("x",), 6)], {"a": 0})
    assert s.step() == "a" and ran == []
    row = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["tasks"]["a"]
    assert row["last_exit"] == 6 and "job:a" in row["last_error"] and "4242" in row["last_error"] and "clear" not in row["last_error"]
