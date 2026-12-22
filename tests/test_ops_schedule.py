import hashlib
import json
import shlex
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from athena.ops import schedule

NS = {"t": schedule.NAMESPACE}
ROOT = Path("C:/Users/Ana María/athena's repo")


class Fake:
    """A stand-in for `schedule._run`: records the argv and input of every call and answers from a script."""

    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}
        self.table = ""  # what `crontab -` was given last

    def __call__(self, argv, input=None):  # noqa: A002
        self.calls.append((list(argv), input))
        if argv[:2] == ["crontab", "-"]:
            self.table = input
        key = tuple(argv[:3]) if argv[0] == "schtasks" else tuple(argv[:2])
        code, out, err = self.answers.get(key, self.answers.get(argv[0], (0, "", "")))
        return subprocess.CompletedProcess(argv, code, out, err)


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(schedule, "_windows", lambda: True)


@pytest.fixture
def posix(monkeypatch):
    monkeypatch.setattr(schedule, "_windows", lambda: False)


def test_the_task_xml_runs_the_supervisor_once_in_the_root_at_each_time(windows, tmp_path):
    (tmp_path / "python.exe").write_bytes(b"")
    (tmp_path / "pythonw.exe").write_bytes(b"")
    root = tmp_path / "repo"
    task = ET.fromstring(schedule.windows_task_xml(root, str(tmp_path / "python.exe")))
    assert [n.text[11:16] for n in task.iterfind(".//t:CalendarTrigger/t:StartBoundary", NS)] == ["08:00", "20:30"]
    assert len(task.findall(".//t:CalendarTrigger/t:ScheduleByDay", NS)) == 2
    assert task.find(".//t:Exec/t:Command", NS).text.endswith("pythonw.exe")
    assert task.find(".//t:Exec/t:Arguments", NS).text == "-m athena.ops.supervisor --once"
    assert task.find(".//t:Exec/t:WorkingDirectory", NS).text == str(root)
    assert task.find(".//t:Principal/t:LogonType", NS).text == "InteractiveToken"
    assert task.find(".//t:Settings/t:MultipleInstancesPolicy", NS).text == "IgnoreNew"
    assert task.find(".//t:Settings/t:StartWhenAvailable", NS).text == "true" and task.find(".//t:Settings/t:ExecutionTimeLimit", NS).text == "PT23H"
    assert task.get("version") == "1.2" and "Password" not in schedule.windows_task_xml(root, "python.exe")


def test_without_pythonw_beside_it_python_is_used_as_given(windows, tmp_path):
    (tmp_path / "python.exe").write_bytes(b"")
    assert schedule.program(str(tmp_path / "python.exe")) == str(tmp_path / "python.exe")


def test_a_root_with_spaces_and_non_ascii_survives_xml_and_cron_quoting(posix):
    task = ET.fromstring(schedule.windows_task_xml(ROOT, "python"))
    assert task.find(".//t:Exec/t:WorkingDirectory", NS).text == str(ROOT)  # round trip through the XML
    python = "/opt/ana's python/bin/python3"
    for line in schedule.cron_lines(ROOT, python):
        words = shlex.split(line)
        assert words[:5] in (["0", "8", "*", "*", "*"], ["30", "20", "*", "*", "*"])
        assert words[5:8] == ["cd", str(ROOT), "&&"] and words[8] == python
        assert words[9:12] == ["-m", "athena.ops.supervisor", "--once"] and line.endswith(f"# athena-jobs {schedule._digest(ROOT)}")


def test_two_roots_get_two_task_names(tmp_path):
    assert schedule.task_name(tmp_path / "a") != schedule.task_name(tmp_path / "b")
    assert schedule.task_name(tmp_path / "a") == schedule.task_name(tmp_path / "a")
    assert schedule.task_name(tmp_path / "a") == "Athena data jobs " + hashlib.sha256(str((tmp_path / "a").resolve()).encode()).hexdigest()[:8]
    assert schedule._digest(tmp_path / "a") != schedule._digest(tmp_path / "b")


def test_enable_disable_status_run_only_the_expected_commands(windows, tmp_path, monkeypatch):
    fake = Fake({("schtasks", "/Query", "/TN"): (0, schedule.windows_task_xml(tmp_path, "python"), "")})
    monkeypatch.setattr(schedule, "_run", fake)
    name = schedule.task_name(tmp_path)
    on = schedule.enable(tmp_path, "python")
    (create, _), = fake.calls
    assert create[:5] == ["schtasks", "/Create", "/TN", name, "/XML"] and create[6] == "/F" and len(create) == 7
    assert not Path(create[5]).exists()  # the temporary definition is removed
    assert on == {"registered": True, "name": name, "times": ["08:00", "20:30"], "command": "python -m athena.ops.supervisor --once", "platform": "windows", "problem": ""}
    fake.calls.clear()
    got = schedule.status(tmp_path)
    assert fake.calls == [(["schtasks", "/Query", "/TN", name, "/XML"], None)]
    assert got["registered"] is True and got["times"] == ["08:00", "20:30"] and got["command"].endswith("-m athena.ops.supervisor --once")
    fake.calls.clear()
    off = schedule.disable(tmp_path)
    assert fake.calls == [(["schtasks", "/Delete", "/TN", name, "/F"], None)] and off["registered"] is False and off["problem"] == ""


