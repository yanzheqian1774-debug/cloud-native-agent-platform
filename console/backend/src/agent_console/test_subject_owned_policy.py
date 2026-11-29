"""New actor-specific Native perimeter; no reviewer history or role substitution."""

from typing import Literal

from pydantic import Field, model_validator

from .owned_business_native_policy import OwnedBusinessPolicyV4
from .test_subject_identity import exact_test_identity


class SubjectOwnedBusinessPolicy(OwnedBusinessPolicyV4):
    schemaVersion: Literal["owned-business-admission.v5-test-subjects"]
    subjectId: Literal[
        "human:demo323-requester", "human:demo323-approver", "human:development-admin"
    ]
    accountId: Literal[
        "local-account:demo324", "local-account:reviewer324", "local-account:devadmin"
    ]
    subjectAuthorizationDigest: str = Field(pattern="^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def exact_subject(self):
        if not exact_test_identity(
            self.tenantId, self.securityDomain, self.subjectId, self.accountId
        ):
            raise ValueError("OWNED_BUSINESS_TEST_SUBJECT_IDENTITY_INVALID")
        # Reviewer retains its original V4 owner instead. New actors cannot
        # consume reviewer/adoption/history via a convenient policy clone.
        if self.retainedReadPolicyDigests:
            raise ValueError("OWNED_BUSINESS_NEW_SUBJECT_HISTORY_FORBIDDEN")
        return self


def require_subject_context(policy, admission, c, context, record):
    """New finite policy cannot consume a legacy or another subject's basis."""
    if not isinstance(policy, SubjectOwnedBusinessPolicy):
        return
    from .conversation_catalogue_input import require
    from .provider_budget_subject_basis import context_fields

    owner = getattr(admission, "subject_basis_budget_owner", None)
    require(owner is not None, "TEST_SUBJECT_BUSINESS_BASIS_REQUIRED")
    fields = context_fields(c, owner, context, admission.configuration).record_fields()
    require(
        fields["subject_authorization_digest"] == policy.subjectAuthorizationDigest
        and all(record.get(k) == v for k, v in fields.items()),
        "TEST_SUBJECT_BUSINESS_BASIS_CHANGED",
    )
