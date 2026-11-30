"""Explicit bounded ordinary maintenance policy; no execution or identity rights."""

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .authority_contracts import AuthorityError
from .resource_automation_policy import AutomationPolicy
from .resource_use_domain import canonical_digest

Kind = Literal["TOOL", "CAPABILITY"]
Action = Literal[
    "LIST",
    "READ",
    "REVISE",
    "VALIDATE",
    "TEST",
    "PUBLISH",
    "REVIEW_PUBLISH",
    "IMPORT",
    "CREATE",
]
ALLOWED = {
    "TOOL": frozenset(
        {"LIST", "READ", "REVISE", "VALIDATE", "TEST", "PUBLISH", "IMPORT"}
    ),
    "CAPABILITY": frozenset({"LIST", "READ", "REVISE", "REVIEW_PUBLISH", "CREATE"}),
}


class MaintenanceScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    namespace: str = Field(min_length=1)
    securityDomain: str = Field(min_length=1)
    subject: str = Field(pattern=r"^human:.+")
    kind: Kind
    actions: tuple[Action, ...] = Field(min_length=1, max_length=9)
    collectionAuthoringActions: tuple[Literal["IMPORT", "CREATE"], ...] = Field(
        default=(), max_length=2
    )
    creatorNamePrefixes: tuple[str, ...] = Field(default=(), max_length=32)
    creatorIdentities: tuple[str, ...] = Field(default=(), max_length=128)
    allowCreatedResourceMaintenance: bool = False
    allowPublishedRead: bool = False
    allowReadMetadataResolution: bool = False
    allowCollectionList: bool = False
    prepareSelectedDependencyReads: bool = False
    expiresAt: datetime


class MaintenancePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schemaVersion: Literal["capability-tool-maintenance-policy.v1"] = (
        "capability-tool-maintenance-policy.v1"
    )
    enabled: bool = False
    policyId: str = Field(min_length=1)
    policyVersion: str = Field(min_length=1)
    issuer: str = Field(pattern=r"^service:.+")
    credentialPath: Path
    readPurpose: str = Field(min_length=1, max_length=64, pattern=r"^[A-Z0-9_]+$")
    maintenancePurpose: str = Field(
        min_length=1, max_length=64, pattern=r"^[A-Z0-9_]+$"
    )
    workScopes: tuple[MaintenanceScope, ...] = Field(max_length=128)
    grantTTLSeconds: int = Field(default=1800, ge=60, le=3600)

    @property
    def digest(self):
        return canonical_digest(self.model_dump(mode="json"))

    def authenticate(self, grants, subject):
        if not self.credentialPath.is_absolute():
            raise AuthorityError("MAINTENANCE_POLICY_CONFIGURATION_INVALID")
        return AutomationPolicy.authenticate(self, grants, subject)

    def metadata_candidates(self, context, kind, now):
        if not self.enabled:
            raise AuthorityError("MAINTENANCE_SCOPE_DENIED")
        matches = tuple(
            s
            for s in self.workScopes
            if (
                s.subject == context.principal_id
                and s.namespace == context.scope.tenant_id
                and s.securityDomain == context.scope.security_domain
                and s.kind == kind
                and "READ" in s.actions
                and s.allowReadMetadataResolution
                and s.expiresAt.tzinfo is not None
                and s.expiresAt > now
            )
        )
        if not matches:
            raise AuthorityError("MAINTENANCE_READ_METADATA_NOT_ALLOWED")
        return matches

    def work(
        self,
        context,
        kind,
        action,
        now,
        *,
        identity="",
        creator=None,
        original_name="",
        published=False,
    ):
        if not self.enabled or action not in ALLOWED[kind]:
            raise AuthorityError("MAINTENANCE_SCOPE_DENIED")
        matches = []
        for scope in self.workScopes:
            if (
                (scope.namespace, scope.securityDomain, scope.subject, scope.kind)
                != (
                    context.scope.tenant_id,
                    context.scope.security_domain,
                    context.principal_id,
                    kind,
                )
                or action not in scope.actions
                or scope.expiresAt.tzinfo is None
                or scope.expiresAt <= now
            ):
                continue
            owned = creator == context.principal_id and (
                scope.allowCreatedResourceMaintenance
                or identity in scope.creatorIdentities
                or any(
                    len(prefix) >= 4 and original_name.startswith(prefix)
                    for prefix in scope.creatorNamePrefixes
                )
            )
            if (
                (action == "LIST" and scope.allowCollectionList)
                or (
                    action in {"IMPORT", "CREATE"}
                    and action in scope.collectionAuthoringActions
                    and identity
                    == (
                        "tool:collection"
                        if kind == "TOOL"
                        else "business-capability:collection"
                    )
                )
                or (action == "READ" and published and scope.allowPublishedRead)
                or (action not in {"LIST", "IMPORT", "CREATE"} and owned)
            ):
                matches.append(scope)
        if len(matches) != 1:
            raise AuthorityError("MAINTENANCE_SCOPE_DENIED")
        return matches[0]
