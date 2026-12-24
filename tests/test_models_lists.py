"""Parsing, grouping and the cache file of the detected model lists. No network, no model call: bodies are fixtures."""
from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path

import pytest

from athena.llm import models_lists as ml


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
