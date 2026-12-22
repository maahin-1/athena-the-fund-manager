"""The broker verification report and the code must not drift apart.

The report (docs/brokers/verification-2026-12.md) is read as text; adapters are only imported, never built, so nothing here
reads a settings file, logs in or touches the network.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

from athena.brokers import registry
from athena.brokers.live import ADAPTERS

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs" / "brokers" / "verification-2026-12.md"
HEADINGS = (
    "Implements", "Checked against the published documentation", "Could not be checked", "Offline tests",
    "The paper path", "Needs a real account", "Defects found and fixed",
)
OWNER_SECTIONS = ("Needs a real account", "The owner's checklist")
_CALL = re.compile(r"^- (funds|holdings|orders|place|cancel): (GET|POST|DELETE) `([^`]+)`", re.MULTILINE)
_COUNT = re.compile(r"^- Status mapping: (\d+) mapped strings", re.MULTILINE)


def _text() -> str:
    return REPORT.read_text(encoding="utf-8")


def _split(text: str, level: str) -> dict[str, str]:
    """{heading: body} for the headings that start with `level` (e.g. '## ')."""
    parts = re.split(rf"^{re.escape(level)}(.+)$", text, flags=re.MULTILINE)
    return {parts[i].strip(): parts[i + 1] for i in range(1, len(parts), 2)}


def _broker_sections() -> dict[str, str]:
    """{adapter key: its section}; the heading names the key as `(key `x`)`."""
    out = {}
    for heading, body in _split(_text(), "## ").items():
        found = re.search(r"\(key `(\w+)`\)", heading)
        if found:
            out[found.group(1)] = body
    return out


def _source(key: str) -> str:
    module = ADAPTERS[key][0]
    return Path(importlib.import_module(module).__file__).read_text(encoding="utf-8")


def test_the_report_has_a_section_for_every_adapter():
    sections = _broker_sections()
    assert sorted(sections) == sorted(ADAPTERS)
    for key, body in sections.items():
        assert list(_split(body, "### ")) == list(HEADINGS), key


def test_every_endpoint_the_report_lists_appears_in_that_adapters_source():
    for key, body in _broker_sections().items():
        implements = _split(body, "### ")["Implements"]
        calls = _CALL.findall(implements)
        assert [name for name, _method, _path in calls] == ["funds", "holdings", "orders", "place", "cancel"], key
        source = _source(key)
        for name, method, path in calls:
            assert re.search(r'["}]' + re.escape(path) + '"', source), (key, name, path)  # as a whole string (or the end of an f-string), not a fragment of another one
            assert f'"{method}"' in source, (key, name, method)


def test_the_class_the_report_names_is_the_one_the_adapter_registers():
    for key, body in _broker_sections().items():
        module, cls = ADAPTERS[key]
        implements = _split(body, "### ")["Implements"]
        assert f"Class: `{cls}` in module `{module}`" in implements, key


def test_the_status_counts_in_the_report_match_the_adapters():
    counts = {}
    for key in ADAPTERS:
        module = importlib.import_module(ADAPTERS[key][0])
        table = next(getattr(module, name) for name in ("STATUS_MAP", "_STATUS") if hasattr(module, name))
        counts[key] = len(table)
    for key, body in _broker_sections().items():
        found = _COUNT.search(_split(body, "### ")["Implements"])
        assert found and int(found.group(1)) == counts[key], (key, counts[key])


def test_every_settings_name_the_registry_lists_is_in_the_report_and_no_value_is():
    sections = _broker_sections()
    for key, body in sections.items():
        info = next(b for b in registry.BROKERS if b.key == key)
        implements = _split(body, "### ")["Implements"]
        for name in info.settings:
            assert f"`{name}`" in implements, (key, name)
            assert not re.search(rf"{name}\s*[=:]\s*\S", implements), (key, name)  # a name, never a value
        module = importlib.import_module(ADAPTERS[key][0])
        cls = getattr(module, ADAPTERS[key][1])
        for name in (*cls.SETTINGS, *cls.OPTIONAL_SETTINGS):
            assert f"`{name}`" in implements, (key, name)
    assert not re.search(r"\b[A-Z][A-Z_]{2,}(?:KEY|TOKEN|SECRET|PIN|CODE)\s*=\s*\S", _text())


def test_the_report_claims_no_live_order_login_or_account_read():
    text = _text()
    cut = text
    for heading in OWNER_SECTIONS:  # the owner's list says what a person will do; it is allowed to name these steps
        cut = re.sub(rf"^#+ {re.escape(heading)}\n.*?(?=^#{{2,3}} |\Z)", "", cut, flags=re.MULTILINE | re.DOTALL)
    lowered = cut.lower()
    for phrase in ("live-tested", "logged in to", "placed a real", "verified"):
        assert phrase not in lowered, phrase


def test_the_registry_marks_no_adapter_live_tested():
    for info in registry.BROKERS:
        if info.key != "paper":
            assert info.live_tested is False, info.key
    assert not any("live-tested" in line for line in registry.describe() if not line.startswith("Paper"))


_CHECKED_LINE = re.compile(r"^- .*https?://\S+.*\b\d{4}-\d{2}-\d{2}\b", re.MULTILINE)


def test_every_checked_line_has_a_url_and_a_date():
    for key, body in _broker_sections().items():
        checked = _split(body, "### ")["Checked against the published documentation"]
        lines = [line for line in checked.splitlines() if line.startswith("- ")]
        assert lines, key
        assert all(_CHECKED_LINE.match(line) for line in lines), key
