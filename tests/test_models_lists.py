"""Parsing, grouping and the cache file of the detected model lists. No network, no model call: bodies are fixtures."""
from __future__ import annotations

import builtins
import itertools
import json
import os
import re
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from athena.llm import acks, store
from athena.llm import models_lists as ml
from athena.llm.agent_client import RunResult, launch_argv
from athena.llm.custom import CustomConnection
from test_llm_custom import LoopbackServer, _drip_body, _drip_headers

_REAL_CONNECT = socket.socket.connect  # kept before the autouse fixture refuses them; the drip test restores them
_REAL_REQUEST = requests.sessions.Session.request


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise AssertionError("network used")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    import requests

    monkeypatch.setattr(requests.sessions.Session, "request", refuse)


def _body(items: list[object]) -> bytes:
    return json.dumps({"data": items}).encode()


def test_ids_filtered_deduped_capped() -> None:
    items: list[object] = [{"id": f"model-{n}"} for n in range(560)]
    items += [{"id": "model-3"}, {"id": "model-4"}]  # repeats
    items += [{"id": "has space"}, {"id": "<script>"}, {"id": "x" * 101}, {"id": ""}, {"id": 7}, {"nope": 1}, "str", None]
    models, total = ml.parse_openai_style(_body(items), "custom:x")
    assert len(models) == ml.LIST_IDS_MAX == 500
    assert total == 560
    ids = [m["id"] for m in models]
    assert len(set(ids)) == 500
    assert ids[0] == "model-0" and ids[-1] == "model-499"
    assert all(set(m) == {"id", "group"} for m in models)


def test_unknown_shapes_give_an_empty_list() -> None:
    for body in (b"not json", b"[]", b"{}", b'{"data": 5}', b'{"data": {"id": "a"}}', b"\xff\xfe", b"", b"null",
                 b'{"data": [' * 5000):
        assert ml.parse_openai_style(body, "openai") == ([], 0)
    assert ml.parse_codex_catalogue(b"nope") == ([], 0)
    assert ml.parse_codex_catalogue(b'{"models": 3}') == ([], 0)


def test_body_over_limit_gives_an_empty_list() -> None:
    big = _body([{"id": "a"}]) + b" " * ml.LIST_BODY_MAX
    assert ml.parse_openai_style(big, "openai") == ([], 0)
    assert ml.parse_codex_catalogue(b" " * (ml.CODEX_LIST_MAX + 1)) == ([], 0)


def test_limits_equal_the_spec() -> None:
    assert (ml.LIST_BODY_MAX, ml.CODEX_LIST_MAX) == (2_097_152, 4_194_304)
    assert (ml.LIST_TIMEOUT, ml.CODEX_LIST_TIMEOUT) == (15.0, 30.0)
    assert (ml.LIST_IDS_MAX, ml.STALE_SECONDS) == (500, 86_400)
    assert ml.LISTS_PATH.name == "model_lists.json" and ml.LISTS_PATH.parent.name == ".athena"


def test_grouping_heuristics() -> None:
    g = ml.group_of
    assert g("openrouter", "a/b", {"architecture": {"output_modalities": ["text"]}}) == "chat"
    assert g("openrouter", "a/b", {"architecture": {"output_modalities": ["text", "image"]}}) == "chat"
    assert g("openrouter", "a/img", {"architecture": {"output_modalities": ["image"]}}) == "other"
    assert g("openrouter", "a/b", {}) == "chat"
    assert g("openrouter", "a/b", {"architecture": "odd"}) == "chat"
    for model in ("text-embedding-3-small", "tts-1", "whisper-1", "gpt-4o-transcribe", "gpt-audio", "gpt-realtime",
                  "gpt-image-1", "dall-e-3", "omni-moderation-latest", "gpt-4o-search-preview", "davinci-002",
                  "babbage-002", "computer-use-preview"):
        assert g("openai", model, {}) == "other", model
    assert g("openai", "gpt-5.4", {}) == "chat"
    for model in ("nvidia/nv-embed-v1", "nvidia/rerank-qa", "x/retriever", "nvidia/nvclip", "nvidia/nemoretriever-parse",
                  "meta/llama-guard-4", "nvidia/safety-x"):
        assert g("nvidia", model, {}) == "other", model
    assert g("nvidia", "meta/llama-3.1-70b-instruct", {}) == "chat"
    assert g("custom:ollama", "text-embedding-3-small", {}) == "chat"
    assert g("codex", "gpt-6-sol", {}) == "chat"


def test_parse_applies_the_route_grouping() -> None:
    models, total = ml.parse_openai_style(_body([{"id": "gpt-5.4"}, {"id": "whisper-1"}]), "openai")
    assert total == 2 and models == [{"id": "gpt-5.4", "group": "chat"}, {"id": "whisper-1", "group": "other"}]
    body = _body([{"id": "a/t", "architecture": {"output_modalities": ["text"]}},
                  {"id": "a/i", "architecture": {"output_modalities": ["image"]}}])
    assert [m["group"] for m in ml.parse_openai_style(body, "openrouter")[0]] == ["chat", "other"]


