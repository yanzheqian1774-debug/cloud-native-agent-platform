"""Bounded config selection does not alter legacy models, roots or authority."""

import json
from types import SimpleNamespace as NS

import pytest
from agent_console.model_governance import ModelGovernanceError
from agent_console.native_wait_configuration import (
    DurableWaitConfiguration,
    selected_wait,
    selected_wait_digest,
    selected_wait_runtime,
    wait_key,
)
from native_wait_set_support import V7, V8, make_set


def test_exact_set_preserves_legacy_bytes_and_session_local_view(tmp_path):
    path, selected, value = make_set(tmp_path)
    old = DurableWaitConfiguration.load(value["legacy"]["path"], "a" * 64)
    assert selected.model_dump() == old.model_dump()
    key7 = (
        V7.revision.executor_id,
        V7.revision.executor_revision,
        V7.revision.configuration_digest,
    )
    key8 = (
        V8.revision.executor_id,
        V8.revision.executor_revision,
        V8.revision.configuration_digest,
    )
    assert selected_wait(selected, key7).model_dump() == old.model_dump()
    assert selected_wait_digest(selected, key8) == value["successor"]["sha256"]
    pool = object()
    runtime = NS(durable_wait=selected, pool=pool, config={"same": "original"})
    seven = selected_wait_runtime(runtime, key7)
    eight = selected_wait_runtime(runtime, key8)
    assert runtime.durable_wait is selected
    assert seven.durable_wait.model_dump() == old.model_dump()
    assert (
        seven.durable_wait.executorRevision == "7"
        and eight.durable_wait.executorRevision == "8"
    )
    assert seven.pool is eight.pool is pool and seven.config is runtime.config
    assert json.loads(path.read_text()) == value


@pytest.mark.parametrize(
    "bad",
    [
        ("native-document-review", "9", "a" * 64),
        ("native-document-review", "8", "0" * 64),
        ("other", "8", "a" * 64),
    ],
)
def test_unknown_or_wrong_tuple_never_falls_back(tmp_path, bad):
    _, selected, _ = make_set(tmp_path)
    with pytest.raises(ValueError, match="EXECUTOR_BINDING_CHANGED"):
        selected_wait(selected, bad)


def test_changed_pinned_file_and_wrong_loop_refuse(tmp_path):
    path, selected, value = make_set(tmp_path)
    from pathlib import Path

    child = Path(value["successor"]["path"])
    child.write_bytes(child.read_bytes() + b" ")
    key = wait_key(selected.successor)
    with pytest.raises(ModelGovernanceError, match="EVIDENCE_CHANGED"):
        selected_wait(selected, key)
    with pytest.raises(ValueError, match="RUNTIME_BINDING_CHANGED"):
        DurableWaitConfiguration.load(path, "b" * 64)


def test_formal_composition_registers_only_two_exact_wait_executors(
    tmp_path, monkeypatch
):
    from agent_console import prepared_native_composition as composition
    from agent_console.native_document_skill import NativeDurableDocumentSkillExecutor
    from agent_console.skill_invocation_domain import SkillInvocationError
    from agent_runtime.native_loop import digest

    runtime = tmp_path / "native.json"
    runtime.write_text(json.dumps({"original": "loop"}))
    path, _, _ = make_set(tmp_path / "waits", digest(json.loads(runtime.read_text())))

    class RegistryReached(Exception):
        pass

    def capture(_url, _migrations, _none, _policy, registry):
        assert isinstance(registry.resolve(V7.revision), V7)
        assert isinstance(registry.resolve(V8.revision), V8)
        with pytest.raises(SkillInvocationError):
            registry.resolve(NativeDurableDocumentSkillExecutor.revision)
        raise RegistryReached

    monkeypatch.setattr(composition, "compose_governed_skill_invocation", capture)
    with pytest.raises(RegistryReached):
        composition.compose(
            None,
            "unused",
            None,
            None,
            None,
            None,
            native_loop_path=runtime,
            durable_wait_path=path,
        )


