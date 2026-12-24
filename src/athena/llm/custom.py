"""Rules for a custom OpenAI-compatible connection (design section 3.6) and the guarded transport that sends to it.

Every refusal text is fixed (design section 6): none holds any part of the value it refused, because a base URL may carry
a key typed into the wrong field. The checks here are the authoritative ones; the Rust side checks only shape.
"""
from __future__ import annotations

import contextlib
import ipaddress
import re
import socket
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator, Sequence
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

POST_BODY_MAX = 4_194_304  # a reply from an other API is at most 4 MiB, counted after any compression is undone
POST_ERROR_MAX = 65_536  # of an answer that is not a 2xx one only this much is kept (the caller quotes it and looks for quota words)
POST_DEADLINE = 120.0  # seconds for a whole reply, headers and body, unless the caller's own timeout is longer
_MSG_REPLY_TOO_LARGE = "the reply was too large"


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


class _DeadlineHit(Exception):
    """The watchdog's deadline passed (or it fired) before a connection could be made or kept. Carries no text."""


def _kill(sock: Any) -> None:
    for step in (lambda: sock.shutdown(socket.SHUT_RDWR), sock.close):
        try:
            step()
        except Exception:  # noqa: BLE001 - already closed, detached or never connected
            pass


def _pinned_connection(base: type, addresses: Sequence[str], owner: Any = None) -> type:
    """``base`` (urllib3's HTTP or HTTPS connection) with its socket opened to one of the checked ``addresses`` only,
    never to a name looked up again. ``self.host`` stays the host name, so the Host header, the TLS server name and the
    certificate check still use it. The peer of the connected socket must be one of the checked addresses.

    With an ``owner`` (the pinned adapter): no address is tried once the owner is aborted or its deadline has passed,
    each connect gets at most the time left, and every socket made is handed to the owner, which refuses and closes it
    if it was aborted meanwhile (``_DeadlineHit``)."""
    allowed = {_address(a) for a in addresses}

    class Pinned(base):  # type: ignore[valid-type, misc]
        def _new_conn(self) -> Any:
            for ip in addresses:
                timeout = self.timeout
                if owner is not None:
                    left = owner._gate()
                    if left is not None:
                        timeout = left if not isinstance(timeout, (int, float)) else min(timeout, left)
                try:
                    sock = _connect((ip, self.port), timeout, source_address=self.source_address,
                                    socket_options=self.socket_options)
                except OSError:
                    continue
                if _address(str(sock.getpeername()[0])) in allowed:
                    if owner is not None:
                        owner._adopt(sock)  # a watchdog can now shut it down; or it is closed here and refused
                    return sock
                sock.close()
            if owner is not None:
                owner._gate()  # a failure caused by the deadline reads as the deadline
            raise NewConnectionError(self, "no checked address could be reached")

        def connect(self) -> None:
            try:
                super().connect()
                if owner is not None and getattr(self, "sock", None) is not None:
                    owner._adopt(self.sock)  # the TLS-wrapped socket; refused if the deadline passed during the handshake
            except _DeadlineHit:
                self.close()
                raise

    return Pinned


