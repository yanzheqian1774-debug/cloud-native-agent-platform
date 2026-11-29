"""Optional normal v6 composition over the original fixed allowance and owners."""

import hashlib
import json
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .catalogue_dialogue_runtime import CatalogueDialogueComposition
from .catalogue_dialogue_runtime import load as load_dialogue
from .catalogue_multisource_protocol import REVISION, WIRE, MultisourcePurposePolicy
from .context_call_admission import ContextCallAdmission
from .conversation_catalogue_input import require
from .conversation_relation_admission import RelationExperience, RelationPolicy
from .draft_assistance_authorization import GrantAdministrationDraftAuthorization
from .task_delegation import configured_limits, digest


class RetainedCatalogueReader(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    runtimePath: Path
    runtimeSha256: str = Field(pattern="^[a-f0-9]{64}$")
    policyPath: Path
    policySha256: str = Field(pattern="^[a-f0-9]{64}$")

    def check(self):
        for path, sha in (
            (self.runtimePath, self.runtimeSha256),
            (self.policyPath, self.policySha256),
        ):
            require(
                path.is_absolute()
                and path.is_file()
                and not path.is_symlink()
                and not path.stat().st_mode & 0o077
                and hashlib.sha256(path.read_bytes()).hexdigest() == sha,
                "MULTISOURCE_RETAINED_READER_PIN_CHANGED",
            )


class MultisourceAdmissionPolicy(RelationPolicy):
    schemaVersion: Literal["f3-catalogue-multisource-admission.v1"]
    scopeMode: Literal["INITIAL_AND_UNSTARTED_GOAL_MULTISOURCE"]
    predecessorRoutingPolicyDigest: str = Field(pattern="^[a-f0-9]{64}$")
    metadataPurpose: dict
    metadataPurposeDigest: str = Field(pattern="^[a-f0-9]{64}$")
    retainedReaders: tuple[RetainedCatalogueReader, ...] = Field(
        min_length=1, max_length=8
    )

    def purpose(self):
        raw = dict(self.metadataPurpose)
        require(
            set(raw) <= {f.name for f in fields(MultisourcePurposePolicy)},
            "MULTISOURCE_PURPOSE_INVALID",
        )
        raw["expires_at"] = datetime.fromisoformat(raw["expires_at"])
        value = MultisourcePurposePolicy(**raw)
        require(
            value.policy_digest == self.metadataPurposeDigest,
            "MULTISOURCE_PURPOSE_CHANGED",
        )
        return value


def load(path):
    path = Path(path)
    require(
        path.is_absolute()
        and path.is_file()
        and not path.is_symlink()
        and not path.stat().st_mode & 0o077,
        "MULTISOURCE_PRIVATE_POLICY_REQUIRED",
    )
    policy = MultisourceAdmissionPolicy.model_validate_json(path.read_text())
    policy.purpose()
    for ref in policy.retainedReaders:
        ref.check()
    return policy


class MultisourceExperience(RelationExperience):
    policy_model = MultisourceAdmissionPolicy

    def __init__(self, root, previous, path, configuration):
        super().__init__(root, path, configuration)
        require(
            previous is not None
            and previous.experience.root is root
            and self.routing_document.predecessorRoutingPolicyDigest
            == previous.experience.understanding_policy_digest,
            "MULTISOURCE_PREDECESSOR_CHANGED",
        )
        self.multisource_purpose = self.routing_document.purpose()
        require(
            (
                self.multisource_purpose.subject,
                self.multisource_purpose.tenant,
                self.multisource_purpose.domain,
            )
            == (
                self.document.subjectId,
                self.document.tenantId,
                self.document.securityDomain,
            )
            and self.multisource_purpose.profile_revision
            == configuration["profile_revision_id"]
            and self.multisource_purpose.profile_digest
            == configuration["profile_digest"],
            "MULTISOURCE_PURPOSE_SCOPE_CHANGED",
        )

    def _require(self, service, c, context):
        require(
            load(self.routing_path) == self.routing_document,
            "MULTISOURCE_POLICY_CHANGED",
        )
        account, now, expiry = super()._require(service, c, context)
        profile = NS(
            profile_revision_id=service.configuration["profile_revision_id"],
            profile_digest=service.configuration["profile_digest"],
        )
        require(
            self.multisource_purpose.permits(context, profile, now)
            and self.multisource_purpose.expires_at <= expiry,
            "MULTISOURCE_PURPOSE_CHANGED",
        )
        return account, now, expiry


class MultisourceDispatchAdmission(ContextCallAdmission):
    def __init__(self, original, port):
        self.original, self.port = original, port

    def __getattr__(self, key):
        return getattr(self.original, key)

    def require_dispatch_grants(self, c, ctx, invocation):
        from .catalogue_multisource_provenance import KEY, provenance
        from .conversation_catalogue_input import current_catalogue
        from .conversation_source_input import read_selected

        self.original.require_dispatch_grants(c, ctx, invocation)
        binding = current_catalogue()
        require(
            binding is not None
            and binding.port is self.port
            and (invocation.conversation_context or {}).get(KEY) == provenance(binding),
            "MULTISOURCE_DISPATCH_BINDING_CHANGED",
        )

        def read(call):
            self.port.recheck_context(call, binding.dialogue)
            for item in binding.frame["candidates"]:
                read_selected(
                    self.port.access.automation, call, item, frozen_binding=True
                )

        self.port.access.execute(
            ctx, binding.dialogue["conversationId"], read, connection=c
        )


class CatalogueMultisourceComposition(CatalogueDialogueComposition):
    """Typed successor; retained v5 services are READ-only and separately pinned."""

    def __init__(
        self,
        service,
        policy_path,
        retained_compositions,
        *,
        allow_local_https_mock=False,
    ):
        self.service, self.policy_path = service, Path(policy_path)
        self.policy = load(policy_path)
        self.purpose, self.owner = self.policy.purpose(), None
        self.allow_local_https_mock = allow_local_https_mock
        self.retained_compositions = tuple(retained_compositions)
        require(
            len(self.retained_compositions) == len(self.policy.retainedReaders),
            "MULTISOURCE_RETAINED_READERS_REQUIRED",
        )

    def close(self):
        from .draft_assistance_bootstrap import close_composition_owners

        close_composition_owners(self.retained_compositions)

    def before_routes(
        self,
        root,
        previous_service,
        grants,
        authorizer,
        legacy_binding,
        planning_budget_owner,
    ):
        from .catalogue_dialogue_runtime import configure as configure_old
        from .catalogue_multisource_adapter import (
            MultisourceCredentialResolver,
            MultisourceUnderstandingTransport,
        )

        require(
            previous_service is not None
            and previous_service.profile.adapter_revision
            == "v4-structured-conversation",
            "MULTISOURCE_RETAINED_STRUCTURED_REQUIRED",
        )
        require(
            (
                self.service.profile.adapter_revision,
                self.service.profile.output_schema_version,
            )
            == (REVISION, WIRE)
            and isinstance(self.service.transport, MultisourceUnderstandingTransport)
            and isinstance(self.service.credentials, MultisourceCredentialResolver)
            and self.service.transport.isolation_enabled,
            "MULTISOURCE_TYPED_SERVICE_REQUIRED",
        )
        self.root, self.previous, self.authorizer, self.planning_budget_owner = (
            root,
            previous_service,
            authorizer,
            planning_budget_owner,
        )
        old_admissions = []
        for ref, composition in zip(
            self.policy.retainedReaders, self.retained_compositions, strict=True
        ):
            ref.check()
            from .catalogue_dialogue_composition import parse_registered_profile

            original_profile, _pepper, original_cfg, _budget = parse_registered_profile(
                json.loads(ref.runtimePath.read_text()),
                allow_local_https_mock=self.allow_local_https_mock,
            )
            require(
                composition.service.profile == original_profile
                and composition.service.transport.configuration == original_cfg,
                "MULTISOURCE_RETAINED_SERVICE_CHANGED",
            )
            old_admissions.append(
                configure_old(
                    composition.service,
                    root,
                    previous_service.authorization.context_admission,
                    grants,
                    authorizer,
                    ref.policyPath,
                )
            )
        matches = [
            a
            for a in old_admissions
            if a.experience.understanding_policy_digest
            == self.policy.predecessorRoutingPolicyDigest
        ]
        require(len(matches) == 1, "MULTISOURCE_DIRECT_PREDECESSOR_REQUIRED")
        predecessor = next(
            c.service
            for c in self.retained_compositions
            if c.service.authorization.context_admission is matches[0]
        )
        require(
            self.service.transport.configuration == predecessor.transport.configuration
            and self.service.profile.scope == predecessor.profile.scope
            and self.service.profile.binding.resource_id
            == predecessor.profile.binding.resource_id
            and self.service.profile.profile_revision_id
            != predecessor.profile.profile_revision_id,
            "MULTISOURCE_CONFIGURATION_CHANGED",
        )
        if (
            self.service.profile.maximum_input_bytes
            > predecessor.profile.maximum_input_bytes
        ):
            from .provider_budget_context_adoption import (
                require_runtime_byte_transition,
            )

            current_configuration = configured_limits(
                self.service.profile,
                self.service.transport.configuration,
                self.service.budget,
            )
            old_configuration = configured_limits(
                predecessor.profile,
                predecessor.transport.configuration,
                predecessor.budget,
            )
            with self.service.budget._connection() as connection:
                require_runtime_byte_transition(
                    connection,
                    self.service.budget,
                    subject=root.experience.document.subjectId,
                    account=root.experience.document.accountId,
                    predecessor=predecessor.profile,
                    profile=self.service.profile,
                    old_configuration=old_configuration,
                    configuration=current_configuration,
                )
        for key in (
            "maximum_output_tokens",
            "total_timeout_seconds",
        ):
            require(
                getattr(self.service.profile, key) <= getattr(predecessor.profile, key),
                "MULTISOURCE_LIMIT_INCREASE",
            )
        for key in ("ledger_id", "allowance_id", "call_cap", "total_cost_cap_microusd"):
            require(
                getattr(self.service.budget, key) == getattr(predecessor.budget, key),
                "MULTISOURCE_BUDGET_CHANGED",
            )
        cfg = configured_limits(
            self.service.profile,
            self.service.transport.configuration,
            self.service.budget,
        )
        admission = ContextCallAdmission(root.delegation, cfg)
        admission.experience = MultisourceExperience(
            root, matches[0], self.policy_path, cfg
        )
        self.service.authorization = GrantAdministrationDraftAuthorization(
            grants, authorizer, clock=grants.clock
        )
        self.service.authorization.context_admission = admission
        self.service.budget.context_admission = admission
        self.service.budget.delegation_configuration = cfg
        admission.retained_catalogue_admissions = tuple(old_admissions)
        self.admission, self.legacy_binding = admission, legacy_binding

        def bind(*args, **kwargs):
            require(self.owner is not None, "MULTISOURCE_COMPOSITION_INCOMPLETE")
            return self.binding(*args, **kwargs)

        return bind

    def after_actions(self, app, automation, actions, *, environment=None):
        from .catalogue_dialogue_context import DialogueContextReader
        from .catalogue_dialogue_input import DialogueMetadataPort
        from .catalogue_invocation_provenance import CatalogueInvocationRepository
        from .catalogue_multisource_context import MultisourceContextReader
        from .catalogue_multisource_input import MultisourceMetadataPort
        from .conversation_source_access import ConversationSourceAccess
        from .draft_assistance import DraftScope

        require(
            self.owner is None
            and getattr(app.state, "conversation_catalogue_input", None) is None,
            "MULTISOURCE_ALREADY_CONFIGURED",
        )
        services = (self.service, *(c.service for c in self.retained_compositions))
        require(
            len({s.profile.profile_revision_id for s in services}) == len(services),
            "MULTISOURCE_DUPLICATE_READER",
        )

        def service_for(ctx, identity):
            value = self.service.repository.get(DraftScope.from_context(ctx), identity)
            matches = [
                s
                for s in services
                if value is not None
                and value.profile_revision_id == s.profile.profile_revision_id
                and value.snapshot is not None
                and value.snapshot.profile_digest == s.profile.profile_digest
                and value.snapshot.adapter_revision == s.profile.adapter_revision
            ]
            require(len(matches) == 1, "MULTISOURCE_EXACT_READER_UNAVAILABLE")
            return matches[0]

        for ref, composition in zip(
            self.policy.retainedReaders, self.retained_compositions, strict=True
        ):
            service = composition.service
            purpose = load_dialogue(ref.policyPath).purpose()
            access = ConversationSourceAccess(
                automation, self.authorizer, actions.records, service
            )
            reader = DialogueContextReader(
                actions.records,
                service_for,
                allowed_profiles=[service.profile.profile_revision_id],
            )
            service.catalogue_input = DialogueMetadataPort(
                access, purpose, service, reader, clock=service.clock
            )
        access = ConversationSourceAccess(
            automation, self.authorizer, actions.records, self.service
        )
        reader = MultisourceContextReader(
            actions.records,
            service_for,
            allowed_profiles=[s.profile.profile_revision_id for s in services],
        )
        test_read = getattr(app.state, "test_resource_read_policy", None)
        require(test_read is not None, "MULTISOURCE_TEST_READ_POLICY_REQUIRED")
        port = MultisourceMetadataPort(
            access,
            self.purpose,
            self.service,
            reader,
            clock=self.service.clock,
            test_read_policy=test_read,
        )
        guarded = MultisourceDispatchAdmission(self.admission, port)
        self.service.authorization.context_admission = guarded
        self.service.budget.context_admission = guarded
        self.service.repository = CatalogueInvocationRepository(
            self.service.repository, self.service.profile.profile_revision_id
        )
        self.service.catalogue_input = port
        app.state.conversation_catalogue_input = port
        app.state.conversation_multisource_input = port
        self.service.retained_catalogue_services = tuple(
            c.service for c in self.retained_compositions
        )
        app.state.retained_catalogue_services = tuple(
            c.service for c in self.retained_compositions
        )
        from .catalogue_source_selection import CatalogueSourceSelection

        retained_selections = {
            c.service.profile.profile_revision_id: CatalogueSourceSelection(
                c.service.catalogue_input, actions
            )
            for c in self.retained_compositions
        }

        def retained_selection_for(ctx, conversation, key):
            with actions.records.connect() as c:
                chat = actions.records.owned(c, ctx, conversation)
                require(
                    chat["owner_id"] == ctx.principal_id, "CATALOGUE_CONTEXT_CHANGED"
                )
                row = c.execute(
                    "SELECT f.facts FROM private_conversation.messages m JOI"
                    "N private_conversation.message_facts f USING(tenant_id,"
                    "security_domain,conversation_id,message_id) WHERE m.ten"
                    "ant_id=%s AND m.security_domain=%s AND m.conversation_i"
                    "d=%s AND m.request_key=%s AND f.kind='OWNER_RECEIPT'",
                    (
                        *actions.records.scope(ctx),
                        conversation,
                        "catalogue-selection:" + key,
                    ),
                ).fetchone()
            require(row is not None, "CATALOGUE_SELECTION_NOT_FOUND")
            receipt = row["facts"].get("catalogueSelection") or {}
            target = service_for(ctx, receipt.get("invocationId"))
            owner = retained_selections.get(target.profile.profile_revision_id)
            require(owner is not None, "CATALOGUE_SELECTION_VERSION")
            return owner

        app.state.retained_catalogue_selection_for = retained_selection_for
        from .catalogue_multisource_selection_composition import compose

        self.owner, self.binding = compose(
            app,
            port=port,
            actions=actions,
            root=self.root,
            admission=guarded,
            legacy_binding=self.legacy_binding,
            planning_budget_owner=self.planning_budget_owner,
            environment=environment,
        )
        automation.owned_business = self.owner


def build_binding(
    service, policy_path, *, database_url, migrations_path, subject_templates=None
):
    from .draft_assistance_bootstrap import (
        build_draft_assistance_composition,
        close_composition_owners,
    )

    if (
        json.loads(Path(policy_path).read_text()).get("schemaVersion")
        == "f3-catalogue-test-subject-set.v1"
    ):
        from .test_subject_composition import TestSubjectComposition, load_subject_set

        group = load_subject_set(policy_path)
        require(subject_templates is not None, "TEST_SUBJECT_FULL_PHASES_REQUIRED")
        group_retained = []
        try:
            reference = next(
                x for x in group.leaves if x.principal == "human:demo323-approver"
            )
            for ref in load(reference.currentPolicy.path).retainedReaders:
                group_retained.append(
                    build_draft_assistance_composition(
                        database_url=database_url,
                        runtime_configuration_path=ref.runtimePath,
                        migrations_path=migrations_path,
                        catalogue_dialogue=True,
                    )
                )
            result = TestSubjectComposition(
                service,
                policy_path,
                subject_templates,
                tuple(x.service for x in group_retained),
            )
            result.owned_retained_compositions = tuple(group_retained)
            return result
        except BaseException:
            close_composition_owners(group_retained)
            raise
    policy = load(policy_path)
    retained = []
    try:
        for ref in policy.retainedReaders:
            ref.check()
            retained.append(
                build_draft_assistance_composition(
                    database_url=database_url,
                    runtime_configuration_path=ref.runtimePath,
                    migrations_path=migrations_path,
                    catalogue_dialogue=True,
                )
            )
        return CatalogueMultisourceComposition(service, policy_path, retained)
    except Exception:
        close_composition_owners(retained)
        raise


@dataclass(frozen=True)
class MultisourceReaderSpec:
    path: Path
    policy: MultisourceAdmissionPolicy
    configuration: dict
    experience: object
    retained_catalogue_admissions: tuple

    def check(self):
        require(load(self.path) == self.policy, "MULTISOURCE_READER_POLICY_CHANGED")


def reader_spec(path):
    policy = load(path)
    retained = []
    from .catalogue_dialogue_runtime import reader_spec as old_reader_spec

    for ref in policy.retainedReaders:
        ref.check()
        retained.append(old_reader_spec(ref.policyPath))
    return MultisourceReaderSpec(
        Path(path),
        policy,
        policy.configuration.model_dump(),
        NS(understanding_policy_digest=digest(policy.model_dump(mode="json"))),
        tuple(retained),
    )
