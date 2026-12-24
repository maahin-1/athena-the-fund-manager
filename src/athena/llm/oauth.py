"""OpenRouter's OAuth PKCE sign-in, Python side: make the state and the verifier, keep them owner-only for ten minutes,
exchange the code and store the key.

OpenRouter's public page (https://openrouter.ai/docs/guides/overview/auth/oauth), read 2026-12-24:
  * sign-in:  ``https://openrouter.ai/auth?callback_url=<url>&code_challenge=<b64url(sha256(verifier))>&code_challenge_method=S256``
  * exchange: ``POST https://openrouter.ai/api/v1/auth/keys``, ``Content-Type: application/json``, body
    ``{"code", "code_verifier", "code_challenge_method": "S256"}``; the reply holds the key as ``key``.
  * callbacks: "localhost" on any port is documented (for example ``http://localhost:51423/callback``); the page does not
    mention 127.0.0.1. ``start`` therefore accepts a base of ``http://127.0.0.1:<port>`` or ``http://localhost:<port>``
    and the caller picks the one OpenRouter takes.

The key is never logged, printed, put in a URL or returned: ``finish`` writes it to the key store and returns nothing. Every
``OAuthError`` message is fixed text; nothing from the exchange (an error body may echo a key) or from the arguments is repeated.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode

from athena.contracts import AthenaError
from athena.llm import store
from athena.llm.envfile import PROJECT_ROOT
from athena.llm.store import KEYS_PATH

AUTH_URL = "https://openrouter.ai/auth"
EXCHANGE_URL = "https://openrouter.ai/api/v1/auth/keys"
PENDING_PATH = PROJECT_ROOT / ".athena" / "oauth_pending.json"
TTL_SECONDS = 600
EXCHANGE_SECONDS = 10
REPLY_MAX = 65536
CALLBACK_PATH = "/oauth/openrouter/callback/"
KEY_NAME = "OPENROUTER_API_KEY"
CLAIM_ATTEMPTS = 8
CLAIM_RETRY_SECONDS = 0.02
_replace = os.replace  # seams: tests swap these so no test sleeps or needs a real sharing violation
_sleep = time.sleep

_BASE = re.compile(r"(?:127\.0\.0\.1|localhost):([1-9]\d{0,4})")
_CODE = re.compile(r"[A-Za-z0-9._~\-]{1,256}")  # the terminal's ``oauth_code_ok``: 1 to 256 of A-Za-z0-9 . _ ~ -
STATE_RE = re.compile(r"[0-9a-f]{64}")  # the terminal's ``oauth_state_ok``: 64 lowercase hex characters
BASE_RULE = "http://127.0.0.1:<port> or http://localhost:<port>"
Poster = Callable[[str, bytes, float], bytes]


class OAuthError(AthenaError):
    """The sign-in failed. The message is fixed text."""


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _clear_stale_claims(path: Path, now: float) -> None:
    """Delete ``<pending>.claimed-*`` files older than the flow's life: what a kill between the rename and the delete leaves."""
    try:
        for leftover in path.parent.glob(f"{path.name}.claimed-*"):
            try:
                if now - leftover.stat().st_mtime > TTL_SECONDS:
                    leftover.unlink(missing_ok=True)
            except OSError:
                continue
    except OSError:
        return


def start(callback_base: str, *, path: Path = PENDING_PATH, now: Callable[[], float] = time.time) -> str:
    """Begin a sign-in: the OpenRouter URL to open. A new start replaces any flow still pending."""
    match = _BASE.fullmatch(callback_base.removeprefix("http://")) if callback_base.startswith("http://") else None
    if match is None or int(match.group(1)) > 65535:
        raise ValueError(f"the callback base must be {BASE_RULE}")
    _clear_stale_claims(Path(path), now())
    state, verifier = secrets.token_hex(32), secrets.token_urlsafe(48)  # the state is 64 lowercase hex, the shape the terminal's callback route accepts
    store.write_private(Path(path), {"state": state, "verifier": verifier, "created": now()})
    query = urlencode(
        {
            "callback_url": callback_base + CALLBACK_PATH + state,
            "code_challenge": _b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
            "code_challenge_method": "S256",
        }
    )
    return f"{AUTH_URL}?{query}"


