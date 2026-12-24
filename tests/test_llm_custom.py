"""Rules for a custom OpenAI-compatible connection and its guarded transport. No network: DNS and the POST are fakes."""
from __future__ import annotations

import socket

import pytest
import requests

from athena.llm import custom
from athena.llm.custom import (
    check_base_url,
    check_id,
    check_label,
    check_models,
    guarded_post,
    is_local,
    key_name,
)
from athena.llm.errors import ProviderError

SCHEME = "A base URL starts with https://, or http://127.0.0.1 or http://localhost for a program on this computer."
CREDENTIALS = "A base URL cannot hold a user name, password, ?query or #fragment. Put the key in the key field."
PRIVATE = "This address is on a private network. Use this computer (127.0.0.1 or localhost) or a public https address."
IPV6 = "An IPv6 address cannot be used yet; use a host name."
SHAPE = "A base URL is at most 200 ASCII characters with no spaces."
BAD_ID = "A name is 1 to 24 lowercase letters, digits and -, starting with a letter."
CLASH = "That name belongs to a built-in provider or coding agent."
LABEL = "A label is 1 to 40 characters with no control characters."
MODEL = "A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit."
MODEL_COUNT = "A connection lists 1 to 8 model ids."
PRIVATE_NOW = "This address now resolves to a private network; nothing was sent."
REDIRECT = "answered with a redirect; Athena does not follow redirects, so nothing more was sent."


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network reached unfaked")

    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.mark.parametrize(
    "url, normalised",
    [
        ("https://api.example.com/v1", "https://api.example.com/v1"),
        ("https://api.example.com/v1/", "https://api.example.com/v1"),
        ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1"),
        ("http://localhost:8080/v1/", "http://localhost:8080/v1"),
        ("https://8.8.8.8/v1", "https://8.8.8.8/v1"),
    ],
)
def test_base_url_accepted(url, normalised):
    assert check_base_url(url) == normalised


@pytest.mark.parametrize(
    "url, message",
    [
        ("http://example.com", SCHEME),
        ("ftp://example.com", SCHEME),
        ("example.com/v1", SCHEME),
        ("https://u:p@example.com", CREDENTIALS),
        ("https://example.com/v1?x=1", CREDENTIALS),
        ("https://example.com/v1#frag", CREDENTIALS),
        ("https://[::1]/v1", IPV6),
        ("https://10.0.0.1/v1", PRIVATE),
        ("https://192.168.1.1/v1", PRIVATE),
        ("https://169.254.169.254/v1", PRIVATE),
        ("https://0.0.0.0/v1", PRIVATE),
        ("https://224.0.0.1/v1", PRIVATE),
        ("http://127.0.0.2/v1", PRIVATE),
        ("https://127.0.0.2/v1", PRIVATE),
        ("https://printer.local/v1", PRIVATE),
        ("https://svc.internal/v1", PRIVATE),
        ("https://box.lan/v1", PRIVATE),
        ("https://nas.home.arpa/v1", PRIVATE),
        ("https://x.intranet/v1", PRIVATE),
        ("http://app.localhost:8000/v1", PRIVATE),
        ("https://app.localhost/v1", PRIVATE),
        ("https://example.com/" + "a" * 190, SHAPE),
        ("https://example.com/v 1", SHAPE),
        ("https://example.com/v1\n", SHAPE),
        ("https://exämple.com/v1", SHAPE),
        ("https://example.com\\v1", SHAPE),
        ("", SHAPE),
    ],
)
def test_base_url_rules(url, message):
    with pytest.raises(ValueError) as caught:
        check_base_url(url)
    assert str(caught.value) == message


def test_refusal_never_repeats_the_url():
    bad = [
        "https://user:hunter2@secret-host.example.com/v1",
        "https://secret-host.example.com/v1?token=abc123",
        "http://secret-host.example.com/v1",
        "https://10.9.8.7/secret-path",
        "https://[2001:db8::7]/secret-path",
        "https://secret-host.example.com/" + "z" * 250,
    ]
    for url in bad:
        with pytest.raises(ValueError) as caught:
            check_base_url(url)
        text = str(caught.value)
        for piece in ("hunter2", "secret", "abc123", "10.9.8.7", "2001", "zzzz"):
            assert piece not in text


def test_base_url_exactly_200_characters_is_accepted():
    url = "https://example.com/" + "a" * (200 - len("https://example.com/"))
    assert len(url) == 200
    assert check_base_url(url) == url
    with pytest.raises(ValueError):
        check_base_url(url + "a")


