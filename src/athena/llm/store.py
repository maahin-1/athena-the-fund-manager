"""The owner's model settings (``.athena/models.json``), the keys entered in the dashboard (``.athena/keys.json``) and
the coding agents that passed their check (``.athena/agent_checks.json``).

In the settings, a provider that ``enabled`` does not name is left as it is by default; a coding agent is on only when
``enabled`` holds True for it. No message or log line here carries a key or the content of either file."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Mapping
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from athena.llm.acks import ACKS_PATH
from athena.llm.agent_client import (
    AGENTS,
    MODEL_ID,
    PROBE_RESULTS,
    AgentClient,
    Runner,
    agent_version,
    profile_digest,
    run_process,
    self_check,
)
from athena.llm.envfile import DEFAULT_ENV_FILE, PROJECT_ROOT, read_setting

if TYPE_CHECKING:  # `custom` imports this module (for PROVIDER_NAMES), so it is imported inside the functions that need it
    from athena.llm.custom import CustomConnection

SETTINGS_PATH = PROJECT_ROOT / ".athena" / "models.json"
KEYS_PATH = PROJECT_ROOT / ".athena" / "keys.json"
CHECKS_PATH = PROJECT_ROOT / ".athena" / "agent_checks.json"
KEY_NAMES = ("NVIDIA_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY")  # each `router.ProviderSpec.key_name`
PROVIDER_NAMES = ("nvidia", "openrouter", "openai")  # the keys of `router.PROVIDERS`; not imported: the router uses this module

_log = logging.getLogger(__name__)
_warned_undecodable: set[str] = set()  # environment files already warned about: each is read once per key


_CUSTOM_KEY_NAME = re.compile(r"CUSTOM_[A-Z][A-Z0-9_]{0,23}_API_KEY")  # what `custom.key_name` produces for an id
_MSG_PICKS = "{name} holds a model pick or other API that cannot be used; it is left out"


@dataclass(frozen=True)
class Pick:
    """The model the owner chose for one role: a route (a provider, ``claude-code`` or ``custom:<id>``) and a model id."""

    route: str
    model: str
    fallback: bool = True


@dataclass(frozen=True)
class ModelSettings:
    """What the owner chose. ``problem`` is set when the file could not be used and these are the defaults, or when
    it names a provider or agent that does not exist and that name has no effect, or when a pick or other API was left
    out."""

    enabled: dict[str, bool]
    order: tuple[str, ...]
    agent: str | None
    judge_other_family: bool
    problem: str = ""
    picks: dict[str, Pick] = field(default_factory=dict)
    custom: tuple[CustomConnection, ...] = ()


def _parse_custom(data: object) -> tuple[tuple[CustomConnection, ...], bool]:
    """The valid connections in ``data`` and whether anything was left out. Each is checked by the rules of
    ``athena.llm.custom``; a bad one, a repeated id or one past the limit is left out, and nothing of it is kept."""
    from athena.llm import custom

    if not isinstance(data, list):
        return (), True
    kept: list[CustomConnection] = []
    problem = False
    for item in data:
        try:
            if not isinstance(item, dict) or len(kept) >= custom.CONNECTIONS_MAX:
                raise ValueError
            conn = custom.CustomConnection(
                custom.check_id(item.get("id")),  # type: ignore[arg-type]
                custom.check_label(item.get("label")),  # type: ignore[arg-type]
                custom.check_base_url(item.get("base_url")),  # type: ignore[arg-type]
                custom.check_models(item.get("models")),  # type: ignore[arg-type]
            )
            if any(conn.id == other.id for other in kept):
                raise ValueError
        except ValueError:
            problem = True
        else:
            kept.append(conn)
    return tuple(kept), problem


def _route_known(route: object, custom_ids: set[str]) -> bool:
    if not isinstance(route, str):
        return False
    if route.startswith("custom:"):
        return route[len("custom:"):] in custom_ids
    return route in PROVIDER_NAMES or route in AGENTS


def _parse_picks(data: object, custom_ids: set[str]) -> tuple[dict[str, Pick], bool]:
    """The usable picks in ``data`` and whether anything was left out. A pick with an unknown route, a route naming a
    custom connection that does not exist, a model id of the wrong shape or a flag that is not true or false is left
    out; the roles are checked by ``athena.llm.picks``."""
    if not isinstance(data, dict):
        return {}, True
    kept: dict[str, Pick] = {}
    problem = False
    for role, item in data.items():
        if not isinstance(role, str) or not isinstance(item, dict):
            problem = True
            continue
        route, model, fallback = item.get("route"), item.get("model"), item.get("fallback", True)
        if not (_route_known(route, custom_ids) and isinstance(model, str) and MODEL_ID.fullmatch(model)
                and isinstance(fallback, bool)):
            problem = True
            continue
        kept[role] = Pick(route, model, fallback)  # type: ignore[arg-type]
    return kept, problem


def _read_object(path: Path) -> dict[str, Any] | None:
    """The JSON object in ``path``, or None when there is no file. Raises ``ValueError``, without the content,
    for a file that cannot be read or holds anything else."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):  # raised here, outside the handler: a parse error keeps the text it failed on
        raise ValueError(f"{path.name} cannot be read as a JSON object")
    return data


