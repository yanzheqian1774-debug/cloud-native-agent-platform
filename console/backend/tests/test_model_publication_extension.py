import json
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest
from agent_console.model_governance import ModelGovernanceError
from agent_console.model_policy_approval import (
    ModelPublicationPolicy,
    ModelPublicationPolicyV2,
    digest,
    parse_policy,
)
from agent_console.model_policy_approval_postgres import ModelPolicyPublicationOwner
from agent_console.model_publication_extension import active_budget, historical_budget
from agent_console.provider_budget_extension import Extension
from test_model_policy_approval import policy_document


def v2_document(tmp_path, original=None, extension_overrides=None):
    doc = deepcopy(original or policy_document(tmp_path))

    def pin(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        return dict(path=str(path), sha256=sha256(path.read_bytes()).hexdigest())

    authorization = pin("extension-authorization.json", {"original": "200/$20"})
    value = Extension.model_validate(
        dict(
            schemaVersion="provider-budget-extension.v1",
            extensionId="extension",
            namespace=doc["namespace"],
            securityDomain=doc["securityDomain"],
            ledgerId=doc["ledgerId"],
            allowanceId=doc["allowanceId"],
            allowanceDigest=doc["allowanceDigest"],
            rootPolicyDigest="a" * 64,
            authorizationEvidenceDigest=authorization["sha256"],
            previousCallCap=100,
            previousCostCapMicrousd=10000000,
            additionalCalls=100,
            additionalCostMicrousd=10000000,
            callCap=200,
            totalCostCapMicrousd=20000000,
            notBefore="2026-11-01T00:00:00+00:00",
            expiresAt=doc["expiresAt"],
            contextBases=[],
            externalWrites=False,
        )
    )
    value = Extension.model_validate(
        value.model_dump(mode="json") | (extension_overrides or {})
    )
    selection = dict(
        schemaVersion="provider-budget-extension-selection.v1",
        namespace=value.namespace,
        securityDomain=value.securityDomain,
        ledgerId=value.ledgerId,
        allowanceId=value.allowanceId,
        extensionId=value.extensionId,
        extensionDigest=digest(value.model_dump(mode="json")),
        authorizationEvidenceDigest=authorization["sha256"],
    )
    doc.update(
        schemaVersion="model-standing-publication.v2",
        cumulativeCallCap=200,
        cumulativeCostMicrousd=20000000,
        budgetExtension=dict(
            selection=selection,
            selector=pin("selector.json", selection),
            authorizationEvidence=authorization,
            activationCommandId="activate-original",
        ),
    )
    return doc, value


class Records:
    def __init__(self, policy, value):
        selected = policy.budgetExtension.selection.model_dump(mode="json")
        self.extension = dict(
            extension_id=value.extensionId,
            allowance_id=value.allowanceId,
            record=value.model_dump(mode="json"),
            digest=digest(value.model_dump(mode="json")),
        )
        record = dict(
            schemaVersion="provider-budget-extension-activation.v1",
            selection=selected,
            commandId="activate-original",
        )
        self.activation = dict(
            allowance_id=value.allowanceId,
            extension_id=value.extensionId,
            command_id="activate-original",
            record=record,
            digest=digest(record),
        )

    def execute(self, sql, params):
        self.row = self.activation if "extension_activations" in sql else self.extension
        return self

    def fetchone(self):
        return self.row


def test_v1_serialization_unchanged_and_v2_private_load(tmp_path):
    original = policy_document(tmp_path)
    before = ModelPublicationPolicy.model_validate(original)
    assert parse_policy(original).model_dump(mode="json") == before.model_dump(
        mode="json"
    )
    assert parse_policy(original).digest == before.digest
    doc, _ = v2_document(tmp_path, original)
    path = tmp_path / "v2.json"
    path.write_text(json.dumps(doc))
    path.chmod(0o600)
    policy = ModelPublicationPolicy.load(path)
    assert isinstance(policy, ModelPublicationPolicyV2)
    assert (
        policy.evidence()["extensionSelectorDigest"]
        == doc["budgetExtension"]["selector"]["sha256"]
    )
    assert policy.allowanceDigest == before.allowanceDigest


@pytest.mark.parametrize(
    "change", ["scope", "authorization", "cap", "cost", "deadline"]
)
def test_v2_bounded_binding(tmp_path, change):
    doc, _ = v2_document(tmp_path)
    if change == "scope":
        doc["budgetExtension"]["selection"]["ledgerId"] = "new-ledger"
    elif change == "authorization":
        doc["budgetExtension"]["selection"]["authorizationEvidenceDigest"] = "0" * 64
    elif change == "cap":
        doc["cumulativeCallCap"] = 201
    elif change == "cost":
        doc["cumulativeCostMicrousd"] = 20000001
    else:
        doc["expiresAt"] = "2026-12-13T00:00:00+00:00"
    with pytest.raises((ValueError, ModelGovernanceError)):
        parse_policy(doc)


def test_selector_and_authorization_bytes_must_still_match(tmp_path):
    doc, _ = v2_document(tmp_path)
    policy = parse_policy(doc)
    from pathlib import Path

    for name in ["selector", "authorizationEvidence"]:
        path = Path(doc["budgetExtension"][name]["path"])
        old = path.read_bytes()
        path.write_bytes(b"{}")
        with pytest.raises(ModelGovernanceError, match="EVIDENCE_CHANGED"):
            policy.evidence()
        path.write_bytes(old)


def test_active_budget_uses_original_locked_require_and_exact_activation(
    tmp_path, monkeypatch
):
    from agent_console import model_publication_extension as module

    doc, value = v2_document(tmp_path)
    policy = parse_policy(doc)
    connection = Records(policy, value)
    calls = []

    def require(c, owner, *, lock):
        calls.append((c, owner.budget_extension, lock))
        return value

    monkeypatch.setattr(module, "require_extension", require)
    budget = active_budget(connection, SimpleNamespace(), policy)
    assert calls == [
        (connection, policy.budgetExtension.selection.model_dump(mode="json"), True)
    ]
    assert budget["extensionActivationCommandId"] == "activate-original"
    connection.activation["command_id"] = "other"
    with pytest.raises(Exception, match="NOT_ACTIVE"):
        active_budget(connection, SimpleNamespace(), policy)


def test_history_checks_immutable_rows_without_requiring_current_activation(
    tmp_path, monkeypatch
):
    from agent_console import model_publication_extension as module

    doc, value = v2_document(tmp_path)
    policy = parse_policy(doc)
    c = Records(policy, value)
    monkeypatch.setattr(
        module,
        "require_extension",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("not historical")),
    )
    budget = dict(
        extensionDigest=policy.budgetExtension.selection.extensionDigest,
        extensionActivationDigest=c.activation["digest"],
        extensionActivationCommandId="activate-original",
        ledgerId=policy.ledgerId,
        allowanceId=policy.allowanceId,
        expiresAt=policy.expiresAt.isoformat(),
    )
    historical_budget(c, policy, budget, value.notBefore + timedelta(days=1))
    for key in budget:
        broken = dict(budget, **{key: "changed"})
        with pytest.raises(ModelGovernanceError):
            historical_budget(c, policy, broken, value.notBefore + timedelta(days=1))
    with pytest.raises(ModelGovernanceError):
        historical_budget(c, policy, budget, value.expiresAt)
    c.extension["digest"] = "0" * 64
    with pytest.raises(ModelGovernanceError, match="EXTENSION_HISTORY_INVALID"):
        historical_budget(c, policy, budget, value.notBefore)


