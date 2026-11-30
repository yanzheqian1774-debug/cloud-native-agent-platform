# ruff: noqa: E501 -- Exact bounded owner SQL statements.
"""Explicit rooted context configuration append on an existing active extension.

No HTTP, automatic adoption, new quota, source permission or invocation replay.
"""

from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
from typing import Literal

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .draft_assistance import DraftAssistanceError
from .draft_provider_budget_postgres import _digest
from .model_policy_approval import PinnedFile
from .model_policy_approval import digest as publication_digest
from .provider_budget_allowance import scope
from .provider_budget_extension import ContextBasis, Selection
from .task_delegation import Limits

VERSION = 82
ADAPTER = "provider-budget-context-adoption-v1"
SCHEMA = "provider-budget-context-adoption.v1"
FIELDS = {
    "configuration_digest",
    "profile_revision_id",
    "profile_digest",
    "model_target",
}


def require(ok, reason):
    if not ok:
        raise DraftAssistanceError("PROVIDER_BUDGET_CONTEXT_ADOPTION_" + reason)


class Adoption(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schemaVersion: Literal["provider-budget-context-adoption-command.v1"]
    commandId: str = Field(min_length=1, max_length=200)
    selection: Selection
    activationCommandId: str = Field(min_length=1, max_length=200)
    activationDigest: str = Field(pattern="^[a-f0-9]{64}$")
    subjectId: str = Field(min_length=1, max_length=200)
    authorizationDigest: str = Field(pattern="^[a-f0-9]{64}$")
    oldConfiguration: Limits
    newConfiguration: Limits
    originalAuthorizationEvidence: PinnedFile
    standingAuthorization: PinnedFile
    oldRuntime: PinnedFile
    newRuntime: PinnedFile
    codeVerification: PinnedFile
    publicationDecisionId: str = Field(min_length=1, max_length=200)
    publicationDecisionDigest: str = Field(pattern="^[a-f0-9]{64}$")
    expiresAt: datetime
    externalWrites: Literal[False]

    @model_validator(mode="after")
    def perimeter(self):
        old, new = (
            self.oldConfiguration.model_dump(),
            self.newConfiguration.model_dump(),
        )
        require(
            {k for k in old if old[k] != new[k]} == FIELDS,
            "CONFIGURATION_DELTA_INVALID",
        )
        require(
            old["ledger_id"] == self.selection.ledgerId
            and (old["calls"], old["cost_microusd"]) == (100, 10_000_000),
            "LIMITS_CHANGED",
        )
        require(self.expiresAt.tzinfo is not None, "EXPIRY_INVALID")
        return self

    def basis(self, *, old=False):
        return ContextBasis(
            subjectId=self.subjectId,
            authorizationDigest=self.authorizationDigest,
            configurationDigest=_digest(
                (self.oldConfiguration if old else self.newConfiguration).model_dump()
            ),
        )


def parse_command(document):
    if (
        isinstance(document, dict)
        and document.get("schemaVersion")
        == "provider-budget-context-adoption-command.v5"
    ):
        from .provider_budget_subject_basis import AutomaticLease

        return AutomaticLease.model_validate(document)
    if (
        isinstance(document, dict)
        and document.get("schemaVersion")
        == "provider-budget-context-adoption-command.v4"
    ):
        from .provider_budget_subject_basis import AutomaticBasis

        return AutomaticBasis.model_validate(document)
    if (
        isinstance(document, dict)
        and document.get("schemaVersion")
        == "provider-budget-context-adoption-command.v3"
    ):
        from .provider_budget_subject_basis import SubjectBasis

        return SubjectBasis.model_validate(document)
    if (
        isinstance(document, dict)
        and document.get("schemaVersion")
        == "provider-budget-context-adoption-command.v2"
    ):
        from .provider_budget_context_successor import parse_v2

        return parse_v2(document)
    return Adoption.model_validate(document)


def validate_command(c, owner, command, value, activation, *, preparing=False):
    if command.schemaVersion in {
        "provider-budget-context-adoption-command.v4",
        "provider-budget-context-adoption-command.v5",
    }:
        from .provider_budget_subject_basis import validate_automatic

        return validate_automatic(
            c, owner, command, value, activation, issuer_current=preparing
        )
    if command.schemaVersion == "provider-budget-context-adoption-command.v3":
        from .provider_budget_subject_basis import validate

        return validate(c, owner, command, value, activation, issuer_current=preparing)
    if command.schemaVersion == "provider-budget-context-adoption-command.v2":
        from .provider_budget_context_successor import validate_predecessor

        return validate_predecessor(c, owner, command, value, activation)
    return validate_root(command, value, activation)


def record_schema(command):
    if command.schemaVersion == "provider-budget-context-adoption-command.v5":
        return "provider-budget-context-adoption.v5"
    if command.schemaVersion in {
        "provider-budget-context-adoption-command.v4",
        "provider-budget-context-adoption-command.v5",
    }:
        return "provider-budget-context-adoption.v4"
    if command.schemaVersion == "provider-budget-context-adoption-command.v3":
        return "provider-budget-context-adoption.v3"
    return (
        "provider-budget-context-adoption.v2"
        if command.schemaVersion == "provider-budget-context-adoption-command.v2"
        else SCHEMA
    )


def migration(owner):
    return owner.migration_path.parent / "0082_provider_budget_context_adoption.sql"


def available(c):
    return bool(
        c.execute(
            "SELECT "
            "to_regclass('draft_provider_budget.extension_context_adoptions') name"
        ).fetchone()["name"]
    )


def marker(c, owner):
    row = c.execute(
        "SELECT checksum,adapter FROM "
        "draft_provider_budget.schema_migrations WHERE version=%s",
        (VERSION,),
    ).fetchone()
    require(
        row
        == {
            "checksum": sha256(migration(owner).read_bytes()).hexdigest(),
            "adapter": ADAPTER,
        },
        "SCHEMA_INCOMPATIBLE",
    )


def migrate(owner):
    """Separate explicit operator action, never called by runtime or prepare."""
    from .provider_budget_extension import require as extension

    with owner._connection() as c:
        from .provider_budget_extension import _root_lock

        _root_lock(c, owner)
        extension(c, owner)
        row = c.execute(
            "SELECT checksum,adapter FROM "
            "draft_provider_budget.schema_migrations WHERE version=%s",
            (VERSION,),
        ).fetchone()
        if row is None:
            c.execute(migration(owner).read_text())
            c.execute(
                "INSERT INTO "
                "draft_provider_budget.schema_migrations(version,checksum,adapter) VALUES(%s,%s,%s)",
                (VERSION, sha256(migration(owner).read_bytes()).hexdigest(), ADAPTER),
            )
        marker(c, owner)


def validate_root(command, value, activation):
    require(command.basis(old=True) in value.contextBases, "OLD_BASIS_NOT_ROOTED")
    require(command.basis() not in value.contextBases, "ALREADY_ROOTED")
    require(
        command.selection.extensionId == value.extensionId
        and command.selection.extensionDigest == _digest(value.model_dump(mode="json")),
        "EXTENSION_CHANGED",
    )
    require(
        command.selection.authorizationEvidenceDigest
        == value.authorizationEvidenceDigest
        == command.originalAuthorizationEvidence.sha256,
        "AUTHORIZATION_CHANGED",
    )
    require(
        command.expiresAt == value.expiresAt
        and command.activationCommandId == activation["command_id"]
        and command.activationDigest == activation["digest"],
        "ACTIVATION_CHANGED",
    )


def activation_row(c, owner):
    return c.execute(
        "SELECT allowance_id,extension_id,command_id,record,digest FROM "
        "draft_provider_budget.extension_activations WHERE namespace=%s AND security_domain=%s AND ledger_id=%s AND allowance_id=%s",
        (*scope(owner), owner.allowance_id),
    ).fetchone()


def profile_perimeter(old, new, old_doc, new_doc):
    allowed = {
        "profile_revision_id",
        "profile_digest",
        "binding",
        "provider_revision_id",
        "provider_digest",
        "adapter_revision",
        "output_schema_version",
    }
    before, after = asdict(old), asdict(new)
    require(
        {k: v for k, v in before.items() if k not in allowed}
        == {k: v for k, v in after.items() if k not in allowed}
        and all(
            old_doc.get(k) == new_doc.get(k)
            for k in ("pepperReference", "pepperVersion", "pepperFile", "transportKind")
        ),
        "RUNTIME_PERIMETER_CHANGED",
    )


def runtime_evidence(c, owner, command, value):
    """Original parsers and same-transaction Model owner; no credential reads."""
    if command.schemaVersion in {
        "provider-budget-context-adoption-command.v4",
        "provider-budget-context-adoption-command.v5",
    }:
        from .provider_budget_subject_basis import validate_automatic

        return validate_automatic(
            c, owner, command, value, activation_row(c, owner), issuer_current=True
        )

    if command.schemaVersion == "provider-budget-context-adoption-command.v3":
        from .provider_budget_subject_basis import validate

        return validate(
            c, owner, command, value, activation_row(c, owner), issuer_current=True
        )

    from types import SimpleNamespace

    from .catalogue_dialogue_composition import parse_registered_profile
    from .draft_assistance_bootstrap import _profile
    from .model_governance import ModelEligibilityState, ModelScope
    from .model_governance_authorization import CallerOwnedPostgresModelGovernanceReader
    from .model_governance_postgres import PostgresModelGovernanceRepository
    from .task_delegation import configured_limits

    command.originalAuthorizationEvidence.bytes()
    standing = command.standingAuthorization.read()
    require(
        standing.get("budgetIncreaseAuthorized") is False
        and standing.get("externalBusinessWritesAuthorized") is False
        and standing.get("doesNotAssertIndividualReview") is True
        and standing.get("noExpiryExtension") is True
        and standing.get("thisStageSubject") == command.subjectId,
        "STANDING_AUTHORIZATION_INVALID",
    )
    old_doc, new_doc = command.oldRuntime.read(), command.newRuntime.read()
    successor = command.schemaVersion == "provider-budget-context-adoption-command.v2"
    if successor:
        from .provider_budget_context_successor import (
            lock_model_revisions,
            parse_runtimes,
        )

        old, old_cfg, old_budget, new, new_cfg, new_budget = parse_runtimes(
            command, old_doc, new_doc
        )
        lock_model_revisions(c, scope(owner)[:2], old, new)
    else:
        require(
            old_doc.get("adapter")
            == {
                "id": "openai-responses-draft",
                "revision": "v4-structured-conversation",
            },
            "OLD_RUNTIME_INVALID",
        )
        old, _, old_cfg, old_budget = _profile(old_doc)
        new, _, new_cfg, new_budget = parse_registered_profile(new_doc)
    if successor:
        from .provider_budget_context_successor import bounded_profile_perimeter

        bounded_profile_perimeter(command, old, new, old_doc, new_doc)
    else:
        profile_perimeter(old, new, old_doc, new_doc)
    from .provider_budget_context_successor import is_timeout
    from .provider_budget_timeout_successor import validate_transport

    if is_timeout(command):
        validate_transport(old_cfg, new_cfg)
    require(
        old_cfg is not None
        and new_cfg is not None
        and (is_timeout(command) or asdict(old_cfg) == asdict(new_cfg))
        and old_budget == new_budget,
        "RUNTIME_PERIMETER_CHANGED",
    )
    require(
        old.scope == new.scope == owner.profile.scope
        and new == owner.profile
        and old.binding.resource_id == new.binding.resource_id
        and old.binding != new.binding,
        "MODEL_BINDING_CHANGED",
    )
    require(
        new_budget["ledgerId"] == owner.ledger_id
        and new_budget.get("allowanceId") == owner.allowance_id
        and new_budget.get("profilePricingRootDigest") == value.rootPolicyDigest
        and new_budget["inputPriceMicrousdPerMillionTokens"] == owner.input_price
        and new_budget["outputPriceMicrousdPerMillionTokens"] == owner.output_price,
        "PRICING_CHANGED",
    )
    # Reuse original digest construction without opening a nested budget pool.
    # These are already validated parent allowance limits, not new authority.
    calculation = SimpleNamespace(
        allowance_id=None,
        ledger_id=owner.ledger_id,
        call_cap=value.previousCallCap,
        total_cost_cap_microusd=value.previousCostCapMicrousd,
    )
    require(
        configured_limits(old, old_cfg, calculation)
        == command.oldConfiguration.model_dump()
        and configured_limits(new, new_cfg, calculation)
        == command.newConfiguration.model_dump(),
        "CONFIGURATION_NOT_DERIVED",
    )
    models = CallerOwnedPostgresModelGovernanceReader(
        PostgresModelGovernanceRepository, c
    )
    model_scope = ModelScope(*scope(owner)[:2])
    previous = models.get_revision(
        model_scope, old.binding.resource_id, old.binding.revision_id
    )
    current = models.get_revision(
        model_scope, new.binding.resource_id, new.binding.revision_id
    )
    require(
        previous.digest == old.binding.digest
        and current.digest == new.binding.digest
        and current.predecessor_revision_id == previous.revision_id
        and previous.provider_native_model_id
        == current.provider_native_model_id
        == new_cfg.native_model_id,
        "MODEL_LINEAGE_CHANGED",
    )
    from .provider_budget_context_successor import BoundedAdoptionV2

    if isinstance(command, BoundedAdoptionV2):
        require(
            previous.revision == 9 and current.revision == 10,
            "BYTE_CAP_MODEL_ORDINAL_CHANGED",
        )
    if is_timeout(command):
        from .provider_budget_timeout_successor import validate_connections

        validate_connections(models, model_scope, previous, current)
    require(
        previous.endpoint == current.endpoint
        and (
            is_timeout(command)
            or previous.connection_profile == current.connection_profile
        )
        and previous.provider.provider_id == current.provider.provider_id,
        "MODEL_PERIMETER_CHANGED",
    )
    for revision in (previous, current):
        require(
            models.read_lifecycle(
                model_scope, revision.model_id, revision.revision_id
            ).state
            is ModelEligibilityState.PUBLISHED_ENABLED,
            "MODEL_UNAVAILABLE",
        )
    require(
        previous.compatibility == current.compatibility
        and previous.capabilities == current.capabilities
        and previous.invocation_limits == current.invocation_limits,
        "MODEL_PERIMETER_CHANGED",
    )
    from .draft_assistance_bootstrap import GovernedProfileModelResolver
    from .model_governance_authorization import invoke_model_use

    for profile, configuration in ((old, old_cfg), (new, new_cfg)):
        GovernedProfileModelResolver(models, configuration).resolve_exact(
            profile,
            invoke_model_use(
                attempt_id="operator-metadata-check",
                binding_snapshot_id="not-an-authorization",
                binding=profile.binding,
            ),
        )
    exact = models.resolve_exact(
        model_scope, current.provider, current.endpoint, current.connection_profile
    )
    require(
        exact.provider.adapter_contract_id == new.adapter_id
        and exact.provider.adapter_contract_revision_id == new.adapter_revision,
        "ADAPTER_CHANGED",
    )
    published = c.execute(
        "SELECT record,digest FROM "
        "model_governance.policy_approval_decisions WHERE namespace=%s AND security_domain=%s AND decision_id=%s",
        (*scope(owner)[:2], command.publicationDecisionId),
    ).fetchone()
    require(
        published is not None
        and published["digest"]
        == publication_digest(published["record"])
        == command.publicationDecisionDigest,
        "PUBLICATION_CHANGED",
    )
    receipt = published["record"]
    require(
        receipt.get("candidate")
        == {
            "modelId": current.model_id,
            "revisionId": current.revision_id,
            "digest": current.digest,
        }
        and receipt.get("codeVerificationDigest") == command.codeVerification.sha256
        and receipt.get("standingAuthorizationDigest")
        == command.standingAuthorization.sha256
        and receipt.get("policy", {}).get("schemaVersion")
        == "model-standing-publication.v2"
        and receipt["policy"]["budgetExtension"]["selection"]
        == command.selection.model_dump(mode="json"),
        "PUBLICATION_CHANGED",
    )
    proof = command.codeVerification.read()
    require(
        proof.get("status") == "PASS_OFFLINE_ONLY"
        and proof.get("modelDigest") == current.digest
        and proof.get("runtimeProfileDigest") == new.profile_digest
        and proof.get("connectionProfileDigest") == current.connection_profile.digest
        and proof.get("modelCalled") is False
        and proof.get("sameOriginalBudget") is True,
        "CODE_EVIDENCE_INVALID",
    )
    require(bool(proof.get("sourceFiles")), "CODE_EVIDENCE_INVALID")
    for pin in proof["sourceFiles"]:
        PinnedFile.model_validate(pin).bytes()
    return {
        "model": new.binding.resource_id,
        "revision": new.binding.revision_id,
        "digest": new.binding.digest,
        "runtimeProfileDigest": new.profile_digest,
        "codeVerificationDigest": command.codeVerification.sha256,
        "publicationDecisionDigest": command.publicationDecisionDigest,
    }


def prepare(owner, document, *, connection=None):
    """Original budget operator append; no implicit migration or activation."""
    from .provider_budget_extension import _root_lock
    from .provider_budget_extension import require as extension

    command = parse_command(document)
    require(
        command.selection.model_dump(mode="json") == owner.budget_extension,
        "SELECTION_CHANGED",
    )
    with (
        nullcontext(connection) if connection is not None else owner._connection()
    ) as c:
        successor = command.schemaVersion in {
            "provider-budget-context-adoption-command.v2",
            "provider-budget-context-adoption-command.v3",
            "provider-budget-context-adoption-command.v4",
            "provider-budget-context-adoption-command.v5",
        }
        if successor:
            from .task_identity_continuity import lock_owner_generation

            lock_owner_generation(c)
        _root_lock(c, owner)
        require(available(c), "NOT_PREPARED")
        marker(c, owner)
        value = extension(c, owner, lock=True) if successor else extension(c, owner)
        require(value is not None, "NOT_ACTIVE")
        validate_command(
            c, owner, command, value, activation_row(c, owner), preparing=True
        )
        evidence = runtime_evidence(c, owner, command, value)
        payload = command.model_dump(mode="json")
        prior = c.execute(
            "SELECT record,digest FROM draft_provider_budget.extension_context_adoptions "
            "WHERE namespace=%s AND security_domain=%s AND ledger_id=%s AND command_id=%s",
            (*scope(owner), command.commandId),
        ).fetchone()
        if prior:
            require(
                prior["digest"] == _digest(prior["record"])
                and prior["record"]["command"] == payload,
                "COMMAND_CONFLICT",
            )
            return prior["record"]
        now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
        require(now < command.expiresAt, "EXPIRED")
        record = {
            "schemaVersion": record_schema(command),
            "command": payload,
            "preparedAt": now.isoformat(),
            "evidence": evidence,
        }
        c.execute(
            "INSERT INTO "
            "draft_provider_budget.extension_context_adoptions(namespace,security_domain,ledger_id,extension_id,command_id,subject_id,authorization_digest,configuration_digest,record,digest,prepared_at,expires_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (
                *scope(owner),
                value.extensionId,
                command.commandId,
                command.subjectId,
                command.authorizationDigest,
                command.basis().configurationDigest,
                Jsonb(record),
                _digest(record),
                now,
                command.expiresAt,
            ),
        )
        actual = c.execute(
            "SELECT record,digest FROM draft_provider_budget.extension_context_adoptions "
            "WHERE namespace=%s AND security_domain=%s AND ledger_id=%s AND command_id=%s",
            (*scope(owner), command.commandId),
        ).fetchone()
        require(
            actual == {"record": record, "digest": _digest(record)}, "COMMAND_CONFLICT"
        )
        return record


