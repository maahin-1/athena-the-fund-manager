"""The one writer of `.athena/jobs.json`, the file that switches a data job off or changes how often it runs.

    {"disabled": ["annual_reports"], "every_hours": {"derivs": 24}}

The dashboard, the `athena` command, the MCP server and the chat all change the file through `set_enabled` and `set_every`, and nothing else writes it. Each change takes the file's short
lock (`athena.ops.filelock`), reads the file again, changes one thing and writes the whole file in one step, so two writers at once lose nothing and no reader sees half a file.

The supervisor reads the same file with `supervisor.load_config`, which ignores a bad file and runs every job. This module is stricter about writing: a file that exists but is not a jobs
file (not JSON, not an object, `disabled` not a list, `every_hours` not an object) is never overwritten, because that would destroy what the person wrote. The refusal names the file and
never its content. Keys this module does not know, and names in `disabled` that are not jobs, are kept as found."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from athena.ops import filelock
from athena.ops.supervisor import CONFIG_PATH, MAX_GAP_HOURS, TASKS, normalise_config

JOB_NAMES: tuple[str, ...] = tuple(task.name for task in TASKS)
MIN_HOURS = 0.25
MAX_HOURS = MAX_GAP_HOURS


@dataclass(frozen=True)
class Switches:
    """What the jobs file says. `present` is False when there is no file (every job is on, at its default gap). `problem` is set when the file exists but cannot be used; the
    switches are then empty, as the supervisor reads them."""

    present: bool
    disabled: tuple[str, ...]
    every_hours: dict[str, float] = field(default_factory=dict)
    problem: str = ""


class SwitchesUnusable(ValueError):
    """The jobs file exists but is not one the dashboard can change. The text holds the path and none of the content."""

    def __init__(self, path: Path):
        super().__init__(f"{path} is not a jobs file the dashboard can change; fix it or delete it")
        self.path = path


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _load(path: Path) -> dict[str, Any] | None:
    """The file's object, None when there is no file. Raises `SwitchesUnusable` when there is a file that is not a jobs file."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")  # utf-8-sig, as `supervisor.load_config` reads it: Windows tools write a byte-order mark
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise SwitchesUnusable(Path(path)) from None
    try:
        data = json.loads(text)
    except ValueError:
        raise SwitchesUnusable(Path(path)) from None
    if not isinstance(data, dict):
        raise SwitchesUnusable(Path(path))
    disabled, every = data.get("disabled"), data.get("every_hours")
    if (disabled is not None and not isinstance(disabled, list)) or (every is not None and not isinstance(every, dict)):
        raise SwitchesUnusable(Path(path))
    return data


def _view(data: dict[str, Any] | None) -> Switches:
    if data is None:
        return Switches(False, (), {})
    config = normalise_config(data)  # the supervisor's own reading, so the two cannot disagree
    return Switches(True, tuple(config.get("disabled", ())), {name: float(hours) for name, hours in config.get("every_hours", {}).items()})


def read_switches(path: Path = CONFIG_PATH) -> Switches:
    try:
        return _view(_load(path))
    except SwitchesUnusable as exc:
        return Switches(True, (), {}, problem=str(exc))


def _check_name(name: object) -> str:
    if not isinstance(name, str) or name not in JOB_NAMES:
        raise ValueError(f"unknown job: {name}; the jobs are: {', '.join(JOB_NAMES)}")
    return name


def _change(path: Path, change: Any) -> Switches:
    path = Path(path)
    with filelock.locked(path):
        data = _load(path) or {}
        change(data)
        filelock.write_json_atomic(path, data)
    return _view(data)


def _enabled_change(name: str, enabled: Any) -> Any:
    """The change that switches `name` on or off, after checking the value."""
    if not isinstance(enabled, bool):
        raise ValueError(f"enabled must be true or false, not {type(enabled).__name__}")

    def change(data: dict[str, Any]) -> None:
        names = [item for item in data.get("disabled") or [] if item != name]
        if not enabled:
            names.append(name)
        strings = sorted({item for item in names if isinstance(item, str)})
        data["disabled"] = [*strings, *(item for item in names if not isinstance(item, str))]

    return change


def set_enabled(name: str, enabled: bool, path: Path = CONFIG_PATH) -> Switches:
    """Switch a job on or off. The supervisor reads the file at its next step."""
    _check_name(name)
    return _change(path, _enabled_change(name, enabled))


def _every_change(name: str, hours: Any) -> Any:
    """The change that sets how many hours `name` waits after a good run, after checking the value."""
    if not _is_number(hours) or not math.isfinite(hours):
        raise ValueError(f"hours must be a number from {MIN_HOURS:g} to {MAX_HOURS}, not {hours!r}"[:200])
    if not MIN_HOURS <= hours <= MAX_HOURS:
        raise ValueError(f"hours must be from {MIN_HOURS:g} to {MAX_HOURS} (a job runs at most every 15 minutes and at least monthly), not {hours:g}")
    default = next(task.every_hours for task in TASKS if task.name == name)
    value: float = int(hours) if float(hours).is_integer() else float(hours)

    def change(data: dict[str, Any]) -> None:
        every = dict(data.get("every_hours") or {})
        if hours == default:
            every.pop(name, None)
        else:
            every[name] = value
        data["every_hours"] = every

    return change


def set_every(name: str, hours: float, path: Path = CONFIG_PATH) -> Switches:
    """Change how many hours a job waits after a good run. The job's default removes the override."""
    _check_name(name)
    return _change(path, _every_change(name, hours))


def set_job(name: str, enabled: bool | None = None, hours: float | None = None, path: Path = CONFIG_PATH) -> Switches:
    """Change a job's switch and/or its gap in one step: both values are checked first, then both are written together under one lock and in one write, so a refusal changes nothing and
    a fault cannot leave one half done."""
    _check_name(name)
    if enabled is None and hours is None:
        raise ValueError("nothing to change: give enabled and/or hours")
    changes = [_enabled_change(name, enabled)] if enabled is not None else []
    if hours is not None:
        changes.append(_every_change(name, hours))

    def change(data: dict[str, Any]) -> None:
        for one in changes:
            one(data)

    return _change(path, change)
