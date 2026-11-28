"""Exact rooted mapping, unchanged old records and fail-closed runtime cases."""

import copy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.draft_provider_budget_postgres import _digest
from agent_console.provider_budget_context_adoption import (
    Adoption,
    read_context,
    validate_root,
)
from agent_console.provider_budget_extension import Extension, context_limits


def document(tmp_path):
    p = tmp_path / "evidence.json"
    p.write_text("{}")
    p.chmod(0o600)
    pin = {"path": str(p), "sha256": sha256(p.read_bytes()).hexdigest()}
    old = {
        "ledger_id": "original",
        "configuration_digest": "a" * 64,
        "profile_revision_id": "old",
        "profile_digest": "b" * 64,
        "model_target": "model:old",
        "calls": 100,
        "input_tokens": 65536,
        "output_tokens": 8192,
        "cost_microusd": 10000000,
    }
    new = {
        **old,
        "configuration_digest": "c" * 64,
        "profile_revision_id": "new",
        "profile_digest": "d" * 64,
        "model_target": "model:new",
    }
    expiry = datetime.now(UTC) + timedelta(hours=1)
    ext = Extension.model_validate(
        dict(
            schemaVersion="provider-budget-extension.v1",
            extensionId="original-extension",
            namespace="tenant",
            securityDomain="domain",
            ledgerId="original",
            allowanceId="allowance",
            allowanceDigest="e" * 64,
            rootPolicyDigest="f" * 64,
            authorizationEvidenceDigest=pin["sha256"],
            predecessorExtensionId=None,
            previousCallCap=100,
            previousCostCapMicrousd=10000000,
            additionalCalls=100,
            additionalCostMicrousd=10000000,
            callCap=200,
            totalCostCapMicrousd=20000000,
            notBefore=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
            expiresAt=expiry.isoformat(),
            contextBases=[
                dict(
                    subjectId="human:original",
                    authorizationDigest="1" * 64,
                    configurationDigest=_digest(old),
                )
            ],
            externalWrites=False,
        )
    )
    selected = dict(
        schemaVersion="provider-budget-extension-selection.v1",
        namespace="tenant",
        securityDomain="domain",
        ledgerId="original",
        allowanceId="allowance",
        extensionId=ext.extensionId,
        extensionDigest=_digest(ext.model_dump(mode="json")),
        authorizationEvidenceDigest=pin["sha256"],
    )
    command = dict(
        schemaVersion="provider-budget-context-adoption-command.v1",
        commandId="original-to-new",
        selection=selected,
        activationCommandId="old-activation",
        activationDigest="2" * 64,
        subjectId="human:original",
        authorizationDigest="1" * 64,
        oldConfiguration=old,
        newConfiguration=new,
        originalAuthorizationEvidence=pin,
        standingAuthorization=pin,
        oldRuntime=pin,
        newRuntime=pin,
        codeVerification=pin,
        publicationDecisionId="published-original-owner",
        publicationDecisionDigest="3" * 64,
        expiresAt=expiry.isoformat(),
        externalWrites=False,
    )
    return command, ext


@pytest.mark.parametrize(
    "key,value",
    [
        ("calls", 101),
        ("cost_microusd", 10000001),
        ("input_tokens", 65535),
        ("output_tokens", 8191),
        ("ledger_id", "other"),
    ],
)
def test_only_four_profile_fields_may_change(tmp_path, key, value):
    doc, _ = document(tmp_path)
    doc["newConfiguration"][key] = value
    with pytest.raises((ValueError, DraftAssistanceError)):
        Adoption.model_validate(doc)


@pytest.mark.parametrize(
    "change",
    [
        "subject",
        "authorization",
        "old-basis",
        "expiry",
        "activation",
        "extension",
        "adopted-chain",
    ],
)
def test_exact_original_root_and_activation(tmp_path, change):
    doc, value = document(tmp_path)
    if change == "subject":
        doc["subjectId"] = "human:other"
    elif change == "authorization":
        doc["authorizationDigest"] = "9" * 64
    elif change == "old-basis":
        doc["oldConfiguration"]["profile_digest"] = "8" * 64
    elif change == "expiry":
        doc["expiresAt"] = (value.expiresAt - timedelta(seconds=1)).isoformat()
    elif change == "activation":
        doc["activationDigest"] = "9" * 64
    elif change == "extension":
        doc["selection"]["extensionDigest"] = "9" * 64
    elif change == "adopted-chain":
        doc["oldConfiguration"] = doc["newConfiguration"]
        doc["newConfiguration"] = {
            **doc["oldConfiguration"],
            "configuration_digest": "4" * 64,
            "profile_revision_id": "third",
            "profile_digest": "5" * 64,
            "model_target": "model:third",
        }
    command = Adoption.model_validate(doc)
    with pytest.raises(DraftAssistanceError):
        validate_root(
            command, value, dict(command_id="old-activation", digest="2" * 64)
        )


