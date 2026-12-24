"""Rules for a custom OpenAI-compatible connection (design section 3.6) and the guarded transport that sends to it.

Every refusal text is fixed (design section 6): none holds any part of the value it refused, because a base URL may carry
a key typed into the wrong field. The checks here are the authoritative ones; the Rust side checks only shape.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests

from athena.llm.agent_client import AGENTS
from athena.llm.errors import ProviderError
from athena.llm.store import PROVIDER_NAMES

CUSTOM_ID_MAX = 24
LABEL_MAX = 40
BASE_URL_MAX = 200
MODELS_MAX = 8
CONNECTIONS_MAX = 4

RESERVED_NAMES: frozenset[str] = frozenset(PROVIDER_NAMES) | frozenset(AGENTS)

_ID = re.compile(r"[a-z][a-z0-9-]{0,23}")
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}")  # equals agent_client's model id pattern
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
        if not isinstance(value, str) or not _MODEL_ID.fullmatch(value):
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


def _resolves_safely(host: str, resolver: Resolver) -> bool:
    try:
        answers = resolver(host)
    except Exception:  # the resolver's own text may name the host; nothing of it is kept
        raise ProviderError(_MSG_UNRESOLVED, retryable=False) from None
    if not answers:
        raise ProviderError(_MSG_UNRESOLVED, retryable=False)
    addresses = [_address(a) for a in answers]
    if any(a is None for a in addresses):
        return False
    if host in _LOCAL_HOSTS:
        return all(a.is_loopback for a in addresses)  # type: ignore[union-attr]
    return all(a.is_global for a in addresses)  # type: ignore[union-attr]


def guarded_post(
    base_url: str,
    resolver: Resolver = default_resolver,
    post: Callable[..., Any] = requests.post,
    label: str = "This connection",
) -> Callable[..., Any]:
    """A ``post`` that first checks where the host resolves now (design 3.6 rule 7; best effort against DNS rebinding,
    because ``requests`` resolves again), never follows a redirect (rule 8), and raises a non-retryable
    ``ProviderError`` for either."""
    host = _host(base_url)

    def guarded(url: str, **kwargs: Any) -> Any:
        if not _resolves_safely(host, resolver):
            raise ProviderError(_MSG_PRIVATE_NOW, retryable=False)
        kwargs["allow_redirects"] = False
        response = post(url, **kwargs)
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 300 <= status < 400:
            raise ProviderError(f"{label} {_MSG_REDIRECT}", status=status, retryable=False)
        return response

    return guarded