def test_wrong_pinned_exact_version_refuses(tmp_path):
    path, _, value = make_set(tmp_path)
    value["successor"] = value["legacy"]
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        DurableWaitConfiguration.load(path, "a" * 64)


def test_set_does_not_silently_extend_human_window(tmp_path):
    from hashlib import sha256
    from pathlib import Path

    path, _, value = make_set(tmp_path)
    child = Path(value["successor"]["path"])
    changed = json.loads(child.read_text())
    changed["maximumHumanWaitSeconds"] += 1
    child.write_text(json.dumps(changed))
    value["successor"]["sha256"] = sha256(child.read_bytes()).hexdigest()
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="HUMAN_WINDOW_CHANGED"):
        DurableWaitConfiguration.load(path, "a" * 64)


@pytest.mark.parametrize("receipt", ["correct", "changed", "missing"])
def test_command_readback_uses_original_program_selected_pin(
    tmp_path, monkeypatch, receipt
):
    from datetime import UTC, datetime, timedelta

    import agent_console.ontology_execution as ontology
    import agent_console.owned_resource_assembly as assembly
    import agent_console.prepared_execution_lineage as lineage
    from agent_console.authority_contracts import AuthorityError, CredentialId
    from agent_console.execution_domain import ScopeIdentity
    from agent_console.native_wait_command_access import NativeWaitCommandAccess

    _, configuration, value = make_set(tmp_path)
    expiry = datetime.now(UTC) + timedelta(hours=1)
    source = NS(digest="d" * 64)
    p = NS(digest="preparation", source_snapshot=source)
    command = NS(
        principal_id="human:test",
        scope=ScopeIdentity("ns", "domain"),
        credential_id=CredentialId("synthetic"),
        authentication_source="BROWSER_SESSION",
        attempt_id="attempt",
    )
    cp = NS(
        executor_id=V8.revision.executor_id,
        executor_revision=V8.revision.executor_revision,
        executor_configuration_digest=V8.revision.configuration_digest,
        identity=NS(
            preparation_digest="preparation",
            task_id="task",
            skill_key=("ns", "domain", "invocation"),
        ),
        root_key="invocation",
        source_digest=source.digest,
        model_profile_digest="a" * 64,
        maximum_decisions=8,
        authority_expires_at=expiry - timedelta(minutes=1),
    )
    runtime = NS(
        durable_wait=configuration,
        authorize_current=lambda *_: True,
        expiry=expiry,
        generation=NS(policy_version="original"),
        config=dict(modelRuntimeDigest="a" * 64, maximumDecisions=8),
    )
    monkeypatch.setattr(
        lineage, "prepared_attempt", lambda *_: dict(preparation={}, task_id="task")
    )
    monkeypatch.setattr(ontology, "parse_preparation", lambda _: p)
    monkeypatch.setattr(
        assembly,
        "prepared_binding",
        lambda *_: NS(scope=NS(source=source), expires_at=expiry),
    )
    observed = []

    def execute(sql, params):
        observed.append(params)
        assert params == ("ns", "domain", "invocation", "invocation:0:MODEL:receipt")
        row = (
            None
            if receipt == "missing"
            else {
                "result": {
                    "selectedWaitDigest": value["successor"]["sha256"]
                    if receipt == "correct"
                    else "0" * 64
                }
            }
        )
        return NS(fetchone=lambda: row)

    owner = NativeWaitCommandAccess(runtime, None, NS(owned_business=object()))
    if receipt == "correct":
        owner._authorize(NS(execute=execute), cp, command)
    else:
        with pytest.raises(
            AuthorityError, match="NATIVE_WAIT_SELECTED_CONFIGURATION_CHANGED"
        ):
            owner._authorize(NS(execute=execute), cp, command)
    assert len(observed) == 1