def owner_for(command):
    return NS(
        profile=NS(scope=NS(namespace="tenant", security_domain="domain")),
        ledger_id="original",
        allowance_id="allowance",
        budget_extension=command.selection.model_dump(mode="json"),
        migration_path=Path(__file__).parents[1]
        / "migrations/0024_draft_provider_budget.sql",
    )


class Records:
    def __init__(self, owner, command, *, present=True):
        self.owner, self.command, self.present = owner, command, present
        self.now = datetime.now(UTC)
        prepared = self.now - timedelta(seconds=2)
        record = {
            "schemaVersion": "provider-budget-context-adoption.v1",
            "command": command.model_dump(mode="json"),
            "preparedAt": prepared.isoformat(),
            "evidence": {"immutable": "test"},
        }
        self.mapping = {
            "record": record,
            "digest": _digest(record),
            "prepared_at": prepared,
            "expires_at": command.expiresAt,
        }
        self.row = {
            "context_id": "actual-context",
            "tenant_id": "tenant",
            "security_domain": "domain",
            "subject_id": command.subjectId,
            "created_at": self.now - timedelta(seconds=1),
            "record": {
                "configuration": command.newConfiguration.model_dump(),
                "authorization_digest": command.authorizationDigest,
            },
            "digest": "6" * 64,
        }
        self.calls = []

    def execute(self, query, args=()):
        self.calls.append(query)
        if "to_regclass" in query:
            value = {"name": "table" if self.present else None}
        elif "schema_migrations" in query:
            p = (
                self.owner.migration_path.parent
                / "0082_provider_budget_context_adoption.sql"
            )
            value = {
                "checksum": sha256(p.read_bytes()).hexdigest(),
                "adapter": "provider-budget-context-adoption-v1",
            }
        elif "extension_activations" in query:
            value = {"command_id": "old-activation", "digest": "2" * 64}
        elif "extension_context_adoptions" in query:
            value = self.mapping
        elif "clock_timestamp" in query:
            value = {"now": self.now}
        else:
            raise AssertionError("Unexpected query, no writes allowed")
        return NS(fetchone=lambda: value)


def test_missing_table_preserves_original_and_listed_basis_does_not_query(
    tmp_path, monkeypatch
):
    from agent_console import provider_budget_extension as module

    doc, value = document(tmp_path)
    command = Adoption.model_validate(doc)
    owner = owner_for(command)
    c = Records(owner, command, present=False)
    monkeypatch.setattr(module, "require", lambda *args: value)
    assert context_limits(c, owner, c.row) == (100, 10000000)
    c.calls.clear()
    c.row["record"]["configuration"] = command.oldConfiguration.model_dump()
    assert context_limits(c, owner, c.row) == (200, 20000000)
    assert c.calls == []


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "corrupt",
        "wrong-subject",
        "old-context",
        "changed-record-time",
        "expired",
    ],
)
def test_exact_runtime_mapping_and_no_retroactive_upgrade(tmp_path, change):
    doc, value = document(tmp_path)
    command = Adoption.model_validate(doc)
    owner = owner_for(command)
    c = Records(owner, command)
    if change == "corrupt":
        c.mapping["digest"] = "0" * 64
    elif change == "wrong-subject":
        c.row["subject_id"] = "human:other"
    elif change == "old-context":
        c.row["created_at"] = c.mapping["prepared_at"] - timedelta(seconds=1)
    elif change == "changed-record-time":
        c.mapping["prepared_at"] -= timedelta(seconds=1)
    elif change == "expired":
        c.now = command.expiresAt
    if change in {"corrupt", "wrong-subject", "changed-record-time", "expired"}:
        with pytest.raises(DraftAssistanceError):
            read_context(c, owner, c.row, value)
    elif change == "old-context":
        assert read_context(c, owner, c.row, value) is None
    else:
        result = read_context(c, owner, c.row, value)
        assert result["contextId"] == "actual-context" and result[
            "basis"
        ] == command.basis().model_dump(mode="json")


