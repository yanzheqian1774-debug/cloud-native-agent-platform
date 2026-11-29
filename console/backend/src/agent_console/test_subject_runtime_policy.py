"""Closed private three-account wiring, distinct from any public task contract."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .model_policy_approval import PinnedFile
from .test_subject_identity import DOMAIN, NAMESPACE, TEST_SUBJECTS, exact_test_identity

PHASES = (
    "ROOT",
    "RELATION",
    "ADOPTION",
    "SOURCE_ADOPTION",
    "TYPED_ANSWER",
    "STRUCTURED",
)


class SubjectLeafPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    principal: Literal[
        "human:demo323-requester", "human:demo323-approver", "human:development-admin"
    ]
    accountId: Literal[
        "local-account:demo324", "local-account:reviewer324", "local-account:devadmin"
    ]
    experiencePolicy: PinnedFile
    phasePolicies: dict[str, PinnedFile]
    currentPolicy: PinnedFile
    ownedBusinessPolicy: PinnedFile
    retainedBusinessPolicies: tuple[PinnedFile, ...] = Field(max_length=8)
    budgetPolicies: dict[str, PinnedFile]

    @model_validator(mode="after")
    def closed(self):
        if (
            not exact_test_identity(NAMESPACE, DOMAIN, self.principal, self.accountId)
            or set(self.phasePolicies) != set(PHASES) - {"ROOT"}
            or set(self.budgetPolicies) != {*PHASES, "V5", "V6", "PLANNING"}
        ):
            raise ValueError("TEST_SUBJECT_PHASE_CONFIGURATION_INVALID")
        if self.principal != "human:demo323-approver" and self.retainedBusinessPolicies:
            raise ValueError("TEST_SUBJECT_REVIEWER_HISTORY_FORBIDDEN")
        return self


class SubjectSetPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schemaVersion: Literal["f3-catalogue-test-subject-set.v1"]
    enabled: Literal[True]
    runtimeFiles: dict[str, PinnedFile]
    currentRuntime: PinnedFile
    leaves: tuple[SubjectLeafPolicy, ...] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def closed(self):
        if set(self.runtimeFiles) != set(PHASES) or {
            x.principal for x in self.leaves
        } != set(TEST_SUBJECTS):
            raise ValueError("TEST_SUBJECT_EXACT_THREE_REQUIRED")
        return self
