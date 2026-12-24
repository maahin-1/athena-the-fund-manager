"""The market-hours check asks the running terminal for quotes. Without the launch token the route only answers what it already holds, so the script must send it."""
from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

TOKEN = "0123456789abcdef" * 4
KEY = "fedcba9876543210" * 4
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "derivs-market-check.py"


def load():
    spec = importlib.util.spec_from_file_location("derivs_market_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def terminal():
    """A stand-in server: the page, and an API that records the token each request carried."""
    seen: list[tuple[str, str | None]] = []
    page = [f'<html><head><meta name="athena-token" content="{TOKEN}"></head></html>']

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("X-Athena-Token")))
            body = page[0] if self.path == "/" else json.dumps({"live": True, "quotes": []})
            opened = self.headers.get("Cookie") == f"athena_open_{self.server.server_address[1]}={KEY}"
            self.send_response(403 if self.path == "/" and not opened else 200)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], seen, page
    server.shutdown()
    server.server_close()


def test_the_quotes_are_asked_for_with_the_token_of_the_served_page(terminal):
    port, seen, _ = terminal
    script = load()
    token = script.launch_token(port, KEY)
    assert token == TOKEN
    assert script.ask(port, ["NFO:1"], token) == {"live": True, "quotes": []}
    assert seen[-1] == ("/api/derivs/quotes?tokens=NFO:1", TOKEN)


def test_a_page_with_no_token_stops_the_check(terminal):
    port, _, page = terminal
    page[0] = "<html><head></head></html>"
    with pytest.raises(SystemExit, match="token"):
        load().launch_token(port, KEY)


def test_a_missing_or_old_open_key_says_to_use_the_launchers_link(terminal):
    port, _, _ = terminal
    script = load()
    for key in ("", "0" * 64):
        with pytest.raises(SystemExit, match="--link") as stopped:
            script.launch_token(port, key)
        assert key == "" or key not in str(stopped.value)


def test_the_open_key_is_read_from_the_launchers_link_or_the_environment(monkeypatch):
    script = load()
    monkeypatch.delenv("ATHENA_OPEN_KEY", raising=False)
    assert script.open_key(f"http://127.0.0.1:8700/?k={KEY}") == KEY
    assert script.open_key("") == ""
    monkeypatch.setenv("ATHENA_OPEN_KEY", KEY)
    assert script.open_key("") == KEY
