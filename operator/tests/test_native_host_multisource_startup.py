# ruff: noqa: F401,F811 -- Original controlled startup fixture, no real manager.
"""New exact reader cold sources; no permission, process or activation claims."""

import hashlib
import json
from pathlib import Path

import pytest
from agent_operator.native_host_startup import (
    MULTISOURCE_NATIVE_READER_SOURCES,
    StartupObservation,
)
from test_native_host_startup import save, setup


@pytest.mark.parametrize("case", ["valid", "missing-v6-source", "wrong-v6-pin"])
def test_v6_private_reader_requires_whole_declared_source_closure(
    setup, tmp_path, monkeypatch, case
):
    from agent_console import catalogue_business_work_reader, catalogue_dialogue_runtime

    path, cfg, assembly = setup
    policy = tmp_path / "catalogue.json"
    policy_sha = save(
        policy,
        {
            "schemaVersion": "f3-catalogue-multisource-admission.v1",
            "synthetic": "provenance-only fixture",
        },
    )
    key = "OWNED_BUSINESS_CATALOGUE_CONTEXT_POLICY"
    for name in (key, "OWNED_BUSINESS_ADMISSION_POLICY"):
        monkeypatch.setenv(name, str(policy))
        cfg["policyFiles"][name] = policy_sha
    manifest_path = Path(cfg["manifestPath"])
    manifest = json.loads(manifest_path.read_text())
    for module in (catalogue_dialogue_runtime, catalogue_business_work_reader):
        file = tmp_path / (module.__name__.split(".")[-1] + ".py")
        file.write_text(file.name)
        monkeypatch.setattr(module, "__file__", str(file))
        manifest["sourceHashes"][file.name] = hashlib.sha256(
            file.read_bytes()
        ).hexdigest()
    for name in MULTISOURCE_NATIVE_READER_SOURCES:
        file = tmp_path / name
        file.write_text(name)
        manifest["sourceHashes"][name] = hashlib.sha256(file.read_bytes()).hexdigest()
    if case == "missing-v6-source":
        manifest["sourceHashes"].pop("catalogue_multisource_provenance.py")
    if case == "wrong-v6-pin":
        manifest["sourceHashes"]["catalogue_multisource_provenance.py"] = "0" * 64
    cfg["manifestDigest"] = save(manifest_path, manifest)
    save(path, cfg)
    if case == "valid":
        observed = StartupObservation(path, assembly)
        assert all(
            str(tmp_path / name) in observed.files
            for name in MULTISOURCE_NATIVE_READER_SOURCES
        )
    else:
        with pytest.raises(ValueError, match="STARTUP_PROVENANCE_INVALID"):
            StartupObservation(path, assembly)