class _PinnedAdapter(HTTPAdapter):
    def __init__(self, addresses: Sequence[str]):
        self._addresses = tuple(addresses)
        self._live: list[Any] = []  # sockets, to lower their read timeout
        self._aliases: list[Any] = []  # dup handles of the same kernel sockets, which outlive an SSL wrap's detach
        self._lock = threading.Lock()
        self._aborted = False
        self._deadline_at: float | None = None
        super().__init__()

    def set_deadline(self, at: float | None) -> None:
        """``at`` is a ``time.monotonic`` value; no connection is made after it."""
        self._deadline_at = at

    def _gate(self) -> float | None:
        """The seconds left to the deadline (None if there is none); ``_DeadlineHit`` once aborted or past it."""
        with self._lock:
            if self._aborted:
                raise _DeadlineHit()
        if self._deadline_at is None:
            return None
        left = self._deadline_at - time.monotonic()
        if left <= 0:
            raise _DeadlineHit()
        return left

    def _adopt(self, sock: Any) -> None:
        """Keep ``sock`` so ``abort`` can reach it. After an abort the socket is shut and closed instead, and
        ``_DeadlineHit`` is raised, so nothing opened after the deadline survives it."""
        alias = None
        dup = getattr(sock, "dup", None)
        if callable(dup):
            try:
                alias = dup()
            except Exception:  # noqa: BLE001 - an SSL socket cannot be duplicated
                alias = None
        with self._lock:
            if not self._aborted:
                self._live.append(sock)
                if alias is not None:
                    self._aliases.append(alias)
                return
        _kill(sock)
        if alias is not None:
            _kill(alias)
        raise _DeadlineHit()

    def _sockets(self) -> list[Any]:
        with self._lock:
            return list(self._live)

    def abort(self) -> None:
        """Shut down every socket this adapter dialled, now and from here on, so a blocked read, connect or handshake in
        another thread ends at once."""
        with self._lock:
            self._aborted = True
            everything = list(self._live) + list(self._aliases)
        for sock in everything:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:  # noqa: BLE001 - already closed, detached or not connected
                pass

    def close(self) -> None:
        with self._lock:
            everything = list(self._live) + list(self._aliases)
        for sock in everything:
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass
        super().close()

    def tighten(self, seconds: float) -> None:
        """Lower the per-read timeout of every live socket to ``seconds``."""
        for sock in self._sockets():
            try:
                sock.settimeout(max(seconds, 0.001))
            except Exception:  # noqa: BLE001
                pass

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        http = type("PinnedHTTPPool", (HTTPConnectionPool,), {
            "ConnectionCls": _pinned_connection(HTTPConnection, self._addresses, self)})
        https = type("PinnedHTTPSPool", (HTTPSConnectionPool,), {
            "ConnectionCls": _pinned_connection(HTTPSConnection, self._addresses, self)})
        self.poolmanager.pool_classes_by_scheme = {"http": http, "https": https}


class _PinnedSession(requests.Session):
    """A session that never resolves a redirect: ``requests`` would otherwise read the whole body of a 3xx that has a
    Location header (even with ``allow_redirects=False``) before handing the response back. A 3xx is just a reply."""

    pinned: _PinnedAdapter

    def get_redirect_target(self, resp: Any) -> None:
        return None

    def abort(self) -> None:
        self.pinned.abort()

    def set_deadline(self, at: float | None) -> None:
        self.pinned.set_deadline(at)

    def tighten(self, seconds: float) -> None:
        self.pinned.tighten(seconds)