def read_context(c, owner, row, value):
    try:
        return _read_context(c, owner, row, value)
    except DraftAssistanceError:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise DraftAssistanceError(
            "PROVIDER_BUDGET_CONTEXT_ADOPTION_RECORD_CHANGED"
        ) from error


def _read_context(c, owner, row, value):
    if not available(c):
        return None
    marker(c, owner)
    basis = ContextBasis(
        subjectId=row.get("subject_id", ""),
        authorizationDigest=(
            (
                row["record"]["subject_lease_digest"]
                if row["record"].get("subject_basis_schema")
                == "provider-budget-context-adoption.v5"
                else row["record"]["subject_authorization_digest"]
            )
            if row["record"].get("subject_basis_schema")
            in {
                "provider-budget-context-adoption.v3",
                "provider-budget-context-adoption.v4",
                "provider-budget-context-adoption.v5",
            }
            else row["record"]["authorization_digest"]
        ),
        configurationDigest=_digest(row["record"]["configuration"]),
    )
    found = c.execute(
        "SELECT record,digest,prepared_at,expires_at FROM draft_provider_budget.extension_context_adoptions WHERE namespace=%s AND "
        "security_domain=%s AND ledger_id=%s AND extension_id=%s AND subject_id=%s AND authorization_digest=%s AND configuration_digest=%s",
        (
            *scope(owner),
            value.extensionId,
            basis.subjectId,
            basis.authorizationDigest,
            basis.configurationDigest,
        ),
    ).fetchone()
    if found is None:
        require(
            row["record"].get("subject_basis_schema")
            != "provider-budget-context-adoption.v5",
            "LEASE_CONTEXT_NOT_FOUND",
        )
        return None
    require(
        found["digest"] == _digest(found["record"])
        and found["record"].get("schemaVersion")
        in {
            SCHEMA,
            "provider-budget-context-adoption.v2",
            "provider-budget-context-adoption.v3",
            "provider-budget-context-adoption.v4",
            "provider-budget-context-adoption.v5",
        },
        "RECORD_CHANGED",
    )
    command = parse_command(found["record"]["command"])
    require(
        found["record"]["schemaVersion"] == record_schema(command), "RECORD_CHANGED"
    )
    validate_command(c, owner, command, value, activation_row(c, owner))
    if command.schemaVersion in {
        "provider-budget-context-adoption-command.v3",
        "provider-budget-context-adoption-command.v4",
        "provider-budget-context-adoption-command.v5",
    }:
        from .provider_budget_subject_basis import require_context_binding

        require_context_binding(row, command)
    require(
        command.selection.model_dump(mode="json") == owner.budget_extension
        and command.basis() == basis
        and command.newConfiguration.model_dump() == row["record"]["configuration"],
        "CONTEXT_CHANGED",
    )
    prepared = datetime.fromisoformat(found["record"]["preparedAt"])
    require(
        prepared == found["prepared_at"] and command.expiresAt == found["expires_at"],
        "TIME_CHANGED",
    )
    created = row.get("created_at")
    if created is None or created < prepared:
        return None  # Never retroactively upgrade an old or dispatched context.
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    require(prepared <= now < command.expiresAt, "EXPIRED")
    return {
        "commandId": command.commandId,
        "digest": found["digest"],
        "contextId": row["context_id"],
        "contextDigest": row["digest"],
        "basis": basis.model_dump(mode="json"),
    }


