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


# ---- guarded_get: the same checks and the same pinned transport, a capped streamed body, fixed texts only ----

TOO_LARGE = "the list was too large"
TIMED_OUT = "timed out"
UNREACHED = "could not be reached"
SECRET = "sk-secret-key-123"


class FakeStream:
    def __init__(self, status_code=200, chunks=(b"{}",), raises=None):
        self.status_code = status_code
        self.headers = {}
        self.chunks = list(chunks)
        self.served = 0
        self.closed = False
        self.raises = raises

    def iter_content(self, chunk_size=1):
        for chunk in self.chunks:
            self.served += 1
            yield chunk
        if self.raises is not None:
            raise self.raises

    def close(self):
        self.closed = True


class FakeGet:
    def __init__(self, response=None, raises=None):
        self.calls = []
        self.response = response or FakeStream()
        self.raises = raises

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.raises is not None:
            raise self.raises
        return self.response


GOOD = lambda host: ["93.184.216.34"]  # noqa: E731


def test_guarded_get_refuses_private_resolution():
    get = FakeGet()
    guarded = custom.guarded_get("https://api.example.com/v1", lambda host: ["10.0.0.5"], get=get)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/models", headers={"Authorization": f"Bearer {SECRET}"})
    assert str(caught.value) == PRIVATE_NOW and caught.value.retryable is False
    assert get.calls == []


@pytest.mark.parametrize("answer", [[], ["not-an-ip"], ["8.8.8.8", "169.254.169.254"], ["64:ff9b::a00:5"], ["::ffff:10.0.0.5"]])
def test_guarded_get_refuses_every_address_the_post_refuses(answer):
    get = FakeGet()
    guarded = custom.guarded_get("https://api.example.com/v1", lambda host: answer, get=get)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/models")
    assert caught.value.retryable is False
    assert get.calls == []


def test_guarded_get_local_host_must_resolve_to_loopback():
    get = FakeGet()
    guarded = custom.guarded_get("http://localhost:11434/v1", lambda host: ["127.0.0.1", "10.0.0.1"], get=get)
    with pytest.raises(ProviderError):
        guarded("http://localhost:11434/v1/models")
    assert get.calls == []
    custom.guarded_get("http://localhost:11434/v1", lambda host: ["::1"], get=get)("http://localhost:11434/v1/models")
    assert len(get.calls) == 1


def test_guarded_get_refuses_the_resolver_text():
    def broken(host):
        raise OSError(f"no such host {SECRET}")

    get = FakeGet()
    with pytest.raises(ProviderError) as caught:
        custom.guarded_get("https://api.example.com/v1", broken, get=get)("https://api.example.com/v1/models")
    assert SECRET not in str(caught.value) and "no such host" not in str(caught.value)
    assert get.calls == []


@pytest.mark.parametrize("url", [
    "https://evil.example.net/v1/models",
    "https://api.example.com.evil.net/v1/models",
    "http://api.example.com/v1/models",
    "https://api.example.com@evil.net/v1/models",
    "https://api.example.com:8443/v1/models",
])
def test_guarded_get_sends_only_to_its_own_host(url):
    """The key travels with the request, so a URL for another host, scheme or port is refused before anything is sent."""
    get = FakeGet()
    guarded = custom.guarded_get("https://api.example.com/v1", GOOD, get=get)
    with pytest.raises(ProviderError) as caught:
        guarded(url, headers={"Authorization": f"Bearer {SECRET}"})
    assert SECRET not in str(caught.value) and caught.value.retryable is False
    assert get.calls == []


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_guarded_get_no_redirects(status):
    stream = FakeStream(status_code=status, chunks=[b"location secret body"])
    get = FakeGet(stream)
    guarded = custom.guarded_get("https://api.example.com/v1", GOOD, get=get, label="Acme")
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/models", headers={"Authorization": "Bearer k"}, allow_redirects=True)
    assert str(caught.value) == f"Acme {REDIRECT}" and caught.value.retryable is False
    assert get.calls[0][1]["allow_redirects"] is False
    assert stream.served == 0 and stream.closed


def test_guarded_get_trust_env_false(monkeypatch):
    """With no ``get`` given: the pinned session, no proxy, no netrc, dialling the checked address only."""
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("NETRC", "x")
    seen = []
    real = custom.pinned_session

    def spy(addresses):
        session = real(addresses)
        seen.append((list(addresses), session.trust_env, dict(session.proxies)))
        return session

    dialled = []

    def fake_connect(address, timeout, **kwargs):
        dialled.append(address[0])
        raise OSError("no real socket")

    monkeypatch.setattr(custom, "pinned_session", spy)
    monkeypatch.setattr(custom, "_connect", fake_connect)
    guarded = custom.guarded_get("https://api.example.com/v1", GOOD)
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/models", proxies={"https": "http://proxy.invalid:1"}, auth=("u", "p"))
    assert str(caught.value).endswith(UNREACHED) and "socket" not in str(caught.value)
    assert seen == [(["93.184.216.34"], False, {})]
    assert dialled == ["93.184.216.34"]