def pinned_session(addresses: Sequence[str]) -> requests.Session:
    """A session that reads no proxy variable and no ``.netrc`` (``trust_env`` off, no proxies) and dials only the
    checked ``addresses``. Redirects are refused by the caller."""
    session = _PinnedSession()
    session.trust_env = False
    session.proxies = {}
    adapter = _PinnedAdapter(addresses)
    session.pinned = adapter
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def guarded_post(
    base_url: str,
    resolver: Resolver = default_resolver,
    post: Callable[..., Any] | None = None,
    label: str = "This connection",
    deadline: float | None = None,
) -> Callable[..., Any]:
    """A ``post`` that resolves the host once, checks every address (design 3.6 rule 7), never follows a redirect
    (rule 8), and raises a non-retryable ``ProviderError`` for either.

    With no ``post`` given, the request goes through ``pinned_session``: no environment proxy, no ``.netrc``, and the
    socket is opened to the checked addresses only (first that connects, peer verified), with the host name kept for
    the Host header, SNI and certificate check. A DNS name that answers a public address first and a private one
    second is therefore not dialled at the private one. Not covered: an injected ``post`` is used as given, with no
    pinning (tests only).

    The answer is streamed and handed back as a ``requests.Response`` that already holds its body. A 2xx body is at most
    ``POST_BODY_MAX`` decoded bytes (more is a non-retryable ``ProviderError``); of another status the first
    ``POST_ERROR_MAX`` bytes are kept. Headers and body together have ``deadline`` seconds (by default
    ``POST_DEADLINE``, or the request's ``timeout`` when that is longer), enforced by the same watchdog as
    ``guarded_get``: a server that drips cannot outlive it, and what it sent until then is not an answer (a retryable
    ``ProviderError`` with ``timed_out``). A network error before the deadline is the library's own, unchanged."""
    host = _host(base_url)

    def guarded(url: str, **kwargs: Any) -> Any:
        addresses = _checked_addresses(host, resolver)
        kwargs["allow_redirects"] = False
        asked = kwargs.get("timeout")
        asked = asked if isinstance(asked, (int, float)) and not isinstance(asked, bool) and asked > 0 else None
        total = deadline if deadline is not None else max(POST_DEADLINE, asked or 0.0)
        response: Any = None
        with _watchdog(total) as watch:
            late = ProviderError(f"{label} {_MSG_TIMED_OUT}", retryable=True, timed_out=True)
            try:
                if post is not None:
                    response = post(url, **kwargs)
                    return _received(response, url, label, watch, late)
                kwargs.pop("proxies", None)
                kwargs.pop("auth", None)
                kwargs["stream"] = True
                kwargs["timeout"] = min(asked or total, total)
                with pinned_session(addresses) as session:
                    if not watch.hold(session):
                        raise late
                    response = session.post(url, **kwargs)
                    return _received(response, url, label, watch, late, getattr(session, "tighten", None))
            except ProviderError:
                raise
            except Exception:
                if watch.over():  # the library's text is not kept: a socket the watchdog shut fails in many ways
                    raise late from None
                raise
            finally:
                if response is not None:
                    _close(response)

    return guarded


def _received(response: Any, url: str, label: str, watch: _Watch, late: ProviderError,
              tighten: Callable[[float], None] | None = None) -> Any:
    """The answer to a POST with its body read under the caps and the deadline. A stand-in that cannot be streamed
    (tests) is handed back as it is."""
    _refuse_redirect(response, label)
    status = getattr(response, "status_code", None)
    if not isinstance(status, int) or not callable(getattr(response, "iter_content", None)):
        return response
    success = 200 <= status < 300
    limit = POST_BODY_MAX if success else POST_ERROR_MAX
    body = bytearray()
    for chunk in response.iter_content(_LIST_CHUNK):
        body += chunk
        if len(body) > limit:
            if success:
                raise ProviderError(f"{label} {_MSG_REPLY_TOO_LARGE}", retryable=False)
            del body[limit:]
            break
        left = watch.due - time.monotonic()
        if left <= 0:
            raise late
        if tighten is not None:
            tighten(left)
    if watch.expired.is_set():  # the watchdog shut the socket: an end of file then is not the end of the reply
        raise late
    reply = requests.Response()
    reply.status_code = status
    reply.headers.update(getattr(response, "headers", None) or {})
    reply.encoding = getattr(response, "encoding", None)
    reply.url = url
    reply._content = bytes(body)  # ``text`` and ``json()`` then work as on any response that was read
    reply._content_consumed = True  # type: ignore[attr-defined]
    return reply


class _Watch:
    """The total deadline of one request: when it is (a ``time.monotonic`` value), whether it has fired, and the
    sessions whose sockets it shuts."""

    def __init__(self, seconds: float):
        self.due = time.monotonic() + seconds
        self.expired = threading.Event()
        self._sessions: list[Any] = []

    def fire(self) -> None:
        self.expired.set()
        for session in self._sessions:
            abort = getattr(session, "abort", None)
            if callable(abort):
                abort()

    def hold(self, session: Any) -> bool:
        """Put ``session`` under the deadline; False when it has already passed."""
        self._sessions.append(session)
        if self.expired.is_set():
            return False
        set_deadline = getattr(session, "set_deadline", None)
        if callable(set_deadline):
            set_deadline(self.due)
        return True

    def over(self) -> bool:
        return self.expired.is_set() or time.monotonic() >= self.due


