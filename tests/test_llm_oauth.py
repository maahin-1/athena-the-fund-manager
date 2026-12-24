"""OpenRouter OAuth PKCE: the pending flow, the exchange and the stored key. A fake transport; no network."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest

from athena import terminal_models
from athena.llm import oauth, store

BASE = "http://127.0.0.1:8123"
FAKE_KEY = "sk-or-v1-FAKEKEY1234567890"


REAL_POST = oauth._post  # the redirect test needs the real poster; every other test gets one that fails when called


@pytest.fixture(autouse=True)
def no_real_openrouter_call(monkeypatch):
    def unfaked(*args, **kwargs):
        pytest.fail("unfaked OpenRouter call")

    monkeypatch.setattr(oauth, "_post", unfaked)


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Clock:
    def __init__(self, value: float = 1000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value


def fake_post(reply: bytes, calls: list):
    def post(url: str, body: bytes, timeout: float) -> bytes:
        calls.append((url, json.loads(body), timeout))
        return reply

    return post


def parts(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def pending(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "pending.json", tmp_path / "keys.json"


def test_start_builds_the_auth_url_with_an_s256_challenge_and_the_callback(paths):
    pend, _ = paths
    url = oauth.start(BASE, path=pend)
    assert url.startswith(oauth.AUTH_URL + "?")
    query, data = parts(url), pending(pend)
    assert query["callback_url"] == BASE + oauth.CALLBACK_PATH + data["state"]
    assert query["code_challenge"] == b64url(hashlib.sha256(data["verifier"].encode()).digest())
    assert query["code_challenge_method"] == "S256"
    assert data["verifier"] not in url


@pytest.mark.parametrize(
    "base",
    ["http://evil.test:1", "https://127.0.0.1:8700", "http://127.0.0.1:0", "http://127.0.0.1:70000", "http://127.0.0.1:8700/x", "http://127.0.0.1"],
)
def test_start_refuses_a_base_that_is_not_loopback_on_a_port(paths, base):
    with pytest.raises(ValueError):
        oauth.start(base, path=paths[0])
    assert not paths[0].exists()


def test_a_new_start_replaces_the_pending_flow(paths):
    pend, keys = paths
    oauth.start(BASE, path=pend)
    first = pending(pend)
    oauth.start(BASE, path=pend)
    assert pending(pend)["state"] != first["state"]
    calls: list = []
    with pytest.raises(oauth.OAuthError):
        oauth.finish(first["state"], "c", path=pend, keys_path=keys, post=fake_post(b"{}", calls))
    assert calls == []


def _flow(paths, clock=None, reply=None, calls=None):
    pend, keys = paths
    clock = clock or Clock()
    oauth.start(BASE, path=pend, now=clock)
    state = pending(pend)["state"]
    reply = json.dumps({"key": FAKE_KEY}).encode() if reply is None else reply
    calls = [] if calls is None else calls
    return state, clock, fake_post(reply, calls), calls


def test_finish_posts_code_and_verifier_and_stores_the_key(paths):
    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    verifier = pending(pend)["verifier"]
    oauth.finish(state, "the-code", path=pend, keys_path=keys, now=clock, post=post)
    assert calls == [(oauth.EXCHANGE_URL, {"code": "the-code", "code_verifier": verifier, "code_challenge_method": "S256"}, oauth.EXCHANGE_SECONDS)]
    assert store.load_stored_keys(keys)["OPENROUTER_API_KEY"] == FAKE_KEY


def test_a_wrong_state_posts_nothing_and_stores_nothing(paths):
    pend, keys = paths
    _, clock, post, calls = _flow(paths)
    with pytest.raises(oauth.OAuthError):
        oauth.finish("wrong", "c", path=pend, keys_path=keys, now=clock, post=post)
    assert calls == [] and not keys.exists()


def test_a_state_with_a_lone_surrogate_is_a_refusal_not_a_crash(paths):
    pend, keys = paths
    _, clock, post, calls = _flow(paths)
    with pytest.raises(oauth.OAuthError):
        oauth.finish("bad\ud800state", "c", path=pend, keys_path=keys, now=clock, post=post)
    assert calls == [] and not keys.exists() and pend.exists()  # the waiting flow is left alone


@pytest.mark.parametrize("code", ["", "x" * 257, "a b", "a/b", "a\nb", "a\ud800b", "caf\u00e9", "a;b"])
def test_a_code_that_is_too_long_or_not_url_safe_is_refused_before_the_flow_is_used(paths, code):
    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    with pytest.raises(oauth.OAuthError) as caught:
        oauth.finish(state, code, path=pend, keys_path=keys, now=clock, post=post)
    assert str(caught.value) == "the sign-in code is not valid" and calls == [] and pend.exists()


def test_a_code_of_the_longest_url_safe_form_is_accepted(paths):
    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    oauth.finish(state, "aZ09._~-" * 32, path=pend, keys_path=keys, now=clock, post=post)
    assert len(calls) == 1


def test_two_finishes_at_once_use_the_flow_once(paths, monkeypatch):
    import threading

    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    gate = threading.Barrier(2)
    real_read = oauth._read_pending

    def meet_after_reading(path):
        found = real_read(path)
        if path == pend:  # both threads have read the waiting flow before either has claimed it
            try:
                gate.wait(timeout=5)
            except threading.BrokenBarrierError:
                pass
        return found

    monkeypatch.setattr(oauth, "_read_pending", meet_after_reading)
    outcomes: list[str] = []

    def attempt():
        try:
            oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
            outcomes.append("used")
        except oauth.OAuthError:
            outcomes.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(outcomes) == ["refused", "used"] and len(calls) == 1
    assert not pend.exists() and not list(pend.parent.glob("pending.json.claimed-*"))


def _race_two_finishes(paths, monkeypatch):
    import threading

    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    gate = threading.Barrier(2)
    real_read = oauth._read_pending

    def meet_after_reading(path):
        found = real_read(path)
        if path == pend:
            try:
                gate.wait(timeout=5)
            except threading.BrokenBarrierError:
                pass
        return found

    monkeypatch.setattr(oauth, "_read_pending", meet_after_reading)
    outcomes: list[str] = []

    def attempt():
        try:
            oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
            outcomes.append("used")
        except oauth.OAuthError:
            outcomes.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    return outcomes, calls


def test_the_two_finishes_race_gives_exactly_one_winner_every_round(paths, monkeypatch, tmp_path):
    for round_no in range(25):
        round_paths = (tmp_path / f"p{round_no}.json", tmp_path / f"k{round_no}.json")
        outcomes, calls = _race_two_finishes(round_paths, monkeypatch)
        assert sorted(outcomes) == ["refused", "used"], f"round {round_no}: {outcomes}"
        assert len(calls) == 1


def test_a_sharing_violation_is_retried_and_one_finish_still_wins(paths, monkeypatch):
    import threading

    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    slept: list[float] = []
    monkeypatch.setattr(oauth, "_sleep", slept.append)
    real_replace = os.replace
    lock = threading.Lock()
    denied = {"n": 0}

    def flaky_replace(src, dst):
        with lock:  # the first caller is denied twice, then works; the second finds the file gone
            if denied["n"] < 2:
                denied["n"] += 1
                raise PermissionError("sharing violation")
            return real_replace(src, dst)

    monkeypatch.setattr(oauth, "_replace", flaky_replace)
    oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
    assert len(calls) == 1 and len(slept) == 2 and not pend.exists()
    with pytest.raises(oauth.OAuthError) as caught:  # the other caller: the file is gone
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
    assert str(caught.value) == "no sign-in is waiting; start it again" and len(calls) == 1


def test_a_caller_denied_then_told_the_file_is_gone_is_refused_with_fixed_text(paths, monkeypatch):
    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    monkeypatch.setattr(oauth, "_sleep", lambda s: None)
    answers = iter([PermissionError("busy"), FileNotFoundError("gone")])

    def replace(src, dst):
        raise next(answers)

    monkeypatch.setattr(oauth, "_replace", replace)
    with pytest.raises(oauth.OAuthError) as caught:
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
    assert str(caught.value) == "no sign-in is waiting; start it again" and calls == []


def test_a_persistent_sharing_violation_refuses_and_leaves_the_pending_file(paths, monkeypatch):
    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    slept: list[float] = []
    attempts: list[int] = []
    monkeypatch.setattr(oauth, "_sleep", slept.append)

    def replace(src, dst):
        attempts.append(1)
        raise PermissionError("sharing violation")

    monkeypatch.setattr(oauth, "_replace", replace)
    with pytest.raises(oauth.OAuthError) as caught:
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
    assert str(caught.value) == "no sign-in is waiting; start it again"
    assert len(attempts) == oauth.CLAIM_ATTEMPTS and len(slept) == oauth.CLAIM_ATTEMPTS - 1
    assert calls == [] and pend.exists() and not keys.exists()


def test_a_momentary_denial_reading_the_claimed_file_is_retried(paths, monkeypatch):
    from pathlib import Path

    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    slept: list[float] = []
    monkeypatch.setattr(oauth, "_sleep", slept.append)
    real_read_text = Path.read_text
    denied = {"n": 0}

    def read_text(self, *args, **kwargs):
        if ".claimed-" in self.name and denied["n"] < 2:
            denied["n"] += 1
            raise PermissionError("sharing violation")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
    assert len(calls) == 1 and len(slept) == 2 and denied["n"] == 2


def test_the_state_is_64_lowercase_hex(paths):
    import re

    for _ in range(20):
        oauth.start(BASE, path=paths[0])
        assert re.fullmatch(r"^[0-9a-f]{64}$", pending(paths[0])["state"])
    assert oauth.STATE_RE.pattern == "[0-9a-f]{64}"


def _rust_function(source: str, name: str) -> str:
    start = source.index(f"pub fn {name}(")
    return source[start:source.index("\n}\n", start)]


def test_the_state_and_code_shapes_match_what_the_terminal_server_accepts():
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "terminal" / "src" / "server.rs").read_text(encoding="utf-8")
    state = _rust_function(source, "oauth_state_ok")
    length = re.search(r"state\.len\(\)\s*==\s*(\d+)", state)
    assert length, "oauth_state_ok no longer checks an exact length: update this test and oauth.STATE_RE together"
    assert "is_ascii_digit" in state and "b'a'..=b'f'" in state and "b'A'" not in state, "the state charset changed in server.rs"
    assert oauth.STATE_RE.pattern == f"[0-9a-f]{{{length.group(1)}}}"

    code = _rust_function(source, "oauth_code_ok")
    span = re.search(r"\((\d+)\.\.=(\d+)\)\.contains\(&code\.len\(\)\)", code)
    assert span, "oauth_code_ok no longer checks a length range: update this test and oauth._CODE together"
    assert "is_ascii_alphanumeric" in code
    extra = re.search(r"matches!\(b,\s*([^)]*)\)", code)
    assert extra, "oauth_code_ok no longer lists its extra characters"
    marks = re.findall(r"b'(.)'", extra.group(1))
    assert sorted(marks) == sorted([".", "_", "~", "-"]), marks
    assert oauth._CODE.pattern == f"[A-Za-z0-9._~\\-]{{{span.group(1)},{span.group(2)}}}"


def test_a_stale_claimed_file_is_cleaned_when_a_new_sign_in_starts(paths):
    import time

    pend, _ = paths
    old = pend.with_name(pend.name + ".claimed-dead")
    fresh = pend.with_name(pend.name + ".claimed-live")
    old.write_text("{}", encoding="utf-8")
    fresh.write_text("{}", encoding="utf-8")
    os.utime(old, (time.time() - oauth.TTL_SECONDS - 60,) * 2)
    oauth.start(BASE, path=pend)
    assert not old.exists() and fresh.exists()


def test_the_start_error_names_both_loopback_hosts(paths):
    with pytest.raises(ValueError, match=r"http://127\.0\.0\.1:<port> or http://localhost:<port>"):
        oauth.start("http://evil.test:1", path=paths[0])


def test_a_flow_older_than_ten_minutes_is_refused(paths):
    pend, keys = paths
    state, clock, post, calls = _flow(paths)
    clock.value += oauth.TTL_SECONDS + 1
    with pytest.raises(oauth.OAuthError):
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
    assert calls == [] and not keys.exists()


def test_the_flow_is_single_use_even_after_a_failed_exchange(paths):
    pend, keys = paths
    state, clock, _, _ = _flow(paths)

    def boom(url, body, timeout):
        raise OSError("down")

    with pytest.raises(oauth.OAuthError):
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=boom)
    calls: list = []
    with pytest.raises(oauth.OAuthError):
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=fake_post(b"{}", calls))
    assert calls == []


def test_an_exchange_failure_never_repeats_the_reply(paths):
    pend, keys = paths
    state, clock, _, _ = _flow(paths)

    def boom(url, body, timeout):
        raise urllib.error.HTTPError(url, 400, "bad", {}, __import__("io").BytesIO(b'{"key":"sk-or-v1-LEAKLEAK"}'))

    with pytest.raises(oauth.OAuthError) as caught:
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=boom)
    assert "LEAK" not in str(caught.value) and "LEAK" not in repr(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.mark.parametrize(
    "reply",
    [b"{}", b'{"key": "sk-or-\xe2\x82\xb9x"}', b'{"key": "sk or v1"}', b"not json", b'{"key": 5}'],
    ids=["missing", "non-ascii", "space", "not-json", "not-text"],
)
def test_a_reply_without_a_usable_key_is_refused(paths, reply):
    pend, keys = paths
    state, clock, post, _ = _flow(paths, reply=reply)
    with pytest.raises(oauth.OAuthError):
        oauth.finish(state, "c", path=pend, keys_path=keys, now=clock, post=post)
    assert not keys.exists()


def test_no_output_holds_the_key_or_the_verifier(paths, monkeypatch, capsys, caplog):
    pend, keys = paths
    monkeypatch.setattr(oauth, "PENDING_PATH", pend)
    monkeypatch.setattr(terminal_models, "KEYS_PATH", keys)
    monkeypatch.setattr(oauth, "_post", fake_post(json.dumps({"key": FAKE_KEY}).encode(), []))
    caplog.set_level(logging.DEBUG)
    assert terminal_models.oauth_start([BASE]) == 0
    first = capsys.readouterr().out
    data = pending(pend)
    assert terminal_models.oauth_finish([data["state"], "the-code"]) == 0
    second = capsys.readouterr().out
    assert json.loads(second)["data"] == {"provider": "openrouter", "key": "set"}
    everything = first + second + caplog.text
    assert FAKE_KEY not in everything and data["verifier"] not in everything and "the-code" not in everything


def test_the_real_poster_refuses_redirects(monkeypatch):
    seen = {}

    class Opener:
        def open(self, request, timeout=None):
            raise OSError("no network")

    def build(*handlers):
        seen["handlers"] = handlers
        return Opener()

    monkeypatch.setattr(oauth, "_post", REAL_POST)
    monkeypatch.setattr(urllib.request, "build_opener", build)
    with pytest.raises(Exception):
        oauth._post(oauth.EXCHANGE_URL, b"{}", 1)
    redirect = [h for h in seen["handlers"] if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert redirect and redirect[0].redirect_request(None, None, 302, "", {}, "http://x/") is None


@pytest.mark.skipif(sys.platform == "win32", reason="no owner-only mode on Windows")
def test_the_pending_file_is_owner_only_where_the_os_has_that(paths):
    oauth.start(BASE, path=paths[0])
    assert os.stat(paths[0]).st_mode & 0o077 == 0
