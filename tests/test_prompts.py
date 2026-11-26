"""Versioned prompts: v1 is byte-identical to the pre-modular prompts (the evaluation baseline); v2 adds modules."""

import hashlib

import pytest

from engine.prompts import catalog, compose, current_version

ORIGINAL_SHA256 = {  # sha256 of the monolithic prompts before modularisation (2026-11-22)
    "backend": "ca97b429f189ae6a76527af655b12d733371e3e9c5f7c230734f2753af3859c7",
    "frontend": "a60a9320a09a2ed0c2bb2e264cccfa639394b7b0e0bfa51fbfbd4fe16417a042",
    "planner": "530d2f64be173f7c3ec731809a608821acbe064a6ba4c6ba6703757bbf5dd510",
}


@pytest.mark.parametrize("role", list(ORIGINAL_SHA256))
def test_v1_is_byte_identical_baseline(role):
    assert hashlib.sha256(compose(role, "v1").text.encode()).hexdigest() == ORIGINAL_SHA256[role]


def test_v2_extends_v1_with_shared_modules():
    for role in ("backend", "frontend"):
        v1, v2 = compose(role, "v1"), compose(role, "v2")
        assert "shared/security_baseline" in v2.modules and set(v1.modules) < set(v2.modules)
        assert v2.text.rstrip().endswith(v1.text.rstrip().splitlines()[-1])  # output format / CCR stay last
    assert "self_check_v2" in " ".join(compose("planner", "v2").modules)


def test_version_selection(monkeypatch):
    monkeypatch.delenv("AF_PROMPT_VERSION", raising=False)
    monkeypatch.delenv("AF_PROMPT_VERSION_BACKEND", raising=False)
    assert current_version("backend") == "v2"  # per-role default (roles.toml defaults)
    assert current_version("frontend") == "v1" and current_version("planner") == "v1"
    monkeypatch.setenv("AF_PROMPT_VERSION", "v2")
    assert compose("frontend").version == "v2"
    monkeypatch.setenv("AF_PROMPT_VERSION_BACKEND", "v1")
    assert compose("backend").version == "v1"
    monkeypatch.setenv("AF_PROMPT_VERSION", "v9")
    with pytest.raises(ValueError):
        compose("planner")


def test_catalog_lists_digests():
    c = catalog()
    assert set(c) >= {"backend", "frontend", "planner"} and "v2" in c["backend"]["versions"]
