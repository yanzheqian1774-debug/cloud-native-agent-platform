"""Private request compatibility and explicit configured issuer bounds."""

from datetime import UTC, datetime, timedelta

import pytest
from agent_console.planning_source_change import SourceChangeRequest
from agent_console.resource_automation_policy import (
    AutomationPolicy,
    SourceRebindAuthority,
    SourceRebindAutomationPolicy,
)
from pydantic import ValidationError


def request():
    ref = dict(resource_id="a", revision_id="1", digest="a" * 64)
    return dict(
        plan_version=1,
        plan_digest="b" * 64,
        expected_proposal_revision=1,
        old_source=ref,
        new_source={**ref, "resource_id": "b"},
        reason="Use B",
        idempotency_key="change",
    )


def test_legacy_request_has_original_keys_even_with_exclude_none():
    value = SourceChangeRequest.model_validate(request())
    expected = {**request(), "new_target": None, "criterion_revision_map": {}}
    assert value.model_dump(mode="json") == expected
    assert value.model_dump(mode="json", exclude_none=True) == {
        k: v for k, v in expected.items() if v is not None
    }


@pytest.mark.parametrize(
    "extra",
    [
        dict(criteria_rebind="SAME_MEANING_SOURCE_V1"),
        dict(confirmed_difference_digest="a" * 64),
        dict(change_origin=dict(conversation_id="chat", message_id="m")),
    ],
)
def test_rebind_needs_exact_message_and_explicit_version(extra):
    with pytest.raises(ValidationError):
        SourceChangeRequest.model_validate({**request(), **extra})


def permit():
    return dict(
        namespace="s5-323-demo",
        securityDomain="isolated-real-demo",
        subjects=["human:demo323-approver"],
        ownedPolicyDigests=["a" * 64],
        authorizationBasisDigests=["b" * 64],
        expiresAt=datetime.now(UTC) + timedelta(hours=1),
    )


@pytest.mark.parametrize(
    "wrong",
    [
        dict(subjects=["human:unknown"]),
        dict(namespace="other"),
        dict(ownedPolicyDigests=["report-not-proof"]),
        dict(authorizationBasisDigests=[]),
        dict(expiresAt=datetime.now()),
        dict(budgetCalls=300),
    ],
)
def test_authority_perimeter_is_finite(wrong):
    with pytest.raises(ValidationError):
        SourceRebindAuthority.model_validate({**permit(), **wrong})


def test_v1_cannot_silently_carry_rebind_authority():
    fields = dict(
        policyId="resource",
        policyVersion="1",
        issuer="service:issuer",
        credentialPath="/private/not-read",
        kubeconfigPath="/private/not-read",
        kubeContext="test",
        workScopes=[],
    )
    with pytest.raises(ValidationError):
        AutomationPolicy.model_validate({**fields, "sourceRebind": permit()})
    configured = SourceRebindAutomationPolicy.model_validate(
        {
            **fields,
            "schemaVersion": "resource-preparation-policy.v2-source-rebind",
            "sourceRebind": permit(),
        }
    )
    assert configured.sourceRebind.subjects == ("human:demo323-approver",)


@pytest.mark.parametrize("document", [None, [], "invalid", 3])
def test_legacy_load_nonobjects_keep_structured_validation(tmp_path, document):
    import json

    path = tmp_path / "policy.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValidationError):
        AutomationPolicy.load(path)
