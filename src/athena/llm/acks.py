"""Stored, versioned acknowledgements for the contained coding agents (Codex, Gemini CLI), in
``.athena/agent_acks.json`` as ``{"codex": {"version": "codex-2026-12-24", "at": "<iso>"}}``.

A contained agent is usable only while ``ack_ok`` is true for the version written here. Changing a text means changing
its version, and then everyone acknowledges again. A file that cannot be read means no acknowledgement (fail closed).
No message here carries the content of the file or the caller's input.

The wording below is the owner's to approve (spec 3.4, decision A1); it is not paraphrased in code or tests.
``athena.llm.store`` is imported inside the functions: the store may import this module for its checks."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from athena.llm.envfile import PROJECT_ROOT

ACKS_PATH = PROJECT_ROOT / ".athena" / "agent_acks.json"

ACK_VERSIONS: dict[str, str] = {
    "codex": "codex-2026-12-24",
    "gemini-cli": "gemini-cli-2026-12-24",
}

ACK_TEXTS: dict[str, str] = {
    "codex": (
        "Codex is OpenAI's coding agent. Unlike Claude Code, its own tools (reading files, applying patches, running "
        "code) cannot be switched off. Athena runs it in Codex's read-only sandbox, in an empty folder, without your "
        "API keys and without your Codex settings. It throws away any answer in which Codex used a tool. Athena cannot "
        "guarantee that Codex will not read files on this computer: the read-only sandbox stops writes, not reads, and "
        "whatever a tool reads has already gone to OpenAI before Athena can refuse the answer. Athena sends Codex text "
        "it did not write (news, filings, announcements), which may try to make it use a tool. Your funds, holdings and "
        "orders are never sent to Codex. This uses your ChatGPT plan under OpenAI's terms. OpenAI's terms of use forbid "
        "\"automatically or programmatically extract[ing] data or Output\", and using a subscription this way can get "
        "your account limited. Where that matters to you, use an OpenAI API key instead."
    ),
    "gemini-cli": (
        "Gemini CLI is Google's coding agent. Its own tools (reading files, running commands, web fetch) cannot be "
        "confirmed switched off: Athena asks Gemini CLI to deny every tool and throws away any answer in which it used "
        "one, but Athena has not been able to test this on a real installation. It runs in an empty folder without your "
        "API keys. Athena cannot guarantee that Gemini CLI will not read files on this computer, and whatever a tool "
        "reads has already gone to Google before Athena can refuse the answer. Athena sends it text it did not write "
        "(news, filings, announcements), which may try to make it use a tool. Your funds, holdings and orders are never "
        "sent to it. Google's Gemini CLI terms page says that accessing the services behind Gemini CLI through "
        "third-party software is \"a violation of applicable terms and policies\" and \"may be grounds for suspension "
        "or termination of your account\". Athena runs your own copy of Gemini CLI, but Google may still treat this as "
        "such use. Where that matters to you, use a Gemini API key through an other API instead."
    ),
}

MSG_UNKNOWN = "unknown agent or acknowledgement version; nothing was stored"
MSG_UNREADABLE = "the acknowledgements file cannot be read; it was left as it is"


def _read(path: Path) -> dict[str, object] | None:
    """The stored acknowledgements, or None when there is no file. Raises ``ValueError`` (without the content) for a
    file that cannot be read as a JSON object."""
    from athena.llm import store

    return store._read_object(Path(path))


def ack_ok(name: str, path: Path = ACKS_PATH) -> bool:
    """Whether ``name`` has a stored acknowledgement of the version now in code. A file that cannot be read, an entry of
    the wrong shape, an old version or an agent that has no text means False."""
    version = ACK_VERSIONS.get(name) if isinstance(name, str) else None
    if version is None:
        return False
    try:
        data = _read(path)
    except ValueError:
        return False
    entry = (data or {}).get(name)
    return isinstance(entry, dict) and entry.get("version") == version


def record_ack(name: str, version: str, path: Path = ACKS_PATH) -> None:
    """Store that the person acknowledged ``version`` of the text for ``name``. Raises ``ValueError``, with a fixed
    text, for an agent without a text or a version other than the one in code. A file that cannot be read is replaced:
    that can only lose acknowledgements, which makes the agents unusable until acknowledged again."""
    from athena.llm import store

    if not (isinstance(name, str) and isinstance(version, str) and ACK_VERSIONS.get(name) == version):
        raise ValueError(MSG_UNKNOWN)
    try:
        current = _read(path) or {}
    except ValueError:
        current = {}
    record = {"version": version, "at": datetime.now(timezone.utc).isoformat()}
    store.write_private(Path(path), {**current, name: record})


def forget_ack(name: str, path: Path = ACKS_PATH) -> None:
    """Withdraw the acknowledgement of ``name``; nothing to withdraw is not an error. Raises ``ValueError`` (a fixed
    text) when the file cannot be read: the caller must not go on as if it had been withdrawn."""
    from athena.llm import store

    try:
        current = _read(path)
    except ValueError:
        raise ValueError(MSG_UNREADABLE) from None
    if current is not None and current.pop(name, None) is not None:
        store.write_private(Path(path), current)
