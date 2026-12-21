"""The backtest, strategies, jobs and dashboard tools.

Nothing here starts a real process, fetches prices or reads the real jobs file or stores.
The wrapped backtest ``main``, ``subprocess.Popen``, the dashboard probe, the port check,
the process lookup and the process kill are fakes that record what they were asked and
answer from the test's own state. The tests that check the Windows and POSIX commands
replace ``subprocess.run`` and ``os.kill`` with recorders. One test opens a loopback
server on a free port to try the real probe and port check against something that is not Athena.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from athena.agent import cli, paths, t_dashboard, t_jobs, t_status, tools
from athena.llm import router as routing
from athena.llm import store
from athena.llm.agent_client import AGENTS, RunResult
from athena.llm.store import ModelSettings
from athena.strategies.presets import PRESETS

tools.load_all()


class FakePopen:
    """Records how it was started; never starts anything."""

    started: list["FakePopen"] = []
    pid = 4321

    def __init__(self, command, **kwargs) -> None:
        self.command = list(command)
        self.kwargs = kwargs
        self.terminated = False
        FakePopen.started.append(self)

    def terminate(self) -> None:
        self.terminated = True


class Dash:
    """What the dashboard fakes answer, and what they were asked."""

    def __init__(self) -> None:
        self.up = False
        self.taken = False
        self.images: dict[int, str | None] = {}
        self.killed: list[int] = []
        self.probed: list[int] = []
        self.looked_up: list[int] = []


@pytest.fixture
def dash(monkeypatch) -> Dash:
    state = Dash()
    FakePopen.started = []
    monkeypatch.setattr(t_dashboard.subprocess, "Popen", FakePopen)

    def probe(port: int) -> bool:
        state.probed.append(port)
        return state.up

    def image(pid: int):
        state.looked_up.append(pid)
        return state.images.get(pid)

    def terminate(pid: int) -> None:
        state.killed.append(pid)

    monkeypatch.setattr(t_status, "_probe_dashboard", probe)
    monkeypatch.setattr(t_dashboard, "_port_taken", lambda port: state.taken)
    monkeypatch.setattr(t_dashboard, "_image_name", image)
    monkeypatch.setattr(t_dashboard, "_terminate", terminate)
    return state


def _build(root: Path) -> Path:
    binary = t_dashboard.binary_path(root)
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"")
    return binary


def _pid_file(root: Path, pid: int = 777, port: int = 8700) -> Path:
    path = root / t_dashboard.PID_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": pid, "port": port, "started": "2026-12-18T09:00:00+00:00"}), encoding="utf-8")
    return path


# ---- registry ----------------------------------------------------------------------------------

def test_tools_are_registered_with_the_right_flags():
    registry = tools.REGISTRY
    for name in ("strategies_list", "strategies_show", "jobs_list", "dashboard_status"):
        assert registry[name].read_only, name
    for name in ("backtest", "dashboard_start", "dashboard_stop"):
        assert not registry[name].read_only, name
    assert "refreshes reference data" in registry["backtest"].summary
    assert registry["dashboard_start"].cli_path == ["dashboard", "start"]
    assert registry["strategies_show"].cli_path == ["strategies", "show"]
    assert registry["jobs_list"].cli_path == ["jobs", "list"]
    start = {p.name: p for p in registry["dashboard_start"].params}
    assert start["fake"].kind is bool and not start["fake"].required
    assert start["port"].default == 8700


# ---- backtest ----------------------------------------------------------------------------------

@pytest.fixture
def fake_backtest(monkeypatch):
    """A fake ``athena.backtest.cli.main`` that records its argv and the strategy file it was given."""
    seen: dict = {"argv": [], "strategy": None, "exists_after": None}

    def main(argv):
        seen["argv"].append(list(argv))
        given = [item for item in argv if item.startswith("--strategy=")]
        if given:
            path = Path(given[0].removeprefix("--strategy="))
            seen["strategy"] = (path, path.read_text(encoding="utf-8") if path.exists() else None)
        print("SBIN trend: total return 12.5%")
        sys.stderr.write("a library warning\n")
        return seen.get("code", 0)

    monkeypatch.setattr("athena.backtest.cli.main", main)
    return seen


def test_backtest_passes_flags_through(fake_backtest, capsys):
    got = tools.call("backtest", {"symbol": " sbin ", "rule": "both", "preset": "golden_cross", "years": 5})
    assert got["ok"] is True
    assert "total return 12.5%" in got["data"]["text"]
    assert fake_backtest["argv"] == [["SBIN", "--rule", "both", "--preset", "golden_cross", "--years", "5"]]
    assert capsys.readouterr().out == ""  # nothing the command printed reaches stdout


def test_backtest_with_only_a_symbol_adds_no_flags(fake_backtest):
    assert tools.call("backtest", {"symbol": "SBIN"})["ok"]
    assert fake_backtest["argv"] == [["SBIN"]]


def test_backtest_treats_null_options_as_absent(fake_backtest):
    got = tools.call("backtest", {"symbol": "SBIN", "rule": None, "preset": None, "strategy": None, "years": None})
    assert got["ok"] is True
    assert fake_backtest["argv"] == [["SBIN"]]


def test_backtest_strategy_text_goes_through_a_temporary_file(fake_backtest):
    text = json.dumps({"name": "mine", "entry": {}, "exit": {}})
    assert tools.call("backtest", {"symbol": "SBIN", "strategy": text})["ok"]
    path, content = fake_backtest["strategy"]
    assert content == text
    assert not path.exists()  # removed afterwards


def test_backtest_strategy_path_inside_the_root_is_passed_as_its_full_path(fake_backtest, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    spec = tmp_path / "strategies" / "mine.json"
    spec.parent.mkdir()
    spec.write_text("{}", encoding="utf-8")
    assert tools.call("backtest", {"symbol": "SBIN", "strategy": str(spec)})["ok"]
    assert fake_backtest["argv"] == [["SBIN", f"--strategy={spec.resolve()}"]]
    assert tools.call("backtest", {"symbol": "SBIN", "strategy": "strategies/../strategies/mine.json"})["ok"]  # relative to the root the tools run in
    assert spec.exists()  # the person's own file is left alone


def test_backtest_refuses_a_strategy_file_outside_the_root(fake_backtest, tmp_path, monkeypatch):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.chdir(root)
    (outside / "secret.json").write_text('{"token": "x"}', encoding="utf-8")
    for path in (outside / "secret.json", "../outside/secret.json", outside / "missing.json"):
        got = tools.call("backtest", {"symbol": "SBIN", "strategy": str(path)})
        assert got["ok"] is False and "inside the Athena folder" in got["error"], path
        assert "secret" not in got["error"]
    assert fake_backtest["argv"] == []  # the command never saw the path


def test_backtest_strategy_text_is_accepted_wherever_it_comes_from(fake_backtest, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path / "root")  # not where the temporary file lives
    assert tools.call("backtest", {"symbol": "SBIN", "strategy": json.dumps({"name": "mine"})})["ok"]


def test_backtest_does_not_echo_the_contents_of_a_bad_strategy(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    spec = tmp_path / "mine.json"
    spec.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("athena.backtest.cli.main", lambda argv: print("error: strategy: unexpected key 'PRIVATE_WORD'") or 1)
    got = tools.call("backtest", {"symbol": "SBIN", "strategy": str(spec)})
    assert got["ok"] is False and "PRIVATE_WORD" not in json.dumps(got)
    assert "unexpected key" in got["error"]  # what is wrong is still said
    bad_text = tools.call("backtest", {"symbol": "SBIN", "strategy": '{"entry": PRIVATE_WORD'})
    assert bad_text["ok"] is False and "PRIVATE_WORD" not in json.dumps(bad_text) and "line 1 column" in bad_text["error"]


def test_backtest_refuses_bad_arguments_without_running(fake_backtest):
    for args in (
        {"symbol": "SBIN", "rule": "random"},
        {"symbol": "SBIN", "preset": "nope"},
        {"symbol": "SBIN", "years": 0},
        {"symbol": "SBIN", "years": 99},
        {"symbol": "SBIN", "years": True},
        {"symbol": "SBIN", "strategy": '{"entry": '},
        {"symbol": "not a symbol!"},
    ):
        got = tools.call("backtest", args)
        assert got["ok"] is False, args
    assert fake_backtest["argv"] == []


def test_backtest_failure_and_ambiguity_become_failures(fake_backtest):
    fake_backtest["code"] = 1
    got = tools.call("backtest", {"symbol": "SBIN"})
    assert got["ok"] is False and "failed" in got["error"]
    fake_backtest["code"] = 2
    got = tools.call("backtest", {"symbol": "SBIN"})
    assert got["ok"] is False and "athena search SBIN" in got["hint"]


def test_backtest_failure_with_empty_stdout_uses_stderr(monkeypatch):
    def main(argv):
        sys.stderr.write("boom at https://example.test/x?apikey=SECRET\n")
        return 1

    monkeypatch.setattr("athena.backtest.cli.main", main)
    got = tools.call("backtest", {"symbol": "SBIN"})
    assert got["ok"] is False
    assert "boom at" in got["error"] and "SECRET" not in got["error"]


def test_backtest_error_text_hides_every_secret_shape(monkeypatch):
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: "sk-test-1234567890" if name == "NVIDIA_API_KEY" else "")
    monkeypatch.setattr(tools, "_secret_cache", None)

    def on_stderr(argv):
        sys.stderr.write("refused: Bearer TOK12345 https://u:p@h.io/x token=abc123 sk-test-1234567890\n")
        return 1

    def on_stdout(argv):
        print("failed with password=hunter22 and sk-test-1234567890")
        return 1

    for main in (on_stderr, on_stdout):
        monkeypatch.setattr("athena.backtest.cli.main", main)
        got = tools.call("backtest", {"symbol": "SBIN"})
        assert got["ok"] is False
        for leaked in ("TOK12345", "u:p@", "abc123", "hunter22", "sk-test-1234567890"):
            assert leaked not in json.dumps(got), (main.__name__, leaked)


# ---- strategies --------------------------------------------------------------------------------

def test_strategies_list_names_presets():
    got = tools.call("strategies_list", {})
    assert got["ok"] is True
    assert [row["name"] for row in got["data"]] == list(PRESETS)
    assert all(row["title"] and row["description"].startswith("Buy when") for row in got["data"])


def test_strategies_show_gives_the_definition_and_refuses_unknown_names():
    got = tools.call("strategies_show", {"name": "golden_cross"})
    assert got["ok"] is True
    assert got["data"]["title"] == "Golden cross"
    assert got["data"]["spec"]["entry"]["op"] == "crosses_above"
    bad = tools.call("strategies_show", {"name": "nope"})
    assert bad["ok"] is False and "golden_cross" in bad["hint"]
    assert tools.call("strategies_show", {})["ok"] is False


# ---- jobs --------------------------------------------------------------------------------------

def test_jobs_list_has_the_status_rows_and_the_switches(tmp_path, monkeypatch):
    rows = [{"name": "prices", "level": "ok", "line": "fine"}]
    monkeypatch.setattr(t_status, "_jobs", lambda now: rows)
    config = tmp_path / ".athena" / "jobs.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"disabled": ["annual_reports"], "every_hours": {"derivs": 24}, "secret": "x"}), encoding="utf-8")
    got = t_jobs.jobs_list(tmp_path)
    assert got["ok"] is True
    data = got["data"]
    assert data["jobs"] == rows
    by_name = {task["name"]: task for task in data["supervisor"]}
    assert by_name["annual_reports"]["enabled"] is False
    assert by_name["prices"]["enabled"] is True
    assert by_name["derivs"]["every_hours"] == 24 and by_name["derivs"]["default_every_hours"] == 6
    assert data["switches"]["present"] is True
    assert data["switches"]["config"] == {"disabled": ["annual_reports"], "every_hours": {"derivs": 24}}


def test_jobs_list_without_a_config_file_or_with_a_bad_one(tmp_path, monkeypatch):
    monkeypatch.setattr(t_status, "_jobs", lambda now: [])
    data = t_jobs.jobs_list(tmp_path)["data"]
    assert data["switches"]["present"] is False and data["switches"]["config"] == {}
    assert all(task["enabled"] for task in data["supervisor"])
    (tmp_path / ".athena").mkdir()
    (tmp_path / ".athena" / "jobs.json").write_text('{"every_hours": "daily", "disabled": ["prices"]}', encoding="utf-8")
    data = t_jobs.jobs_list(tmp_path)["data"]
    prices = next(task for task in data["supervisor"] if task["name"] == "prices")
    assert prices["enabled"] is False and prices["every_hours"] == prices["default_every_hours"]


def test_jobs_list_tool_runs_through_the_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(t_status, "_jobs", lambda now: [])
    monkeypatch.setattr(paths, "ROOT", tmp_path)  # not the real .athena/jobs.json
    got = tools.call("jobs_list", {})
    assert got["ok"] is True and got["data"]["switches"]["present"] is False


# ---- dashboard status and start ----------------------------------------------------------------

def test_dashboard_status_is_the_status_dashboard_part(dash):
    dash.up = True
    assert tools.call("dashboard_status", {"port": 8701})["data"] == {"up": True, "port": 8701}
    assert tools.call("dashboard_status", {})["data"] == {"up": True, "port": 8700}
    assert tools.call("dashboard_status", {"port": None})["data"]["port"] == 8700
    assert tools.call("dashboard_status", {"port": 0})["ok"] is False


def test_dashboard_start_when_running_starts_nothing(dash, tmp_path):
    dash.up = True
    _build(tmp_path)
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is True and got["data"] == {"already_running": True}
    assert FakePopen.started == []
    assert not (tmp_path / t_dashboard.PID_FILE).exists()


def test_dashboard_start_when_the_port_is_taken_by_something_else_starts_nothing(dash, tmp_path):
    dash.taken = True  # the probe does not see Athena, yet something accepts connections
    _build(tmp_path)
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False and got["error"] == "port 8700 is in use"
    assert FakePopen.started == []
    assert not (tmp_path / t_dashboard.PID_FILE).exists()


def test_dashboard_start_reports_our_own_slow_terminal_before_the_port_check(dash, tmp_path):
    dash.taken = True  # our own terminal already holds the port but does not answer yet
    _build(tmp_path)
    _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False and "started earlier" in got["error"] and "in use" not in got["error"]
    assert FakePopen.started == []


def test_a_server_that_is_not_athena_means_the_port_is_in_use(tmp_path, monkeypatch):
    """The real probe against a loopback server that answers 200 with JSON or HTML that is not Athena's."""
    state = Dash()
    FakePopen.started = []
    monkeypatch.setattr(t_dashboard.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(t_dashboard, "_image_name", lambda pid: None)
    _build(tmp_path)
    for body in (b'{"hello": "world"}', b"<html><body>hi</body></html>", b"[1, 2]"):

        class Other(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            assert t_status._probe_dashboard(port) is False
            got = t_dashboard.dashboard_start(tmp_path, False, port)  # real probe and real port check
        finally:
            server.shutdown()
            server.server_close()
        assert got["ok"] is False and got["error"] == f"port {port} is in use", body
    assert FakePopen.started == [] and state.killed == []


def test_dashboard_start_missing_binary_hint(dash, tmp_path):
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False
    assert got["hint"] == "cargo build --release --manifest-path terminal/Cargo.toml"
    assert FakePopen.started == []


def test_dashboard_start_writes_pid_file(dash, tmp_path):
    binary = _build(tmp_path)
    got = t_dashboard.dashboard_start(tmp_path, True, 8712)
    assert got["ok"] is True
    assert set(got["data"]) == {"pid", "port", "started"}
    assert got["data"]["pid"] == 4321 and got["data"]["port"] == 8712
    assert json.loads((tmp_path / ".athena" / "terminal.pid.json").read_text(encoding="utf-8")) == got["data"]
    (proc,) = FakePopen.started
    assert proc.command == [str(binary), "--port", "8712", "--web-dir", "terminal/web/dist", "--no-jobs", "--fake-feed"]
    assert proc.kwargs["cwd"] == tmp_path
    assert "shell" not in proc.kwargs
    if sys.platform == "win32":
        assert proc.kwargs["creationflags"] == 0x08 | 0x200 | 0x08000000
    else:
        assert proc.kwargs["start_new_session"] is True
    logs = sorted(path.name for path in (tmp_path / "logs").iterdir())
    assert len(logs) == 2 and logs[0].startswith("terminal-agent-") and logs[0].endswith(".err") and logs[1].endswith(".out")


def test_dashboard_start_without_fake_has_no_fake_flag(dash, tmp_path):
    _build(tmp_path)
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"]
    assert "--fake-feed" not in FakePopen.started[0].command


def test_dashboard_start_leaves_the_background_data_jobs_off_unless_asked(dash, tmp_path):
    """The terminal's supervisor of data jobs uses the network and some jobs call a model."""
    binary = _build(tmp_path)
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"]
    assert FakePopen.started[0].command == [str(binary), "--port", "8700", "--web-dir", "terminal/web/dist", "--no-jobs"]
    dash.up = False
    assert t_dashboard.dashboard_start(tmp_path, False, 8700, jobs=True)["ok"]
    assert FakePopen.started[1].command == [str(binary), "--port", "8700", "--web-dir", "terminal/web/dist"]
    assert "--no-jobs" not in FakePopen.started[1].command


def test_the_dashboard_start_tool_and_command_take_jobs(dash, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    _build(tmp_path)
    jobs = {p.name: p for p in tools.REGISTRY["dashboard_start"].params}["jobs"]
    assert jobs.kind is bool and not jobs.required
    assert "background data jobs" in tools.REGISTRY["dashboard_start"].summary and "call a model" in tools.REGISTRY["dashboard_start"].summary
    assert tools.call("dashboard_start", {"jobs": "yes"})["ok"] is False
    assert tools.call("dashboard_start", {"jobs": True})["ok"] is True
    assert "--no-jobs" not in FakePopen.started[0].command
    (tmp_path / t_dashboard.PID_FILE).unlink()
    assert cli.main(["dashboard", "start"]) == 0
    capsys.readouterr()
    assert "--no-jobs" in FakePopen.started[1].command


def test_dashboard_start_does_not_start_a_second_copy_beside_a_live_earlier_one(dash, tmp_path):
    _build(tmp_path)
    _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"  # alive, but the probe does not see it yet
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False and "777" in got["error"]
    assert FakePopen.started == []


def test_dashboard_start_replaces_a_stale_or_unreadable_pid_file(dash, tmp_path):
    _build(tmp_path)
    _pid_file(tmp_path, pid=777)
    dash.images[777] = "notepad.exe"  # the id was reused by something else
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"] is True
    assert json.loads((tmp_path / t_dashboard.PID_FILE).read_text(encoding="utf-8"))["pid"] == 4321
    (tmp_path / t_dashboard.PID_FILE).write_text("not json", encoding="utf-8")
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"] is True


def test_dashboard_start_checks_its_arguments(dash):
    assert tools.call("dashboard_start", {"fake": "yes"})["ok"] is False
    assert tools.call("dashboard_start", {"port": 70000})["ok"] is False
    assert FakePopen.started == []


def test_dashboard_start_tool_uses_the_repo_root(dash, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    _build(tmp_path)
    got = tools.call("dashboard_start", {"fake": None, "port": None})
    assert got["ok"] is True and got["data"]["port"] == 8700
    assert (tmp_path / t_dashboard.PID_FILE).exists()


# ---- dashboard stop ----------------------------------------------------------------------------

def test_dashboard_stop_refuses_without_pid_file(dash, tmp_path):
    got = t_dashboard.dashboard_stop(tmp_path)
    assert got["ok"] is False
    assert got["error"] == "not started by athena; stop it where it was started"
    assert dash.killed == [] and dash.looked_up == []


def test_dashboard_stop_checks_image_name(dash, tmp_path):
    path = _pid_file(tmp_path, pid=777)
    dash.images[777] = "python.exe"
    got = t_dashboard.dashboard_stop(tmp_path)
    assert got["ok"] is False and "python.exe" in got["error"]
    assert dash.killed == []
    assert not path.exists()  # the id belongs to something else now, so the file is stale
    path = _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"
    got = t_dashboard.dashboard_stop(tmp_path)
    assert got["ok"] is True and got["data"]["stopped"] is True
    assert dash.killed == [777]
    assert not path.exists()


def test_dashboard_stop_accepts_the_bare_image_name_used_off_windows(dash, tmp_path):
    _pid_file(tmp_path, pid=55)
    dash.images[55] = "athena-terminal"
    assert t_dashboard.dashboard_stop(tmp_path)["data"]["stopped"] is True
    assert dash.killed == [55]


def test_dashboard_stop_when_the_process_is_gone_only_removes_the_file(dash, tmp_path):
    path = _pid_file(tmp_path, pid=777)
    got = t_dashboard.dashboard_stop(tmp_path)  # no image: no such process
    assert got["ok"] is True and got["data"]["stopped"] is False
    assert dash.killed == [] and not path.exists()


def test_dashboard_stop_with_an_unreadable_pid_file_stops_nothing(dash, tmp_path):
    path = _pid_file(tmp_path)
    path.write_text('{"pid": "seven"}', encoding="utf-8")
    with pytest.raises(ValueError):
        t_dashboard.dashboard_stop(tmp_path)
    assert dash.killed == [] and path.exists()


def test_dashboard_stop_tool_reports_an_unreadable_pid_file_as_a_failure(dash, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    _pid_file(tmp_path).write_text("[]", encoding="utf-8")
    got = tools.call("dashboard_stop", {})
    assert got["ok"] is False and "terminal.pid.json" in got["error"]
    assert dash.killed == []


def test_dashboard_stop_does_not_hide_a_failed_kill(dash, tmp_path, monkeypatch):
    path = _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"

    def refuse(pid: int) -> None:
        raise OSError("taskkill failed (exit code 128)")

    monkeypatch.setattr(t_dashboard, "_terminate", refuse)
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    got = tools.call("dashboard_stop", {})
    assert got["ok"] is False and "taskkill" in got["error"]
    assert path.exists()  # still running, so the file stays


# ---- the process lookup itself -----------------------------------------------------------------

def test_parse_tasklist_reads_the_image_name_or_none():
    row = '"athena-terminal.exe","4321","Console","1","52,000 K"\r\n'
    assert t_dashboard._parse_tasklist(row, 4321) == "athena-terminal.exe"
    assert t_dashboard._parse_tasklist("INFO: No tasks are running which match the specified criteria.\r\n", 4321) is None
    assert t_dashboard._parse_tasklist("", 4321) is None
    assert t_dashboard._parse_tasklist(row, 432) is None  # a row for another process id is not the answer
    assert t_dashboard._parse_tasklist("not csv at all", 4321) is None


def test_image_name_asks_tasklist_without_a_shell_on_windows(monkeypatch):
    calls = []

    class Done:
        returncode = 0
        stdout = '"athena-terminal.exe","4321","Console","1","52,000 K"\r\n'

    monkeypatch.setattr(t_dashboard, "_WINDOWS", True)
    monkeypatch.setattr(t_dashboard.subprocess, "run", lambda command, **kw: calls.append((command, kw)) or Done())
    assert t_dashboard._image_name(4321) == "athena-terminal.exe"
    command, kw = calls[0]
    assert command == ["tasklist", "/FI", "PID eq 4321", "/FO", "CSV", "/NH"]
    assert not kw.get("shell")


def test_terminate_uses_taskkill_on_windows_and_a_signal_elsewhere(monkeypatch):
    runs, kills = [], []

    class Done:
        returncode = 0

    monkeypatch.setattr(t_dashboard.subprocess, "run", lambda command, **kw: runs.append((command, kw)) or Done())
    monkeypatch.setattr(t_dashboard.os, "kill", lambda pid, sig: kills.append((pid, sig)))
    monkeypatch.setattr(t_dashboard, "_WINDOWS", True)
    t_dashboard._terminate(4321)
    assert runs[0][0] == ["taskkill", "/PID", "4321", "/F"] and not runs[0][1].get("shell") and kills == []
    monkeypatch.setattr(t_dashboard, "_WINDOWS", False)
    t_dashboard._terminate(4321)
    assert kills == [(4321, t_dashboard.signal.SIGTERM)] and len(runs) == 1


# ---- the command line --------------------------------------------------------------------------

def test_the_athena_command_reaches_the_new_tools(dash, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    assert cli.main(["dashboard", "stop"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["error"].startswith("not started by athena")
    assert cli.main(["strategies", "list"]) == 0
    assert json.loads(capsys.readouterr().out)["data"][0]["name"] == "breakout_52w"
    _build(tmp_path)
    assert cli.main(["dashboard", "start", "--fake", "--port", "8705"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["port"] == 8705
    assert "--fake-feed" in FakePopen.started[0].command


# ---- models status -----------------------------------------------------------------------------

ENV_SECRET = "sk-env-do-not-show-1234567890"
STORED_SECRET = "sk-stored-do-not-show-0987654321"


@pytest.fixture
def models(monkeypatch, tmp_path):
    """Model settings, key store, environment file and usage log in the temporary folder; only claude is installed."""
    for name in store.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)

    class Paths:
        settings = tmp_path / ".athena" / "models.json"
        keys = tmp_path / ".athena" / "keys.json"
        usage = tmp_path / ".athena" / "llm_usage.jsonl"
        checks = tmp_path / ".athena" / "agent_checks.json"
        executable = str(tmp_path / "claude.exe")
        sent: list[str] = []
        agent_tools: list[str] = []

    Paths.sent, Paths.agent_tools = [], []
    Path(Paths.executable).write_bytes(b"")

    def found(name, path=None):
        return Paths.executable if name == "claude-code" else None

    def runner(argv, stdin, cwd, env, timeout):
        Paths.sent.append(argv[-1])
        if argv[-1] == "--version":
            return RunResult(0, b"9.9.9 (fake)\n", False)
        lines = (
            {"type": "system", "subtype": "init", "tools": Paths.agent_tools, "mcp_servers": []},
            {"type": "result", "is_error": False, "result": "NO TOOLS"},
        )
        return RunResult(0, "\n".join(map(json.dumps, lines)).encode(), False)

    monkeypatch.setattr(t_status, "CHECKS_PATH", Paths.checks)
    monkeypatch.setattr(t_status, "AGENT_RUNNER", runner)

    monkeypatch.setattr(t_status, "SETTINGS_PATH", Paths.settings)
    monkeypatch.setattr(t_status, "KEYS_PATH", Paths.keys)
    monkeypatch.setattr(t_status, "USAGE_PATH", Paths.usage)
    monkeypatch.setattr(t_status, "ENV_FILE", tmp_path / "no-settings-file")
    monkeypatch.setattr(t_status, "find_agent", found)
    monkeypatch.setattr(routing, "find_agent", found)
    return Paths


def _models() -> dict:
    got = tools.call("models_status", {})
    assert got["ok"] is True, got
    return got["data"]


def test_models_status_is_a_read_only_command():
    tool = tools.REGISTRY["models_status"]
    assert tool.read_only and not tool.calls_model and tool.params == ()
    assert tool.cli_path == ["models", "status"]


def test_models_status_without_any_settings(models):
    data = _models()
    assert data["providers"] == [{"name": n, "key": "not set", "enabled": True} for n in ("openrouter", "nvidia", "openai")]
    assert data["order"] == ["openrouter", "nvidia", "openai"]
    assert data["order_saved"] is False
    agents = {row["name"]: row for row in data["agents"]}
    assert set(agents) == set(AGENTS)
    assert agents["claude-code"] == {"name": "claude-code", "found": True, "supported": True, "reason": "", "enabled": False, "chosen": False, "check": "not checked"}
    assert agents["codex"]["supported"] is False and agents["codex"]["found"] is False and "apply_patch" in agents["codex"]["reason"]
    assert data["judge_other_family"] is False and data["judge_note"] is None
    assert data["last_answer"] is None and data["settings_problem"] is None
    assert not models.settings.parent.exists()  # reading creates nothing


def test_models_status_lists_a_saved_partial_order_first_then_the_rest_as_the_router_has_them(models):
    store.save_settings(ModelSettings({}, ("nvidia",), None, False), models.settings)
    assert _models()["order"] == ["nvidia", "openrouter", "openai"]
    store.save_settings(ModelSettings({}, ("openai", "nvidia"), None, False), models.settings)
    assert _models()["order"] == ["openai", "nvidia", "openrouter"]
    store.save_settings(ModelSettings({"openai": False}, (), None, False), models.settings)  # settings without an order
    data = _models()
    assert data["order"] == ["openrouter", "nvidia", "openai"] and data["order_saved"] is False


def test_models_status_shows_the_settings_and_no_key(models, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", ENV_SECRET)
    store.set_key("OPENAI_API_KEY", STORED_SECRET, models.keys)
    store.save_settings(ModelSettings({"openrouter": False, "claude-code": True}, ("openai",), "claude-code", True), models.settings)

    data = _models()

    assert data["providers"] == [
        {"name": "openai", "key": "set", "enabled": True},
        {"name": "openrouter", "key": "not set", "enabled": False},
        {"name": "nvidia", "key": "set", "enabled": True},
    ]
    assert data["order"] == ["openai", "openrouter", "nvidia"]
    assert data["order_saved"] is True
    claude = next(row for row in data["agents"] if row["name"] == "claude-code")
    assert claude["enabled"] is True and claude["chosen"] is True
    assert data["judge_other_family"] is True
    text = json.dumps(tools.call("models_status", {}))
    assert ENV_SECRET not in text and STORED_SECRET not in text


@pytest.mark.parametrize(
    "keys,said",
    [(("NVIDIA_API_KEY",), True), (("NVIDIA_API_KEY", "OPENAI_API_KEY"), False), ((), True)],
    ids=["one-family", "another-family", "no-model"],
)
def test_models_status_says_when_no_judge_of_another_family_is_set_up(models, keys, said):
    for name in keys:
        store.set_key(name, STORED_SECRET, models.keys)
    store.save_settings(ModelSettings({}, (), None, True), models.settings)

    note = _models()["judge_note"]

    assert bool(note) is said


def test_models_status_names_the_model_that_answered_last(models):
    models.usage.parent.mkdir()
    rows = [
        {"at": "2026-12-19T10:00:00+00:00", "tier": "mid", "model": "nvidia:old"},
        {"at": "2026-12-20T10:00:00+00:00", "tier": "judge", "model": "openai:gpt-5.4"},
        {"at": "2026-12-20T11:00:00+00:00", "tier": "mid", "failed": True, "error": "down"},
    ]
    models.usage.write_text("".join(json.dumps(row) + "\n" for row in rows) + "not json\n", encoding="utf-8")

    assert _models()["last_answer"] == {"model": "openai:gpt-5.4", "tier": "judge", "at": "2026-12-20T10:00:00+00:00"}


def test_models_status_with_an_unusable_settings_file_says_so_without_its_content(models):
    models.settings.parent.mkdir()
    models.settings.write_text("{" + STORED_SECRET, encoding="utf-8")

    got = tools.call("models_status", {})

    assert "models.json" in got["data"]["settings_problem"] and STORED_SECRET not in json.dumps(got)


WARNING = "Using a subscription this way may breach the vendor's terms and can get your account limited."


def test_models_status_warns_when_an_agent_can_be_selected(models, monkeypatch):
    assert _models()["warning"] == WARNING

    monkeypatch.setattr(t_status, "find_agent", lambda name, path=None: None)

    assert _models()["warning"] is None


def test_models_check_says_what_it_spends_and_is_not_read_only():
    tool = tools.REGISTRY["models_check"]
    assert tool.read_only is False and tool.calls_model is True and tool.cli_path == ["models", "check"]
    assert "one small prompt on your subscription" in tool.summary
    assert [(p.name, p.required) for p in tool.params] == [("agent", False)]


def test_models_check_records_a_pass_and_status_shows_it(models):
    got = tools.call("models_check", {"agent": "claude-code"})

    assert got["ok"] is True, got
    assert got["data"]["agent"] == "claude-code" and got["data"]["version"] == "9.9.9 (fake)"
    assert models.sent[0] == "--version" and models.checks.is_file()
    rows = {row["name"]: row for row in _models()["agents"]}
    assert rows["claude-code"]["check"] == "checked" and rows["codex"]["check"] == "not checked"


def test_models_check_without_a_name_checks_the_chosen_agent(models):
    assert tools.call("models_check", {})["ok"] is False and models.sent == []

    store.save_settings(ModelSettings({"claude-code": True}, (), "claude-code", False), models.settings)

    assert tools.call("models_check", {})["data"]["agent"] == "claude-code"


def test_a_failed_models_check_is_an_error_and_is_not_recorded_as_checked(models):
    models.agent_tools.append("Bash")

    got = tools.call("models_check", {"agent": "claude-code"})

    assert got["ok"] is False and "tool" in got["error"]
    rows = {row["name"]: row for row in _models()["agents"]}
    assert rows["claude-code"]["check"] == "not checked"


@pytest.mark.parametrize(("agent", "said"), [("codex", "apply_patch"), ("gemini-cli", "not installed"), ("other", "unknown agent")])
def test_models_check_starts_nothing_for_an_agent_it_cannot_check(models, agent, said):
    got = tools.call("models_check", {"agent": agent})

    assert got["ok"] is False and said in got["error"] and models.sent == []