def test_the_definition_given_to_schtasks_is_a_utf16_file(windows, tmp_path, monkeypatch):
    seen = {}

    def fake(argv, input=None):  # noqa: A002
        seen["bytes"] = Path(argv[5]).read_bytes()
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(schedule, "_run", fake)
    schedule.enable(ROOT, "python")
    text = seen["bytes"].decode("utf-16")
    assert seen["bytes"][:2] in (b"\xff\xfe", b"\xfe\xff") and text.startswith("<?xml") and str(ROOT) in text


def test_a_task_that_is_not_there_is_off_not_an_error(windows, tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "_run", Fake({"schtasks": (1, "", "ERROR: The system cannot find the file specified.")}))
    assert schedule.status(tmp_path)["registered"] is False and schedule.status(tmp_path)["problem"] == ""
    assert schedule.disable(tmp_path)["problem"] == ""


def test_cron_off_removes_only_this_checkouts_line(posix, tmp_path, monkeypatch):
    other = schedule.cron_lines(tmp_path / "other", "python")
    mine = schedule.cron_lines(tmp_path / "mine", "python")
    table = "\n".join(["MAILTO=me", "5 4 * * 1 /usr/bin/backup", *other, *mine]) + "\n"
    fake = Fake({("crontab", "-l"): (0, table, "")})
    monkeypatch.setattr(schedule, "_run", fake)
    got = schedule.disable(tmp_path / "mine")
    assert fake.calls[0] == (["crontab", "-l"], None) and fake.calls[1][0] == ["crontab", "-"]
    assert fake.table.splitlines() == ["MAILTO=me", "5 4 * * 1 /usr/bin/backup", *other] and got["registered"] is False
    # on keeps the person's lines and the other checkout's, and replaces its own
    again = schedule.enable(tmp_path / "other", "python")
    assert again["registered"] is True and fake.table.splitlines()[:2] == ["MAILTO=me", "5 4 * * 1 /usr/bin/backup"]
    assert fake.table.splitlines().count(other[0]) == 1 and len([ln for ln in fake.table.splitlines() if "athena-jobs" in ln]) == 4
    assert schedule.status(tmp_path / "other")["times"] == ["08:00", "20:30"]


def test_no_crontab_yet_is_an_empty_table_not_an_error(posix, tmp_path, monkeypatch):
    fake = Fake({("crontab", "-l"): (1, "", "no crontab for ana")})
    monkeypatch.setattr(schedule, "_run", fake)
    assert schedule.status(tmp_path)["registered"] is False and schedule.status(tmp_path)["problem"] == ""
    on = schedule.enable(tmp_path, "python")
    assert on["registered"] is True and on["problem"] == "" and len(fake.table.splitlines()) == 2 and fake.table.endswith("\n")


def test_a_failed_registration_reports_the_exit_code_redacted(windows, tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "_run", Fake({"schtasks": (5, "", "ERROR: Access is denied. token=abcdefgh12345678 " + "x" * 400)}))
    got = schedule.enable(tmp_path, "python")
    assert got["registered"] is False and "5" in got["problem"] and "abcdefgh1234" not in got["problem"] and len(got["problem"]) <= 300 and "<redacted>" in got["problem"]


def test_a_crontab_that_cannot_be_read_is_not_overwritten(posix, tmp_path, monkeypatch):
    fake = Fake({("crontab", "-l"): (2, "", "crontab: permission denied")})
    monkeypatch.setattr(schedule, "_run", fake)
    got = schedule.enable(tmp_path, "python")
    assert got["registered"] is False and "2" in got["problem"] and [c[0] for c in fake.calls] == [["crontab", "-l"]]


def test_the_scheduler_is_never_reached_unless_a_test_fakes_it():
    with pytest.raises(AssertionError):
        schedule._run(["schtasks", "/Query"])


def test_the_guard_cannot_be_undone_by_a_test(monkeypatch):
    monkeypatch.undo()
    with pytest.raises(AssertionError):
        schedule._run(["crontab", "-l"])
    with pytest.raises(AssertionError):
        schedule.status(Path("anywhere"))


def test_the_real_run_uses_no_shell_and_a_timeout(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("schedule_unguarded", schedule.__file__)  # a fresh copy: the guard replaced `_run` only on the imported module
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs, argv=argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    fresh._run(["crontab", "-"], input="table\n")
    assert seen["argv"] == ["crontab", "-"] and seen["shell"] is False and seen["timeout"] == 30 and seen["input"] == "table\n" and seen["capture_output"] is True


def test_nothing_registers_the_task_unless_asked(tmp_path, monkeypatch):
    from athena.agent import t_dashboard, t_status
    from athena.ops import detach, supervisor

    binary = t_dashboard.binary_path(tmp_path)
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"")
    monkeypatch.setattr(t_status, "_probe_dashboard", lambda port: False)
    monkeypatch.setattr(t_dashboard, "_port_taken", lambda port: False)
    monkeypatch.setattr(detach, "spawn_detached", lambda *a, **k: 4321)
    assert t_dashboard.dashboard_start(tmp_path, False, 8716)["ok"] is True  # the guard would raise if this reached schtasks or crontab
    monkeypatch.chdir(tmp_path)
    assert supervisor.main(["--list"]) == 0
