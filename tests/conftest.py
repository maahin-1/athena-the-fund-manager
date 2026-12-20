import os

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


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="needs --live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
