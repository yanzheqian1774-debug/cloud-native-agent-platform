# ruff: noqa: F401,F811 -- Original local configuration fixture.
"""Optional dialogue context is pinned to Human, never Service fallback."""

import hashlib

import pytest
from agent_operator.native_host_service_config import Configuration
from agent_operator.native_host_service_state import write
from test_native_host_service_config import configured

KEY = "OWNED_BUSINESS_CATALOGUE_CONTEXT_POLICY"


def test_dialogue_file_requires_exact_pin_and_human_owner(
    configured, monkeypatch, tmp_path
):
    path, value = configured
    policy = tmp_path / "dialogue.json"
    write(policy, {"explicit": "test-only"})
    monkeypatch.setenv(KEY, str(policy))
    with pytest.raises(ValueError, match="POLICY_BINDING"):
        Configuration(path)
    value["policyFiles"][KEY] = hashlib.sha256(policy.read_bytes()).hexdigest()
    write(path, value)
    current = Configuration(path)
    current.verify()
    policy.write_text("changed")
    with pytest.raises(ValueError, match="PINNED_SOURCE_CHANGED"):
        current.verify()


def test_dialogue_never_borrows_service_or_missing_human_policy(
    configured, monkeypatch, tmp_path
):
    path, _value = configured
    policy = tmp_path / "dialogue.json"
    write(policy, {"explicit": "test-only"})
    monkeypatch.setenv(KEY, str(policy))
    monkeypatch.delenv("OWNED_BUSINESS_ADMISSION_POLICY")
    with pytest.raises(ValueError, match="CATALOGUE_HUMAN_OWNER_REQUIRED"):
        Configuration(path)
    monkeypatch.setenv("NATIVE_BOUND_SERVICE_EXECUTION_POLICY", str(policy))
    with pytest.raises(ValueError, match="CATALOGUE_HUMAN_OWNER_REQUIRED"):
        Configuration(path)