def test_custom_id_rules_and_name_clash():
    assert check_id("ollama") == "ollama"
    assert check_id("my-llm2") == "my-llm2"
    assert check_id("a" * 24) == "a" * 24
    for value in ("A", "a_b", "-a", "1a", "", "a" * 25, "a b"):
        with pytest.raises(ValueError) as caught:
            check_id(value)
        assert str(caught.value) == BAD_ID
    for value in ("openai", "nvidia", "openrouter", "claude-code", "codex", "gemini-cli"):
        with pytest.raises(ValueError) as caught:
            check_id(value)
        assert str(caught.value) == CLASH
    assert {"openai", "nvidia", "openrouter", "claude-code", "codex", "gemini-cli"} <= custom.RESERVED_NAMES


def test_label_rules():
    assert check_label("My local model") == "My local model"
    assert check_label("a" * 40) == "a" * 40
    for value in ("", "   ", "a" * 41, "bad\nlabel", "tab\there", "nul\x00"):
        with pytest.raises(ValueError) as caught:
            check_label(value)
        assert str(caught.value) == LABEL


def test_models_rules_count_and_pattern():
    assert check_models(["llama3.1:8b"]) == ("llama3.1:8b",)
    assert check_models(["a", "b", "a", "c", "b"]) == ("a", "b", "c")
    assert len(check_models([f"m{i}" for i in range(8)])) == 8
    for values in ([], [f"m{i}" for i in range(9)]):
        with pytest.raises(ValueError) as caught:
            check_models(values)
        assert str(caught.value) == MODEL_COUNT
    for bad in ("", " x", "-x", "x y", "x" * 101, "a;b", "é"):
        with pytest.raises(ValueError) as caught:
            check_models(["ok", bad])
        assert str(caught.value) == MODEL
    assert check_models(["x" * 100]) == ("x" * 100,)
    with pytest.raises(ValueError):
        check_models("llama")  # a bare string is not a list of ids


def test_key_name_is_injective():
    assert key_name("my-llm") == "CUSTOM_MY_LLM_API_KEY"
    assert key_name("ollama") == "CUSTOM_OLLAMA_API_KEY"
    names = {key_name(i) for i in ("a-b", "ab", "a", "a-b-c", "ab-c", "a-bc")}
    assert len(names) == 6


def test_is_local():
    assert is_local("http://127.0.0.1:11434/v1")
    assert is_local("http://localhost:8080/v1")
    assert is_local("https://localhost/v1")
    assert not is_local("https://api.example.com/v1")
    assert not is_local("http://127.0.0.2/v1")
    assert not is_local("http://app.localhost/v1")
    assert not is_local("http://localhost.evil.com/v1")


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code
        self.headers = {}


class FakePost:
    def __init__(self, status_code=200):
        self.calls = []
        self.status_code = status_code

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.status_code)


def test_guarded_post_refuses_private_resolution():
    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: ["10.0.0.5"], post=post)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/chat/completions", json={}, headers={})
    assert str(caught.value) == PRIVATE_NOW
    assert caught.value.retryable is False
    assert post.calls == []


def test_guarded_post_refuses_any_private_address_among_several():
    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: ["8.8.8.8", "169.254.169.254"], post=post)
    with pytest.raises(ProviderError):
        guarded("https://api.example.com/v1/chat/completions")
    assert post.calls == []


@pytest.mark.parametrize("answer", [[], ["not-an-ip"]])
def test_guarded_post_refuses_empty_or_unparseable_resolution(answer):
    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: answer, post=post)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/chat/completions")
    assert caught.value.retryable is False
    assert post.calls == []


def test_guarded_post_refuses_when_the_resolver_fails():
    def broken(host):
        raise OSError("no such host")

    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=broken, post=post)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/chat/completions")
    assert caught.value.retryable is False
    assert "no such host" not in str(caught.value)
    assert post.calls == []


def test_guarded_post_refuses_ipv4_mapped_private_address():
    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: ["::ffff:10.0.0.5"], post=post)
    with pytest.raises(ProviderError):
        guarded("https://api.example.com/v1/chat/completions")
    assert post.calls == []


@pytest.mark.parametrize("answer", ["64:ff9b::a00:5", "64:ff9b::808:808", "64:ff9b:1::a00:5", "64:ff9b:1:ffff::1", "::ffff:10.0.0.5", "::ffff:127.0.0.1"])
def test_guarded_post_refuses_nat64_and_ipv4_mapped_addresses(answer):
    """A NAT64 address (64:ff9b::/96, 64:ff9b:1::/48) can reach any IPv4 host, so it is never global enough; nor is a mapped private one."""
    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: [answer], post=post)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/chat/completions")
    assert str(caught.value) == PRIVATE_NOW and caught.value.retryable is False
    assert post.calls == []


