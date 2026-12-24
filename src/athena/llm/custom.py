"""Rules for a custom OpenAI-compatible connection (design section 3.6) and the guarded transport that sends to it.

Every refusal text is fixed (design section 6): none holds any part of the value it refused, because a base URL may carry
a key typed into the wrong field. The checks here are the authoritative ones; the Rust side checks only shape.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError
from urllib3.util.connection import create_connection

from athena.llm.agent_client import AGENTS, MODEL_ID
from athena.llm.errors import ProviderError
from athena.llm.store import PROVIDER_NAMES

CUSTOM_ID_MAX = 24
LABEL_MAX = 40
BASE_URL_MAX = 200
MODELS_MAX = 8
CONNECTIONS_MAX = 4

RESERVED_NAMES: frozenset[str] = frozenset(PROVIDER_NAMES) | frozenset(AGENTS)

_ID = re.compile(r"[a-z][a-z0-9-]{0,23}")
_LOCAL_HOSTS = ("127.0.0.1", "localhost")
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".intranet")

_MSG_SCHEME = "A base URL starts with https://, or http://127.0.0.1 or http://localhost for a program on this computer."
_MSG_CREDENTIALS = "A base URL cannot hold a user name, password, ?query or #fragment. Put the key in the key field."
_MSG_PRIVATE = "This address is on a private network. Use this computer (127.0.0.1 or localhost) or a public https address."
_MSG_IPV6 = "An IPv6 address cannot be used yet; use a host name."
_MSG_SHAPE = "A base URL is at most 200 ASCII characters with no spaces."
_MSG_ID = "A name is 1 to 24 lowercase letters, digits and -, starting with a letter."
_MSG_CLASH = "That name belongs to a built-in provider or coding agent."
_MSG_LABEL = "A label is 1 to 40 characters with no control characters."
_MSG_MODEL = "A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit."
_MSG_MODEL_COUNT = "A connection lists 1 to 8 model ids."
_MSG_PRIVATE_NOW = "This address now resolves to a private network; nothing was sent."
_MSG_UNRESOLVED = "This address could not be resolved; nothing was sent."
_MSG_REDIRECT = "answered with a redirect; Athena does not follow redirects, so nothing more was sent."
_MSG_TOO_LARGE = "the list was too large"
_MSG_TIMED_OUT = "timed out"
_MSG_UNREACHED = "could not be reached"
_MSG_OTHER_HOST = "was asked for an address that is not its own; nothing was sent."

LIST_BODY_MAX = 2_097_152  # a model list is at most 2 MiB
LIST_TIMEOUT = 15.0  # seconds, for the connection, each read and the whole answer
_LIST_CHUNK = 65_536


@dataclass(frozen=True)
class CustomConnection:
    id: str
    label: str
    base_url: str
    models: tuple[str, ...]


def check_id(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(_MSG_ID)
    if value in RESERVED_NAMES:
        raise ValueError(_MSG_CLASH)
    return value


def check_label(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError(_MSG_LABEL)
    label = value.strip()
    if not 1 <= len(label) <= LABEL_MAX or any(unicodedata.category(c).startswith("C") for c in label):
        raise ValueError(_MSG_LABEL)
    return label


def check_models(values: Sequence[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError(_MSG_MODEL_COUNT)
    for value in values:
        if not isinstance(value, str) or not MODEL_ID.fullmatch(value):
            raise ValueError(_MSG_MODEL)
    models = tuple(dict.fromkeys(values))
    if not 1 <= len(models) <= MODELS_MAX:
        raise ValueError(_MSG_MODEL_COUNT)
    return models


def key_name(conn_id: str) -> str:
    return "CUSTOM_" + conn_id.upper().replace("-", "_") + "_API_KEY"


def _host(base_url: str) -> str:
    try:
        return urlsplit(base_url).hostname or ""
    except ValueError:
        return ""


def is_local(base_url: str) -> bool:
    return _host(base_url) in _LOCAL_HOSTS


def check_base_url(value: str) -> str:
    """The URL without a trailing ``/``, or ``ValueError`` with a fixed text (design 3.6 rules 1 to 6 and 9)."""
    if (not isinstance(value, str) or not 1 <= len(value) <= BASE_URL_MAX or not value.isascii()
            or not value.isprintable() or any(c.isspace() for c in value) or "\\" in value):
        raise ValueError(_MSG_SHAPE)
    if "[" in value:
        raise ValueError(_MSG_IPV6)
    if any(c in value for c in "@?#"):
        raise ValueError(_MSG_CREDENTIALS)
    if value.startswith("https://"):
        secure = True
    elif value.startswith("http://"):
        secure = False
    else:
        raise ValueError(_MSG_SCHEME)
    try:
        parts = urlsplit(value)
        _ = parts.port  # a bad port raises here
    except ValueError:
        raise ValueError(_MSG_SHAPE) from None
    host = parts.hostname or ""
    if not host:
        raise ValueError(_MSG_SHAPE)
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        address = None
        try:  # a decimal, hex or octal spelling (2130706433, 0x7f000001, 0177.0.0.1, 127.1) that a name lookup turns into an address
            address = ipaddress.IPv4Address(socket.inet_ntoa(socket.inet_aton(host)))
        except (OSError, ValueError):
            pass
        if address is not None:
            if address.is_global and not (address.is_private or address.is_multicast or address.is_reserved):
                raise ValueError(_MSG_SHAPE)  # a public address is written as four numbers with dots
            host = ""  # the address checks below refuse it
    if address is not None:
        if host != "127.0.0.1" and (
            not address.is_global or address.is_private or address.is_loopback or address.is_link_local
            or address.is_multicast or address.is_reserved or address.is_unspecified
        ):
            raise ValueError(_MSG_PRIVATE)
    elif host.endswith(_PRIVATE_SUFFIXES):
        raise ValueError(_MSG_PRIVATE)
    if not secure and host not in _LOCAL_HOSTS:  # after the address checks, so a private address gets the private text
        raise ValueError(_MSG_SCHEME)
    return value.rstrip("/")


Resolver = Callable[[str], list[str]]


def default_resolver(host: str) -> list[str]:
    return sorted({str(info[4][0]) for info in socket.getaddrinfo(host, None)})


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


_NAT64 = (ipaddress.IPv6Network("64:ff9b::/96"), ipaddress.IPv6Network("64:ff9b:1::/48"))


def _is_nat64(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """A NAT64 address (the well-known prefix and the local-use one) carries an IPv4 address inside it, so on a network with NAT64 it can reach a private host; the guard does not use it."""
    return isinstance(address, ipaddress.IPv6Address) and any(address in network for network in _NAT64)


def _checked_addresses(host: str, resolver: Resolver) -> list[str]:
    """The addresses ``host`` resolves to now, every one of them allowed (all loopback for a local host, else all global).
    Raises a non-retryable ``ProviderError`` otherwise."""
    try:
        answers = resolver(host)
    except Exception:  # the resolver's own text may name the host; nothing of it is kept
        raise ProviderError(_MSG_UNRESOLVED, retryable=False) from None
    if not answers:
        raise ProviderError(_MSG_UNRESOLVED, retryable=False)
    parsed = [_address(a) for a in answers]
    if any(a is None for a in parsed):
        raise ProviderError(_MSG_PRIVATE_NOW, retryable=False)
    if host in _LOCAL_HOSTS:
        ok = all(a.is_loopback for a in parsed)  # type: ignore[union-attr]
    else:
        ok = all(a.is_global and not a.is_reserved and not _is_nat64(a) for a in parsed)  # type: ignore[union-attr]
    if not ok:
        raise ProviderError(_MSG_PRIVATE_NOW, retryable=False)
    return [a.split("%", 1)[0] for a in answers]


_connect = create_connection  # the one place a socket is opened; tests replace it


def _pinned_connection(base: type, addresses: Sequence[str]) -> type:
    """``base`` (urllib3's HTTP or HTTPS connection) with its socket opened to one of the checked ``addresses`` only,
    never to a name looked up again. ``self.host`` stays the host name, so the Host header, the TLS server name and the
    certificate check still use it. The peer of the connected socket must be one of the checked addresses."""
    allowed = {_address(a) for a in addresses}

    class Pinned(base):  # type: ignore[valid-type, misc]
        def _new_conn(self) -> Any:
            for ip in addresses:
                try:
                    sock = _connect((ip, self.port), self.timeout, source_address=self.source_address,
                                    socket_options=self.socket_options)
                except OSError:
                    continue
                if _address(str(sock.getpeername()[0])) in allowed:
                    return sock
                sock.close()
            raise NewConnectionError(self, "no checked address could be reached")

    return Pinned


class _PinnedAdapter(HTTPAdapter):
    def __init__(self, addresses: Sequence[str]):
        self._addresses = tuple(addresses)
        super().__init__()

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        http = type("PinnedHTTPPool", (HTTPConnectionPool,), {
            "ConnectionCls": _pinned_connection(HTTPConnection, self._addresses)})
        https = type("PinnedHTTPSPool", (HTTPSConnectionPool,), {
            "ConnectionCls": _pinned_connection(HTTPSConnection, self._addresses)})
        self.poolmanager.pool_classes_by_scheme = {"http": http, "https": https}


def pinned_session(addresses: Sequence[str]) -> requests.Session:
    """A session that reads no proxy variable and no ``.netrc`` (``trust_env`` off, no proxies) and dials only the
    checked ``addresses``. Redirects are refused by the caller."""
    session = requests.Session()
    session.trust_env = False
    session.proxies = {}
    adapter = _PinnedAdapter(addresses)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _pinned_sender(addresses: Sequence[str]) -> Callable[..., Any]:
    def send(url: str, **kwargs: Any) -> Any:
        kwargs.pop("proxies", None)
        kwargs.pop("auth", None)
        with pinned_session(addresses) as session:
            return session.post(url, **kwargs)

    return send


def guarded_post(
    base_url: str,
    resolver: Resolver = default_resolver,
    post: Callable[..., Any] | None = None,
    label: str = "This connection",
) -> Callable[..., Any]:
    """A ``post`` that resolves the host once, checks every address (design 3.6 rule 7), never follows a redirect
    (rule 8), and raises a non-retryable ``ProviderError`` for either.

    With no ``post`` given, the request goes through ``pinned_session``: no environment proxy, no ``.netrc``, and the
    socket is opened to the checked addresses only (first that connects, peer verified), with the host name kept for
    the Host header, SNI and certificate check. A DNS name that answers a public address first and a private one
    second is therefore not dialled at the private one. Not covered: an injected ``post`` is used as given, with no
    pinning (tests only); a response body is read from the pinned socket only, so nothing further is resolved."""
    host = _host(base_url)

    def guarded(url: str, **kwargs: Any) -> Any:
        addresses = _checked_addresses(host, resolver)
        sender = post if post is not None else _pinned_sender(addresses)
        kwargs["allow_redirects"] = False
        response = sender(url, **kwargs)
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 300 <= status < 400:
            raise ProviderError(f"{label} {_MSG_REDIRECT}", status=status, retryable=False)
        return response

    return guarded


def _refuse_redirect(response: Any, label: str) -> None:
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and 300 <= status < 400:
        raise ProviderError(f"{label} {_MSG_REDIRECT}".strip(), status=status, retryable=False)


@dataclass(frozen=True)
class GuardedReply:
    """What ``guarded_get`` hands back: the status and the body, read up to ``LIST_BODY_MAX`` and only for a 2xx
    answer. A non-success body is never read, so nothing a server wrote into an error page can travel on."""

    status_code: int
    body: bytes


def _same_origin(url: str, base_url: str) -> bool:
    try:
        wanted, own = urlsplit(url), urlsplit(base_url)
        return (wanted.scheme == own.scheme and wanted.netloc.lower() == own.netloc.lower() and "@" not in wanted.netloc
                and wanted.port == own.port)
    except ValueError:
        return False


def _close(response: Any) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - closing must never replace the real outcome
            pass


def _read_capped(response: Any, label: str, deadline: float) -> GuardedReply:
    """The status, and for a 2xx answer the body in chunks until the end, ``LIST_BODY_MAX`` or ``deadline``."""
    _refuse_redirect(response, label)
    status = getattr(response, "status_code", None)
    if not isinstance(status, int):
        raise ProviderError(f"{label} {_MSG_UNREACHED}".strip(), retryable=False)
    if not 200 <= status < 300:
        return GuardedReply(status, b"")
    body = bytearray()
    for chunk in response.iter_content(_LIST_CHUNK):
        body += chunk
        if len(body) > LIST_BODY_MAX:
            raise ProviderError(f"{label} {_MSG_TOO_LARGE}".strip(), retryable=False)
        if time.monotonic() > deadline:
            raise ProviderError(f"{label} {_MSG_TIMED_OUT}".strip(), retryable=False, timed_out=True)
    return GuardedReply(status, bytes(body))


def guarded_get(
    base_url: str,
    resolver: Resolver = default_resolver,
    *,
    get: Callable[..., Any] | None = None,
    label: str = "",
) -> Callable[..., GuardedReply]:
    """A ``get`` for a model list: the same address checks as ``guarded_post`` (``_checked_addresses`` on a fresh
    resolution, every address allowed), the same pinned session when no ``get`` is injected (``trust_env`` off, no
    proxy, no ``.netrc``, only the checked addresses dialled, peer verified), and redirects never followed.

    Beyond the POST: the URL must be the base URL's own scheme, host and port (so a key in the headers reaches only
    that origin); the request streams and the body is read in chunks, at most ``LIST_BODY_MAX`` and within
    ``LIST_TIMEOUT`` seconds in all; a non-2xx answer is returned with an empty body; and every failure is a
    non-retryable ``ProviderError`` with a fixed text that holds no part of the body, the URL, the key or the library's
    own message. An injected ``get`` is used as given, with no pinning (tests only)."""
    host = _host(base_url)
    prefix = label.strip()

    def fixed(text: str, **kwargs: Any) -> ProviderError:
        return ProviderError(f"{prefix} {text}".strip(), retryable=False, **kwargs)

    def guarded(url: str, **kwargs: Any) -> GuardedReply:
        if not _same_origin(url, base_url):
            raise fixed(_MSG_OTHER_HOST)
        addresses = _checked_addresses(host, resolver)
        kwargs.pop("proxies", None)
        kwargs.pop("auth", None)
        kwargs["allow_redirects"] = False
        kwargs["stream"] = True
        asked = kwargs.get("timeout")
        kwargs["timeout"] = min(asked, LIST_TIMEOUT) if isinstance(asked, (int, float)) and not isinstance(asked, bool) and asked > 0 else LIST_TIMEOUT
        deadline = time.monotonic() + kwargs["timeout"]
        response: Any = None
        try:
            if get is not None:
                response = get(url, **kwargs)
                return _read_capped(response, prefix, deadline)
            with pinned_session(addresses) as session:
                response = session.get(url, **kwargs)
                return _read_capped(response, prefix, deadline)
        except ProviderError:
            raise
        except requests.exceptions.Timeout:
            raise fixed(_MSG_TIMED_OUT, timed_out=True) from None
        except Exception:  # noqa: BLE001 - the library's text may hold the URL or the key; nothing of it is kept
            raise fixed(_MSG_UNREACHED) from None
        finally:
            if response is not None:
                _close(response)

    return guarded