def _write_object(path: Path, data: Mapping[str, Any]) -> None:
    """Replace ``path`` in one step. ``mkstemp`` creates the file readable by its owner only, where the OS has that."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)  # already gone when the replace succeeded


write_private = _write_object  # the public name for modules that keep their own owner-only file


def _parse_settings(data: Mapping[str, Any]) -> ModelSettings | None:
    """The settings in ``data``, or None when a value has the wrong type."""
    enabled, order = data.get("enabled", {}), data.get("order", [])
    agent, judge = data.get("agent"), data.get("judge_other_family", False)
    if not (
        isinstance(enabled, dict)
        and all(isinstance(value, bool) for value in enabled.values())
        and isinstance(order, list)
        and all(isinstance(name, str) for name in order)
        and (agent is None or isinstance(agent, str))
        and isinstance(judge, bool)
    ):
        return None
    return ModelSettings(enabled, tuple(order), agent, judge)


def load_settings(path: Path = SETTINGS_PATH) -> ModelSettings | None:
    """The saved settings; None when there is no file; the defaults with ``problem`` set when it cannot be used.
    A name in it that is not a provider or agent also sets ``problem``; the rest of the file is used."""
    path = Path(path)
    try:
        data = _read_object(path)
    except ValueError as error:
        problem = str(error)
    else:
        if data is None:
            return None
        settings = _parse_settings(data)
        if settings is not None:
            known = (
                set(settings.enabled) <= {*PROVIDER_NAMES, *AGENTS}
                and set(settings.order) <= set(PROVIDER_NAMES)
                and (settings.agent is None or settings.agent in AGENTS)
            )
            # a name is never repeated: it may be anything, a pasted key included
            problems = [] if known else [f"{path.name} names an unknown provider or agent, which has no effect"]
            custom, custom_problem = _parse_custom(data["custom"]) if "custom" in data else ((), False)
            picks, picks_problem = (
                _parse_picks(data["picks"], {c.id for c in custom}) if "picks" in data else ({}, False)
            )
            if custom_problem or picks_problem:
                problems.append(_MSG_PICKS.format(name=path.name))
            return replace(settings, picks=picks, custom=custom, problem="; ".join(problems))
        problem = f"{path.name} holds a setting of the wrong type"
    return ModelSettings({}, (), None, False, problem=f"{problem}; using the defaults")


def save_settings(settings: ModelSettings, path: Path = SETTINGS_PATH) -> None:
    """Write the settings; ``problem`` is a fact about one load and is not kept."""
    data = {
        "enabled": dict(settings.enabled),
        "order": list(settings.order),
        "agent": settings.agent,
        "judge_other_family": settings.judge_other_family,
        "picks": {role: {"route": p.route, "model": p.model, "fallback": p.fallback} for role, p in settings.picks.items()},
        "custom": [
            {"id": c.id, "label": c.label, "base_url": c.base_url, "models": list(c.models)} for c in settings.custom
        ],
    }
    _write_object(Path(path), data)


def _check_name(name: str) -> None:
    if name not in KEY_NAMES and not _CUSTOM_KEY_NAME.fullmatch(name):
        raise ValueError(f"unknown key name; expected one of {', '.join(KEY_NAMES)} or a name of an other API's key")


def _load_keys(path: Path) -> dict[str, str]:
    data = _read_object(path) or {}
    if not all(isinstance(value, str) for value in data.values()):
        raise ValueError(f"{path.name} holds a value that is not text")
    return data


def _is_key_text(value: str) -> bool:
    """One word of ASCII: a key goes into an HTTP header."""
    return value.isascii() and value.isprintable() and " " not in value  # `isprintable` is false for every other space and control character


def read_stored_keys(path: Path = KEYS_PATH) -> dict[str, str]:
    """``load_stored_keys``, with a file that cannot be used logged and holding none."""
    try:
        return load_stored_keys(path)
    except ValueError as error:
        _log.warning("%s; no stored key is used. Fix or delete the file.", error)
        return {}


def load_stored_keys(path: Path = KEYS_PATH) -> dict[str, str]:
    """The stored keys by name, stripped, without the blank ones or those holding white space, a control character or a
    character that is not ASCII (a hand-edited file; an HTTP library may quote such a value in an error). Raises
    ``ValueError``, without the content, for a file that cannot be used."""
    keys = _load_keys(Path(path))
    stripped = {name: value.strip() for name, value in keys.items()}
    return {name: value for name, value in stripped.items() if value and _is_key_text(value)}


def read_stored_key(name: str, path: Path = KEYS_PATH) -> str:
    """The stored key, or "" when there is none. A file that cannot be used is logged and reads as no key."""
    _check_name(name)
    return read_stored_keys(path).get(name, "")


def environment_key(
    name: str, env_file: Path | str = DEFAULT_ENV_FILE, environ: Mapping[str, str] | None = None
) -> str:
    """``read_setting``, with an environment file that cannot be decoded counting as not set and warned about once."""
    try:
        return read_setting(name, env_file, environ)
    except UnicodeDecodeError:  # the error holds the bytes of the file, so it is neither logged nor kept
        if str(env_file) not in _warned_undecodable:
            _warned_undecodable.add(str(env_file))
            _log.warning("%s cannot be decoded; its settings are read as not set", Path(env_file).name)
        return ""


def key_value(name: str, value: str) -> str:
    """``value`` as it would be stored. Raises ``ValueError``, never with the value, for one that cannot be a key."""
    value = value.strip()
    if not value:
        raise ValueError(f"the value for {name} is empty")
    if not _is_key_text(value):
        raise ValueError(f"the value for {name} holds white space or a control character, or is not ASCII")
    return value


def set_key(name: str, value: str, path: Path = KEYS_PATH) -> None:
    """Store a key. Raises ``ValueError``, never with the value, for a value that is empty or holds white space, a
    control character or a character that is not ASCII, and rather than replace a file that cannot be read, which would
    lose its keys."""
    _check_name(name)
    value = key_value(name, value)
    path = Path(path)
    _write_object(path, {**_load_keys(path), name: value})


def delete_key(name: str, path: Path = KEYS_PATH) -> None:
    """Forget a stored key; nothing to delete is not an error."""
    _check_name(name)
    path = Path(path)
    keys = _load_keys(path)
    if keys.pop(name, None) is not None:
        _write_object(path, keys)


def _custom_name(conn_id: str) -> str:
    """The key name for an other API's id. Raises ``ValueError`` (a fixed text) for an id that cannot be one."""
    from athena.llm import custom

    return custom.key_name(custom.check_id(conn_id))


