"""The owner's model settings (``.athena/models.json``) and the keys entered in the dashboard (``.athena/keys.json``).

In the settings, a provider that ``enabled`` does not name is left as it is by default; a coding agent is on only when
``enabled`` holds True for it. No message or log line here carries a key or the content of either file."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from athena.llm.envfile import DEFAULT_ENV_FILE, PROJECT_ROOT, read_setting

SETTINGS_PATH = PROJECT_ROOT / ".athena" / "models.json"
KEYS_PATH = PROJECT_ROOT / ".athena" / "keys.json"
KEY_NAMES = ("NVIDIA_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY")  # each `router.ProviderSpec.key_name`

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelSettings:
    """What the owner chose. ``problem`` is set when the file could not be used and these are the defaults."""

    enabled: dict[str, bool]
    order: tuple[str, ...]
    agent: str | None
    judge_other_family: bool
    problem: str = ""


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
    """The saved settings; None when there is no file; the defaults with ``problem`` set when it cannot be used."""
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
            return settings
        problem = f"{path.name} holds a setting of the wrong type"
    return ModelSettings({}, (), None, False, problem=f"{problem}; using the defaults")


def save_settings(settings: ModelSettings, path: Path = SETTINGS_PATH) -> None:
    """Write the settings; ``problem`` is a fact about one load and is not kept."""
    data = asdict(settings)
    del data["problem"]
    _write_object(Path(path), data)


def _check_name(name: str) -> None:
    if name not in KEY_NAMES:
        raise ValueError(f"unknown key name; expected one of {', '.join(KEY_NAMES)}")


def _load_keys(path: Path) -> dict[str, str]:
    data = _read_object(path) or {}
    if not all(isinstance(value, str) for value in data.values()):
        raise ValueError(f"{path.name} holds a value that is not text")
    return data


def read_stored_key(name: str, path: Path = KEYS_PATH) -> str:
    """The stored key, or "" when there is none. A file that cannot be used is logged and reads as no key."""
    _check_name(name)
    try:
        return _load_keys(Path(path)).get(name, "")
    except ValueError as error:
        _log.warning("%s; no stored key is used. Fix or delete the file.", error)
        return ""


def set_key(name: str, value: str, path: Path = KEYS_PATH) -> None:
    """Store a key. Raises ``ValueError`` rather than replace a file that cannot be read, which would lose its keys."""
    _check_name(name)
    value = value.strip()
    if not value:
        raise ValueError(f"the value for {name} is empty")
    path = Path(path)
    _write_object(path, {**_load_keys(path), name: value})


def delete_key(name: str, path: Path = KEYS_PATH) -> None:
    """Forget a stored key; nothing to delete is not an error."""
    _check_name(name)
    path = Path(path)
    keys = _load_keys(path)
    if keys.pop(name, None) is not None:
        _write_object(path, keys)


def key_status(
    env_file: Path | str = DEFAULT_ENV_FILE,
    environ: Mapping[str, str] | None = None,
    path: Path = KEYS_PATH,
) -> dict[str, bool]:
    """Whether each provider key is set, in the environment settings or in the store. Never the values."""
    return {name: bool(read_setting(name, env_file, environ) or read_stored_key(name, path)) for name in KEY_NAMES}
