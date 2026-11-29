"""Finite codecs; these shape checks do not claim issuer authorization."""

from dataclasses import FrozenInstanceError

import pytest
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.provider_budget_context_adoption import Adoption, parse_command
from agent_console.provider_budget_context_successor import AdoptionV2
from agent_console.provider_budget_subject_basis import (
    ACCOUNTS,
    SubjectBasis,
    SubjectContextFields,
)
from pydantic import ValidationError
from test_provider_budget_context_adoption import document
from test_provider_budget_context_successor import successor


def doc(tmp):
    d, _, _ = successor(tmp)
    return {
        **d,
        "schemaVersion": "provider-budget-context-adoption-command.v3",
        "subjectId": "human:demo323-requester",
        "oldConfiguration": d["newConfiguration"],
        "oldRuntime": d["newRuntime"],
        "subjectPolicy": d["standingAuthorization"],
        "grantRequestId": "fixture-request",
        "grantDecisionId": "fixture-decision",
        "accountRevision": 1,
        "issuerSessionId": "synthetic-meta-session",
    }


@pytest.mark.parametrize("subject", list(ACCOUNTS))
def test_finite_three_subject_codec(tmp_path, subject):
    d = doc(tmp_path)
    d["subjectId"] = subject
    assert isinstance(parse_command(d), SubjectBasis)


@pytest.mark.parametrize(
    "fault",
    [
        "fourth",
        "cross-ledger",
        "configuration",
        "runtime",
        "revision",
        "command-policy",
        "self-asserted-generation",
    ],
)
def test_changed_subject_perimeter_refused(tmp_path, fault):
    d = doc(tmp_path)
    if fault == "fourth":
        d["subjectId"] = "human:fourth"
    elif fault == "cross-ledger":
        d["newConfiguration"] = {**d["newConfiguration"], "ledger_id": "other"}
    elif fault == "configuration":
        d["newConfiguration"] = {**d["newConfiguration"], "calls": 200}
    elif fault == "runtime":
        d["oldRuntime"] = {**d["oldRuntime"], "sha256": "9" * 64}
    elif fault == "revision":
        d["accountRevision"] = 0
    elif fault == "command-policy":
        d["configuredPolicy"] = {"trusted": True}
    else:
        d["subject_basis_generation"] = {"digest": "a" * 64}
    with pytest.raises((ValidationError, DraftAssistanceError)):
        parse_command(d)


def test_v1_v2_dispatch_remains_explicit(tmp_path):
    d, _ = document(tmp_path)
    assert type(parse_command(d)) is Adoption
    d, _, _ = successor(tmp_path)
    assert type(parse_command(d)) is AdoptionV2


def test_context_fields_are_immutable_and_root_digest_separate():
    fields = SubjectContextFields("1" * 64, "2" * 64, "basis")
    assert fields.record_fields() == dict(
        subject_basis_schema="provider-budget-context-adoption.v3",
        authorization_digest="1" * 64,
        subject_authorization_digest="2" * 64,
        subject_basis_command_id="basis",
    )
    with pytest.raises(FrozenInstanceError):
        fields.subject_basis_command_id = "other"


@pytest.mark.parametrize("value", [None, [], "v3", 5])
def test_non_objects_still_original_validation_error(value):
    with pytest.raises(ValidationError):
        parse_command(value)


def test_generation_cannot_be_a_self_declared_mapping_or_namespace():
    from types import SimpleNamespace

    from agent_console.provider_budget_subject_basis import configure_subject_basis

    for generation in ({"generation": 36}, SimpleNamespace(generation=36)):
        with pytest.raises(DraftAssistanceError, match="SUBJECT_GENERATION_REQUIRED"):
            configure_subject_basis(None, None, generation)