def require_runtime_byte_transition(
    c,
    owner,
    *,
    subject,
    account,
    predecessor,
    profile,
    old_configuration,
    configuration,
):
    """Read one real bounded v2 funding fact for this cold composition, no issuance.

    Subject-set forks may use only their already trusted configured ADOPTED
    policy's exact donor. That configuration is not an invocation grant; per-call
    subject issuance/current READ/BIND/INVOKE remain the existing owner checks.
    """
    from .authority_configuration import StaticAuthorityGeneration
    from .grant_administration_application import GenerationAuthorizationReader
    from .provider_budget_context_successor import (
        BoundedAdoptionV2,
        is_timeout,
        parse_runtimes,
    )
    from .provider_budget_extension import require as extension
    from .provider_budget_subject_basis import (
        ACCOUNTS,
        AdoptedSource,
        AutomaticSubjectPolicy,
        parse_subject_policy,
    )
    from .provider_budget_timeout_successor import TimeoutAdoptionV2

    require(
        predecessor.maximum_input_bytes == 16384
        and profile.maximum_input_bytes == 65536
        and owner.profile == profile,
        "COLD_BYTE_CAP_PROFILE_CHANGED",
    )
    value = extension(c, owner, lock=True)
    require(value is not None and available(c), "COLD_BYTE_CAP_NOT_ADOPTED")
    marker(c, owner)
    activation = activation_row(c, owner)
    selected = getattr(owner, "subject_basis_policy", None)
    policy = None
    if selected is not None:
        policy_pin = PinnedFile.model_validate(selected)
        policy = parse_subject_policy(policy_pin.read())
        generation = getattr(owner, "subject_basis_generation", None)
        authorization = getattr(owner, "subject_basis_authorization", None)
        require(
            isinstance(generation, StaticAuthorityGeneration)
            and isinstance(authorization, GenerationAuthorizationReader)
            and authorization.generation is generation
            and isinstance(policy, AutomaticSubjectPolicy)
            and isinstance(policy.source, AdoptedSource)
            and subject in ACCOUNTS
            and policy.accounts[subject] == account == ACCOUNTS[subject]
            and (policy.namespace, policy.securityDomain) == scope(owner)[:2]
            and policy.configurationDigest == _digest(configuration)
            and policy.selection.model_dump(mode="json") == owner.budget_extension
            and policy.activationDigest == activation["digest"]
            and (policy.modelId, policy.modelRevision, policy.modelDigest)
            == (
                profile.binding.resource_id,
                profile.binding.revision_id,
                profile.binding.digest,
            )
            and (policy.profileRevision, policy.profileDigest)
            == (profile.profile_revision_id, profile.profile_digest),
            "COLD_BYTE_CAP_SUBJECT_POLICY_CHANGED",
        )
        active = c.execute(
            "SELECT generation,generation_digest,recovery_epoch FROM authorization_admin.active_generation "
            "WHERE singleton=true FOR SHARE"
        ).fetchone()
        require(
            active is not None
            and (
                active["generation"],
                active["generation_digest"],
                active["recovery_epoch"],
            )
            == (generation.generation, generation.digest, authorization.recovery_epoch),
            "COLD_BYTE_CAP_GENERATION_CHANGED",
        )
        command_key = policy.source.predecessor.commandId
        rows = c.execute(
            "SELECT record,digest,prepared_at,expires_at,subject_id,authorization_digest,configuration_digest,extension_id FROM "
            "draft_provider_budget.extension_context_adoptions WHERE namespace=%s "
            "AND security_domain=%s AND ledger_id=%s AND extension_id=%s "
            "AND command_id=%s FOR SHARE",
            (*scope(owner), value.extensionId, command_key),
        ).fetchall()
    else:
        # The original single subject may read its own funding fact. An
        # unconfigured other actor cannot borrow the reviewer's root record.
        rows = c.execute(
            "SELECT record,digest,prepared_at,expires_at,subject_id,authorization_digest,configuration_digest,extension_id FROM "
            "draft_provider_budget.extension_context_adoptions WHERE namespace=%s "
            "AND security_domain=%s AND ledger_id=%s AND extension_id=%s "
            "AND subject_id=%s AND configuration_digest=%s "
            "AND record->>'schemaVersion'='provider-budget-context-adoption.v2' FOR SHARE",
            (*scope(owner), value.extensionId, subject, _digest(configuration)),
        ).fetchall()
    require(len(rows) == 1, "COLD_BYTE_CAP_NOT_ADOPTED")
    row = rows[0]
    record = row["record"]
    command = parse_command(record["command"])
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    require(
        isinstance(command, (BoundedAdoptionV2, TimeoutAdoptionV2))
        and record["schemaVersion"] == record_schema(command)
        and row["digest"] == _digest(record)
        and row["subject_id"] == command.subjectId
        and row["authorization_digest"] == command.authorizationDigest
        and row["configuration_digest"] == command.basis().configurationDigest
        and row["extension_id"] == value.extensionId
        and row["prepared_at"] == datetime.fromisoformat(record["preparedAt"])
        and row["prepared_at"] <= now < row["expires_at"] == command.expiresAt
        and (
            is_timeout(command)
            or command.oldConfiguration.model_dump() == old_configuration
        )
        and command.newConfiguration.model_dump() == configuration,
        "COLD_BYTE_CAP_RECORD_CHANGED",
    )
    if policy is None:
        require(command.subjectId == subject, "COLD_BYTE_CAP_SUBJECT_CHANGED")
    else:
        donor = policy.source.predecessor
        require(
            donor.recordDigest == row["digest"]
            and donor.record.read() == record
            and command.authorizationDigest == policy.rootAuthorizationDigest
            and command.originalAuthorizationEvidence
            == policy.originalAuthorizationEvidence
            and command.selection == policy.selection
            and policy.notBefore <= now < policy.expiresAt <= command.expiresAt,
            "COLD_BYTE_CAP_SUBJECT_DONOR_CHANGED",
        )
    old, _old_cfg, _old_budget, new, _new_cfg, _new_budget = parse_runtimes(
        command, command.oldRuntime.read(), command.newRuntime.read()
    )
    if is_timeout(command):
        donor = parse_command(command.predecessor.record.read()["command"])
        require(
            isinstance(donor, BoundedAdoptionV2)
            and donor.newRuntime == command.oldRuntime
            and donor.newConfiguration == command.oldConfiguration
            and donor.oldConfiguration.model_dump() == old_configuration,
            "COLD_TIMEOUT_BYTE_CAP_DONOR_CHANGED",
        )
        old, _, _, donor_new, _, _ = parse_runtimes(
            donor, donor.oldRuntime.read(), donor.newRuntime.read()
        )
        require(
            donor_new
            == parse_runtimes(
                command, command.oldRuntime.read(), command.newRuntime.read()
            )[0],
            "COLD_TIMEOUT_DONOR_RUNTIME_CHANGED",
        )
    require(old == predecessor and new == profile, "COLD_BYTE_CAP_RUNTIME_CHANGED")
    validate_command(c, owner, command, value, activation)
    evidence = runtime_evidence(c, owner, command, value)
    require(evidence == record["evidence"], "COLD_BYTE_CAP_EVIDENCE_CHANGED")
    # All checks use the same caller transaction; no prepare/adopt/grant/call.
    return record