@pytest.mark.parametrize(
    "calls,cost,allowed",
    [
        (150, 15000000, True),
        (200, 20000000, True),
        (201, 0, False),
        (0, 20000001, False),
    ],
)
def test_cumulative_budget_uses_same_ledger_and_unknown_worst_case(
    tmp_path, monkeypatch, calls, cost, allowed
):
    from agent_console import model_policy_approval_postgres as module
    from agent_console import provider_budget_allowance

    doc, _ = v2_document(tmp_path)
    policy = parse_policy(doc)
    base = SimpleNamespace(
        callCap=100,
        totalCostCapMicrousd=10000000,
        expiresAt=policy.expiresAt,
        externalWrites=False,
        model_dump=lambda **kw: {"original": True},
    )
    monkeypatch.setattr(provider_budget_allowance, "require", lambda c, owner: base)
    monkeypatch.setattr(module, "budget_digest", lambda v: policy.allowanceDigest)
    monkeypatch.setattr(module, "active_budget", lambda c, owner, p: {})
    statements = []

    class Connection:
        def execute(self, sql, params):
            statements.append((sql, params))
            return self

        def fetchone(self):
            return dict(calls=calls, cost=cost)

    if allowed:
        result = ModelPolicyPublicationOwner._budget(Connection(), policy)
        assert (
            result["calls"] == calls and result["reservedOrSettledCostMicrousd"] == cost
        )
    else:
        with pytest.raises(ModelGovernanceError, match="ALLOWANCE_EXCEEDED"):
            ModelPolicyPublicationOwner._budget(Connection(), policy)
    assert "FOR SHARE" in statements[0][0]
    assert (
        "COALESCE(s.actual_cost_microusd,r.worst_case_cost_microusd)"
        in statements[-1][0]
    )
    assert statements[-1][1] == (
        policy.namespace,
        policy.securityDomain,
        policy.ledgerId,
    )


@pytest.mark.parametrize("change", ["digest", "cap", "cost", "expiry", "writes"])
def test_v2_does_not_replace_or_extend_original_allowance(
    tmp_path, monkeypatch, change
):
    from agent_console import model_policy_approval_postgres as module
    from agent_console import provider_budget_allowance

    doc, _ = v2_document(tmp_path)
    policy = parse_policy(doc)
    base = SimpleNamespace(
        callCap=100,
        totalCostCapMicrousd=10000000,
        expiresAt=policy.expiresAt,
        externalWrites=False,
        model_dump=lambda **kw: {"original": True},
    )
    if change == "cap":
        base.callCap = 200
    elif change == "cost":
        base.totalCostCapMicrousd = 20000000
    elif change == "expiry":
        base.expiresAt -= timedelta(seconds=1)
    elif change == "writes":
        base.externalWrites = True
    monkeypatch.setattr(provider_budget_allowance, "require", lambda c, owner: base)
    monkeypatch.setattr(
        module,
        "budget_digest",
        lambda value: "0" * 64 if change == "digest" else policy.allowanceDigest,
    )

    class Connection:
        def execute(self, *args):
            return self

        def fetchone(self):
            return {}

    with pytest.raises(ModelGovernanceError, match="ALLOWANCE_CHANGED"):
        ModelPolicyPublicationOwner._budget(Connection(), policy)