def _codex_fixture() -> bytes:
    listed = ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-astra", "gpt-6-sol",
              "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5"]
    models: list[object] = [{"slug": s, "visibility": "list", "display_name": s.upper()} for s in listed]
    models += [{"slug": "gpt-hidden", "visibility": "hide", "display_name": "H"}, {"slug": "gpt-6-sol", "visibility": "list"},
               {"slug": "bad slug", "visibility": "list"}, {"visibility": "list"}, {"slug": "no-vis"}, 3]
    return json.dumps({"models": models}).encode()


def test_codex_list_from_debug_models_fixture() -> None:
    models, total = ml.parse_codex_catalogue(_codex_fixture())
    assert total == 12 and len(models) == 12
    assert all(m["group"] == "chat" for m in models)
    ids = [m["id"] for m in models]
    assert "gpt-hidden" not in ids and ids[0] == "gpt-6.3-astra" and ids[-1] == "gpt-5.5"


def test_cache_roundtrip_owner_only_no_key(tmp_path: Path) -> None:
    path = tmp_path / ".athena" / "model_lists.json"
    record = {"at": "2026-12-24T09:00:00+00:00", "source": "detected", "scope": "", "error": None,
              "models": [{"id": "gpt-5.4", "group": "chat", "api_key": "sk-secret-123"}], "api_key": "sk-secret-123",
              "Authorization": "Bearer sk-secret-123"}
    ml.save_list("openai", record, path)
    text = path.read_text(encoding="utf-8")
    assert "sk-secret" not in text and "Authorization" not in text and "api_key" not in text
    assert not list(path.parent.glob("*.tmp"))
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    loaded = ml.load_lists(path)
    assert loaded["openai"]["models"] == [{"id": "gpt-5.4", "group": "chat"}]
    assert loaded["openai"]["source"] == "detected" and loaded["openai"]["error"] is None
    ml.save_list("nvidia", {**record, "source": "bundled"}, path)
    assert set(ml.load_lists(path)) == {"openai", "nvidia"}


def test_load_never_raises_on_a_bad_file(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    assert ml.load_lists(path) == {}
    for text in ("not json {", "[]", "7", "", '{"openai": 5}', '{"openai": {"at": 1, "models": "x"}}'):
        path.write_text(text, encoding="utf-8")
        assert ml.load_lists(path) == {}, text
    path.write_bytes(b"\xff\xfe\x00")
    assert ml.load_lists(path) == {}
    path.write_text(json.dumps({"openai": {"at": "2026-12-24T09:00:00+00:00", "source": "detected", "scope": "", "error": None,
                                           "models": [{"id": "ok", "group": "chat"}, {"id": "bad id", "group": "chat"},
                                                      {"id": "g", "group": "weird"}, 5]},
                                "evil": {"at": "x", "source": "detected", "models": []}}), encoding="utf-8")
    loaded = ml.load_lists(path)
    assert [m["id"] for m in loaded["openai"]["models"]] == ["ok"]


def test_save_over_a_corrupt_file_starts_fresh(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text("garbage", encoding="utf-8")
    ml.save_list("openai", {"at": "2026-12-24T09:00:00+00:00", "source": "detected", "scope": "", "error": None,
                            "models": [{"id": "a", "group": "chat"}]}, path)
    assert list(ml.load_lists(path)) == ["openai"]


def test_failed_refresh_keeps_old_list(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    good = {"at": "2026-12-23T09:00:00+00:00", "source": "detected", "scope": "", "error": None,
            "models": [{"id": "gpt-5.4", "group": "chat"}]}
    ml.save_list("openai", good, path)
    failed = {"at": "2026-12-24T09:00:00+00:00", "source": "failed", "scope": "", "error": "could not be reached", "models": []}
    ml.save_list("openai", failed, path)
    kept = ml.load_lists(path)["openai"]
    assert kept["models"] == [{"id": "gpt-5.4", "group": "chat"}]
    assert kept["at"] == "2026-12-24T09:00:00+00:00" and kept["error"] == "could not be reached"
    assert kept["source"] == "detected"
    ml.save_list("nvidia", failed, path)  # nothing older: the failure stands alone
    alone = ml.load_lists(path)["nvidia"]
    assert alone["models"] == [] and alone["source"] == "failed"


def test_custom_list_ignored_when_base_url_changes(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    scope = ml.scope_of("http://localhost:11434/v1")
    assert len(scope) == 16 and scope == ml.scope_of("http://localhost:11434/v1")
    ml.save_list("custom:ollama", {"at": "2026-12-24T09:00:00+00:00", "source": "detected", "scope": scope, "error": None,
                                   "models": [{"id": "llama3", "group": "chat"}]}, path)
    lists = ml.load_lists(path)
    assert ml.usable(lists, "custom:ollama", scope) is not None
    assert ml.usable(lists, "custom:ollama", ml.scope_of("http://other.example/v1")) is None
    assert ml.usable(lists, "openai") is None


def test_stale() -> None:
    now = time.time()

    def at(seconds_ago: float) -> dict[str, str]:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - seconds_ago))
        return {"at": stamp}

    assert ml.stale(None, now) is True
    assert ml.stale(at(60), now) is False
    assert ml.stale(at(ml.STALE_SECONDS - 120), now) is False
    assert ml.stale(at(ml.STALE_SECONDS + 120), now) is True
    for bad in ({}, {"at": 5}, {"at": "yesterday"}, {"at": None}):
        assert ml.stale(bad, now) is True


# ---- the refresh: every fetch goes through the GET, RUNNER and RESOLVER seams; nothing real is reached ----------------

OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
OPENAI_URL = "https://api.openai.com/v1/models"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1/models"
FAKE_KEYS = {"OPENAI_API_KEY": "sk-fake-openai-0001", "NVIDIA_API_KEY": "nvapi-fake-nvidia-0002",
             "OPENROUTER_API_KEY": "sk-or-fake-0003", "CUSTOM_OLLAMA_API_KEY": "fake-ollama-key-0004"}
VENDOR_TEXT = "VENDOR-BODY-TEXT-xyzzy"
FIXED_ERRORS = re.compile(
    r"could not be reached|answered HTTP \d{3}|the key was refused \(HTTP 40[13]\)|the list was too large"
    r"|the answer was not a model list|timed out|answered with a redirect; nothing more was sent"
    r"|This address now resolves to a private network; nothing was sent\.|This address could not be resolved; nothing was sent\.")


class Reply:
    """A streamed HTTP answer: counts the chunks read and whether it was closed."""

    def __init__(self, status: int = 200, body: bytes = b"", chunks: object = None) -> None:
        self.status_code = status
        self._chunks = chunks if chunks is not None else [body]
        self.read = 0
        self.closed = False

    def iter_content(self, size: int):  # noqa: ANN201
        for chunk in self._chunks:  # type: ignore[attr-defined]
            self.read += 1
            yield chunk

    def close(self) -> None:
        self.closed = True


class FakeGet:
    def __init__(self, replies: dict[str, object]) -> None:
        self.replies = replies
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str, **kwargs: object) -> object:
        self.calls.append((url, kwargs))
        reply = self.replies[url]
        if isinstance(reply, BaseException):
            raise reply
        return reply


class FakeRunner:
    def __init__(self, *results: RunResult) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[str], bytes, str, dict[str, str], float]] = []

    def __call__(self, argv: list[str], stdin: bytes, cwd: str, env: dict[str, str], timeout: float) -> RunResult:
        self.calls.append((argv, stdin, cwd, env, timeout))
        return self.results.pop(0) if self.results else RunResult(1, b"", False)


