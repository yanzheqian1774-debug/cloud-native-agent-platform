"""New private policy identity, original funding and no fake owner authorization."""

import json
from hashlib import sha256
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.conversation_experience_admission import (
    LEDGER,
    ConversationExperienceAdmission,
    ExperiencePolicy,
)
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.owned_business_policy import OwnedBusinessPolicy
from agent_console.task_delegation import digest
from agent_console.test_subject_experience import (
    SubjectExperienceAdmission,
    subject_context_fields,
)
from agent_console.test_subject_identity import TEST_SUBJECTS
from test_owned_native_business_policy import candidate


def root(tmp_path):
    config = dict(
        ledger_id=LEDGER,
        configuration_digest="a" * 64,
        profile_revision_id="exact-root",
        profile_digest="b" * 64,
        model_target="model:exact-root",
        calls=100,
        input_tokens=65536,
        output_tokens=8192,
        cost_microusd=10000000,
    )
    base = dict(
        schemaVersion="f3-conversation-experience.v2",
        tenantId="s5-323-demo",
        securityDomain="isolated-real-demo",
        subjectId="human:demo323-approver",
        accountId="local-account:reviewer324",
        authorizationDigest="c" * 64,
        configuration=config,
        conversations={"existing": "SYNTHETIC_DOCUMENT_REVIEW"},
        externalWrites=False,
        allowanceId="existing-allowance",
        historyReadEnabled=True,
    )
    prior = ExperiencePolicy.model_validate(base).model_dump(
        mode="json", exclude_none=True, exclude={"historyReadEnabled"}
    )
    document = {
        **base,
        "schemaVersion": "f3-conversation-experience.v3",
        "ownedConversationUnderstanding": True,
        "predecessorSchemaVersion": base["schemaVersion"],
        "predecessorPolicyDigest": digest(prior),
    }
    path = tmp_path / "funding.json"
    path.write_text(json.dumps(document))
    path.chmod(0o600)
    legacy = ConversationExperienceAdmission(path, config)
    assert legacy.policy_digest == digest(prior)
    return (
        document,
        config,
        dict(path=str(path), sha256=sha256(path.read_bytes()).hexdigest()),
    )


@pytest.mark.parametrize("principal", list(TEST_SUBJECTS))
def test_subject_policy_actual_tuple_keeps_funding_root_and_does_not_issue_on_load(
    tmp_path, principal
):
    base, config, pin = root(tmp_path)
    value = {
        **base,
        "schemaVersion": "f3-conversation-experience.v4-test-subjects",
        "subjectId": principal,
        "accountId": TEST_SUBJECTS[principal],
        "predecessorSchemaVersion": None,
        "predecessorPolicyDigest": None,
        "subjectAuthorizationDigests": ["d" * 64],
        "fundingRootPolicy": pin,
    }
    path = tmp_path / "subject.json"
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    experience = SubjectExperienceAdmission(path, config)
    assert experience.matches(NS(principal_id=principal))
    assert not experience.matches(NS(principal_id="human:other"))
    assert experience.document.configuration.model_dump() == config
    with pytest.raises(AuthorityError, match="BASIS_OWNER_REQUIRED"):
        subject_context_fields(NS(), None, NS(), experience)
    with pytest.raises(AuthorityError, match="BASIS_OWNER_REQUIRED"):
        subject_context_fields(
            NS(subject_basis_budget_owner=NS()), None, NS(), experience
        )
    for change in [
        {"accountId": "local-account:someone"},
        {"subjectId": "human:someone"},
        {"configuration": {**config, "calls": 200}},
        {"authorizationDigest": "0" * 64},
    ]:
        path.write_text(json.dumps({**value, **change}))
        with pytest.raises((ValueError, AuthorityError)):
            SubjectExperienceAdmission(path, config)


@pytest.mark.parametrize("principal", list(TEST_SUBJECTS))
def test_actor_owned_policy_has_no_reviewer_history_and_old_schema_stays_exact(
    tmp_path, principal
):
    raw, _ = candidate()
    raw.update(
        schemaVersion="owned-business-admission.v5-test-subjects",
        subjectId=principal,
        accountId=TEST_SUBJECTS[principal],
        subjectAuthorizationDigest="e" * 64,
        retainedReadPolicyDigests=[],
    )
    path = tmp_path / "owned.json"
    path.write_text(json.dumps(raw))
    path.chmod(0o600)
    current = OwnedBusinessPolicy.load(path)
    assert (
        current.subjectId == principal and current.accountId == TEST_SUBJECTS[principal]
    )
    path.write_text(json.dumps({**raw, "retainedReadPolicyDigests": ["f" * 64]}))
    with pytest.raises(AuthorityError):
        OwnedBusinessPolicy.load(path)
    with pytest.raises(ValueError):
        OwnedBusinessPolicy.model_validate(raw)


def test_legacy_experience_no_subject_owner_keeps_empty_context_fields(tmp_path):
    _, config, pin = root(tmp_path)
    legacy = ConversationExperienceAdmission(pin["path"], config)
    assert subject_context_fields(NS(), None, NS(), legacy) == {}


def test_finite_group_cannot_replace_the_existing_reviewer_root_before_fork(
    monkeypatch,
):
    from agent_console import test_subject_context_chain as module

    called = []
    monkeypatch.setattr(
        module, "fork_normal_service", lambda service: called.append(service)
    )
    leaf = NS(
        principal="human:demo323-approver",
        experiencePolicy=NS(
            read=lambda: {
                "schemaVersion": "f3-conversation-experience.v4-test-subjects"
            }
        ),
    )
    with pytest.raises(DraftAssistanceError, match="REVIEWER_ROOT_MUST_REMAIN_LEGACY"):
        module.build_chain(leaf, dict.fromkeys(module.PHASES), NS(), NS())
    assert called == []