def set_custom_key(conn_id: str, value: str, path: Path = KEYS_PATH) -> None:
    """Store the key of an other API, under ``CUSTOM_<ID>_API_KEY``; the rules and refusals are those of ``set_key``."""
    set_key(_custom_name(conn_id), value, path)


def delete_custom_key(conn_id: str, path: Path = KEYS_PATH) -> None:
    delete_key(_custom_name(conn_id), path)


def custom_key(conn_id: str, path: Path = KEYS_PATH) -> str:
    """The stored key of an other API, or "". Only the key store is read, never the environment: a built-in key in the
    environment must not reach a base URL the owner typed."""
    try:
        name = _custom_name(conn_id)
    except ValueError:
        return ""
    return read_stored_key(name, path)


def custom_key_set(conn_id: str, path: Path = KEYS_PATH) -> bool:
    return bool(custom_key(conn_id, path))


def key_status(
    env_file: Path | str = DEFAULT_ENV_FILE,
    environ: Mapping[str, str] | None = None,
    path: Path = KEYS_PATH,
) -> dict[str, bool]:
    """Whether each provider key is set, in the environment settings or in the store. Never the values."""
    stored = read_stored_keys(path)
    return {name: bool(environment_key(name, env_file, environ) or stored.get(name)) for name in KEY_NAMES}


def _load_checks(path: Path) -> dict[str, Any]:
    """The records of passed checks by agent name; a file that cannot be used holds none."""
    try:
        return _read_object(path) or {}
    except ValueError:
        return {}


_SEEN_WITH = ("path", "version", "profile")  # what a sandbox probe was seen with
_KEPT = "kept_probe"  # in place of a check record: a "read" probe of an agent that has no passed check now


