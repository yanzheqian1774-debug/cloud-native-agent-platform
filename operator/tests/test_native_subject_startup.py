"""New source completeness guard only; not a running Native host observation."""


# ruff: noqa: F811 -- pytest injects the imported fixture by parameter name.

import hashlib
import json
from pathlib import Path

import pytest
from agent_console import provider_budget_subject_basis
from agent_operator import native_host_startup as startup
from test_native_host_startup import (
    save,
    setup,  # noqa: F401
)


@pytest.mark.parametrize(
    "missing",
    [None, "provider_budget_context_adoption.py", "provider_budget_extension.py"],
)
def test_subject_budget_requires_both_cold_budget_sources(setup, monkeypatch, missing):
    path, cfg, assembly = setup
    root = path.parent
    original_module = Path(provider_budget_subject_basis.__file__)
    names = (
        "provider_budget_subject_basis.py",
        "provider_budget_context_adoption.py",
        "provider_budget_extension.py",
        "test_subject_identity.py",
        "test_subject_owned_policy.py",
        "native_loop_runtime.py",
        "plan_suggestion_runtime.py",
        "task_delegation.py",
    )
    manifest = json.loads(Path(cfg["manifestPath"]).read_text())
    for name in names:
        p = root / name
        p.write_bytes(original_module.with_name(name).read_bytes())
        if name != missing:
            manifest["sourceHashes"][name] = hashlib.sha256(p.read_bytes()).hexdigest()
    monkeypatch.setattr(
        provider_budget_subject_basis, "__file__", str(root / original_module.name)
    )
    cfg["manifestDigest"] = save(Path(cfg["manifestPath"]), manifest)
    pin_path = root / "subject.json"
    pin_sha = save(pin_path, {"syntheticSourceCompletenessFixtureOnly": True})
    runtime = root / "runtime.json"
    runtime_sha = save(runtime, {"synthetic": True})
    loop = root / "loop.json"
    loop_sha = save(
        loop,
        dict(
            modelRuntimeFile=str(runtime),
            modelRuntimeDigest=runtime_sha,
            subjectBudgetPolicy=dict(path=str(pin_path), sha256=pin_sha),
        ),
    )
    monkeypatch.setenv("NATIVE_LOOP_RUNTIME_FILE", str(loop))
    cfg["policyFiles"]["NATIVE_LOOP_RUNTIME_FILE"] = loop_sha
    save(path, cfg)
    if missing:
        with pytest.raises(ValueError, match="NATIVE_HOST_STARTUP_PROVENANCE_INVALID"):
            startup.StartupObservation(path, assembly)
        assert not Path(cfg["recordPath"]).exists()
    else:
        observed = startup.StartupObservation(path, assembly)
        assert observed.files[str(pin_path)] == pin_sha
        assert all(str(root / name) in observed.files for name in names)
