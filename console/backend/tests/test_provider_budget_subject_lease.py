"""Explicit immutable lease codec, stable policy versus exact lease identity."""

from types import SimpleNamespace as NS

import pytest
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.provider_budget_context_adoption import parse_command, record_schema
from agent_console.provider_budget_subject_basis import (
    LEASE_SCHEMA,
    AutomaticBasis,
    AutomaticLease,
    LeasePredecessor,
    SubjectContextFields,
    lease_command,
    lease_key,
)
from pydantic import ValidationError
from test_provider_budget_subject_automatic import command


def lease(tmp_path):
    old = AutomaticBasis.model_validate(command(tmp_path))
    previous = LeasePredecessor(
        commandId=old.commandId, recordDigest="a" * 64, ordinal=1
    )
    from agent_console.provider_budget_subject_basis import renewal_key

    key = renewal_key(
        old.subjectPolicy.sha256, old.subjectId, old.accountRevision, previous
    )
    return lease_command(old, previous, key)


def test_private_lease_dispatch_and_stable_policy_are_distinct(tmp_path):
    actual = lease(tmp_path)
    assert isinstance(parse_command(actual.model_dump(mode="json")), AutomaticLease)
    assert record_schema(actual) == LEASE_SCHEMA
    assert (
        actual.authorizationDigest == lease_key(actual) != actual.subjectPolicy.sha256
    )
    fields = SubjectContextFields(
        "c" * 64,
        actual.subjectPolicy.sha256,
        actual.commandId,
        LEASE_SCHEMA,
        actual.authorizationDigest,
    ).record_fields()
    assert fields["subject_authorization_digest"] == actual.subjectPolicy.sha256
    assert fields["subject_lease_digest"] == actual.authorizationDigest


@pytest.mark.parametrize(
    "fault",
    ["digest", "ordinal", "prior", "account", "subject", "schema", "extra", "scope"],
)
def test_lease_cannot_self_assert_other_identity(tmp_path, fault):
    actual = lease(tmp_path).model_dump(mode="json")
    if fault == "digest":
        actual["authorizationDigest"] = "b" * 64
    elif fault == "ordinal":
        actual["renewal"]["ordinal"] = 2
    elif fault == "prior":
        actual["renewal"]["recordDigest"] = "b" * 64
    elif fault == "account":
        actual["accountRevision"] += 1
    elif fault == "subject":
        actual["subjectId"] = "human:fourth"
    elif fault == "schema":
        actual["schemaVersion"] = "provider-budget-context-adoption-command.v55"
    elif fault == "scope":
        actual["selection"]["ledgerId"] = "other-ledger"
    else:
        actual["rootConfirmed"] = True
    with pytest.raises((DraftAssistanceError, ValidationError)):
        parse_command(actual)


def test_old_v4_cannot_smuggle_new_lease_fields(tmp_path):
    actual = command(tmp_path)
    actual["renewal"] = {"commandId": "x", "recordDigest": "a" * 64, "ordinal": 1}
    with pytest.raises(ValidationError):
        parse_command(actual)


def test_old_subject_context_fields_have_no_extra_lease_field():
    fields = SubjectContextFields("c" * 64, "d" * 64, "old-command").record_fields()
    assert set(fields) == {
        "subject_basis_schema",
        "authorization_digest",
        "subject_authorization_digest",
        "subject_basis_command_id",
    }


@pytest.mark.parametrize(
    "fault",
    [None, "schema", "schema-empty", "missing", "digest", "old-extra", "configuration"],
)
def test_exact_typed_experience_lease_fields(tmp_path, monkeypatch, fault):
    from agent_console import provider_budget_subject_basis as basis
    from agent_console.authority_contracts import AuthorityError
    from agent_console.draft_provider_budget_postgres import PostgresProviderCallBudget
    from agent_console.test_subject_experience import subject_context_fields

    actual = lease(tmp_path)
    owner = object.__new__(PostgresProviderCallBudget)
    owner.delegation_configuration = {"exact": "configuration"}
    service = NS(
        subject_basis_budget_owner=owner,
        configuration={"exact": "configuration"},
        subject_basis_policy_digest=actual.subjectPolicy.sha256,
    )
    fields = SubjectContextFields(
        "c" * 64,
        actual.subjectPolicy.sha256,
        actual.commandId,
        LEASE_SCHEMA,
        actual.authorizationDigest,
    )
    if fault == "schema":
        fields = SubjectContextFields(
            "c" * 64,
            actual.subjectPolicy.sha256,
            actual.commandId,
            "unknown",
            actual.authorizationDigest,
        )
    elif fault == "schema-empty":
        fields = SubjectContextFields(
            "c" * 64, actual.subjectPolicy.sha256, actual.commandId, "unknown", None
        )
    elif fault == "missing":
        fields = SubjectContextFields(
            "c" * 64, actual.subjectPolicy.sha256, actual.commandId, LEASE_SCHEMA, None
        )
    elif fault == "digest":
        fields = SubjectContextFields(
            "c" * 64,
            actual.subjectPolicy.sha256,
            actual.commandId,
            LEASE_SCHEMA,
            "b" * 64,
        )
    elif fault == "old-extra":
        fields = SubjectContextFields(
            "c" * 64,
            actual.subjectPolicy.sha256,
            actual.commandId,
            "provider-budget-context-adoption.v4",
            actual.authorizationDigest,
        )
    elif fault == "configuration":
        service.configuration = {"other": "configuration"}
    monkeypatch.setattr(basis, "issue_subject_basis_grants", lambda *args: fields)
    experience = NS(document=NS(authorizationDigest="c" * 64))
    if fault:
        with pytest.raises(AuthorityError):
            subject_context_fields(service, None, None, experience)
    else:
        assert (
            subject_context_fields(service, None, None, experience)
            == fields.record_fields()
        )


@pytest.mark.parametrize(
    "schema", ["provider-budget-context-adoption.v4", LEASE_SCHEMA]
)
def test_explicit_lease_context_never_falls_back_without_exact_record(
    monkeypatch, schema
):
    from agent_console import provider_budget_context_adoption as adoption

    class Empty:
        def execute(self, *args):
            return self

        def fetchone(self):
            return None

    monkeypatch.setattr(adoption, "available", lambda c: True)
    monkeypatch.setattr(adoption, "marker", lambda c, o: None)
    owner = NS(
        profile=NS(
            scope=NS(namespace="s5-323-demo", security_domain="isolated-real-demo")
        ),
        ledger_id="original-ledger",
    )
    row = {
        "subject_id": "human:demo323-approver",
        "record": {
            "subject_basis_schema": schema,
            "subject_authorization_digest": "a" * 64,
            "subject_lease_digest": "b" * 64,
            "configuration": {},
        },
    }
    if schema == LEASE_SCHEMA:
        with pytest.raises(DraftAssistanceError, match="LEASE_CONTEXT_NOT_FOUND"):
            adoption._read_context(Empty(), owner, row, NS(extensionId="extension"))
    else:
        assert (
            adoption._read_context(Empty(), owner, row, NS(extensionId="extension"))
            is None
        )