@pytest.mark.parametrize("answer", ["::a00:5", "::808:808", "::1", "::"])
def test_guarded_post_refuses_the_old_ipv4_compatible_form_and_the_unspecified_ones(answer):
    """``::a00:5`` (``::/96``) counts as global on Python 3.13; it is reserved and must be refused with ``::1`` and ``::``."""
    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: [answer], post=post)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/chat/completions")
    assert str(caught.value) == PRIVATE_NOW and post.calls == []


def test_an_ordinary_public_ipv6_address_still_passes():
    post = FakePost()
    guarded_post("https://api.example.com/v1", resolver=lambda host: ["2606:4700::1111"], post=post)("https://api.example.com/v1/chat/completions")
    assert len(post.calls) == 1


def test_a_mapped_global_address_still_passes():
    post = FakePost()
    guarded_post("https://api.example.com/v1", resolver=lambda host: ["::ffff:93.184.216.34"], post=post)("https://api.example.com/v1/chat/completions")
    assert len(post.calls) == 1


ODD_IPV4 = ["2130706433", "0x7f000001", "0177.0.0.1", "127.1", "0x7f.1", "017700000001"]


@pytest.mark.parametrize("host", ODD_IPV4)
def test_odd_ipv4_spellings_in_a_url_are_refused_at_call_time(host):
    """A name lookup turns these into loopback; the guard refuses it as it refuses any host that does not resolve to a global address."""
    post = FakePost()
    url = f"https://{host}/v1"
    guarded = guarded_post(url, resolver=lambda name: ["127.0.0.1"], post=post)
    with pytest.raises(ProviderError) as caught:
        guarded(f"{url}/chat/completions")
    assert str(caught.value) == PRIVATE_NOW and post.calls == []


@pytest.mark.parametrize("host", ODD_IPV4)
def test_odd_ipv4_spellings_are_refused_at_save_time_too(host):
    for scheme in ("https", "http"):
        with pytest.raises(ValueError) as caught:
            check_base_url(f"{scheme}://{host}:8080/v1")
        assert str(caught.value) == PRIVATE


def test_an_odd_spelling_of_a_public_address_is_refused_too():
    with pytest.raises(ValueError):
        check_base_url("https://134744072/v1")  # 8.8.8.8 as one number: only the dotted form is a base URL


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_guarded_post_does_not_follow_redirects(status):
    post = FakePost(status_code=status)
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: ["93.184.216.34"], post=post, label="Acme")
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/chat/completions", json={"a": 1}, headers={"Authorization": "Bearer k"})
    assert caught.value.retryable is False
    assert str(caught.value) == f"Acme {REDIRECT}"
    assert len(post.calls) == 1
    assert post.calls[0][1]["allow_redirects"] is False


def test_guarded_post_forces_allow_redirects_false_even_if_asked_otherwise():
    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: ["93.184.216.34"], post=post)
    guarded("https://api.example.com/v1/chat/completions", allow_redirects=True)
    assert post.calls[0][1]["allow_redirects"] is False


def test_localhost_must_resolve_to_loopback():
    post = FakePost()
    guarded = guarded_post("http://localhost:11434/v1", resolver=lambda host: ["192.168.1.20"], post=post)
    with pytest.raises(ProviderError) as caught:
        guarded("http://localhost:11434/v1/chat/completions")
    assert str(caught.value) == PRIVATE_NOW
    assert post.calls == []
    mixed = guarded_post("http://localhost:11434/v1", resolver=lambda host: ["127.0.0.1", "10.0.0.1"], post=post)
    with pytest.raises(ProviderError):
        mixed("http://localhost:11434/v1/chat/completions")
    assert post.calls == []


def test_localhost_resolving_to_loopback_passes():
    post = FakePost()
    guarded = guarded_post("http://localhost:11434/v1", resolver=lambda host: ["::1", "127.0.0.1"], post=post)
    response = guarded("http://localhost:11434/v1/chat/completions", json={})
    assert response.status_code == 200
    assert len(post.calls) == 1


def test_loopback_literal_must_stay_loopback():
    post = FakePost()
    guarded = guarded_post("http://127.0.0.1:11434/v1", resolver=lambda host: ["127.0.0.1"], post=post)
    guarded("http://127.0.0.1:11434/v1/chat/completions")
    assert len(post.calls) == 1


def test_global_address_passes_and_post_called_once():
    seen = []

    def resolver(host):
        seen.append(host)
        return ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]

    post = FakePost()
    guarded = guarded_post("https://api.example.com/v1", resolver=resolver, post=post)
    response = guarded("https://api.example.com/v1/chat/completions", json={"x": 1}, headers={"h": "v"}, timeout=5)
    assert response.status_code == 200
    assert seen == ["api.example.com"]
    assert len(post.calls) == 1
    url, kwargs = post.calls[0]
    assert url == "https://api.example.com/v1/chat/completions"
    assert kwargs == {"json": {"x": 1}, "headers": {"h": "v"}, "timeout": 5, "allow_redirects": False}


