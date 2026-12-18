import pytest


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", default=False, help="run tests that hit real data sources")


def pytest_configure(config):
    config.addinivalue_line("markers", "live: hits real network data sources (needs --live)")


@pytest.fixture(autouse=True)
def _agent_tests_never_read_settings(request, monkeypatch):
    """The agent tools redact the configured key values from error text. In the agent tests that
    lookup is a fake that finds nothing, so the real settings file is never opened."""
    if not request.node.path.name.startswith("test_agent_"):
        return
    from athena.agent import tools

    monkeypatch.setattr(tools, "read_setting", lambda name, *args, **kwargs: "", raising=False)
    monkeypatch.setattr(tools, "_secret_cache", None, raising=False)


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="needs --live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
