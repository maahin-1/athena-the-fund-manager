"""`python -m athena.dashboard` must bind to 127.0.0.1 and never start Streamlit in these tests."""

import sys
import types

from athena.dashboard.__main__ import APP, main, streamlit_argv


def test_the_dashboard_binds_to_the_local_address_by_default():
    argv = streamlit_argv([])
    assert argv == ["streamlit", "run", str(APP), "--server.address", "127.0.0.1"]


def test_other_arguments_are_kept_after_the_local_address():
    argv = streamlit_argv(["--server.port", "8600", "--server.headless", "true"])
    assert argv[:5] == ["streamlit", "run", str(APP), "--server.address", "127.0.0.1"]
    assert argv[5:] == ["--server.port", "8600", "--server.headless", "true"]


def test_an_address_the_caller_names_wins():
    spaced = streamlit_argv(["--server.address", "0.0.0.0", "--server.port", "8600"])
    assert spaced.count("--server.address") == 1 and "127.0.0.1" not in spaced
    assert spaced[3:] == ["--server.address", "0.0.0.0", "--server.port", "8600"]
    joined = streamlit_argv(["--server.address=192.168.1.5"])
    assert joined == ["streamlit", "run", str(APP), "--server.address=192.168.1.5"]


def test_main_hands_the_local_address_to_streamlit_without_starting_it(monkeypatch):
    seen = {}

    def fake_main():
        seen["argv"] = list(sys.argv)
        return 0

    streamlit = types.ModuleType("streamlit")
    web = types.ModuleType("streamlit.web")
    cli = types.ModuleType("streamlit.web.cli")
    cli.main = fake_main
    streamlit.web, web.cli = web, cli
    monkeypatch.setitem(sys.modules, "streamlit", streamlit)
    monkeypatch.setitem(sys.modules, "streamlit.web", web)
    monkeypatch.setitem(sys.modules, "streamlit.web.cli", cli)
    monkeypatch.setattr(sys, "argv", ["python", "--server.port", "8600"])

    assert main() == 0
    assert seen["argv"] == ["streamlit", "run", str(APP), "--server.address", "127.0.0.1", "--server.port", "8600"]
