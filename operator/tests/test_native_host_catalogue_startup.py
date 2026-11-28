# ruff: noqa: F401,F811 -- Reuse original controlled startup fixture only.
"""Actual StartupObservation key/source pins, not merely Configuration parser."""

import hashlib
import json
from pathlib import Path

import pytest
from agent_operator.native_host_startup import StartupObservation
from test_native_host_startup import save, setup

KEY = "OWNED_BUSINESS_CATALOGUE_CONTEXT_POLICY"


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "missing-human",
        "service-principal",
        "service-env",
        "wrong-pin",
        "unpinned-env",
        "missing-runtime-source",
        "missing-reader-source",
    ],
)
def test_human_catalogue_startup_exact_policy_and_source(
    setup, tmp_path, monkeypatch, case
):
    from agent_console import (
        bound_service_execution,
        catalogue_business_work_reader,
        catalogue_dialogue_runtime,
    )

    path, cfg, assembly = setup
    policy = tmp_path / "catalogue-context.json"
    policy_hash = save(policy, {"synthetic": "exact pin only"})
    monkeypatch.setenv(KEY, str(policy))
    monkeypatch.setenv("OWNED_BUSINESS_ADMISSION_POLICY", str(policy))
    cfg["principalId"] = "human:ordinary-test"
    cfg["policyFiles"].update(
        {KEY: policy_hash, "OWNED_BUSINESS_ADMISSION_POLICY": policy_hash}
    )
    manifest_path = Path(cfg["manifestPath"])
    manifest = json.loads(manifest_path.read_text())
    for module in (
        catalogue_dialogue_runtime,
        catalogue_business_work_reader,
        bound_service_execution,
    ):
        name = module.__name__.split(".")[-1] + ".py"
        source = tmp_path / name
        source.write_text(name)
        monkeypatch.setattr(module, "__file__", str(source))
        manifest["sourceHashes"][name] = hashlib.sha256(source.read_bytes()).hexdigest()
    if case == "missing-human":
        cfg["policyFiles"].pop("OWNED_BUSINESS_ADMISSION_POLICY")
        monkeypatch.delenv("OWNED_BUSINESS_ADMISSION_POLICY")
    elif case == "service-principal":
        cfg["principalId"] = "service:test-only"
    elif case == "service-env":
        monkeypatch.setenv("NATIVE_BOUND_SERVICE_EXECUTION_POLICY", str(policy))
        cfg["policyFiles"]["NATIVE_BOUND_SERVICE_EXECUTION_POLICY"] = policy_hash
    elif case == "wrong-pin":
        cfg["policyFiles"][KEY] = "0" * 64
    elif case == "unpinned-env":
        cfg["policyFiles"].pop(KEY)
    elif case == "missing-runtime-source":
        manifest["sourceHashes"].pop("catalogue_dialogue_runtime.py")
    elif case == "missing-reader-source":
        manifest["sourceHashes"].pop("catalogue_business_work_reader.py")
    cfg["manifestDigest"] = save(manifest_path, manifest)
    save(path, cfg)
    if case == "valid":
        observed = StartupObservation(path, assembly)
        result = observed.current()
        assert observed.files[str(policy)] == policy_hash
        assert result["observation"]["principalId"] == "human:ordinary-test"
        assert str(tmp_path / "catalogue_dialogue_runtime.py") in observed.files
        assert str(tmp_path / "catalogue_business_work_reader.py") in observed.files
    else:
        with pytest.raises(ValueError, match="STARTUP_PROVENANCE_INVALID"):
            StartupObservation(path, assembly)
