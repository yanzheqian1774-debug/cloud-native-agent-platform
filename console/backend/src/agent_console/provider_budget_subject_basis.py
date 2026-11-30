"""Finite local-account basis append; real owner decisions, never new quota."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .authority_configuration import StaticAuthorityGeneration
from .authority_contracts import (
    AuthenticationSource,
    AuthorityScope,
    ExactGrant,
    TrustedRequestContext,
)
from .draft_provider_budget_postgres import _digest
from .grant_administration_application import (
    GenerationAuthorizationReader,
    canonical_digest,
)
from .model_binding_resolution import ExactModelBinding
from .model_governance_authorization import bind_model_use, model_revision_grant
from .model_policy_approval import PinnedFile
from .provider_budget_allowance import scope
from .provider_budget_context_adoption import Adoption, require
from .provider_budget_context_successor import AdoptedPredecessor
from .provider_budget_extension import ContextBasis, Selection

COMMAND = "provider-budget-context-adoption-command.v3"
SCHEMA = "provider-budget-context-adoption.v3"
SCOPE = ("s5-323-demo", "isolated-real-demo")
ACCOUNTS = {
    "human:demo323-requester": "local-account:demo324",
    "human:demo323-approver": "local-account:reviewer324",
    "human:development-admin": "local-account:devadmin",
}
PURPOSE = "F3_OWN_CONVERSATION_MODEL_USE"
POLICY_ISSUER = "policy:f3-conversation-experience"


class SubjectPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schemaVersion: Literal["provider-budget-subject-basis-policy.v1"]
    purpose: Literal["F3_OWN_CONVERSATION_MODEL_USE"]
    namespace: Literal["s5-323-demo"]
    securityDomain: Literal["isolated-real-demo"]
    accounts: dict[str, str]
    selection: Selection
    activationDigest: str = Field(pattern="^[a-f0-9]{64}$")
    originalAuthorizationEvidence: PinnedFile
    rootAuthorizationDigest: str = Field(pattern="^[a-f0-9]{64}$")
    configurationDigest: str = Field(pattern="^[a-f0-9]{64}$")
    modelId: str
    modelRevision: str
    modelDigest: str = Field(pattern="^[a-f0-9]{64}$")
    profileRevision: str
    profileDigest: str = Field(pattern="^[a-f0-9]{64}$")
    notBefore: datetime
    expiresAt: datetime
    policyIssuer: Literal["policy:f3-conversation-experience"]
    sharedCallCap: Literal[200]
    sharedCostMicrousd: Literal[20000000]
    externalWrites: Literal[False]
    grantsInvocation: Literal[False]
    doesNotAssertIndividualReview: Literal[True]

    @model_validator(mode="after")
    def finite(self):
        require(self.accounts == ACCOUNTS, "SUBJECT_SET_CHANGED")
        require(
            self.notBefore.tzinfo is not None
            and self.expiresAt.tzinfo is not None
            and self.notBefore < self.expiresAt,
            "SUBJECT_POLICY_TIME_INVALID",
        )
        return self


class SubjectBasis(Adoption):
    schemaVersion: Literal["provider-budget-context-adoption-command.v3"]
    predecessor: AdoptedPredecessor
    subjectPolicy: PinnedFile
    grantRequestId: str = Field(min_length=1, max_length=200)
    grantDecisionId: str = Field(min_length=1, max_length=200)
    accountRevision: int = Field(ge=1)
    issuerSessionId: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def perimeter(self):
        require(self.subjectId in ACCOUNTS, "SUBJECT_NOT_ENROLLED")
        require(
            self.oldConfiguration == self.newConfiguration
            and self.oldRuntime == self.newRuntime
            and self.newConfiguration.ledger_id == self.selection.ledgerId
            and (self.newConfiguration.calls, self.newConfiguration.cost_microusd)
            == (100, 10000000),
            "SUBJECT_CONFIG_CHANGED",
        )
        require(self.expiresAt.tzinfo is not None, "EXPIRY_INVALID")
        return self


def configured_policy(owner, command):
    # This is an explicit private operator composition port, not a request field.
    configured = getattr(owner, "subject_basis_policy", None)
    require(configured is not None, "SUBJECT_POLICY_NOT_CONFIGURED")
    selected = PinnedFile.model_validate(configured)
    require(selected == command.subjectPolicy, "SUBJECT_POLICY_NOT_CONFIGURED")
    policy = parse_subject_policy(selected.read())
    require(
        scope(owner)[:2] == SCOPE
        and command.selection == policy.selection
        and command.activationDigest == policy.activationDigest
        and command.originalAuthorizationEvidence
        == policy.originalAuthorizationEvidence
        and command.authorizationDigest
        == (
            lease_digest(command)
            if isinstance(command, AutomaticLease)
            else selected.sha256
        )
        and command.expiresAt <= policy.expiresAt
        and _digest(command.newConfiguration.model_dump()) == policy.configurationDigest
        and command.newConfiguration.profile_revision_id == policy.profileRevision
        and command.newConfiguration.profile_digest == policy.profileDigest,
        "SUBJECT_POLICY_BINDING_CHANGED",
    )
    return policy


def expected_grants(policy):
    binding = ExactModelBinding(
        policy.modelId, policy.modelRevision, policy.modelDigest
    )
    use = bind_model_use(
        consumer_kind="conversation-understanding",
        consumer_id=PURPOSE,
        consumer_revision_id=policy.configurationDigest,
        binding=binding,
    )
    return (
        model_revision_grant(binding),
        ExactGrant("MODEL_GOVERNANCE", "BIND_MODEL", use.exact_resource),
    )


def effective_grant(
    c, subject, account, grant, generation, now, request_id, decision_id
):
    """Original exact effective projection + revocation/delegation conditions."""
    from .task_delegation import grant_condition

    c.execute(
        "SELECT grant_id FROM authorization_admin.grants WHERE "
        "subject_principal_id=%s AND tenant_id=%s AND security_domain=%s "
        "AND owner=%s AND action=%s AND exact_resource=%s ORDER BY grant_id FOR SHARE",
        (subject, *SCOPE, grant.owner, grant.action, grant.exact_resource),
    ).fetchall()
    condition = grant_condition(c, account)
    row = c.execute(
        "SELECT g.*,d.approved,d.issuer_principal_id AS decision_issuer,"
        "d.reason_category,d.basis_reference_digest AS decision_basis,"
        "d.basis_type AS decision_basis_type,"
        "d.issuer_meta_decision_id AS decision_meta,"
        "d.policy_version AS decision_policy,d.audit_source AS decision_source,"
        "r.purpose,r.state,"
        "r.subject_principal_id AS request_subject,r.tenant_id AS request_tenant,"
        "r.security_domain AS request_domain FROM authorization_admin.grants g "
        "JOIN authorization_admin.effective_grants e USING(grant_id) "
        "JOIN authorization_admin.grant_decisions d ON d.decision_id=g.decision_id "
        "AND d.request_id=g.request_id JOIN authorization_admin.grant_requests r "
        "ON r.request_id=g.request_id WHERE g.subject_principal_id=%s "
        "AND g.tenant_id=%s AND g.security_domain=%s AND g.owner=%s "
        "AND g.action=%s AND g.exact_resource=%s "
        "AND g.request_id=%s AND g.decision_id=%s AND g.not_before<=%s "
        "AND g.expires_at>%s AND g.recovery_epoch=%s "
        "AND e.subject_principal_id=g.subject_principal_id "
        "AND e.tenant_id=g.tenant_id AND e.security_domain=g.security_domain "
        "AND e.owner=g.owner AND e.action=g.action "
        "AND e.exact_resource=g.exact_resource "
        "AND e.not_before=g.not_before AND e.expires_at=g.expires_at "
        "AND e.recovery_epoch=g.recovery_epoch "
        + condition
        + " AND NOT EXISTS(SELECT 1 FROM authorization_admin.grants old "
        "JOIN authorization_admin.grant_revocation_facts rev USING(grant_id) "
        "WHERE old.subject_principal_id=g.subject_principal_id "
        "AND old.tenant_id=g.tenant_id AND old.security_domain=g.security_domain "
        "AND old.owner=g.owner AND old.action=g.action "
        "AND old.exact_resource=g.exact_resource AND rev.revoked_at>=g.created_at) "
        "ORDER BY g.created_at DESC,g.grant_id DESC LIMIT 1",
        (
            subject,
            *SCOPE,
            grant.owner,
            grant.action,
            grant.exact_resource,
            request_id,
            decision_id,
            now,
            now,
            generation["recovery_epoch"],
        ),
    ).fetchone()
    require(row is not None, "SUBJECT_GRANT_NOT_EFFECTIVE")
    require(
        row["approved"] is True
        and row["state"] == "APPROVED"
        and (row["request_subject"], row["request_tenant"], row["request_domain"])
        == (subject, *SCOPE)
        and row["decision_issuer"] == row["issuer_principal_id"]
        and row["decision_basis"] == row["basis_reference_digest"]
        and row["decision_basis_type"] == row["basis_type"]
        and row["decision_meta"] == row["issuer_meta_decision_id"]
        and row["decision_policy"] == row["policy_version"]
        and row["decision_source"] == row["audit_source"],
        "SUBJECT_DECISION_CHANGED",
    )
    member = c.execute(
        "SELECT 1 FROM authorization_admin.grant_request_members WHERE request_id=%s "
        "AND owner=%s AND action=%s AND exact_resource=%s",
        (row["request_id"], grant.owner, grant.action, grant.exact_resource),
    ).fetchone()
    require(member is not None, "SUBJECT_REQUEST_CHANGED")
    return row


def authority(c, owner, command, policy, *, issuer_current):
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    require(
        policy.notBefore <= now < command.expiresAt <= policy.expiresAt,
        "SUBJECT_POLICY_EXPIRED",
    )
    account = c.execute(
        "SELECT account_id,principal_id,tenant_id,security_domain,status,revision "
        "FROM browser_identity.local_accounts WHERE account_id=%s FOR SHARE",
        (ACCOUNTS[command.subjectId],),
    ).fetchone()
    require(
        account
        == dict(
            account_id=ACCOUNTS[command.subjectId],
            principal_id=command.subjectId,
            tenant_id=SCOPE[0],
            security_domain=SCOPE[1],
            status="ENABLED",
            revision=command.accountRevision,
        ),
        "SUBJECT_ACCOUNT_INACTIVE",
    )
    generation = c.execute(
        "SELECT "
        "generation,generation_digest,recovery_epoch"
        " FROM authorization_admin.active_generation "
        "WHERE singleton=true FOR SHARE"
    ).fetchone()
    configured_generation = getattr(owner, "subject_basis_generation", None)
    require(
        generation is not None
        and isinstance(configured_generation, StaticAuthorityGeneration)
        and (generation["generation"], generation["generation_digest"])
        == (configured_generation.generation, configured_generation.digest),
        "SUBJECT_GENERATION_REQUIRED",
    )
    binding = configured_generation.account_by_id(ACCOUNTS[command.subjectId])
    require(
        binding is not None
        and binding.principal_id == command.subjectId
        and (binding.scope.tenant_id, binding.scope.security_domain) == SCOPE
        and binding.credential_id
        not in configured_generation.credential_revocation_tombstones
        and binding.grant_source_id
        not in configured_generation.credential_revocation_tombstones,
        "SUBJECT_BINDING_INACTIVE",
    )
    issuance = None if issuer_current else stored_issuance(c, owner, command)
    decisions = []
    for grant in expected_grants(policy):
        row = effective_grant(
            c,
            command.subjectId,
            account["account_id"],
            grant,
            generation,
            now,
            command.grantRequestId,
            command.grantDecisionId,
        )
        require(
            row["request_id"] == command.grantRequestId
            and row["decision_id"] == command.grantDecisionId
            and row["purpose"] == PURPOSE
            and row["basis_type"] == "POLICY"
            and row["basis_reference_digest"]
            == canonical_digest(
                {"type": "POLICY", "reference": command.subjectPolicy.sha256}
            )
            and command.expiresAt <= row["expires_at"]
            and row["issuer_principal_id"] != command.subjectId,
            "SUBJECT_AUTHORIZATION_CHANGED",
        )
        issuer = row["issuer_principal_id"]
        if issuer == policy.policyIssuer:
            automatic_issuer_proof(c, owner, command, policy, row, generation, issuance)
        else:
            require(
                issuer in ACCOUNTS and issuer != command.subjectId,
                "SUBJECT_ISSUER_INVALID",
            )
            if not issuer_current:
                require(
                    issuance["issuerPrincipalId"] == issuer
                    and issuance["issuerAuthenticationSource"] == "BROWSER_SESSION"
                    and issuance["issuerSessionId"] == command.issuerSessionId
                    and row["issuer_meta_decision_id"]
                    == f"static-meta:{issuance['generation']}:{issuer}"
                    and row["policy_version"] == issuance["issuerPolicyVersion"]
                    and row["audit_source"] == issuance["issuerAuditSource"],
                    "SUBJECT_ISSUANCE_CHANGED",
                )
                decisions.append(row["decision_id"])
                continue
            reader = getattr(owner, "subject_basis_authorization", None)
            require(
                isinstance(reader, GenerationAuthorizationReader)
                and reader.generation is configured_generation,
                "SUBJECT_AUTHORITY_READER_REQUIRED",
            )
            issuer_context = TrustedRequestContext(
                issuer,
                AuthorityScope(*SCOPE),
                command.issuerSessionId,
                AuthenticationSource.BROWSER_SESSION,
                configured_generation.policy_version,
            )
            role = ExactGrant("GRANT_ADMIN", "DECIDE", "grant-scope:" + ":".join(SCOPE))
            require(
                row["issuer_meta_decision_id"]
                == f"static-meta:{generation['generation']}:{issuer}"
                and row["policy_version"] == configured_generation.policy_version
                and row["audit_source"] == configured_generation.audit_source
                and reader.has_current_grants(
                    issuer_context,
                    (role,),
                    now=now,
                    generation=generation["generation"],
                    recovery_epoch=generation["recovery_epoch"],
                    connection=c,
                    configure_transaction=False,
                )
                == (True,),
                "SUBJECT_ISSUER_NOT_AUTHORIZED",
            )
        decisions.append(row["decision_id"])
    if not issuer_current:
        return issuance
    if isinstance(command, AutomaticBasis):
        return {
            "decisionId": command.grantDecisionId,
            "requestId": command.grantRequestId,
            "policyDigest": command.subjectPolicy.sha256,
            "generation": generation["generation"],
            "recoveryEpoch": generation["recovery_epoch"],
            "issuerPrincipalId": POLICY_ISSUER,
            "issuerSessionId": None,
            "issuerAuthenticationSource": "POLICY",
            "issuerOwnerCapability": AUTO_OWNER,
            "issuerSourceDigest": canonical_digest(
                policy.source.model_dump(mode="json")
            ),
            "issuerPolicyVersion": configured_generation.policy_version,
            "issuerAuditSource": auto_audit(command.subjectPolicy),
            "accountRevision": command.accountRevision,
        }
    return {
        "decisionId": command.grantDecisionId,
        "requestId": command.grantRequestId,
        "policyDigest": command.subjectPolicy.sha256,
        "generation": generation["generation"],
        "recoveryEpoch": generation["recovery_epoch"],
        "issuerPrincipalId": issuer,
        "issuerSessionId": command.issuerSessionId,
        "issuerAuthenticationSource": "BROWSER_SESSION",
        "issuerPolicyVersion": configured_generation.policy_version,
        "issuerAuditSource": configured_generation.audit_source,
        "accountRevision": command.accountRevision,
    }


def stored_issuance(c, owner, command):
    row = c.execute(
        "SELECT record,digest FROM draft_provider_budget.extension_context_adoptions "
        "WHERE namespace=%s AND security_domain=%s AND ledger_id=%s AND command_id=%s",
        (*scope(owner), command.commandId),
    ).fetchone()
    require(
        row is not None
        and row["digest"] == _digest(row["record"])
        and row["record"].get("schemaVersion") == subject_record_schema(command)
        and row["record"]["command"] == command.model_dump(mode="json"),
        "SUBJECT_ISSUANCE_REQUIRED",
    )
    proof = row["record"]["evidence"]["subjectAuthorization"]
    require(
        proof["decisionId"] == command.grantDecisionId
        and proof["requestId"] == command.grantRequestId
        and proof["policyDigest"] == command.subjectPolicy.sha256
        and proof["accountRevision"] == command.accountRevision,
        "SUBJECT_ISSUANCE_CHANGED",
    )
    return proof


def validate(c, owner, command, value, activation, *, issuer_current=False):
    from .provider_budget_context_adoption import (
        parse_command,
        runtime_evidence,
        validate_command,
    )

    policy = configured_policy(owner, command)
    require(
        (
            value.previousCallCap,
            value.previousCostCapMicrousd,
            value.callCap,
            value.totalCostCapMicrousd,
        )
        == (100, 10000000, 200, 20000000),
        "SUBJECT_CAPS_CHANGED",
    )
    row = c.execute(
        "SELECT record,digest,extension_id,prepared_at,expires_at FROM "
        "draft_provider_budget.extension_context_adoptions WHERE namespace=%s "
        "AND security_domain=%s AND ledger_id=%s AND command_id=%s FOR SHARE",
        (*scope(owner), command.predecessor.commandId),
    ).fetchone()
    require(row is not None, "SUBJECT_DONOR_NOT_FOUND")
    require(
        row["digest"] == command.predecessor.recordDigest == _digest(row["record"])
        and command.predecessor.record.read() == row["record"]
        and row["record"]["schemaVersion"]
        in {
            "provider-budget-context-adoption.v1",
            "provider-budget-context-adoption.v2",
        },
        "SUBJECT_DONOR_CHANGED",
    )
    donor = parse_command(row["record"]["command"])
    require(
        donor.subjectId == "human:demo323-approver"
        and donor.authorizationDigest == policy.rootAuthorizationDigest
        and command.selection == donor.selection
        and command.originalAuthorizationEvidence == donor.originalAuthorizationEvidence
        and command.activationCommandId == donor.activationCommandId
        and command.activationDigest == donor.activationDigest
        and command.newConfiguration == donor.newConfiguration
        and command.newRuntime == donor.newRuntime
        and command.codeVerification == donor.codeVerification
        and command.publicationDecisionId == donor.publicationDecisionId
        and command.publicationDecisionDigest == donor.publicationDecisionDigest
        and command.standingAuthorization == donor.standingAuthorization
        and row["extension_id"] == value.extensionId
        and row["expires_at"] == donor.expiresAt == value.expiresAt
        and command.expiresAt <= donor.expiresAt
        and policy.expiresAt <= value.expiresAt,
        "SUBJECT_DONOR_BINDING_CHANGED",
    )
    validate_command(c, owner, donor, value, activation)
    require(
        row["prepared_at"] == datetime.fromisoformat(row["record"]["preparedAt"]),
        "SUBJECT_DONOR_TIME_CHANGED",
    )
    evidence = runtime_evidence(c, owner, donor, value)
    require(
        (evidence["model"], evidence["revision"], evidence["digest"])
        == (policy.modelId, policy.modelRevision, policy.modelDigest),
        "SUBJECT_MODEL_CHANGED",
    )
    # Original donor checks bind config, price and source.
    evidence["subjectAuthorization"] = authority(
        c, owner, command, policy, issuer_current=issuer_current
    )
    return evidence


def require_context_binding(row, command):
    record = row["record"]
    policy = parse_subject_policy(command.subjectPolicy.read())
    require(
        record.get("authorization_digest") == policy.rootAuthorizationDigest
        and record.get("subject_basis_schema") == subject_record_schema(command)
        and row.get("account_id") == ACCOUNTS[command.subjectId]
        and row.get("account_revision") == command.accountRevision
        and record.get("subject_authorization_digest")
        == (
            command.subjectPolicy.sha256
            if isinstance(command, AutomaticLease)
            else command.authorizationDigest
        )
        and (
            not isinstance(command, AutomaticLease)
            or record.get("subject_lease_digest") == command.authorizationDigest
        )
        and record.get("subject_basis_command_id") == command.commandId,
        "SUBJECT_CONTEXT_CHANGED",
    )


class SubjectBasisGrantTargets:
    """Finite Model owner target lookup, composed into normal GrantAdministration."""

    def __init__(self, owner):
        self.owner = owner

    def is_known_exact_target(self, context, grant, *, connection=None):
        from .model_governance import ModelEligibilityState, ModelScope
        from .model_governance_authorization import (
            CallerOwnedPostgresModelGovernanceReader,
        )
        from .model_governance_postgres import PostgresModelGovernanceRepository

        configured = getattr(self.owner, "subject_basis_policy", None)
        if connection is None or configured is None:
            return False
        policy = parse_subject_policy(PinnedFile.model_validate(configured).read())
        if (
            scope(self.owner)[:2] != SCOPE
            or (context.scope.tenant_id, context.scope.security_domain) != SCOPE
            or context.principal_id not in ACCOUNTS
            or grant not in expected_grants(policy)
        ):
            return False
        now = connection.execute("SELECT clock_timestamp() now").fetchone()["now"]
        if not policy.notBefore <= now < policy.expiresAt:
            return False
        models = CallerOwnedPostgresModelGovernanceReader(
            PostgresModelGovernanceRepository, connection
        )
        s = ModelScope(*SCOPE)
        revision = models.get_revision(s, policy.modelId, policy.modelRevision)
        return (
            revision.digest == policy.modelDigest
            and models.read_lifecycle(s, policy.modelId, policy.modelRevision).state
            is ModelEligibilityState.PUBLISHED_ENABLED
            and self.owner.profile.binding
            == ExactModelBinding(
                policy.modelId, policy.modelRevision, policy.modelDigest
            )
        )


@dataclass(frozen=True)
class SubjectContextFields:
    root_authorization_digest: str
    subject_authorization_digest: str
    subject_basis_command_id: str
    basis_schema: str = SCHEMA
    lease_digest: str | None = None

    def record_fields(self):
        result = {
            "subject_basis_schema": self.basis_schema,
            "authorization_digest": self.root_authorization_digest,
            "subject_authorization_digest": self.subject_authorization_digest,
            "subject_basis_command_id": self.subject_basis_command_id,
        }
        if self.lease_digest is not None:
            result["subject_lease_digest"] = self.lease_digest
        return result


def context_fields(c, owner, context, configuration):
    """Trusted Experience owner port; no browser payload or persistent writes."""
    from .authority_contracts import AuthenticationSource, TrustedRequestContext
    from .authority_postgres import PostgresAuthorityRepository
    from .provider_budget_context_adoption import activation_row
    from .provider_budget_extension import require as extension
    from .task_identity_continuity import lock_owner_generation

    require(
        isinstance(context, TrustedRequestContext)
        and context.authentication_source is AuthenticationSource.BROWSER_SESSION
        and context.principal_id in ACCOUNTS
        and (context.scope.tenant_id, context.scope.security_domain) == SCOPE,
        "SUBJECT_CONTEXT_ACTOR_INVALID",
    )
    lock_owner_generation(c)
    active = c.execute(
        "SELECT generation,recovery_epoch FROM authorization_admin.active_generation "
        "WHERE singleton=true FOR SHARE"
    ).fetchone()
    require(active is not None, "SUBJECT_GENERATION_REQUIRED")
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    credential = PostgresAuthorityRepository._current_credential_id(
        c, context, now=now, recovery_epoch=active["recovery_epoch"], lock_session=True
    )
    require(credential == ACCOUNTS[context.principal_id], "SUBJECT_SESSION_INVALID")
    selected = getattr(owner, "subject_basis_policy", None)
    require(selected is not None, "SUBJECT_POLICY_NOT_CONFIGURED")
    policy_pin = PinnedFile.model_validate(selected)
    policy = parse_subject_policy(policy_pin.read())
    row = latest_automatic_basis(
        c, owner, context.principal_id, policy_pin.sha256, _digest(configuration)
    )
    require(
        row is not None
        and row["digest"] == _digest(row["record"])
        and row["record"].get("schemaVersion") in {SCHEMA, AUTO_SCHEMA, LEASE_SCHEMA},
        "SUBJECT_CONTEXT_BASIS_REQUIRED",
    )
    command = parse_subject_command(row["record"]["command"])
    require(
        row["prepared_at"] == datetime.fromisoformat(row["record"]["preparedAt"])
        and row["prepared_at"] <= now < row["expires_at"] == command.expiresAt
        and command.newConfiguration.model_dump() == configuration,
        "SUBJECT_CONTEXT_BASIS_CHANGED",
    )
    value = extension(c, owner, lock=True)
    require(value is not None, "NOT_ACTIVE")
    if isinstance(command, AutomaticBasis):
        validate_automatic(c, owner, command, value, activation_row(c, owner))
    else:
        validate(c, owner, command, value, activation_row(c, owner))
    return SubjectContextFields(
        policy.rootAuthorizationDigest,
        policy_pin.sha256,
        command.commandId,
        subject_record_schema(command),
        command.authorizationDigest if isinstance(command, AutomaticLease) else None,
    )


def configure_subject_basis(
    owner, policy_pin, generation, authorization=None, grant_service=None
):
    """Private trusted composition only; callers cannot pass this in a command."""
    require(
        isinstance(generation, StaticAuthorityGeneration), "SUBJECT_GENERATION_REQUIRED"
    )
    require(
        isinstance(authorization, GenerationAuthorizationReader)
        and authorization.generation is generation,
        "SUBJECT_AUTHORITY_READER_REQUIRED",
    )
    selected = PinnedFile.model_validate(policy_pin)
    policy = parse_subject_policy(selected.read())
    require(
        scope(owner)[:2] == SCOPE
        and owner.budget_extension == policy.selection.model_dump(mode="json")
        and owner.profile.binding
        == ExactModelBinding(policy.modelId, policy.modelRevision, policy.modelDigest)
        and _digest(getattr(owner, "delegation_configuration", None))
        == policy.configurationDigest,
        "SUBJECT_COMPOSITION_CHANGED",
    )
    for principal, account in ACCOUNTS.items():
        binding = generation.account_by_id(account)
        require(
            binding is not None
            and binding.principal_id == principal
            and (binding.scope.tenant_id, binding.scope.security_domain) == SCOPE,
            "SUBJECT_BINDING_INACTIVE",
        )
    if isinstance(policy, AutomaticSubjectPolicy):
        from .authority_postgres import PostgresAuthorityRepository
        from .grant_administration_application import GrantAdministrationService

        require(
            isinstance(grant_service, GrantAdministrationService)
            and grant_service.authorization is authorization
            and grant_service.generation is generation
            and isinstance(grant_service.repository, PostgresAuthorityRepository)
            and grant_service.repository is authorization.dynamic,
            "AUTO_GRANT_OWNER_REQUIRED",
        )
        from copy import copy

        private_service = copy(grant_service)
        private_service.target_validator = SubjectBasisGrantTargets(owner)
        owner.subject_basis_grant_service = private_service
    owner.subject_basis_policy = selected.model_dump(mode="json")
    owner.subject_basis_generation = generation
    owner.subject_basis_authorization = authorization
    return policy


AUTO_OWNER = "conversation-experience-budget-basis.v1"
AUTO_COMMAND = "provider-budget-context-adoption-command.v4"
AUTO_SCHEMA = "provider-budget-context-adoption.v4"


class AdoptedSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["ADOPTED"]
    predecessor: AdoptedPredecessor


class RootExtensionSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["ROOT_EXTENSION"]
    rootBasis: ContextBasis
    runtime: PinnedFile
    planning: bool = False


class AutomaticSubjectPolicy(SubjectPolicy):
    schemaVersion: Literal["provider-budget-subject-basis-policy.v2"]
    automaticReadBindEnabled: Literal[True]
    automaticIssuerOwner: Literal["conversation-experience-budget-basis.v1"]
    grantTTLSeconds: int = Field(strict=True, ge=60, le=28800)
    source: AdoptedSource | RootExtensionSource = Field(discriminator="kind")


class AutomaticBasis(SubjectBasis):
    schemaVersion: Literal["provider-budget-context-adoption-command.v4"]
    automaticSource: Literal["conversation-experience-budget-basis.v1"]
    source: AdoptedSource | RootExtensionSource = Field(discriminator="kind")
    predecessor: AdoptedPredecessor | None = None
    issuerSessionId: None = None
    standingAuthorization: PinnedFile | None = None
    codeVerification: PinnedFile | None = None
    publicationDecisionId: str | None = None
    publicationDecisionDigest: str | None = None

    @model_validator(mode="after")
    def source_shape(self):
        if isinstance(self.source, AdoptedSource):
            require(
                self.predecessor == self.source.predecessor
                and all(
                    x is not None
                    for x in (
                        self.standingAuthorization,
                        self.codeVerification,
                        self.publicationDecisionId,
                        self.publicationDecisionDigest,
                    )
                ),
                "AUTO_ADOPTED_SOURCE_INVALID",
            )
        else:
            require(
                self.predecessor is None
                and all(
                    x is None
                    for x in (
                        self.standingAuthorization,
                        self.codeVerification,
                        self.publicationDecisionId,
                        self.publicationDecisionDigest,
                    )
                ),
                "AUTO_ROOT_SOURCE_INVALID",
            )
        return self


def parse_subject_policy(document):
    if (
        isinstance(document, dict)
        and document.get("schemaVersion") == "provider-budget-subject-basis-policy.v2"
    ):
        return AutomaticSubjectPolicy.model_validate(document)
    return SubjectPolicy.model_validate(document)


def auto_key(policy_pin, subject, revision):
    return _digest([AUTO_OWNER, policy_pin.sha256, subject, revision])


def auto_decision_payload(command, generation, epoch):
    result = {
        "owner": AUTO_OWNER,
        "policy": command.subjectPolicy.sha256,
        "subject": command.subjectId,
        "accountRevision": command.accountRevision,
        "configuration": _digest(command.newConfiguration.model_dump()),
        "source": command.source.model_dump(mode="json"),
        "requestId": command.grantRequestId,
        "expiresAt": command.expiresAt.isoformat(),
        "generation": generation,
        "recoveryEpoch": epoch,
    }
    if isinstance(command, AutomaticLease):
        result.update(
            lease=command.renewal.model_dump(mode="json"),
            leaseDigest=command.authorizationDigest,
        )
    return result


def auto_meta(command, generation, epoch):
    return "auto-subject-basis:" + canonical_digest(
        auto_decision_payload(command, generation, epoch)
    )


def auto_audit(policy_pin):
    return "f3-subject-basis-auto:" + policy_pin.sha256


def automatic_issuer_proof(c, owner, command, policy, row, generation, issuance):
    """Require the formal claim, audit and exact configured owner capability."""
    from .authority_postgres import PostgresAuthorityRepository

    require(
        isinstance(command, AutomaticBasis)
        and isinstance(policy, AutomaticSubjectPolicy)
        and command.source == policy.source
        and command.automaticSource == AUTO_OWNER,
        "SUBJECT_AUTOMATIC_ISSUER_NOT_IMPLEMENTED",
    )
    issued_generation = (
        generation["generation"] if issuance is None else issuance["generation"]
    )
    issued_epoch = (
        generation["recovery_epoch"] if issuance is None else issuance["recoveryEpoch"]
    )
    expected_meta = auto_meta(command, issued_generation, issued_epoch)
    require(
        row["issuer_meta_decision_id"] == expected_meta
        and row["audit_source"] == auto_audit(command.subjectPolicy)
        and row["reason_category"] == "AUTO_RULE"
        and row["basis_type"] == "POLICY"
        and row["expires_at"] == command.expiresAt,
        "SUBJECT_AUTO_OWNER_PROOF_REQUIRED",
    )
    members = c.execute(
        (
            "SELECT owner,action,exact_resource FROM authorization_admin.gran"
            "t_request_members WHERE request_id=%s ORDER BY ordinal"
        ),
        (command.grantRequestId,),
    ).fetchall()
    require(
        {(x["owner"], x["action"], x["exact_resource"]) for x in members}
        == {(g.owner, g.action, g.exact_resource) for g in expected_grants(policy)}
        and len(members) == 2,
        "SUBJECT_AUTO_OWNER_PROOF_REQUIRED",
    )
    key = (
        lease_key(command)
        if isinstance(command, AutomaticLease)
        else auto_key(command.subjectPolicy, command.subjectId, command.accountRevision)
    )
    claim = c.execute(
        (
            "SELECT payload_digest,result_kind,result_id,result_record FROM a"
            "uthorization_admin.idempotency_claims WHERE tenant_id=%s AND sec"
            "urity_domain=%s AND actor_id=%s AND command_type=%s AND idempote"
            "ncy_key=%s"
        ),
        (
            *SCOPE,
            POLICY_ISSUER,
            PostgresAuthorityRepository._epoch_command_type(
                "DECIDE_GRANT_REQUEST", issued_epoch
            ),
            "auto-subject-decision:" + key,
        ),
    ).fetchone()
    require(
        claim
        == dict(
            payload_digest=canonical_digest(
                auto_decision_payload(command, issued_generation, issued_epoch)
            ),
            result_kind="GRANT_DECISION",
            result_id=command.grantDecisionId,
            result_record={"id": command.grantDecisionId},
        ),
        "SUBJECT_AUTO_OWNER_PROOF_REQUIRED",
    )
    occurred = row["created_at"]
    semantic = dict(
        eventType="GRANT_REQUEST_DECIDED",
        actorId=POLICY_ISSUER,
        scope=list(SCOPE),
        subjectId=command.subjectId,
        generation=None,
        recoveryEpoch=issued_epoch,
        outcome="APPROVED",
        reason="AUTO_RULE",
        occurredAt=occurred.isoformat(),
    )
    audit = c.execute(
        (
            "SELECT 1 FROM authorization_admin.audit_events WHERE event_type="
            "'GRANT_REQUEST_DECIDED' AND actor_id=%s AND tenant_id=%s AND sec"
            "urity_domain=%s AND subject_id=%s AND outcome='APPROVED' AND rea"
            "son_category='AUTO_RULE' AND occurred_at=%s AND event_digest=%s"
        ),
        (
            POLICY_ISSUER,
            *SCOPE,
            command.subjectId,
            occurred,
            canonical_digest(semantic),
        ),
    ).fetchone()
    require(audit is not None, "SUBJECT_AUTO_OWNER_PROOF_REQUIRED")
    if issuance is not None:
        require(
            issuance["issuerOwnerCapability"] == AUTO_OWNER
            and issuance["issuerAuthenticationSource"] == "POLICY"
            and issuance["issuerSourceDigest"]
            == canonical_digest(policy.source.model_dump(mode="json")),
            "SUBJECT_ISSUANCE_CHANGED",
        )


def root_runtime_adapter_supported(document, *, planning):
    """Only original exact phase contracts; v5/v6 require adopted provenance."""
    if not isinstance(document, dict) or not isinstance(document.get("adapter"), dict):
        return False
    pair = (document["adapter"].get("revision"), document.get("outputSchemaVersion"))
    if planning:
        return pair == ("v1", "plan-suggestion-output.v1")
    return pair in {
        ("v3-execution", "conversation-understanding-output.v3-execution"),
        ("v3-relation", "conversation-understanding-output.v3-relation"),
        (
            "v3-relation-adoption",
            "conversation-understanding-output.v3-relation-adoption",
        ),
        (
            "v3-relation-adoption-source",
            "conversation-understanding-output.v3-relation-adoption",
        ),
        (
            "v3-relation-adoption-source-answers",
            "conversation-understanding-output.v3-relation-adoption-answers",
        ),
        ("v4-structured-conversation", "conversation-understanding-wire.v4"),
    }


def root_runtime_evidence(c, owner, command, policy, value, activation):
    """Existing exact root basis and current published runtime; no forged adoption."""
    from types import SimpleNamespace

    from .draft_assistance_bootstrap import GovernedProfileModelResolver, _profile
    from .model_governance import ModelEligibilityState, ModelScope
    from .model_governance_authorization import (
        CallerOwnedPostgresModelGovernanceReader,
        invoke_model_use,
    )
    from .model_governance_postgres import PostgresModelGovernanceRepository
    from .provider_budget_extension import ContextBasis
    from .task_delegation import configured_limits

    root = ContextBasis.model_validate(command.source.rootBasis)
    require(
        root in value.contextBases
        and root.subjectId == "human:demo323-approver"
        and root.authorizationDigest == policy.rootAuthorizationDigest
        and root.configurationDigest == policy.configurationDigest
        and policy.configurationDigest == _digest(command.newConfiguration.model_dump())
        and command.oldRuntime == command.newRuntime == command.source.runtime,
        "AUTO_ROOT_BASIS_NOT_ROOTED",
    )
    require(
        command.selection.extensionDigest == _digest(value.model_dump(mode="json"))
        and command.selection.authorizationEvidenceDigest
        == value.authorizationEvidenceDigest
        == command.originalAuthorizationEvidence.sha256
        and command.activationDigest == activation["digest"]
        and command.activationCommandId == activation["command_id"]
        and policy.expiresAt <= value.expiresAt
        and command.expiresAt <= policy.expiresAt,
        "AUTO_ROOT_AUTHORIZATION_CHANGED",
    )
    command.originalAuthorizationEvidence.bytes()
    document = command.newRuntime.read()
    require(
        root_runtime_adapter_supported(document, planning=command.source.planning),
        "AUTO_ROOT_ADAPTER_UNSUPPORTED",
    )
    profile, _, cfg, budget = _profile(document, planning=command.source.planning)
    require(
        profile == owner.profile and cfg is not None and budget is not None,
        "AUTO_ROOT_RUNTIME_CHANGED",
    )
    baseline = SimpleNamespace(
        allowance_id=None,
        ledger_id=owner.ledger_id,
        call_cap=100,
        total_cost_cap_microusd=10000000,
    )
    require(
        configured_limits(profile, cfg, baseline, planning=command.source.planning)
        == command.newConfiguration.model_dump()
        and budget["ledgerId"] == owner.ledger_id
        and budget.get("allowanceId") == owner.allowance_id
        and budget.get("profilePricingRootDigest") == value.rootPolicyDigest
        and budget["inputPriceMicrousdPerMillionTokens"] == owner.input_price
        and budget["outputPriceMicrousdPerMillionTokens"] == owner.output_price,
        "AUTO_ROOT_CONFIGURATION_CHANGED",
    )
    models = CallerOwnedPostgresModelGovernanceReader(
        PostgresModelGovernanceRepository, c
    )
    scope_value = ModelScope(*SCOPE)
    exact = models.get_revision(
        scope_value, profile.binding.resource_id, profile.binding.revision_id
    )
    require(
        exact.digest == profile.binding.digest
        and models.read_lifecycle(scope_value, exact.model_id, exact.revision_id).state
        is ModelEligibilityState.PUBLISHED_ENABLED,
        "MODEL_UNAVAILABLE",
    )
    GovernedProfileModelResolver(models, cfg).resolve_exact(
        profile,
        invoke_model_use(
            attempt_id="operator-metadata-check",
            binding_snapshot_id="not-an-authorization",
            binding=profile.binding,
        ),
    )
    require(
        (exact.model_id, exact.revision_id, exact.digest)
        == (policy.modelId, policy.modelRevision, policy.modelDigest),
        "SUBJECT_MODEL_CHANGED",
    )
    return dict(
        model=exact.model_id,
        revision=exact.revision_id,
        digest=exact.digest,
        runtimeProfileDigest=profile.profile_digest,
        rootBasis=root.model_dump(mode="json"),
        sourceKind="ROOT_EXTENSION",
    )


def validate_automatic(c, owner, command, value, activation, *, issuer_current=False):
    policy = configured_policy(owner, command)
    if isinstance(command, AutomaticLease):
        validate_lease_predecessor(c, owner, command, policy)
    require(
        isinstance(policy, AutomaticSubjectPolicy) and command.source == policy.source,
        "AUTO_POLICY_SOURCE_CHANGED",
    )
    if isinstance(command.source, AdoptedSource):
        return validate(
            c, owner, command, value, activation, issuer_current=issuer_current
        )
    require(
        (
            value.previousCallCap,
            value.previousCostCapMicrousd,
            value.callCap,
            value.totalCostCapMicrousd,
        )
        == (100, 10000000, 200, 20000000),
        "SUBJECT_CAPS_CHANGED",
    )
    evidence = root_runtime_evidence(c, owner, command, policy, value, activation)
    evidence["subjectAuthorization"] = authority(
        c, owner, command, policy, issuer_current=issuer_current
    )
    return evidence


def automatic_command(
    owner,
    policy_pin,
    policy,
    subject,
    revision,
    request_id,
    decision_id,
    expires,
    activation,
):
    """Derive every authority-bearing field from trusted configuration and source."""
    base = dict(
        schemaVersion=AUTO_COMMAND,
        automaticSource=AUTO_OWNER,
        commandId="subject-basis-auto:" + auto_key(policy_pin, subject, revision),
        selection=policy.selection.model_dump(mode="json"),
        activationCommandId=activation["command_id"],
        activationDigest=activation["digest"],
        subjectId=subject,
        authorizationDigest=policy_pin.sha256,
        oldConfiguration=owner.delegation_configuration,
        newConfiguration=owner.delegation_configuration,
        originalAuthorizationEvidence=policy.originalAuthorizationEvidence.model_dump(
            mode="json"
        ),
        subjectPolicy=policy_pin.model_dump(mode="json"),
        grantRequestId=request_id,
        grantDecisionId=decision_id,
        accountRevision=revision,
        expiresAt=expires,
        source=policy.source.model_dump(mode="json"),
        externalWrites=False,
    )
    if isinstance(policy.source, AdoptedSource):
        donor = policy.source.predecessor.record.read()["command"]
        base.update(
            predecessor=policy.source.predecessor.model_dump(mode="json"),
            oldRuntime=donor["newRuntime"],
            newRuntime=donor["newRuntime"],
            standingAuthorization=donor["standingAuthorization"],
            codeVerification=donor["codeVerification"],
            publicationDecisionId=donor["publicationDecisionId"],
            publicationDecisionDigest=donor["publicationDecisionDigest"],
        )
    else:
        base.update(
            oldRuntime=policy.source.runtime.model_dump(mode="json"),
            newRuntime=policy.source.runtime.model_dump(mode="json"),
        )
    return AutomaticBasis.model_validate(base)


def issue_subject_basis_grants(c, owner, context):
    """Experience-owned prepare hook; normal grant owner + basis append in one UoW.

    It has no browser payload, provider call or new quota. Never called for GET.
    A previously decided/revoked/expired basis is observed, never renewed here.
    """
    from datetime import timedelta

    from .authority_contracts import (
        AuthorityScope,
        GrantDecision,
        GrantId,
        GrantRequestStatus,
    )
    from .authority_postgres import PostgresAuthorityRepository
    from .grant_administration_application import (
        GrantAdministrationService,
        GrantRequestCommand,
    )
    from .provider_budget_context_adoption import activation_row, prepare
    from .provider_budget_extension import _root_lock
    from .provider_budget_extension import require as extension
    from .task_identity_continuity import lock_owner_generation
    from .workbench_prepared_resources import bind_service

    require(
        isinstance(context, TrustedRequestContext)
        and context.authentication_source is AuthenticationSource.BROWSER_SESSION
        and context.principal_id in ACCOUNTS
        and (context.scope.tenant_id, context.scope.security_domain) == SCOPE,
        "SUBJECT_CONTEXT_ACTOR_INVALID",
    )
    selected = getattr(owner, "subject_basis_policy", None)
    require(selected is not None, "SUBJECT_POLICY_NOT_CONFIGURED")
    policy_pin = PinnedFile.model_validate(selected)
    policy = parse_subject_policy(policy_pin.read())
    require(
        isinstance(policy, AutomaticSubjectPolicy), "AUTO_POLICY_CAPABILITY_REQUIRED"
    )
    grant_service = getattr(owner, "subject_basis_grant_service", None)
    reader = getattr(owner, "subject_basis_authorization", None)
    gen = getattr(owner, "subject_basis_generation", None)
    require(
        isinstance(grant_service, GrantAdministrationService)
        and grant_service.authorization is reader
        and grant_service.generation is gen
        and isinstance(reader, GenerationAuthorizationReader)
        and reader.generation is gen,
        "AUTO_GRANT_OWNER_REQUIRED",
    )
    lock_owner_generation(c)
    active = c.execute(
        "SELECT generation,generation_digest,recovery_epoch FROM authoriz"
        "ation_admin.active_generation WHERE singleton=true FOR SHARE"
    ).fetchone()
    require(
        active is not None
        and isinstance(gen, StaticAuthorityGeneration)
        and (
            active["generation"],
            active["generation_digest"],
            active["recovery_epoch"],
        )
        == (gen.generation, gen.digest, reader.recovery_epoch),
        "SUBJECT_GENERATION_REQUIRED",
    )
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    credential = PostgresAuthorityRepository._current_credential_id(
        c, context, now=now, recovery_epoch=active["recovery_epoch"], lock_session=True
    )
    require(credential == ACCOUNTS[context.principal_id], "SUBJECT_SESSION_INVALID")
    account = c.execute(
        (
            "SELECT revision FROM browser_identity.local_accounts WHERE accou"
            "nt_id=%s AND principal_id=%s AND tenant_id=%s AND security_domai"
            "n=%s AND status='ENABLED' FOR SHARE"
        ),
        (credential, context.principal_id, *SCOPE),
    ).fetchone()
    require(account is not None, "SUBJECT_ACCOUNT_INACTIVE")
    _root_lock(c, owner)
    value = extension(c, owner, lock=True)
    require(value is not None, "NOT_ACTIVE")
    activation = activation_row(c, owner)
    existing = latest_automatic_basis(
        c, owner, context.principal_id, policy_pin.sha256, policy.configurationDigest
    )
    renewal = None
    if existing is not None:
        if now < existing["expires_at"]:
            return context_fields(c, owner, context, owner.delegation_configuration)
        renewal = expired_predecessor(
            c, owner, existing, policy, context.principal_id, account["revision"], now
        )
    require(
        policy.notBefore <= now < policy.expiresAt <= value.expiresAt,
        "SUBJECT_POLICY_EXPIRED",
    )
    key = (
        auto_key(policy_pin, context.principal_id, account["revision"])
        if renewal is None
        else renewal_key(
            policy_pin.sha256, context.principal_id, account["revision"], renewal
        )
    )
    bound = bind_service(grant_service, c)
    # Existing target/registry checks are performed by the normal owner.
    request = bound.submit_request(
        context,
        GrantRequestCommand(
            PURPOSE, expected_grants(policy), "auto-subject-request:" + key
        ),
    )
    if request.status is GrantRequestStatus.PENDING:
        expires = min(
            policy.expiresAt,
            value.expiresAt,
            now + timedelta(seconds=policy.grantTTLSeconds),
        )
        decision_id = "grant-decision-auto:" + key
        command = automatic_command(
            owner,
            policy_pin,
            policy,
            context.principal_id,
            account["revision"],
            request.request_id,
            decision_id,
            expires,
            activation,
        )
        if renewal is not None:
            command = lease_command(command, renewal, key)
        configured_policy(owner, command)
        # Prove root/model/config before any decision; a later failure rolls back UoW.
        if isinstance(policy.source, RootExtensionSource):
            root_runtime_evidence(c, owner, command, policy, value, activation)
        else:
            donor = policy.source.predecessor.record.read()["command"]
            from .provider_budget_context_adoption import (
                parse_command,
                runtime_evidence,
                validate_command,
            )

            parsed = parse_command(donor)
            validate_command(c, owner, parsed, value, activation)
            runtime_evidence(c, owner, parsed, value)
        decision = GrantDecision(
            decision_id,
            request.request_id,
            POLICY_ISSUER,
            auto_meta(command, gen.generation, reader.recovery_epoch),
            True,
            "AUTO_RULE",
            "POLICY",
            canonical_digest({"type": "POLICY", "reference": policy_pin.sha256}),
            gen.policy_version,
            auto_audit(policy_pin),
            now,
        )
        bound.repository.decide_request(
            decision,
            grants=tuple(
                (GrantId("grant-auto:" + _digest([decision_id, i])), g, None, expires)
                for i, g in enumerate(expected_grants(policy))
            ),
            issuer_scope=AuthorityScope(*SCOPE),
            expected_version=1,
            expected_status=GrantRequestStatus.PENDING,
            idempotency_key="auto-subject-decision:" + key,
            payload_digest=canonical_digest(
                auto_decision_payload(command, gen.generation, reader.recovery_epoch)
            ),
            recovery_epoch=reader.recovery_epoch,
        )
    elif request.status is GrantRequestStatus.APPROVED:
        row = c.execute(
            (
                "SELECT decision_id FROM authorization_admin.grant_decisions WHER"
                "E request_id=%s"
            ),
            (request.request_id,),
        ).fetchone()
        require(row is not None, "AUTO_DECIDED_REQUEST_NOT_RENEWED")
        decision = bound.repository._decision(c, row["decision_id"])
        require(
            decision.expires_at is not None and now < decision.expires_at,
            "AUTO_DECIDED_REQUEST_NOT_RENEWED",
        )
        command = automatic_command(
            owner,
            policy_pin,
            policy,
            context.principal_id,
            account["revision"],
            request.request_id,
            decision.decision_id,
            decision.expires_at,
            activation,
        )
        if renewal is not None:
            command = lease_command(command, renewal, key)
    else:
        require(False, "AUTO_DECIDED_REQUEST_NOT_RENEWED")
    prepare(owner, command.model_dump(mode="json"), connection=c)
    return context_fields(c, owner, context, owner.delegation_configuration)


@dataclass(frozen=True)
class NativeSubjectBudgetCall:
    """Owner-only carrier; never part of transport/HTTP request codecs."""

    runtime: object
    command: object
    skill_invocation_id: str
    decision_key: str
    current_authority: object
    capability: object


def _native_runtime_configuration(owner, runtime):
    """Recheck immutable composition at every new reserve/dispatch."""
    from .native_loop_runtime import NativeLoopRuntime

    require(
        isinstance(runtime, NativeLoopRuntime)
        and runtime.model.budget is owner
        and runtime.generation is getattr(owner, "subject_basis_generation", None)
        and runtime.reader is getattr(owner, "subject_basis_authorization", None)
        and runtime.subject in ACCOUNTS
        and runtime.service_credential_id is None
        and runtime.config.get("purpose") == "NATIVE_TASK_DECISION_V1"
        and callable(runtime.authorize_current)
        and runtime.dependencies.provider.transport_profile == owner.profile
        and runtime.dependencies.budget.owner is owner,
        "NATIVE_SUBJECT_OWNER_REQUIRED",
    )
    policy = parse_subject_policy(
        PinnedFile.model_validate(owner.subject_basis_policy).read()
    )
    require(
        isinstance(policy, AutomaticSubjectPolicy), "NATIVE_AUTOMATIC_POLICY_REQUIRED"
    )
    source_runtime = (
        policy.source.runtime
        if isinstance(policy.source, RootExtensionSource)
        else None
    )
    if source_runtime is None:
        prior = policy.source.predecessor.record.read()
        source_runtime = PinnedFile.model_validate(prior["command"]["newRuntime"])
    require(
        runtime.config["modelRuntimeFile"] == source_runtime.path
        and runtime.config["modelRuntimeDigest"] == source_runtime.sha256,
        "NATIVE_SUBJECT_RUNTIME_CHANGED",
    )
    from agent_runtime.native_loop import digest as native_digest

    require(
        runtime.policy_digest == native_digest(runtime.config),
        "NATIVE_SUBJECT_RUNTIME_CHANGED",
    )
    source_runtime.bytes()


def configure_native_subject_budget(owner, runtime):
    """Bind only the existing real Human Native owner and its exact budget."""
    _native_runtime_configuration(owner, runtime)
    owner.native_subject_budget_runtime = runtime
    owner.native_subject_budget_capability = object()


def native_subject_budget_call(
    owner, runtime, command, skill_invocation_id, key, current_authority
):
    "Called inside verified Native run, after its original authority closure exists."
    from .prepared_native_coordinator import original_native_budget_command

    require(
        getattr(owner, "native_subject_budget_runtime", None) is runtime
        and original_native_budget_command(
            command, runtime.subject, require_current=True
        )
        and callable(current_authority),
        "NATIVE_SUBJECT_CALL_REQUIRED",
    )
    return NativeSubjectBudgetCall(
        runtime,
        command,
        skill_invocation_id,
        key,
        current_authority,
        owner.native_subject_budget_capability,
    )


def native_subject_binding(c, owner, invocation, quote=None):
    """Fresh exact Native proof, within the original reserve/dispatch transaction."""
    from .prepared_native_coordinator import (
        current_native_budget_dispatch,
        original_native_budget_command,
    )

    runtime = getattr(owner, "native_subject_budget_runtime", None)
    call = getattr(invocation, "native_subject_budget_call", None)
    if runtime is None:
        require(call is None, "NATIVE_SUBJECT_OWNER_REQUIRED")
        return None
    require(
        isinstance(call, NativeSubjectBudgetCall)
        and call.runtime is runtime
        and call.capability is owner.native_subject_budget_capability
        and original_native_budget_command(call.command, runtime.subject)
        and runtime.model.budget is owner,
        "NATIVE_SUBJECT_CALL_REQUIRED",
    )
    _native_runtime_configuration(owner, runtime)
    # The placement owner is the sole interpreter of the opaque command.
    command = call.command
    proof = original_native_budget_command(command, runtime.subject)
    require(
        proof is not None
        and proof.subject == runtime.subject in ACCOUNTS
        and (proof.namespace, proof.security_domain) == scope(owner)[:2] == SCOPE
        and invocation.scope == owner.profile.scope
        and invocation.profile_revision_id == owner.profile.profile_revision_id
        and invocation.invocation_id == call.decision_key,
        "NATIVE_SUBJECT_IDENTITY_CHANGED",
    )
    from .task_identity_continuity import lock_owner_generation

    lock_owner_generation(c)
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    require(now < runtime.expiry, "NATIVE_SUBJECT_EXPIRED")
    generation = c.execute(
        "SELECT generation,recovery_epoch FROM authorization_admin.active"
        "_generation WHERE singleton=true FOR SHARE"
    ).fetchone()
    require(
        generation is not None
        and generation
        == dict(
            generation=proof.generation,
            recovery_epoch=proof.recovery_epoch,
        ),
        "NATIVE_SUBJECT_GENERATION_CHANGED",
    )
    dispatch = current_native_budget_dispatch(c, command, runtime.subject)
    require(dispatch is not None, "NATIVE_SUBJECT_DISPATCH_CHANGED")
    skill = c.execute(
        (
            "SELECT attempt_id,task_run_id,workflow_run_id,assignment_id FROM"
            " skill_invocation.invocations WHERE namespace=%s AND security_do"
            "main=%s AND skill_invocation_id=%s FOR SHARE"
        ),
        (*scope(owner)[:2], call.skill_invocation_id),
    ).fetchone()
    require(
        dispatch.task_run_id is not None
        and skill is not None
        and skill["attempt_id"] == proof.attempt_id
        and skill["task_run_id"] == dispatch.task_run_id
        and skill["workflow_run_id"] == dispatch.workflow_run_id
        and skill["assignment_id"] == dispatch.assignment_id == proof.assignment_id,
        "NATIVE_SUBJECT_TASK_CHANGED",
    )
    prefix = call.skill_invocation_id + ":"
    tail = (
        call.decision_key[len(prefix) :] if call.decision_key.startswith(prefix) else ""
    )
    ordinal = tail.removesuffix(":MODEL")
    require(
        tail.endswith(":MODEL")
        and ordinal.isdigit()
        and str(int(ordinal)) == ordinal
        and 0 <= int(ordinal) < 8,
        "NATIVE_SUBJECT_DECISION_KEY_INVALID",
    )
    journal = c.execute(
        (
            "SELECT request_digest,result FROM skill_invocation.native_loop_r"
            "ecords WHERE namespace=%s AND security_domain=%s AND skill_invoc"
            "ation_id=%s AND record_key=%s FOR SHARE"
        ),
        (*scope(owner)[:2], call.skill_invocation_id, call.decision_key),
    ).fetchone()
    require(
        journal is not None and journal["result"] is None,
        "NATIVE_SUBJECT_JOURNAL_REQUIRED",
    )
    require(
        call.current_authority(c) and runtime.authorize_current(c, command),
        "NATIVE_SUBJECT_AUTHORITY_REVOKED",
    )
    context = TrustedRequestContext(
        proof.subject,
        AuthorityScope(*SCOPE),
        proof.credential_id,
        AuthenticationSource.BROWSER_SESSION,
        runtime.generation.policy_version,
    )
    fields = issue_subject_basis_grants(c, owner, context)
    require(
        fields == context_fields(c, owner, context, owner.delegation_configuration),
        "NATIVE_SUBJECT_BASIS_CHANGED",
    )
    policy = parse_subject_policy(
        PinnedFile.model_validate(owner.subject_basis_policy).read()
    )
    if quote is not None:
        require(
            1
            <= quote.input_token_upper_bound
            <= owner.delegation_configuration["input_tokens"]
            and quote.output_token_ceiling
            <= owner.delegation_configuration["output_tokens"],
            "NATIVE_SUBJECT_QUOTE_CHANGED",
        )
    return dict(
        schemaVersion="native-subject-budget-binding.v1",
        commandId=proof.command_id,
        commandDigest=proof.command_digest,
        attemptId=proof.attempt_id,
        taskRunId=skill["task_run_id"],
        skillInvocationId=call.skill_invocation_id,
        decisionKey=call.decision_key,
        journalDigest=journal["request_digest"],
        subjectId=proof.subject,
        configurationDigest=policy.configurationDigest,
        **fields.record_fields(),
    )


LEASE_COMMAND = "provider-budget-context-adoption-command.v5"
LEASE_SCHEMA = "provider-budget-context-adoption.v5"


class LeasePredecessor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    commandId: str = Field(min_length=1, max_length=200)
    recordDigest: str = Field(pattern="^[a-f0-9]{64}$")
    ordinal: int = Field(ge=1)


class AutomaticLease(AutomaticBasis):
    schemaVersion: Literal["provider-budget-context-adoption-command.v5"]
    renewal: LeasePredecessor

    @model_validator(mode="after")
    def lease_identity(self):
        require(self.authorizationDigest == lease_digest(self), "LEASE_DIGEST_CHANGED")
        require(
            self.commandId == "subject-basis-lease:" + lease_key(self),
            "LEASE_COMMAND_CHANGED",
        )
        return self


def renewal_key(policy_digest, subject, revision, previous):
    return _digest(
        [
            "subject-basis-lease.v1",
            policy_digest,
            subject,
            revision,
            previous.model_dump(mode="json"),
        ]
    )


def lease_key(command):
    return renewal_key(
        command.subjectPolicy.sha256,
        command.subjectId,
        command.accountRevision,
        command.renewal,
    )


def lease_digest(command):
    return lease_key(command)


def lease_command(command, previous, key):
    document = command.model_dump(mode="json")
    document.update(
        schemaVersion=LEASE_COMMAND,
        renewal=previous.model_dump(mode="json"),
        authorizationDigest=key,
        commandId="subject-basis-lease:" + key,
    )
    return AutomaticLease.model_validate(document)


def parse_subject_command(document):
    if isinstance(document, dict) and document.get("schemaVersion") == LEASE_COMMAND:
        return AutomaticLease.model_validate(document)
    if isinstance(document, dict) and document.get("schemaVersion") == AUTO_COMMAND:
        return AutomaticBasis.model_validate(document)
    return SubjectBasis.model_validate(document)


def subject_record_schema(command):
    return (
        LEASE_SCHEMA
        if isinstance(command, AutomaticLease)
        else AUTO_SCHEMA
        if isinstance(command, AutomaticBasis)
        else SCHEMA
    )


def latest_automatic_basis(c, owner, subject, policy_digest, configuration_digest):
    return c.execute(
        "SELECT record,digest,prepared_at,expires_at FROM "
        "draft_provider_budget.extension_context_adoptions "
        "WHERE namespace=%s AND security_domain=%s AND ledger_id=%s AND "
        "subject_id=%s AND configuration_digest=%s "
        "AND (authorization_digest=%s OR (record->>'schemaVersion'=%s AND "
        "record->'command'->'subjectPolicy'->>'sha256'=%s)) "
        "ORDER BY prepared_at DESC,command_id DESC LIMIT 1 FOR SHARE",
        (
            *scope(owner),
            subject,
            configuration_digest,
            policy_digest,
            LEASE_SCHEMA,
            policy_digest,
        ),
    ).fetchone()


def validate_lease_predecessor(c, owner, command, policy):
    previous = c.execute(
        "SELECT record,digest,prepared_at,expires_at FROM "
        "draft_provider_budget.extension_context_adoptions WHERE "
        "namespace=%s AND security_domain=%s AND ledger_id=%s AND "
        "command_id=%s FOR SHARE",
        (*scope(owner), command.renewal.commandId),
    ).fetchone()
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    expected = expired_predecessor(
        c, owner, previous, policy, command.subjectId, command.accountRevision, now
    )
    require(expected == command.renewal, "LEASE_PREDECESSOR_CHANGED")
    from datetime import timedelta

    require(
        previous["expires_at"]
        < command.expiresAt
        <= min(policy.expiresAt, now + timedelta(seconds=policy.grantTTLSeconds)),
        "LEASE_EXPIRY_CHANGED",
    )


def expired_predecessor(c, owner, row, policy, subject, revision, now):
    from datetime import timedelta

    require(
        row is not None
        and row["digest"] == _digest(row["record"])
        and row["record"].get("schemaVersion") in {AUTO_SCHEMA, LEASE_SCHEMA},
        "LEASE_PREDECESSOR_INVALID",
    )
    old = parse_subject_command(row["record"]["command"])
    require(
        subject_record_schema(old) == row["record"]["schemaVersion"]
        and old.subjectId == subject
        and old.accountRevision == revision
        and old.subjectPolicy == PinnedFile.model_validate(owner.subject_basis_policy)
        and old.newConfiguration.model_dump() == owner.delegation_configuration
        and row["prepared_at"] == datetime.fromisoformat(row["record"]["preparedAt"])
        and row["prepared_at"] < row["expires_at"] == old.expiresAt <= now,
        "LEASE_NOT_PURE_EXPIRY",
    )
    configured_policy(owner, old)
    issuance = stored_issuance(c, owner, old)
    generation = c.execute(
        "SELECT generation,generation_digest,recovery_epoch FROM "
        "authorization_admin.active_generation WHERE singleton=true FOR "
        "SHARE"
    ).fetchone()
    require(generation is not None, "SUBJECT_GENERATION_REQUIRED")
    grants = expected_grants(policy)
    denied = c.execute(
        "SELECT 1 FROM authorization_admin.grant_requests r JOIN "
        "authorization_admin.grant_decisions d USING(request_id) JOIN "
        "authorization_admin.grant_request_members m USING(request_id) "
        "WHERE r.subject_principal_id=%s AND r.tenant_id=%s AND "
        "r.security_domain=%s AND r.purpose=%s AND d.approved=false AND"
        " d.created_at>=%s AND (m.owner,m.action,m.exact_resource) IN "
        "((%s,%s,%s),(%s,%s,%s)) LIMIT 1",
        (
            subject,
            *SCOPE,
            PURPOSE,
            row["prepared_at"],
            *(
                part
                for grant in grants
                for part in (grant.owner, grant.action, grant.exact_resource)
            ),
        ),
    ).fetchone()
    require(denied is None, "LEASE_DENIED_NOT_RENEWED")
    # Historical effective projection is inspected only to prove natural expiry;
    # current revocation facts/delegation conditions and exact owner claim remain
    # mandatory.
    for grant in expected_grants(policy):
        fact = effective_grant(
            c,
            subject,
            ACCOUNTS[subject],
            grant,
            generation,
            old.expiresAt - timedelta(microseconds=1),
            old.grantRequestId,
            old.grantDecisionId,
        )
        require(
            fact["expires_at"] == old.expiresAt
            and fact["issuer_principal_id"] == POLICY_ISSUER
            and fact["basis_reference_digest"]
            == canonical_digest(
                {"type": "POLICY", "reference": old.subjectPolicy.sha256}
            ),
            "LEASE_ISSUER_CHANGED",
        )
        automatic_issuer_proof(c, owner, old, policy, fact, generation, issuance)
    return LeasePredecessor(
        commandId=old.commandId,
        recordDigest=row["digest"],
        ordinal=old.renewal.ordinal + 1 if isinstance(old, AutomaticLease) else 1,
    )
