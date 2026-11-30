"""Explicit finite test-account Experience variant on the existing funding root."""

from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .authority_contracts import AuthorityError
from .conversation_experience_admission import (
    ConversationExperienceAdmission,
    ExperiencePolicy,
)
from .model_policy_approval import PinnedFile
from .task_delegation import digest
from .test_subject_identity import exact_test_identity


class SubjectExperiencePolicy(ExperiencePolicy):
    schemaVersion: Literal["f3-conversation-experience.v4-test-subjects"]
    subjectId: Literal[
        "human:demo323-requester", "human:demo323-approver", "human:development-admin"
    ]
    accountId: Literal[
        "local-account:demo324", "local-account:reviewer324", "local-account:devadmin"
    ]
    ownedConversationUnderstanding: Literal[True]
    predecessorSchemaVersion: None = None
    predecessorPolicyDigest: None = None
    subjectAuthorizationDigests: tuple[str, ...] = Field(min_length=1, max_length=9)
    fundingRootPolicy: PinnedFile

    @model_validator(mode="after")
    def allowance_version(self):
        if (
            not exact_test_identity(
                self.tenantId, self.securityDomain, self.subjectId, self.accountId
            )
            or not self.allowanceId
        ):
            raise ValueError("SUBJECT_EXPERIENCE_IDENTITY_INVALID")
        import re

        if len(set(self.subjectAuthorizationDigests)) != len(
            self.subjectAuthorizationDigests
        ) or any(
            re.fullmatch("[a-f0-9]{64}", item) is None
            for item in self.subjectAuthorizationDigests
        ):
            raise ValueError("SUBJECT_EXPERIENCE_AUTHORIZATION_PINS_INVALID")
        original_raw = self.fundingRootPolicy.read()
        original = ExperiencePolicy.model_validate(original_raw)
        funding = ConversationExperienceAdmission(
            self.fundingRootPolicy.path, self.configuration.model_dump()
        )
        if (
            funding.document != original
            or self.fundingRootPolicy.read() != original_raw
        ):
            raise ValueError("SUBJECT_EXPERIENCE_FUNDING_ROOT_CHANGED")
        if (
            not original.ownedConversationUnderstanding
            or original.configuration != self.configuration
            or original.allowanceId != self.allowanceId
            or original.authorizationDigest != self.authorizationDigest
            or original.externalWrites is not False
        ):
            raise ValueError("SUBJECT_EXPERIENCE_FUNDING_ROOT_CHANGED")
        return self


class SubjectExperienceAdmission(ConversationExperienceAdmission):
    def __init__(self, path, configuration):
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.stat().st_mode & 0o077:
            raise AuthorityError("CONTEXT_ADMISSION_EXPERIENCE_POLICY_INVALID")
        self.document = SubjectExperiencePolicy.model_validate_json(
            self.path.read_text()
        )
        # This is a genuinely new per-subject policy, never an invented legacy
        # predecessor or a rewritten original reviewer policy digest.
        self.policy_digest = digest(
            self.document.model_dump(
                mode="json", exclude_none=True, exclude={"historyReadEnabled"}
            )
        )
        self.understanding_policy_digest = self.policy_digest
        self.history_policy_digest = digest(
            self.document.model_dump(mode="json", exclude_none=True)
        )
        self._validate_configuration(configuration)


def subject_context_fields(service, c, context, experience):
    """Only a trusted composition can install a real budget owner on admission."""
    owner = getattr(service, "subject_basis_budget_owner", None)
    if owner is None:
        if isinstance(experience.document, SubjectExperiencePolicy):
            raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_OWNER_REQUIRED")
        return {}
    from .draft_provider_budget_postgres import PostgresProviderCallBudget

    if not isinstance(owner, PostgresProviderCallBudget):
        raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_OWNER_REQUIRED")
    if getattr(owner, "delegation_configuration", None) != service.configuration:
        raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_CONFIGURATION_CHANGED")
    expected = getattr(service, "subject_basis_policy_digest", None)
    if expected is None or (
        isinstance(experience.document, SubjectExperiencePolicy)
        and expected not in experience.document.subjectAuthorizationDigests
    ):
        raise AuthorityError("SUBJECT_EXPERIENCE_AUTHORIZATION_CHANGED")
    from .provider_budget_subject_basis import (
        SubjectContextFields,
        issue_subject_basis_grants,
    )

    issued = issue_subject_basis_grants(c, owner, context)
    if not isinstance(issued, SubjectContextFields):
        raise AuthorityError("SUBJECT_EXPERIENCE_TYPED_BASIS_REQUIRED")
    fields = issued.record_fields()
    expected_fields = {
        "authorization_digest",
        "subject_authorization_digest",
        "subject_basis_command_id",
        "subject_basis_schema",
    }
    from .provider_budget_subject_basis import AUTO_SCHEMA, LEASE_SCHEMA, SCHEMA

    if issued.basis_schema not in {SCHEMA, AUTO_SCHEMA, LEASE_SCHEMA}:
        raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_CHANGED")
    if issued.basis_schema == LEASE_SCHEMA:
        if (
            issued.lease_digest is None
            or len(issued.lease_digest) != 64
            or any(char not in "0123456789abcdef" for char in issued.lease_digest)
            or fields.get("subject_lease_digest") != issued.lease_digest
            or issued.subject_basis_command_id
            != "subject-basis-lease:" + issued.lease_digest
        ):
            raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_CHANGED")
        expected_fields.add("subject_lease_digest")
    elif issued.lease_digest is not None:
        raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_CHANGED")
    if (
        fields.get("authorization_digest") != experience.document.authorizationDigest
        or fields.get("subject_authorization_digest") != expected
        or set(fields) != expected_fields
    ):
        raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_CHANGED")
    return fields