def _routes(*ids: str) -> bytes:
    return _body([{"id": i} for i in ids])


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Every path in a temporary folder, every seam a fake, the keys fake and in a temporary store."""
    keys = tmp_path / "keys.json"
    for name, value in FAKE_KEYS.items():
        store.set_key(name, value, keys)
    settings = tmp_path / "models.json"
    store.save_settings(store.ModelSettings({"codex": True}, (), None, False, custom=(
        CustomConnection("ollama", "Ollama", "http://localhost:11434/v1", ("llama3",)),)), settings)
    ack_file = tmp_path / "agent_acks.json"  # codex is switched on and its warning accepted, so it may use the network
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], ack_file)
    monkeypatch.setattr(ml, "ACKS_PATH", ack_file)
    codex = str(tmp_path / "codex.exe")  # never run: the runner is a fake
    get, runner = FakeGet({}), FakeRunner()
    monkeypatch.setattr(ml, "LISTS_PATH", tmp_path / "model_lists.json")
    monkeypatch.setattr(ml, "KEYS_PATH", keys)
    monkeypatch.setattr(ml, "SETTINGS_PATH", settings)
    monkeypatch.setattr(ml, "SETTINGS_FILE", tmp_path / "absent.cfg")
    monkeypatch.setattr(ml, "ENVIRON", {})
    monkeypatch.setattr(ml, "GET", get)
    monkeypatch.setattr(ml, "RUNNER", runner)
    monkeypatch.setattr(ml, "RESOLVER", lambda host: ["127.0.0.1"] if host in ("localhost", "127.0.0.1") else ["93.184.216.34"])
    monkeypatch.setattr(ml, "find_agent", lambda name, path=None: codex if name == "codex" else None)
    return SimpleNamespace(get=get, runner=runner, codex=codex, keys=keys, cache=tmp_path / "model_lists.json",
                           settings=settings, acks=ack_file, tmp=tmp_path)


def _headers(kwargs: dict) -> dict[str, str]:
    return {k.lower(): v for k, v in (kwargs.get("headers") or {}).items()}


def test_openrouter_sends_no_key(lab: SimpleNamespace) -> None:
    lab.get.replies[OPENROUTER_URL] = Reply(body=_routes("a/b", "c/d"))
    result = ml.refresh(["openrouter"], now=1_766_567_000.0)
    assert result == {"openrouter": {"source": "detected", "shown": 2, "total": 2, "error": None}}
    (url, kwargs), = lab.get.calls
    assert url == OPENROUTER_URL
    assert "authorization" not in _headers(kwargs)
    assert FAKE_KEYS["OPENROUTER_API_KEY"] not in repr(kwargs)  # not in a header, a parameter or an auth object
    assert kwargs["allow_redirects"] is False and kwargs["stream"] is True and kwargs["timeout"] == ml.LIST_TIMEOUT
    lab.get.calls.clear()
    lab.get.replies[OPENROUTER_URL] = Reply(body=_routes("a/b"))
    assert ml._fetch_http("openrouter", OPENROUTER_URL, "sk-handed-in-by-mistake") == _routes("a/b")
    assert "authorization" not in _headers(lab.get.calls[0][1]) and "sk-handed-in" not in repr(lab.get.calls[0][1])
    assert [m["id"] for m in ml.load_lists(lab.cache)["openrouter"]["models"]] == ["a/b", "c/d"]  # from the refresh, not the direct fetch


def test_openai_and_nvidia_key_to_own_url_only(lab: SimpleNamespace) -> None:
    lab.get.replies[OPENAI_URL] = Reply(body=_routes("gpt-5.4"))
    lab.get.replies[NVIDIA_URL] = Reply(body=_routes("meta/llama-3.1-70b-instruct"))
    result = ml.refresh(["openai", "nvidia"])
    assert result["openai"]["source"] == "detected" and result["nvidia"]["source"] == "detected"
    calls = dict((url, kwargs) for url, kwargs in lab.get.calls)
    assert sorted(url for url, _ in lab.get.calls) == sorted([OPENAI_URL, NVIDIA_URL])  # once each, in either order
    assert _headers(calls[OPENAI_URL])["authorization"] == "Bearer " + FAKE_KEYS["OPENAI_API_KEY"]
    assert _headers(calls[NVIDIA_URL])["authorization"] == "Bearer " + FAKE_KEYS["NVIDIA_API_KEY"]
    assert FAKE_KEYS["NVIDIA_API_KEY"] not in repr(calls[OPENAI_URL]) and FAKE_KEYS["OPENAI_API_KEY"] not in repr(calls[NVIDIA_URL])
    assert all(kw["allow_redirects"] is False for kw in calls.values())
    lab.get.calls.clear()
    for route, other in (("openai", NVIDIA_URL), ("nvidia", OPENAI_URL), ("openai", "https://evil.example/v1/models"),
                         ("openai", OPENAI_URL + "?x=1"), ("openrouter", OPENAI_URL), ("custom:x", OPENAI_URL)):
        with pytest.raises(Exception) as caught:  # a key goes only to its own route's fixed URL
            ml._fetch_http(route, other, "sk-must-not-travel")
        assert "sk-must-not-travel" not in str(caught.value)
    assert lab.get.calls == []
    # no key set: nothing is sent, and the route is skipped (not failed)
    store.delete_key("OPENAI_API_KEY", lab.keys)
    assert ml.refresh(["openai"])["openai"] == {"source": "skipped", "shown": 0, "total": 0, "error": "no key is set"}
    assert lab.get.calls == []


def test_openai_key_from_the_process_beats_the_store(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ml, "ENVIRON", {"OPENAI_API_KEY": "sk-from-process-9"})
    lab.get.replies[OPENAI_URL] = Reply(body=_routes("gpt-5.4"))
    ml.refresh(["openai"])
    assert _headers(lab.get.calls[0][1])["authorization"] == "Bearer sk-from-process-9"  # the router's order


def test_custom_uses_guarded_get(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "http://localhost:11434/v1/models"
    lab.get.replies[url] = Reply(body=_routes("llama3", "qwen3"))
    result = ml.refresh(["custom:ollama"])
    assert result["custom:ollama"] == {"source": "detected", "shown": 2, "total": 2, "error": None}
    (called, kwargs), = lab.get.calls
    assert called == url and kwargs["allow_redirects"] is False and kwargs["stream"] is True
    assert _headers(kwargs)["authorization"] == "Bearer " + FAKE_KEYS["CUSTOM_OLLAMA_API_KEY"]  # its own stored key
    record = ml.load_lists(lab.cache)["custom:ollama"]
    assert record["scope"] == ml.scope_of("http://localhost:11434/v1")
    assert ml.usable(ml.load_lists(lab.cache), "custom:ollama", ml.scope_of("http://localhost:11434/v1")) is not None
    # an other API on a public name: a private resolution is refused before the get
    store.save_settings(store.ModelSettings({}, (), None, False, custom=(
        CustomConnection("remote", "Remote", "https://models.example.com/v1", ("m",)),)), lab.settings)
    lab.get.calls.clear()
    monkeypatch.setattr(ml, "RESOLVER", lambda host: ["10.0.0.5"])
    private = ml.refresh(["custom:remote"])["custom:remote"]
    assert private["source"] == "failed" and FIXED_ERRORS.fullmatch(private["error"]) and "private network" in private["error"]
    assert lab.get.calls == []
    # a 302 gives the fixed text, and its body is never read
    monkeypatch.setattr(ml, "RESOLVER", lambda host: ["93.184.216.34"])
    redirect = Reply(302, VENDOR_TEXT.encode())
    lab.get.replies["https://models.example.com/v1/models"] = redirect
    answer = ml.refresh(["custom:remote"])["custom:remote"]
    assert answer["error"] == "answered with a redirect; nothing more was sent" and answer["source"] == "failed"
    assert lab.get.calls[0][1]["allow_redirects"] is False and redirect.read == 0 and redirect.closed
    # a URL of another origin never gets the key: the guarded get refuses it
    guarded = ml.custom.guarded_get("https://models.example.com/v1", lambda host: ["93.184.216.34"], get=lab.get)
    lab.get.calls.clear()
    with pytest.raises(Exception):
        guarded("https://evil.example/v1/models", headers={"Authorization": "Bearer x"})
    assert lab.get.calls == []


def test_body_over_limit_stops(lab: SimpleNamespace) -> None:
    chunk = b" " * 65_536
    endless = Reply(chunks=itertools.repeat(chunk))
    lab.get.replies[OPENAI_URL] = endless
    result = ml.refresh(["openai"])["openai"]
    assert result["error"] == "the list was too large" and result["source"] == "failed"
    assert endless.read <= ml.LIST_BODY_MAX // len(chunk) + 2  # it stopped at the limit and did not drain the stream
    assert endless.closed
    # exactly at the limit is accepted, one byte more is not
    head = b'{"data": [{"id": "a"}]}'
    at_limit = Reply(chunks=[head + b" " * (ml.LIST_BODY_MAX - len(head))])
    lab.get.replies[NVIDIA_URL] = at_limit
    assert ml._fetch_http("nvidia", NVIDIA_URL, "k") == head + b" " * (ml.LIST_BODY_MAX - len(head))
    lab.get.replies[NVIDIA_URL] = Reply(chunks=[head + b" " * (ml.LIST_BODY_MAX - len(head) + 1)])
    with pytest.raises(Exception) as caught:
        ml._fetch_http("nvidia", NVIDIA_URL, "k")
    assert str(caught.value) == "the list was too large"
    # Codex output past its own limit
    lab.runner.results = [RunResult(0, b" " * (ml.CODEX_LIST_MAX + 1), False)] * 2
    assert ml.refresh(["codex"])["codex"]["error"] == "the list was too large"


@pytest.mark.parametrize("make, expected", [
    (lambda: Reply(401, VENDOR_TEXT.encode()), "the key was refused (HTTP 401)"),
    (lambda: Reply(403, VENDOR_TEXT.encode()), "the key was refused (HTTP 403)"),
    (lambda: Reply(500, VENDOR_TEXT.encode()), "answered HTTP 500"),
    (lambda: Reply(429, VENDOR_TEXT.encode()), "answered HTTP 429"),
    (lambda: Reply(302, VENDOR_TEXT.encode()), "answered with a redirect; nothing more was sent"),
    (lambda: requests.exceptions.Timeout(VENDOR_TEXT + " " + FAKE_KEYS["OPENAI_API_KEY"]), "timed out"),
    (lambda: requests.exceptions.ConnectionError(f"{VENDOR_TEXT} {OPENAI_URL}?key={FAKE_KEYS['OPENAI_API_KEY']}"), "could not be reached"),
    (lambda: RuntimeError(VENDOR_TEXT + FAKE_KEYS["OPENAI_API_KEY"]), "could not be reached"),
    (lambda: Reply(200, f"<html>{VENDOR_TEXT} {FAKE_KEYS['OPENAI_API_KEY']}</html>".encode()), "the answer was not a model list"),
    (lambda: Reply(200, b'{"data": 5}'), "the answer was not a model list"),
    (lambda: Reply(200, b""), "the answer was not a model list"),
])
def test_errors_are_fixed_texts(lab: SimpleNamespace, make: object, expected: str) -> None:
    reply = make()  # type: ignore[operator]
    lab.get.replies[OPENAI_URL] = reply
    result = ml.refresh(["openai"], now=1_766_567_000.0)["openai"]
    assert result == {"source": "failed", "shown": 0, "total": 0, "error": expected}
    assert FIXED_ERRORS.fullmatch(result["error"])
    if isinstance(reply, Reply):
        if reply.status_code != 200:
            assert reply.read == 0  # a body that is not an answer is never read
        assert reply.closed
    everything = json.dumps(result) + lab.cache.read_text(encoding="utf-8")
    assert VENDOR_TEXT not in everything and FAKE_KEYS["OPENAI_API_KEY"] not in everything and "http" not in everything
    assert ml.load_lists(lab.cache)["openai"]["error"] == expected


def test_openrouter_401_is_not_a_refused_key(lab: SimpleNamespace) -> None:
    lab.get.replies[OPENROUTER_URL] = Reply(401, b"x")  # no key was sent, so none was refused
    assert ml.refresh(["openrouter"])["openrouter"]["error"] == "answered HTTP 401"


def _debug_models() -> bytes:
    return _codex_fixture()


def test_codex_falls_back_to_bundled(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-process-must-not-pass")
    monkeypatch.setenv("CODEX_HOME", str(lab.tmp / "codex-home"))
    lab.runner.results = [RunResult(1, b"", False), RunResult(0, _debug_models(), False)]
    result = ml.refresh(["codex"], now=1_766_567_000.0)["codex"]
    assert result == {"source": "bundled", "shown": 12, "total": 12, "error": None}
    first, second = lab.runner.calls
    assert first[0] == [*launch_argv(lab.codex), "debug", "models"]
    assert second[0] == [*launch_argv(lab.codex), "debug", "models", "--bundled"]
    for argv, stdin, cwd, env, timeout in lab.runner.calls:
        assert stdin == b"" and timeout == ml.CODEX_LIST_TIMEOUT == 30.0
        assert Path(cwd).name.startswith("athena-agent-") and Path(cwd) != Path.cwd()  # a scratch directory, gone afterwards
        assert "OPENAI_API_KEY" not in env and env.get("CODEX_HOME") == str(lab.tmp / "codex-home")  # reduced environment
    assert not Path(first[2]).exists()
    assert ml.load_lists(lab.cache)["codex"]["source"] == "bundled"
    # the live list works: one call, labelled detected
    lab.runner.calls.clear()
    lab.runner.results = [RunResult(0, _debug_models(), False)]
    assert ml.refresh(["codex"])["codex"]["source"] == "detected" and len(lab.runner.calls) == 1
    # a timed-out first run also falls back
    lab.runner.calls.clear()
    lab.runner.results = [RunResult(-1, b"", True), RunResult(0, _debug_models(), False)]
    assert ml.refresh(["codex"])["codex"]["source"] == "bundled"
    # both fail: the fixed text of the first failure, and the earlier list stays
    lab.runner.results = [RunResult(-1, b"", True), RunResult(2, VENDOR_TEXT.encode(), False)]
    failed = ml.refresh(["codex"])["codex"]
    assert failed["source"] == "failed" and failed["error"] == "timed out" and failed["shown"] == 12
    assert VENDOR_TEXT not in lab.cache.read_text(encoding="utf-8")
    # output that is not a catalogue counts as a failure of that attempt
    lab.runner.results = [RunResult(0, b"not json " + VENDOR_TEXT.encode(), False), RunResult(0, _debug_models(), False)]
    assert ml.refresh(["codex"])["codex"]["source"] == "bundled"
    # a runner that cannot start the program
    monkeypatch.setattr(ml, "RUNNER", lambda *a, **k: (_ for _ in ()).throw(OSError(VENDOR_TEXT)))
    assert ml.refresh(["codex"])["codex"]["error"] == "could not be reached"


def test_never_reads_agent_folders(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path.home()
    forbidden = [os.path.normcase(os.path.abspath(home / d)) for d in (".codex", ".claude", ".gemini")]
    touched: list[str] = []

    def inside(path: object) -> bool:
        try:
            text = os.path.normcase(os.path.abspath(os.fspath(path)))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        return any(text == f or text.startswith(f + os.sep) for f in forbidden)

    def guard(real):  # noqa: ANN001, ANN202
        def wrapper(path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
            if inside(path):
                touched.append(str(path))
                raise OSError("an agent folder was read")
            return real(path, *args, **kwargs)
        return wrapper

    def guard_method(real):  # noqa: ANN001, ANN202
        def wrapper(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
            if inside(self):
                touched.append(str(self))
                raise OSError("an agent folder was read")
            return real(self, *args, **kwargs)
        return wrapper

    monkeypatch.setattr(builtins, "open", guard(builtins.open))
    monkeypatch.setattr(os, "listdir", guard(os.listdir))
    monkeypatch.setattr(os, "scandir", guard(os.scandir))
    for name in ("read_text", "read_bytes", "open", "iterdir"):
        monkeypatch.setattr(Path, name, guard_method(getattr(Path, name)))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))  # the agent is told where its own folder is; Athena never opens it
    lab.get.replies[OPENROUTER_URL] = Reply(body=_routes("a/b"))
    lab.get.replies["http://localhost:11434/v1/models"] = Reply(body=_routes("llama3"))
    lab.runner.results = [RunResult(1, b"", False), RunResult(0, _debug_models(), False)]
    results = ml.refresh()  # every route
    assert results["openrouter"]["source"] == "detected" and results["codex"]["source"] == "bundled"
    assert results["custom:ollama"]["source"] == "detected"
    assert touched == []
    assert ml.load_lists(lab.cache)["codex"]["models"][0]["id"] == "gpt-6.3-astra"


def test_default_routes_and_skips(lab: SimpleNamespace) -> None:
    store.delete_key("OPENAI_API_KEY", lab.keys)
    store.delete_key("NVIDIA_API_KEY", lab.keys)
    lab.get.replies[OPENROUTER_URL] = Reply(body=_routes("a/b"))
    lab.get.replies["http://localhost:11434/v1/models"] = Reply(body=_routes("llama3"))
    lab.runner.results = [RunResult(0, _debug_models(), False)]
    results = ml.refresh()
    assert list(results) == ["openrouter", "openai", "nvidia", "custom:ollama", "codex"]
    assert results["openai"]["source"] == results["nvidia"]["source"] == "skipped" and results["openai"]["error"] == "no key is set"
    assert set(results["openrouter"]) == {"source", "shown", "total", "error"}
    assert set(ml.load_lists(lab.cache)) == {"openrouter", "custom:ollama", "codex"}  # a skipped route leaves no record
    # agents with no listing command, a connection that is gone
    skipped = ml.refresh(["claude-code", "gemini-cli", "custom:gone", "claude-code"])
    assert list(skipped) == ["claude-code", "gemini-cli", "custom:gone"]
    assert all(r["source"] == "skipped" and r["shown"] == 0 for r in skipped.values())
    assert skipped["claude-code"]["error"] == "this agent has no command that lists its models"
    assert skipped["custom:gone"]["error"] == "this connection is not set up"
    for bad in ("nope", "custom:Bad Id", "", "custom:", 7, "claude-code\n"):
        with pytest.raises(ValueError):
            ml.refresh([bad])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        ml.refresh("openai")  # type: ignore[arg-type]


def test_codex_not_installed_is_skipped(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ml, "find_agent", lambda name, path=None: None)
    assert ml.refresh(["codex"])["codex"] == {"source": "skipped", "shown": 0, "total": 0, "error": "the codex command was not found"}
    assert lab.runner.calls == []


def test_a_failed_refresh_keeps_the_old_list(lab: SimpleNamespace) -> None:
    lab.get.replies[OPENAI_URL] = Reply(body=_routes("gpt-5.4", "whisper-1"))
    assert ml.refresh(["openai"], now=1_766_500_000.0)["openai"]["shown"] == 2
    lab.get.replies[OPENAI_URL] = Reply(500, b"x")
    failed = ml.refresh(["openai"], now=1_766_567_000.0)["openai"]
    assert failed == {"source": "failed", "shown": 2, "total": 2, "error": "answered HTTP 500"}
    kept = ml.load_lists(lab.cache)["openai"]
    assert [m["id"] for m in kept["models"]] == ["gpt-5.4", "whisper-1"] and kept["source"] == "detected"
    assert kept["error"] == "answered HTTP 500" and kept["at"] == ml.now_iso(1_766_567_000.0)
    # an other API whose base URL changed does not show the old server's models after a failure
    lab.get.replies["http://localhost:11434/v1/models"] = Reply(body=_routes("llama3"))
    ml.refresh(["custom:ollama"])
    store.save_settings(store.ModelSettings({}, (), None, False, custom=(
        CustomConnection("ollama", "Ollama", "http://localhost:8080/v1", ("llama3",)),)), lab.settings)
    lab.get.replies["http://localhost:8080/v1/models"] = Reply(500, b"x")
    again = ml.refresh(["custom:ollama"])["custom:ollama"]
    assert again == {"source": "failed", "shown": 0, "total": 0, "error": "answered HTTP 500"}


@pytest.mark.parametrize("behave", [_drip_headers, _drip_body], ids=["header-phase", "body-phase"])
@pytest.mark.parametrize("route", ["openrouter", "openai"])
def test_a_dripping_vendor_is_cut_at_the_total_deadline(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                                        behave: object, route: str) -> None:
    """The real transport against a loopback server standing in for the vendor's fixed URL: one byte every 0.2 s never
    trips a read timeout, so only the guard's watchdog can end the headers or the body."""
    def dial(address, timeout, **kwargs):  # noqa: ANN001, ANN003, ANN202
        assert address[0] == "127.0.0.1"
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout if isinstance(timeout, (int, float)) else None)
        _REAL_CONNECT(sock, address)
        return sock

    monkeypatch.setattr(socket.socket, "connect", _REAL_CONNECT)  # loopback only: ``dial`` asserts it
    monkeypatch.setattr(requests.sessions.Session, "request", _REAL_REQUEST)
    monkeypatch.setattr(ml.custom, "_connect", dial)
    server = LoopbackServer(behave)
    try:
        monkeypatch.setitem(ml.FIXED_URLS, route, server.base + "/models")
        monkeypatch.setattr(ml, "GET", requests.get)  # not replaced: the pinned session is used
        monkeypatch.setattr(ml, "LIST_TIMEOUT", 1.0)
        started = time.monotonic()
        result = ml.refresh([route])[route]
        took = time.monotonic() - started
    finally:
        server.close()
    assert result == {"source": "failed", "shown": 0, "total": 0, "error": "timed out"}
    assert 0.9 <= took < 2.0, took


