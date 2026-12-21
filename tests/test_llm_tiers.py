"""OpenRouter is the primary model provider: it leads every tier and one key serves every role.

Kept apart from tests/test_llm_router.py, which the CI Python gate skips (python-exclusions.json).
Offline: the settings file points at a path that does not exist and the keys are passed in.
"""

from athena.llm.router import ROLE_TIERS, TIERS, build_router


def test_every_tier_starts_with_openrouter():
    for tier, entries in TIERS.items():
        assert entries[0][0] == "openrouter", tier


def test_openrouter_key_alone_serves_every_role(tmp_path):
    router = build_router(env_file=tmp_path / "none.env", environ={"OPENROUTER_API_KEY": "k"})
    for role in ROLE_TIERS:
        names = router.client_for(role).names
        assert names and all(n.startswith("openrouter:") for n in names), role
