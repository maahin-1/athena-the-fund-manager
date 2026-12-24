"""The limits of design section 5.2 are written twice, in Python and in Rust: they must be equal. The Rust constants are read from
the source text of ``terminal/src/models.rs``."""
from __future__ import annotations

import re
from pathlib import Path

from athena.llm import custom, picks
from athena.llm.agent_client import MODEL_ID

RUST = (Path(__file__).resolve().parents[1] / "terminal" / "src" / "models.rs").read_text(encoding="utf-8")


def rust_number(name: str) -> int:
    found = re.search(rf"pub const {name}: usize = (\d+);", RUST)
    assert found, f"{name} is not a number constant of models.rs"
    return int(found.group(1))


def test_rust_limits_equal_python():
    assert rust_number("CUSTOM_ID_MAX") == custom.CUSTOM_ID_MAX == 24
    assert rust_number("LABEL_MAX") == custom.LABEL_MAX == 40
    assert rust_number("BASE_URL_MAX") == custom.BASE_URL_MAX == 200
    assert rust_number("CUSTOM_MODELS_MAX") == custom.MODELS_MAX == 8


def test_rust_model_id_length_equals_the_python_pattern():
    quantifier = re.search(r"\{0,(\d+)\}\)?$", MODEL_ID.pattern)
    assert quantifier, MODEL_ID.pattern
    assert rust_number("MODEL_ID_MAX") == int(quantifier.group(1)) + 1 == 100
    assert MODEL_ID.fullmatch("a" * 100) and not MODEL_ID.fullmatch("a" * 101)


def test_rust_roles_equal_python():
    found = re.search(r"pub const PICK_ROLES: \[&str; (\d+)\] = \[([^\]]*)\];", RUST)
    assert found
    roles = tuple(re.findall(r'"([^"]+)"', found.group(2)))
    assert roles == picks.ROLES and int(found.group(1)) == len(roles)


def test_the_custom_id_pattern_is_the_one_in_the_design():
    assert custom._ID.pattern == r"[a-z][a-z0-9-]{0,23}"
    assert custom.CUSTOM_ID_MAX == 1 + 23


def rust_text(name: str) -> str:
    found = re.search(rf'pub const {name}: &str = "([^"]*)";', RUST)
    assert found, f"{name} is not a text constant of models.rs"
    return found.group(1)


def test_rust_custom_id_texts_equal_python():
    assert rust_text("CUSTOM_ID_SHAPE_TEXT") == custom._MSG_ID
    assert rust_text("CUSTOM_ID_CLASH_TEXT") == custom._MSG_CLASH


def test_refresh_limits_are_those_of_the_design():
    """Section 10 of the more-coding-agents design: the refresh job's limits live only in Rust."""
    assert rust_number("REFRESH_ROUTES_MAX") == 12
    found = re.search(r"pub const REFRESH_LIMIT: Duration = Duration::from_secs\((\d+)\);", RUST)
    assert found, "REFRESH_LIMIT is not a duration constant of models.rs"
    assert int(found.group(1)) == 90


def test_ack_versions_and_contained_agents_equal_python():
    from athena.llm import acks
    from athena.llm.agent_client import AGENTS

    found = re.search(r"pub const ACK_VERSIONS: \[\(&str, &str\); (\d+)\] = \[([^\]]*)\];", RUST)
    assert found, "ACK_VERSIONS is not a pair table of models.rs"
    pairs = re.findall(r'\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\)', found.group(2))
    assert dict(pairs) == acks.ACK_VERSIONS and int(found.group(1)) == len(pairs) == len(acks.ACK_VERSIONS)
    found = re.search(r"pub const CONTAINED_AGENTS: \[&str; (\d+)\] = \[([^\]]*)\];", RUST)
    assert found, "CONTAINED_AGENTS is not a name table of models.rs"
    names = re.findall(r'"([^"]+)"', found.group(2))
    contained = {n for n, s in AGENTS.items() if s.contained}
    assert set(names) == contained == set(acks.ACK_VERSIONS) and int(found.group(1)) == len(names) == len(contained)
    assert rust_number("ACK_BODY_MAX") == 1024