def test_a_vendor_host_that_resolves_privately_is_not_asked(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ml, "RESOLVER", lambda host: ["10.0.0.5"])
    result = ml.refresh(["openai"])["openai"]
    assert result["source"] == "failed" and "private network" in result["error"] and lab.get.calls == []


def test_ids_are_filtered_in_a_refresh(lab: SimpleNamespace) -> None:
    items: list[object] = [{"id": f"model-{n}"} for n in range(600)] + [{"id": "bad id"}, {"id": "<x>"}, {"id": "model-1"}]
    lab.get.replies[OPENROUTER_URL] = Reply(body=_body(items))
    result = ml.refresh(["openrouter"])["openrouter"]
    assert result == {"source": "detected", "shown": 500, "total": 600, "error": None}


# ---- what may reach out: codex only when switched on and acknowledged, a provider only while switched on --------------


@pytest.mark.parametrize("enabled, acked", [(False, True), (True, False), (False, False), (None, True)],
                         ids=["switched-off", "no-ack", "neither", "never-set"])
def test_codex_asks_nothing_over_the_network_until_on_and_acknowledged(lab: SimpleNamespace, enabled: bool | None,
                                                                       acked: bool) -> None:
    store.save_settings(store.ModelSettings({} if enabled is None else {"codex": enabled}, (), None, False), lab.settings)
    if not acked:
        acks.forget_ack("codex", lab.acks)
    lab.runner.results = [RunResult(0, _debug_models(), False)]
    assert ml.refresh(["codex"])["codex"] == {"source": "bundled", "shown": 12, "total": 12, "error": None}
    (argv, *_), = lab.runner.calls
    assert argv == [*launch_argv(lab.codex), "debug", "models", "--bundled"]
    # the offline list failing does not fall back to the network one
    lab.runner.calls.clear()
    lab.runner.results = [RunResult(1, b"", False), RunResult(0, _debug_models(), False)]
    assert ml.refresh(["codex"])["codex"]["source"] == "failed"
    assert [call[0][-1] for call in lab.runner.calls] == ["--bundled"]