def _seen_read(record: object) -> dict[str, Any] | None:
    """The sandbox probe that read the file, with what it was seen with, from a check record or what was kept of one."""
    note = record.get(_KEPT, record) if isinstance(record, dict) else None
    probe = note.get("probe") if isinstance(note, dict) else None
    if not (isinstance(probe, dict) and probe.get("result") == "read"):
        return None
    return {**{key: note.get(key) for key in _SEEN_WITH}, "probe": probe}


def record_check(name: str, executable: str, version: str, path: Path = CHECKS_PATH, *, profile: str) -> None:
    """Note that the agent at ``executable``, at this ``version`` and with this ``profile`` (``profile_digest``), passed
    ``self_check``. A new record replaces the whole earlier one, a sandbox probe included, except a probe that read the
    file while program, version and profile are the same: a check does not show that it can no longer."""
    path = Path(path)
    record: dict[str, Any] = {"path": os.path.realpath(executable), "version": version, "profile": profile,
                              "checked_at": datetime.now(timezone.utc).isoformat()}
    checks = _load_checks(path)
    seen = _seen_read(checks.get(name))
    if seen is not None and all(seen[key] == record[key] for key in _SEEN_WITH):
        record["probe"] = seen["probe"]
    _write_object(path, {**checks, name: record})


MSG_NO_CHECK = "no passed check is on record for that agent, so no probe was stored"
MSG_BAD_PROBE = "a probe holds a result and a time, each as text"


def record_probe(name: str, probe: dict[str, str], path: Path = CHECKS_PATH) -> None:
    """Keep the result of a sandbox probe (``sandbox_probe``) in the agent's check record. It is information only:
    ``check_passed`` does not read it. "failed" is not stored over another result, and nothing but "read" over a "read":
    a later probe that saw less does not undo what was seen. Raises ``ValueError``, with a fixed text and writing
    nothing, when the agent has no check on record or the probe is not
    ``{"result": <one of PROBE_RESULTS>, "at": <text>}``."""
    path = Path(path)
    if not (isinstance(probe, dict) and probe.get("result") in PROBE_RESULTS and isinstance(probe.get("at"), str)):
        raise ValueError(MSG_BAD_PROBE)
    checks = _load_checks(path)
    record = checks.get(name)
    if not isinstance(record, dict) or _KEPT in record:
        raise ValueError(MSG_NO_CHECK)
    earlier = record.get("probe")
    before = earlier.get("result") if isinstance(earlier, dict) else None
    result = probe["result"]
    if before in PROBE_RESULTS and before != result and (result == "failed" or before == "read"):
        return
    _write_object(path, {**checks, name: {**record, "probe": {"result": result, "at": probe["at"]}}})


def forget_check(name: str, path: Path = CHECKS_PATH) -> None:
    """Remove the agent's passed check. A probe that read the file is kept aside, for ``record_check`` to take up."""
    path = Path(path)
    checks = _load_checks(path)
    record = checks.pop(name, None)
    if record is None:
        return
    seen = _seen_read(record)
    if seen is not None:
        checks[name] = {_KEPT: seen}
    _write_object(path, checks)


def check_passed(name: str, executable: str, path: Path = CHECKS_PATH, runner: Runner = run_process) -> bool:
    """Whether a passed check is on record for this agent, this executable, the profile in code now and the version it
    reports now. A record with no profile, or another one, does not pass: a change to the flags needs a new check. The
    agent is started (for ``--version``) only when the name, the executable and the profile already match."""
    record = _load_checks(Path(path)).get(name)
    if not isinstance(record, dict) or record.get("path") != os.path.realpath(executable):
        return False
    try:
        profile = profile_digest(name)
    except ValueError:  # a record of an agent that no longer exists
        return False
    if record.get("profile") != profile:
        return False
    version = agent_version(name, executable, runner)
    return bool(version) and record.get("version") == version


def run_check(name: str, executable: str, path: Path = CHECKS_PATH, runner: Runner = run_process,
              acks_path: Path = ACKS_PATH) -> tuple[bool, str, str]:
    """``self_check`` the agent and record the outcome: ``(passed, reason, version)``. A failed check removes an earlier
    pass. ``acks_path`` is where a contained agent's acknowledgement is kept.

    This sends one prompt to the agent.
    """
    version = agent_version(name, executable, runner)
    if not version:
        passed, reason = False, f"{name}: the command did not answer --version, so no prompt was sent"
    else:
        passed, reason = self_check(AgentClient(name, path=executable, runner=runner), acks_path)
    if passed:
        record_check(name, executable, version, path, profile=profile_digest(name))
    else:
        forget_check(name, path)
    return passed, reason, version
