"""The helper's jobs operations: the view, a switch or gap changed, and run now. Offline; every path is a temporary one."""
from __future__ import annotations

import json
import time

import pytest

from athena import terminal_helper, terminal_jobs
from athena.agent import paths, t_jobs, t_status
from athena.ops import run_now, schedule, switches


def run(op, *argv, capsys):
    assert op(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(t_status, "_jobs", lambda now: [])
    monkeypatch.setattr(schedule, "status", lambda r, timeout=None: {"registered": False, "problem": ""})
    t_jobs.reset_schedule_cache()
    return tmp_path


def test_jobs_set_switches_a_job_and_answers_with_its_row(capsys, tmp_path):
    off = run(terminal_jobs.jobs_set, "name=prices", "enabled=false", capsys=capsys)
    assert off["ok"] is True and off["data"]["job"]["name"] == "prices" and off["data"]["job"]["enabled"] is False
    assert json.loads((tmp_path / ".athena" / "jobs.json").read_text(encoding="utf-8"))["disabled"] == ["prices"]
    every = run(terminal_jobs.jobs_set, "name=derivs", "every_hours=24", capsys=capsys)
    assert every["data"]["job"]["every_hours"] == 24 and every["data"]["job"]["default_every_hours"] == 6
    both = run(terminal_jobs.jobs_set, "every_hours=12", "name=prices", "enabled=true", capsys=capsys)
    assert both["data"]["job"]["enabled"] is True and both["data"]["job"]["every_hours"] == 12


def test_jobs_set_refuses_unknown_names_bad_words_and_repeats(capsys, tmp_path):
    path = tmp_path / ".athena" / "jobs.json"
    path.parent.mkdir()
    path.write_bytes(b'{"disabled": ["ipo"]}')
    for argv in (["name=nope", "enabled=false"], ["name=PRICES", "enabled=false"], ["name=prices", "enabled=maybe"], ["name=prices", "every_hours=x"], ["name=prices", "every_hours=0.1"],
                 ["name=prices", "every_hours=745"], ["name=prices", "every_hours=nan"], ["name=prices", "enabled=false", "enabled=true"], ["name=prices", "name=ipo", "enabled=false"],
                 ["enabled=false"], ["name=prices"], ["name=prices", "color=red", "enabled=false"], ["prices", "enabled=false"], []):
        got = run(terminal_jobs.jobs_set, *argv, capsys=capsys)
        assert got["ok"] is False and "fault" not in got, argv  # one envelope, a refusal
    assert path.read_bytes() == b'{"disabled": ["ipo"]}'


def test_an_unusable_jobs_file_is_a_refusal_and_an_unwritable_folder_a_store_fault(capsys, tmp_path):
    (tmp_path / ".athena").mkdir()
    (tmp_path / ".athena" / "jobs.json").write_text("{bad", encoding="utf-8")
    got = run(terminal_jobs.jobs_set, "name=prices", "enabled=false", capsys=capsys)
    assert got["ok"] is False and "fault" not in got and "{bad" not in json.dumps(got) and str(tmp_path) in got["error"]
    (tmp_path / ".athena" / "jobs.json").unlink()
    (tmp_path / ".athena").rmdir()
    (tmp_path / ".athena").write_text("a file where the folder should be", encoding="utf-8")  # .athena cannot be a folder
    fault = run(terminal_jobs.jobs_set, "name=prices", "enabled=false", capsys=capsys)
    assert fault["ok"] is False and fault["fault"] == "store" and "a file where" not in json.dumps(fault)


def test_jobs_run_answers_without_waiting(capsys, monkeypatch):
    real_start = run_now.start
    monkeypatch.setattr(run_now, "start", lambda name, root_, **kw: {"started": True, "job": name, "pid": 4})
    began = time.monotonic()
    got = run(terminal_jobs.jobs_run, "name=prices", capsys=capsys)
    assert time.monotonic() - began < 1.0 and got == {"ok": True, "data": {"started": True, "job": "prices", "pid": 4}}
    monkeypatch.setattr(run_now, "start", lambda name, root_, **kw: {"started": False, "refused": "nse is held by pid 5 (derivs)", "lock": "nse", "holder_pid": 5, "holder_job": "derivs"})
    refused = run(terminal_jobs.jobs_run, "name=prices", capsys=capsys)
    assert refused["ok"] is True and refused["data"]["started"] is False and refused["data"]["holder_job"] == "derivs"
    monkeypatch.setattr(run_now, "start", real_start)  # not undo(): the fixture's folder stays
    for argv in (["name=nope"], [], ["name=prices", "name=ipo"], ["job=prices"]):
        assert run(terminal_jobs.jobs_run, *argv, capsys=capsys)["ok"] is False


def test_jobs_view_is_the_jobs_list_data(capsys):
    got = run(terminal_jobs.jobs_view, capsys=capsys)
    expected = t_jobs.jobs_list()
    assert got["ok"] is True and set(got["data"]) == set(expected["data"]) and [r["name"] for r in got["data"]["supervisor"]] == list(switches.JOB_NAMES)
    assert run(terminal_jobs.jobs_view, "x=1", capsys=capsys)["ok"] is False


def test_the_helper_lists_the_three_jobs_operations_and_runs_them_through_the_protocol(tmp_path):
    ops = terminal_helper.operations()
    for name in ("jobs_view", "jobs_set", "jobs_run"):
        assert name in ops
    reply = terminal_helper.handle(ops, {"id": 7, "op": "jobs_set", "args": ["name=ipo", "enabled=false"]})
    assert reply["ok"] is True and json.loads(reply["out"])["data"]["job"]["enabled"] is False
    assert terminal_helper.handle(ops, {"id": 8, "op": "jobs_set", "args": ["name=" + "x" * 400]})["error"] == "bad request"


def test_the_job_names_in_rust_are_the_supervisors():
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "terminal" / "src" / "jobs.rs").read_text(encoding="utf-8")
    block = re.search(r"pub const JOB_NAMES: \[&str; (\d+)\] = \[(.*?)\];", source, re.S)
    assert block, "terminal/src/jobs.rs has no JOB_NAMES list yet"
    names = re.findall(r'"([a-z_]+)"', block.group(2))
    assert names == list(switches.JOB_NAMES) and int(block.group(1)) == len(names) == 14