def test_an_old_acknowledgement_does_not_let_codex_reach_out(lab: SimpleNamespace) -> None:
    lab.acks.write_text(json.dumps({"codex": {"version": "codex-2020-01-01"}}), encoding="utf-8")
    lab.runner.results = [RunResult(0, _debug_models(), False)]
    assert ml.refresh(["codex"])["codex"]["source"] == "bundled"
    assert [call[0][-1] for call in lab.runner.calls] == ["--bundled"]


@pytest.mark.parametrize("route", ["openai", "nvidia"])
def test_a_switched_off_provider_is_not_sent_its_key(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                                     route: str) -> None:
    monkeypatch.setattr(ml, "ENVIRON", {"OPENAI_API_KEY": "sk-from-process-9", "NVIDIA_API_KEY": "nvapi-from-process-9"})
    store.save_settings(store.ModelSettings({route: False}, (), None, False), lab.settings)
    assert ml.refresh([route])[route] == {"source": "skipped", "shown": 0, "total": 0, "error": "it is switched off"}
    assert lab.get.calls == [] and not lab.cache.exists()


def test_a_switched_off_openrouter_list_is_public_and_still_read(lab: SimpleNamespace) -> None:
    store.save_settings(store.ModelSettings({"openrouter": False}, (), None, False), lab.settings)
    lab.get.replies[OPENROUTER_URL] = Reply(body=_routes("a/b"))
    assert ml.refresh(["openrouter"])["openrouter"]["source"] == "detected"
    assert "authorization" not in _headers(lab.get.calls[0][1])