def test_client_error_status_is_returned_not_raised():
    post = FakePost(status_code=404)
    guarded = guarded_post("https://api.example.com/v1", resolver=lambda host: ["93.184.216.34"], post=post)
    assert guarded("https://api.example.com/v1/chat/completions").status_code == 404


class FakeSocket:
    def __init__(self, peer):
        self.peer = peer
        self.closed = False

    def getpeername(self):
        return (self.peer, 443)

    def close(self):
        self.closed = True


def test_default_sender_session_reads_no_proxy_or_netrc(monkeypatch, tmp_path):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("NETRC", str(tmp_path / "netrc"))
    session = custom.pinned_session(["93.184.216.34"])
    assert session.trust_env is False
    assert session.proxies == {}
    assert session.rebuild_proxies(requests.Request("POST", "https://api.example.com/").prepare(), {}) == {}
    assert isinstance(session.get_adapter("https://api.example.com/v1"), custom._PinnedAdapter)
    assert isinstance(session.get_adapter("http://127.0.0.1/v1"), custom._PinnedAdapter)


def test_pinned_connection_dials_the_checked_address_and_keeps_the_host_name(monkeypatch):
    from urllib3.connection import HTTPSConnection

    dialled = []

    def fake_connect(address, timeout, **kwargs):
        dialled.append(address)
        return FakeSocket(address[0])

    monkeypatch.setattr(custom, "_connect", fake_connect)
    conn = custom._pinned_connection(HTTPSConnection, ["93.184.216.34", "8.8.8.8"])("api.example.com", 443)
    sock = conn._new_conn()
    assert dialled == [("93.184.216.34", 443)]  # an address, never the name
    assert sock.peer == "93.184.216.34"
    assert conn.host == "api.example.com"  # Host header, SNI and certificate check use this


def test_pinned_connection_tries_the_next_checked_address(monkeypatch):
    from urllib3.connection import HTTPConnection

    dialled = []

    def fake_connect(address, timeout, **kwargs):
        dialled.append(address[0])
        if address[0] == "8.8.4.4":
            raise OSError("refused")
        return FakeSocket(address[0])

    monkeypatch.setattr(custom, "_connect", fake_connect)
    conn = custom._pinned_connection(HTTPConnection, ["8.8.4.4", "8.8.8.8"])("api.example.com", 80)
    assert conn._new_conn().peer == "8.8.8.8"
    assert dialled == ["8.8.4.4", "8.8.8.8"]


def test_pinned_connection_refuses_a_peer_that_was_not_checked(monkeypatch):
    from urllib3.connection import HTTPConnection
    from urllib3.exceptions import NewConnectionError

    sockets = []

    def fake_connect(address, timeout, **kwargs):
        sockets.append(FakeSocket("10.0.0.5"))
        return sockets[-1]

    monkeypatch.setattr(custom, "_connect", fake_connect)
    conn = custom._pinned_connection(HTTPConnection, ["93.184.216.34"])("api.example.com", 80)
    with pytest.raises(NewConnectionError):
        conn._new_conn()
    assert sockets[0].closed


def test_public_then_private_dns_is_never_dialled_at_the_private_address(monkeypatch):
    answers = [["93.184.216.34"], ["10.0.0.5"]]
    asked = []

    def resolver(host):
        asked.append(host)
        return answers[len(asked) - 1]

    dialled = []

    def fake_connect(address, timeout, **kwargs):
        dialled.append(address[0])
        raise OSError("no real socket")

    monkeypatch.setattr(custom, "_connect", fake_connect)
    guarded = guarded_post("https://api.example.com/v1", resolver=resolver)
    with pytest.raises(requests.exceptions.ConnectionError):
        guarded("https://api.example.com/v1/chat/completions", json={}, timeout=2)
    assert asked == ["api.example.com"]  # resolved once; requests never looks the name up again
    assert dialled == ["93.184.216.34"]


def test_default_sender_ignores_a_caller_proxy_and_auth(monkeypatch):
    dialled = []

    def fake_connect(address, timeout, **kwargs):
        dialled.append(address[0])
        raise OSError("no real socket")

    monkeypatch.setattr(custom, "_connect", fake_connect)
    guarded = guarded_post("http://localhost:11434/v1", resolver=lambda host: ["127.0.0.1"])
    with pytest.raises(requests.exceptions.ConnectionError):
        guarded("http://localhost:11434/v1/chat/completions", proxies={"http": "http://proxy.invalid:1"}, auth=("u", "p"))
    assert dialled == ["127.0.0.1"]