@contextlib.contextmanager
def _watchdog(seconds: float) -> Iterator[_Watch]:
    """A ``_Watch`` that fires after ``seconds``; its timer thread is gone on the way out."""
    watch = _Watch(seconds)
    timer = threading.Timer(seconds, watch.fire)
    timer.daemon = True
    timer.start()
    try:
        yield watch
    finally:
        timer.cancel()
        timer.join()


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


def _read_capped(response: Any, label: str, deadline: float, tighten: Callable[[float], None] | None = None) -> GuardedReply:
    """The status, and for a 2xx answer the body in chunks until the end, ``LIST_BODY_MAX`` or ``deadline`` (a
    ``time.monotonic`` value); each read's own timeout is lowered to the time left."""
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
        now = time.monotonic()
        if now > deadline:
            raise ProviderError(f"{label} {_MSG_TIMED_OUT}".strip(), retryable=False, timed_out=True)
        if tighten is not None:
            tighten(deadline - now)
    return GuardedReply(status, bytes(body))


def guarded_get(
    base_url: str,
    resolver: Resolver = default_resolver,
    *,
    get: Callable[..., Any] | None = None,
    label: str = "",
    deadline: float = LIST_TIMEOUT,
    read_timeout: float = LIST_TIMEOUT,
) -> Callable[..., GuardedReply]:
    """A ``get`` for a model list: the same address checks as ``guarded_post`` (``_checked_addresses`` on a fresh
    resolution, every address allowed), the same pinned session when no ``get`` is injected (``trust_env`` off, no
    proxy, no ``.netrc``, only the checked addresses dialled, peer verified), and redirects never followed.

    Beyond the POST: the URL must be the base URL's own scheme, host and port (so a key in the headers reaches only
    that origin); the request streams and the body is read in chunks, at most ``LIST_BODY_MAX`` and within
    ``deadline`` (``LIST_TIMEOUT``) seconds in all, enforced by a watchdog that shuts the sockets down, so a server that
    drips a byte at a time cannot outlive it, in the header phase or the body phase; a non-2xx answer is returned with an empty body; and every failure is a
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
        limit = min(read_timeout, deadline)
        asked = kwargs.get("timeout")
        kwargs["timeout"] = min(asked, limit) if isinstance(asked, (int, float)) and not isinstance(asked, bool) and asked > 0 else limit
        response: Any = None
        with _watchdog(deadline) as watch:

            def read(tighten: Callable[[float], None] | None = None) -> GuardedReply:
                reply = _read_capped(response, prefix, watch.due, tighten)
                if watch.expired.is_set():  # the watchdog shut the socket: an end of file then is not the end of the list
                    raise fixed(_MSG_TIMED_OUT, timed_out=True)
                return reply

            try:
                if get is not None:
                    response = get(url, **kwargs)
                    return read()
                with pinned_session(addresses) as session:
                    if not watch.hold(session):
                        raise fixed(_MSG_TIMED_OUT, timed_out=True)
                    response = session.get(url, **kwargs)
                    return read(getattr(session, "tighten", None))
            except ProviderError:
                raise
            except Exception as error:  # noqa: BLE001 - the library's text may hold the URL or the key; nothing of it is kept
                if isinstance(error, (requests.exceptions.Timeout, _DeadlineHit)) or watch.over():
                    raise fixed(_MSG_TIMED_OUT, timed_out=True) from None
                raise fixed(_MSG_UNREACHED) from None
            finally:
                if response is not None:
                    _close(response)

    return guarded
