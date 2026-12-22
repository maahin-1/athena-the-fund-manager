import os
import subprocess

import pytest


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", default=False, help="run tests that hit real data sources")


def pytest_configure(config):
    config.addinivalue_line("markers", "live: hits real network data sources (needs --live)")


@pytest.fixture(autouse=True)
def _agent_tests_never_read_settings(monkeypatch):
    """The agent tools redact the configured key values from error text. In every test the lookup
    they use is a fake that finds nothing, so the real settings file is never opened, whichever
    test module reaches ``athena.agent.tools``. Only that module's own name is replaced; nothing
    else sees the change."""
    from athena.agent import tools

    monkeypatch.setattr(tools, "read_setting", lambda name, *args, **kwargs: "", raising=False)
    monkeypatch.setattr(tools, "_secret_cache", None, raising=False)


@pytest.fixture(autouse=True)
def _a_test_cannot_move_the_working_directory_for_the_next(monkeypatch):
    """The ``athena`` command and the MCP server move to the repository root when they start. A test that runs one leaves the
    directory it began in for the tests after it."""
    monkeypatch.chdir(os.getcwd())


@pytest.fixture(autouse=True)
def _tests_never_use_the_owners_model_settings(monkeypatch):
    """``build_router`` reads the model settings, the key store and the record of checked agents by default. In every test
    the store sees no file in the project's ``.athena`` folder and cannot write one; temporary paths work as usual. With no
    record, no coding agent counts as checked, so none is started."""
    from athena.llm import store

    read, write, real = store._read_object, store._write_object, store.SETTINGS_PATH.parent

    def guarded_read(path):
        return None if path.parent == real else read(path)

    def guarded_write(path, data):
        assert path.parent != real, "a test tried to write the owner's model settings, keys or agent checks"
        write(path, data)

    monkeypatch.setattr(store, "_read_object", guarded_read)
    monkeypatch.setattr(store, "_write_object", guarded_write)


@pytest.fixture(autouse=True)
def _tests_never_use_the_owners_chat_folder(monkeypatch):
    """The chat writes its history, pending cards and settings under ``.athena/chat`` by default. In every test the owner's
    folder reads as empty and cannot be written; temporary paths work as usual."""
    from athena.chat import history

    real = history.CHAT_DIR

    def owners(path):
        return path == real or real in path.parents

    def fenced(name, instead=None):
        original = getattr(history, name)

        def guarded(path, *args):
            if owners(path):
                assert instead is not None, "a test tried to write the owner's chat folder"
                return instead()
            return original(path, *args)

        monkeypatch.setattr(history, name, guarded)

    fenced("_read_text", instead=lambda: None)
    fenced("_files", instead=list)
    for writes in ("_write_text", "_remove", "_set_aside", "_locked"):
        fenced(writes)


@pytest.fixture(autouse=True)
def _tests_never_use_the_owners_lists_folder(monkeypatch):
    """The saved strategies are kept in the terminal's lists folder under ``.athena``. In every test the owner's folder reads as
    empty and cannot be written; temporary paths work as usual."""
    from athena.strategies import saved

    real = saved.SAVED_PATH.parent
    read, write = saved._read_text, saved._write_text

    def owners(path):
        return path == real or real in path.parents

    def guarded_read(path):
        return None if owners(path) else read(path)

    def guarded_write(path, text):
        assert not owners(path), "a test tried to write the owner's lists folder"
        write(path, text)

    monkeypatch.setattr(saved, "_read_text", guarded_read)
    monkeypatch.setattr(saved, "_write_text", guarded_write)