def test_guarded_get_default_path_streams_and_never_follows(monkeypatch):
    sent = {}

    class Session:
        trust_env = False
        proxies = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            sent["closed"] = True

        def get(self, url, **kwargs):
            sent["url"], sent["kwargs"] = url, kwargs
            return FakeStream(chunks=[b'{"data": []}'])

    monkeypatch.setattr(custom, "pinned_session", lambda addresses: Session())
    reply = custom.guarded_get("https://api.example.com/v1", GOOD)("https://api.example.com/v1/models", headers={"h": "v"})
    assert reply.status_code == 200 and reply.body == b'{"data": []}'
    assert sent["kwargs"]["stream"] is True and sent["kwargs"]["allow_redirects"] is False
    assert sent["kwargs"]["timeout"] == custom.LIST_TIMEOUT == 15.0
    assert sent["closed"]


def test_guarded_get_reads_at_most_the_limit():
    chunk = b"x" * 65536
    stream = FakeStream(chunks=[chunk] * 1000)  # 64 MiB on offer
    guarded = custom.guarded_get("https://api.example.com/v1", GOOD, get=FakeGet(stream))
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/models")
    assert str(caught.value).endswith(TOO_LARGE) and caught.value.retryable is False
    assert custom.LIST_BODY_MAX == 2_097_152
    assert stream.served * len(chunk) <= custom.LIST_BODY_MAX + len(chunk)  # stopped; the rest was never read
    assert stream.closed


def test_guarded_get_body_exactly_at_the_limit_is_accepted():
    stream = FakeStream(chunks=[b"x" * 1_048_576, b"y" * 1_048_576])
    reply = custom.guarded_get("https://api.example.com/v1", GOOD, get=FakeGet(stream))("https://api.example.com/v1/models")
    assert len(reply.body) == custom.LIST_BODY_MAX


def test_guarded_get_timeout_is_enforced_and_clamped():
    get = FakeGet()
    guarded = custom.guarded_get("https://api.example.com/v1", GOOD, get=get)
    guarded("https://api.example.com/v1/models")
    guarded("https://api.example.com/v1/models", timeout=600)
    guarded("https://api.example.com/v1/models", timeout=3)
    assert [call[1]["timeout"] for call in get.calls] == [15.0, 15.0, 3]


def test_guarded_get_a_slow_drip_hits_the_total_deadline(monkeypatch):
    clock = iter([0.0, 1.0, 20.0, 40.0])
    monkeypatch.setattr(custom.time, "monotonic", lambda: next(clock))
    stream = FakeStream(chunks=[b"a", b"b", b"c"])
    guarded = custom.guarded_get("https://api.example.com/v1", GOOD, get=FakeGet(stream))
    with pytest.raises(ProviderError) as caught:
        guarded("https://api.example.com/v1/models")
    assert str(caught.value).endswith(TIMED_OUT) and caught.value.timed_out is True
    assert stream.closed


@pytest.mark.parametrize("raised, tail, timed_out", [
    (requests.exceptions.ConnectTimeout(f"timeout {SECRET}"), TIMED_OUT, True),
    (requests.exceptions.ReadTimeout(f"timeout {SECRET}"), TIMED_OUT, True),
    (requests.exceptions.ConnectionError(f"https://api.example.com/v1/models?key={SECRET}"), UNREACHED, False),
    (requests.exceptions.SSLError(f"cert for {SECRET}"), UNREACHED, False),
    (OSError(SECRET), UNREACHED, False),
    (ValueError(SECRET), UNREACHED, False),
])
def test_guarded_get_errors_are_fixed_texts(raised, tail, timed_out):
    for get in (FakeGet(raises=raised), FakeGet(FakeStream(raises=raised))):
        guarded = custom.guarded_get("https://api.example.com/v1", GOOD, get=get, label="Acme")
        with pytest.raises(ProviderError) as caught:
            guarded("https://api.example.com/v1/models", headers={"Authorization": f"Bearer {SECRET}"})
        assert str(caught.value) == f"Acme {tail}"
        assert caught.value.timed_out is timed_out and caught.value.retryable is False
        assert SECRET not in str(caught.value) and caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
def test_guarded_get_a_non_success_status_is_returned_with_no_body_read(status):
    stream = FakeStream(status_code=status, chunks=[f"error says {SECRET}".encode()])
    reply = custom.guarded_get("https://api.example.com/v1", GOOD, get=FakeGet(stream))("https://api.example.com/v1/models")
    assert reply.status_code == status and reply.body == b""
    assert stream.served == 0 and stream.closed


def test_guarded_get_empty_label_gives_a_plain_text():
    with pytest.raises(ProviderError) as caught:
        custom.guarded_get("https://api.example.com/v1", GOOD, get=FakeGet(raises=OSError("x")))("https://api.example.com/v1/models")
    assert str(caught.value) == UNREACHED


def test_guarded_get_passes_the_headers_through_unchanged():
    get = FakeGet()
    custom.guarded_get("https://api.example.com/v1", GOOD, get=get)("https://api.example.com/v1/models", headers={"Authorization": "Bearer k"})
    assert get.calls[0][0] == "https://api.example.com/v1/models"
    assert get.calls[0][1]["headers"] == {"Authorization": "Bearer k"}