def test_original_extension_v1_dispatch_proof_unchanged(tmp_path, monkeypatch):
    from agent_console import provider_budget_extension as module

    doc, value = document(tmp_path)
    command = Adoption.model_validate(doc)
    owner = owner_for(command)
    original = {
        "schemaVersion": "provider-budget-extension-basis.v1",
        "reservationId": "provider-budget-reservation:"
        + sha256(b"invocation").hexdigest(),
        "selection": owner.budget_extension,
    }
    frozen = copy.deepcopy(original)
    monkeypatch.setattr(module, "_available", lambda c: True)
    monkeypatch.setattr(module, "require", lambda *args, **kwargs: value)
    c = NS(
        execute=lambda query, args: NS(
            fetchone=lambda: {
                "extension_id": value.extensionId,
                "record": original,
                "digest": _digest(original),
            }
        )
    )
    module.dispatch(c, owner, NS(invocation_id="invocation"))
    assert original == frozen


@pytest.mark.parametrize(
    "field",
    [
        "none",
        "maximum_input_bytes",
        "maximum_output_tokens",
        "total_timeout_seconds",
        "target_format_version",
        "pepperFile",
        "pepperReference",
        "transportKind",
    ],
)
def test_runtime_protected_perimeter_does_not_hide_inside_config_digest(field):
    from dataclasses import replace

    from agent_console.provider_budget_context_adoption import profile_perimeter
    from test_draft_provider_budget_postgres import _profile

    old = _profile()
    new = replace(
        old,
        profile_revision_id="new",
        profile_digest="b" * 64,
        adapter_revision="v5-catalogue-dialogue",
        output_schema_version="conversation-understanding-wire.v5-dialogue",
    )
    old_doc = dict(
        pepperReference="same",
        pepperVersion="1",
        pepperFile="/controlled/same",
        transportKind="REAL_PROVIDER",
    )
    new_doc = dict(old_doc)
    if field in {
        "maximum_input_bytes",
        "maximum_output_tokens",
        "total_timeout_seconds",
    }:
        new = replace(new, **{field: getattr(old, field) + 1})
    elif field == "target_format_version":
        new = replace(new, target_format_version="other")
    elif field != "none":
        new_doc[field] = "other"
    if field == "none":
        profile_perimeter(old, new, old_doc, new_doc)
    else:
        with pytest.raises(DraftAssistanceError, match="RUNTIME_PERIMETER_CHANGED"):
            profile_perimeter(old, new, old_doc, new_doc)


@pytest.mark.parametrize(
    "change", ["none", "adoption-digest", "other-context", "missing-active"]
)
def test_v2_dispatch_rechecks_exact_adoption_context_and_active_parent(
    tmp_path, monkeypatch, change
):
    from agent_console import provider_budget_extension as module

    doc, value = document(tmp_path)
    command = Adoption.model_validate(doc)
    owner = owner_for(command)
    c = Records(owner, command)
    adopted = read_context(c, owner, c.row, value)
    rid = "provider-budget-reservation:" + sha256(b"invocation").hexdigest()
    record = {
        "schemaVersion": "provider-budget-extension-basis.v2",
        "reservationId": rid,
        "selection": owner.budget_extension,
        "contextAdoption": adopted,
    }
    if change == "adoption-digest":
        record["contextAdoption"]["digest"] = "0" * 64
    proof = {
        "extension_id": value.extensionId,
        "record": record,
        "digest": _digest(record),
    }
    original = c.execute

    def execute(query, args=()):
        if "reservation_extension_basis" in query:
            return NS(fetchone=lambda: proof)
        if "context_call_requests" in query:
            return NS(
                fetchone=lambda: c.row if args[0] == c.row["context_id"] else None
            )
        return original(query, args)

    c.execute = execute
    monkeypatch.setattr(module, "_available", lambda c: True)
    monkeypatch.setattr(
        module,
        "require",
        lambda *args, **kwargs: None if change == "missing-active" else value,
    )
    invocation = NS(
        invocation_id="invocation",
        context_id="other" if change == "other-context" else c.row["context_id"],
    )
    if change == "none":
        module.dispatch(c, owner, invocation)
    else:
        with pytest.raises(DraftAssistanceError, match="RESERVATION_BINDING_MISMATCH"):
            module.dispatch(c, owner, invocation)