@pytest.fixture(autouse=True)
def _tests_never_touch_the_owners_jobs_files():
    """The data jobs keep their switches in ``.athena/jobs.json``, their schedule in ``.athena/supervisor.json`` and their locks under ``.athena/locks``.
    In every test a call of ``schedule._run`` (the one place ``schtasks`` and ``crontab`` are run) fails unless the test fakes it, and a write to any of those in the project's own folder fails, so a test that forgot a temporary path fails instead of changing the
    owner's jobs; temporary paths work as usual. Callers reach the writers through the module (``filelock.locked``, ``filelock.write_json_atomic``), so every call is seen here,
    and every lock file path (take, release, read, clear) goes through ``jobs._lock_path``. The guard has its own patcher, so a test's ``monkeypatch.undo()`` cannot remove it."""
    from pathlib import Path

    from athena.ops import filelock, jobs, schedule

    root = Path(__file__).resolve().parents[1] / ".athena"
    files = {root / "jobs.json", root / "supervisor.json", root / "checks.json"}
    locks_dir = root / "locks"

    def owners(path):
        resolved = Path(path).resolve()
        return resolved in files or locks_dir in resolved.parents or resolved == locks_dir

    locked, atomic, write, lock_path = filelock.locked, filelock.write_json_atomic, jobs._write, jobs._lock_path

    def guarded_locked(path, *args, **kwargs):
        assert not owners(path), "a test tried to take a lock on the owner's jobs files"
        return locked(path, *args, **kwargs)

    def guarded_atomic(path, *args, **kwargs):
        assert not owners(path), "a test tried to write the owner's jobs files"
        return atomic(path, *args, **kwargs)

    def guarded_write(path, data):
        assert not owners(path), "a test tried to write a lock in the owner's locks folder"
        return write(path, data)

    def guarded_lock_path(lock, directory):
        path = lock_path(lock, directory)
        assert not owners(path), "a test tried to use a lock in the owner's locks folder"
        return path

    def no_schtasks(argv, input=None, timeout=None):  # noqa: A002
        # pytest.fail raises an exception that is not an `Exception`, so no tool's `except Exception` can swallow it and turn the test's mistake into a quiet "problem" in an answer
        pytest.fail(f"a test reached the operating system's scheduler ({argv[0]}); fake athena.ops.schedule._run or schedule.status", pytrace=False)

    real_run = subprocess.run

    def guarded_subprocess_run(argv, *args, **kwargs):  # the scheduler's programs are not reached by another road either
        first = argv[0] if isinstance(argv, (list, tuple)) and argv else argv
        assert os.path.basename(str(first)).lower() not in ("schtasks", "schtasks.exe", "crontab"), "a test ran the operating system's scheduler directly"
        return real_run(argv, *args, **kwargs)

    patcher = pytest.MonkeyPatch()
    patcher.setattr(subprocess, "run", guarded_subprocess_run)
    patcher.setattr(schedule, "_run", no_schtasks)
    patcher.setattr(filelock, "locked", guarded_locked)
    patcher.setattr(filelock, "write_json_atomic", guarded_atomic)
    patcher.setattr(jobs, "_write", guarded_write)
    patcher.setattr(jobs, "_lock_path", guarded_lock_path)
    yield
    patcher.undo()


@pytest.fixture(autouse=True)
def _a_broker_test_can_never_reach_a_real_broker(monkeypatch):
    """Every road from a live adapter to the network or to a real login is closed in every test: the HTTP call the adapters make when no fake transport is given, the instrument and security-master
    downloads, and the Angel One login (the SDK's connection class). A test that forgot a fake fails at once instead of logging in with the owner's settings. ``pytest.fail`` raises an exception that is not an ``Exception``, so no adapter's
    ``except Exception`` can swallow it. A test that hands an adapter its own transport, loader or login function is not affected."""
    from athena.brokers.live import angelone, base, icici, upstox

    def closed(road):
        def refuse(*args, **kwargs):
            pytest.fail(f"a test reached a real broker road ({road}); give the adapter a fake transport, loader or login", pytrace=False)

        return refuse

    monkeypatch.setattr(base, "requests_transport", closed("the HTTP call"))
    monkeypatch.setattr(icici, "requests_transport", closed("ICICI's session exchange"))  # these two modules bound the name themselves
    monkeypatch.setattr(upstox, "requests_transport", closed("Upstox's token exchange"))
    # Any other road to a broker's own hosts (the login helpers, the instrument downloads, a default argument bound earlier) goes through `requests`, whose every call ends in `Session.request`.
    import requests.sessions

    real_request = requests.sessions.Session.request

    def fenced_request(session, method, url, *args, **kwargs):
        if str(url).split("/")[2:3] and str(url).split("/")[2].split(":")[0].lower() in BROKER_HOSTS:
            pytest.fail(f"a test reached a real broker host ({url.split('/')[2]}); give the code a fake transport", pytrace=False)
        return real_request(session, method, url, *args, **kwargs)

    monkeypatch.setattr(requests.sessions.Session, "request", fenced_request)
    # An adapter built with no `ledger_dir` would write its send record into the owner's own folder; that fails the test instead.
    from pathlib import Path

    owners = {(Path(__file__).resolve().parents[1] / ".athena" / "broker").resolve(), (Path.cwd() / ".athena" / "broker").resolve()}
    real_init = base.LiveBroker.__init__

    def guarded_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        if self._ledger_path.parent.resolve() in owners:
            pytest.fail("a test built a live adapter over the owner's own .athena/broker folder; give it a ledger_dir under tmp_path", pytrace=False)

    monkeypatch.setattr(base.LiveBroker, "__init__", guarded_init)
    monkeypatch.setattr(angelone, "_fetch_master", closed("Angel One's instrument download"))
    monkeypatch.setattr(upstox, "_download_instruments", closed("Upstox's instrument download"))
    monkeypatch.setattr(icici, "_fetch_master_bytes", closed("ICICI's security master download"))
    try:  # the login reaches Angel One only through the SDK's own class; the login tests pass their own `connect`, so they are not affected
        import SmartApi

        monkeypatch.setattr(SmartApi, "SmartConnect", closed("the Angel One login"))
    except ImportError:
        pass  # without the SDK there is no login to guard


BROKER_HOSTS = {
    "api.kite.trade", "kite.zerodha.com", "kite.trade", "apiconnect.angelone.in", "smartapi.angelone.in", "margincalculator.angelbroking.com", "api.groww.in", "growwapi-assets.groww.in",
    "api.icicidirect.com", "directlink.icicidirect.com", "api.upstox.com", "api-hft.upstox.com", "assets.upstox.com",
}


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="needs --live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
