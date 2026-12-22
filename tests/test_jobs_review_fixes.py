"""The review fixes of the jobs commands, helper operations and routes. Offline; every path is a temporary one and the scheduler is a fake."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest

from athena import terminal_jobs
from athena.agent import paths, t_jobs, t_status, tools
from athena.ops import schedule, switches

ROOT = Path(__file__).resolve().parents[1]


def run(op, *argv, capsys):
    assert op(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(t_status, "_jobs", lambda now: [])
    t_jobs.reset_schedule_cache()
    yield tmp_path
    t_jobs.reset_schedule_cache()


def fake_status(monkeypatch, answer=None, delay=0.0, calls=None, error=None):
    def status(root_, timeout=None):
        if calls is not None:
            calls.append(timeout)
        if delay:
            time.sleep(delay)
        if error:
            raise error
        return answer or {"registered": False, "name": "n", "times": [], "command": "", "platform": "cron", "problem": ""}

    monkeypatch.setattr(schedule, "status", status)


# ---- I2: the scheduler never costs the shared helper its deadline
def test_the_scheduler_gets_a_timeout_below_the_helpers_deadline():
    source = (ROOT / "terminal" / "src" / "models.rs").read_text(encoding="utf-8")
    limit = int(re.search(r"pub const LIMIT: Duration = Duration::from_secs\((\d+)\)", source).group(1))
    assert t_jobs.SCHEDULE_TIMEOUT_SECONDS < limit and t_jobs.SCHEDULE_TIMEOUT_SECONDS <= 8.0


def test_the_view_in_the_helper_returns_at_once_while_a_slow_scheduler_is_asked_in_the_background(monkeypatch, capsys):
    calls = []
    fake_status(monkeypatch, answer={"registered": True, "name": "n", "times": ["08:00"], "command": "x", "platform": "cron", "problem": ""}, delay=1.5, calls=calls)
    began = time.monotonic()
    first = run(terminal_jobs.jobs_view, capsys=capsys)
    assert time.monotonic() - began < 1.0 and first["ok"] is True  # not waiting for the scheduler
    assert first["data"]["schedule"] == {"registered": None, "problem": "", "pending": True}
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not t_jobs._schedule_cache:
        time.sleep(0.05)
    second = run(terminal_jobs.jobs_view, capsys=capsys)
    assert second["data"]["schedule"]["registered"] is True and calls == [t_jobs.SCHEDULE_TIMEOUT_SECONDS]  # asked once, with the short limit


def test_a_scheduler_that_times_out_is_a_problem_and_is_not_asked_again_for_five_minutes(monkeypatch, root):
    calls = []
    fake_status(monkeypatch, error=subprocess.TimeoutExpired(["schtasks"], 8), calls=calls)
    clock = {"now": 1000.0}
    monkeypatch.setattr(t_jobs.time, "monotonic", lambda: clock["now"])
    first = t_jobs.jobs_list(root)["data"]["schedule"]
    assert first["registered"] is None and "TimeoutExpired" in first["problem"]
    clock["now"] += 200
    t_jobs.jobs_list(root)
    assert len(calls) == 1
    clock["now"] += 150  # five minutes and a bit after the failure
    t_jobs.jobs_list(root)
    assert len(calls) == 2
    # a good answer is kept for a minute only
    fake_status(monkeypatch, calls=calls)
    t_jobs.reset_schedule_cache()
    t_jobs.jobs_list(root)
    clock["now"] += 61
    t_jobs.jobs_list(root)
    assert len(calls) == 4


def test_a_test_that_forgets_to_fake_the_scheduler_fails_instead_of_getting_a_quiet_problem(root, monkeypatch):
    original = schedule.status
    monkeypatch.undo()  # the conftest guard stays; the module's own function is back
    assert schedule.status is original
    with pytest.raises(pytest.fail.Exception):
        t_jobs.jobs_list(root)


# ---- I3: one change, one write, one refusal for both values
def test_a_switch_and_a_gap_given_together_are_checked_first_and_written_once(capsys, root):
    path = root / ".athena" / "jobs.json"
    path.parent.mkdir()
    path.write_bytes(b'{"disabled": ["ipo"], "note": "keep"}')
    for argv in (["name=prices", "enabled=false", "every_hours=0.1"], ["name=prices", "enabled=false", "every_hours=745"], ["name=prices", "enabled=false", "every_hours=nan"]):
        got = run(terminal_jobs.jobs_set, *argv, capsys=capsys)
        assert got["ok"] is False and "fault" not in got, argv
        assert path.read_bytes() == b'{"disabled": ["ipo"], "note": "keep"}', argv  # the switch was not flipped before the gap was refused
    good = run(terminal_jobs.jobs_set, "name=prices", "enabled=false", "every_hours=24", capsys=capsys)
    assert good["ok"] is True and good["data"]["job"]["enabled"] is False and good["data"]["job"]["every_hours"] == 24
    assert json.loads(path.read_text(encoding="utf-8")) == {"disabled": ["ipo", "prices"], "note": "keep", "every_hours": {"prices": 24}}


def test_set_job_writes_both_under_one_lock_and_refuses_before_writing(tmp_path, monkeypatch):
    from athena.ops import filelock

    path = tmp_path / "jobs.json"
    writes = []
    real = filelock.write_json_atomic
    monkeypatch.setattr(filelock, "write_json_atomic", lambda p, data, *a, **k: writes.append(p) or real(p, data, *a, **k))
    result = switches.set_job("derivs", enabled=False, hours=12, path=path)
    assert result.disabled == ("derivs",) and result.every_hours == {"derivs": 12.0} and writes == [path]  # one write
    for kwargs in ({"enabled": "no", "hours": 12}, {"enabled": True, "hours": True}, {}, {"hours": 0}):
        with pytest.raises(ValueError):
            switches.set_job("derivs", path=path, **kwargs)
    assert writes == [path]
    with pytest.raises(ValueError):
        switches.set_job("nope", enabled=True, path=path)


# ---- M3, M5, M6, M7, M11
def test_a_damaged_state_file_does_not_blank_the_view(root, monkeypatch):
    fake_status(monkeypatch)
    state = root / ".athena" / "supervisor.json"
    state.parent.mkdir()
    for text in ('{"tasks": {"prices": "x"}}', '{"tasks": [1]}', '{"tasks": {"prices": {"next_due": null, "fail_streak": "x", "last_error": 5}}}', '{"tasks": {"prices": {"next_due": "2030-01-01T00:00:00"}}}'):
        state.write_text(text, encoding="utf-8")
        data = t_jobs.jobs_list(root)["data"]
        row = next(r for r in data["supervisor"] if r["name"] == "prices")
        assert row["fail_streak"] == 0 and row["last_error"] == "" and len(data["supervisor"]) == 14, text


def test_the_chats_view_names_no_folder_of_this_machine(root, monkeypatch):
    here = str(root)
    program = "C:\\Users\\Someone Real\\AppData\\Local\\Python\\pythonw.exe"
    fake_status(monkeypatch, answer={"registered": True, "name": "n", "times": ["08:00"], "command": f"{program} -m athena.ops.supervisor --once", "platform": "windows",
                                     "problem": f"{here}/x could not be read"})
    (root / ".athena").mkdir()
    (root / ".athena" / "jobs.json").write_text("{bad", encoding="utf-8")
    text = json.dumps(t_jobs.jobs_list(root))
    assert "Someone Real" not in text and here not in text and "pythonw.exe -m athena.ops.supervisor --once" in text
    assert "could not be read" in text


def test_a_registration_that_did_not_work_is_a_failure_and_a_status_with_a_problem_is_not(monkeypatch, root):
    bad = {"registered": False, "problem": "schtasks exited with 5: access denied"}
    monkeypatch.setattr(schedule, "enable", lambda r: bad)
    monkeypatch.setattr(schedule, "disable", lambda r: {"registered": None, "problem": "crontab exited with 2"})
    monkeypatch.setattr(schedule, "status", lambda r, timeout=None: {"registered": None, "problem": "slow"})
    on, off, state = (tools.call("jobs_schedule", {"action": a}) for a in ("on", "off", "status"))
    assert on["ok"] is False and "access denied" in on["error"] and off["ok"] is False
    assert state["ok"] is True and state["data"]["problem"] == "slow"


def test_the_hours_word_is_plain_digits_only(capsys, root):
    for word in ("2_4", " 24", "24 ", "1e2", "+5", "-5", "inf", "0x10", "", "٢٤"):
        got = run(terminal_jobs.jobs_set, "name=derivs", f"every_hours={word}", capsys=capsys)
        assert got["ok"] is False, word
    assert not (root / ".athena" / "jobs.json").exists()
    assert run(terminal_jobs.jobs_set, "name=derivs", "every_hours=24.5", capsys=capsys)["data"]["job"]["every_hours"] == 24.5


def test_text_about_a_refusal_is_redacted_and_cut(root):
    got = tools.call("jobs_off", {"name": "nope"})
    assert got["ok"] is False and len(got["error"]) <= 300
    got = tools.call("jobs_run", {"name": "token=abcdefgh12345678"})
    assert got["ok"] is False and "abcdefgh1234" not in got["error"]