def _read_pending(path: Path) -> tuple[str, str, float]:
    """``(state, verifier, created)`` from a pending file; fixed text when there is none or it is not one."""
    try:
        for attempt in range(CLAIM_ATTEMPTS):
            try:
                text = Path(path).read_text(encoding="utf-8")
                break
            except PermissionError:  # Windows: another thread's rename of the same name can deny a read for a moment
                if attempt + 1 == CLAIM_ATTEMPTS:
                    raise
                _sleep(CLAIM_RETRY_SECONDS)
        data = json.loads(text)
        saved, verifier, created = data["state"], data["verifier"], float(data["created"])
        if not (isinstance(saved, str) and isinstance(verifier, str)):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        raise OAuthError("no sign-in is waiting; start it again") from None
    return saved, verifier, created


def _discard(path: Path) -> None:
    """Delete a claimed file, retrying a momentary Windows denial; a file that will not go is left for ``_clear_stale_claims``."""
    for attempt in range(CLAIM_ATTEMPTS):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt + 1 < CLAIM_ATTEMPTS:
                _sleep(CLAIM_RETRY_SECONDS)
        except OSError:
            return


def _same(saved: str, state: str) -> bool:
    """Whether the two states are equal; a lone surrogate in either is just a different state, never an exception."""
    return hmac.compare_digest(saved.encode("utf-8", "surrogatepass"), state.encode("utf-8", "surrogatepass"))


def _take_pending(path: Path, state: str, now: float) -> str:
    """The verifier of the pending flow for ``state``. The flow is claimed with one rename before it is used, so that of two
    finishes at once only one gets it, and it works once."""
    saved, _, _ = _read_pending(path)
    if not _same(saved, state):  # a request with the wrong state leaves the waiting flow alone
        raise OAuthError("this sign-in does not match the one that was started")
    claimed = Path(path).with_name(f"{Path(path).name}.claimed-{secrets.token_hex(8)}")
    for attempt in range(CLAIM_ATTEMPTS):
        try:
            _replace(path, claimed)
            break
        except FileNotFoundError:
            raise OAuthError("no sign-in is waiting; start it again") from None  # another finish got it first
        except PermissionError:  # Windows: a sharing violation while another thread renames or reads the file
            if attempt + 1 == CLAIM_ATTEMPTS:
                raise OAuthError("no sign-in is waiting; start it again") from None  # nothing consumed; the file stays
            _sleep(CLAIM_RETRY_SECONDS)
        except OSError:
            raise OAuthError("no sign-in is waiting; start it again") from None
    try:
        saved, verifier, created = _read_pending(claimed)
    finally:
        _discard(claimed)
    if not _same(saved, state):
        raise OAuthError("this sign-in does not match the one that was started")
    if not 0 <= now - created <= TTL_SECONDS:
        raise OAuthError("the sign-in took too long; start it again")
    return verifier


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # a redirect is an error, never followed
        return None


def _post(url: str, body: bytes, timeout: float) -> bytes:
    """POST JSON and return at most ``REPLY_MAX`` bytes; redirects are refused."""
    request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(_NoRedirect())
    with opener.open(request, timeout=timeout) as reply:
        data = reply.read(REPLY_MAX + 1)
    if len(data) > REPLY_MAX:
        raise ValueError("reply too long")
    return data


def finish(
    state: str,
    code: str,
    *,
    path: Path = PENDING_PATH,
    keys_path: Path = KEYS_PATH,
    now: Callable[[], float] = time.time,
    post: Poster | None = None,
) -> None:
    """Exchange ``code`` and store the key. Raises ``OAuthError`` with fixed text; a flow is used once, failed or not."""
    if not isinstance(code, str) or not _CODE.fullmatch(code):  # checked first: a malformed request does not use up the flow
        raise OAuthError("the sign-in code is not valid")
    verifier = _take_pending(path, state, now())
    body = json.dumps({"code": code, "code_verifier": verifier, "code_challenge_method": "S256"}).encode("utf-8")
    try:
        reply = (post or _post)(EXCHANGE_URL, body, EXCHANGE_SECONDS)
    except Exception:  # an error from the transport may quote the reply, which may hold the key
        raise OAuthError("OpenRouter did not accept the sign-in") from None
    try:
        key = json.loads(reply)["key"]
        if not isinstance(key, str):
            raise TypeError
        key = store.key_value(KEY_NAME, key)
    except (ValueError, KeyError, TypeError):
        raise OAuthError("OpenRouter's reply held no usable key") from None
    try:
        store.set_key(KEY_NAME, key, Path(keys_path))
    except (ValueError, OSError):
        raise OAuthError("the key could not be saved") from None