# ---- a failed fetch is tried again after an hour ---------------------------------------------------------------------


def test_a_record_with_an_error_is_stale_after_an_hour() -> None:
    now = time.time()

    def record(age: float, error: str | None) -> dict[str, object]:
        return {"at": ml.now_iso(now - age), "error": error}

    assert ml.ERROR_STALE_SECONDS == 3_600
    assert ml.stale(record(3_500, "timed out"), now) is False
    assert ml.stale(record(3_700, "timed out"), now) is True
    assert ml.stale(record(3_700, None), now) is False


# ---- the routes are refreshed side by side ---------------------------------------------------------------------------


def test_routes_are_refreshed_side_by_side(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    barrier = threading.Barrier(3, timeout=5)

    def slow(route: str, *_: object) -> dict[str, object]:
        barrier.wait()  # only passes when all three are running at once
        return {"source": "detected", "shown": 0, "total": 0, "error": None}

    monkeypatch.setattr(ml, "_refresh_route", slow)
    assert list(ml.refresh(["openrouter", "openai", "nvidia"])) == ["openrouter", "openai", "nvidia"]


def test_lists_saved_at_the_same_moment_are_all_kept(tmp_path: Path) -> None:
    routes = ["openrouter", "openai", "nvidia", *[f"custom:c{n}" for n in range(9)]]
    path = tmp_path / "m.json"
    record = {"at": "2026-12-25T09:00:00+00:00", "source": "detected", "scope": "", "error": None,
              "models": [{"id": "a", "group": "chat"}]}
    threads = [threading.Thread(target=ml.save_list, args=(route, record, path)) for route in routes]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(ml.load_lists(path)) == sorted(routes)


def test_the_cache_is_only_read_under_the_save_lock(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed route reads the cache again to count its older list. On Windows a file that is open for reading cannot be
    replaced, so that read must not overlap another route's save."""
    real = ml.load_lists
    locked: list[bool] = []

    def load(path: Path) -> dict:
        locked.append(ml._SAVE_LOCK.locked())  # one route, so only this thread can be holding it
        return real(path)

    monkeypatch.setattr(ml, "load_lists", load)
    lab.get.replies[OPENAI_URL] = Reply(500, b"x")
    ml.refresh(["openai"])
    assert locked == [True, True]  # the save, then the count
