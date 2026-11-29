"""One optional final-profile composition; no default enable/registration/DDL."""

from dataclasses import fields
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Literal

from pydantic import Field

from .catalogue_dialogue_composition import install_dialogue_input
from .catalogue_dialogue_context import DialogueContextReader
from .catalogue_dialogue_protocol import REVISION, DialoguePurposePolicy
from .catalogue_selection_composition import compose_catalogue_selection
from .context_call_admission import ContextCallAdmission
from .conversation_catalogue_input import require
from .conversation_relation_admission import RelationExperience, RelationPolicy
from .draft_assistance_authorization import GrantAdministrationDraftAuthorization
from .task_delegation import configured_limits, digest

RUNTIME_ENV = "CATALOGUE_DIALOGUE_RUNTIME_FILE"
POLICY_ENV = "OWNED_BUSINESS_CATALOGUE_CONTEXT_POLICY"


def configured_paths(environment):
    """Explicit normal startup opt-in; no ambient default or half configuration."""
    runtime, policy = environment.get(RUNTIME_ENV, ""), environment.get(POLICY_ENV, "")
    require(bool(runtime) == bool(policy), "DIALOGUE_RUNTIME_POLICY_PAIR_REQUIRED")
    if not runtime:
        return None
    paths = tuple(Path(value) for value in (runtime, policy))
    for path in paths:
        require(
            path.is_absolute()
            and path.is_file()
            and not path.is_symlink()
            and not path.stat().st_mode & 0o077,
            "DIALOGUE_PRIVATE_CONFIGURATION_REQUIRED",
        )
    load(paths[1])  # Policy shape/purpose pin before opening composition pools.
    return paths


class DialogueAdmissionPolicy(RelationPolicy):
    schemaVersion: Literal["f3-catalogue-dialogue-admission.v1"]
    scopeMode: Literal["INITIAL_AND_UNSTARTED_GOAL_DIALOGUE"]
    predecessorRoutingPolicyDigest: str = Field(pattern="^[a-f0-9]{64}$")
    metadataPurpose: dict
    metadataPurposeDigest: str = Field(pattern="^[a-f0-9]{64}$")

    def purpose(self):
        value = dict(self.metadataPurpose)
        require(
            set(value) <= {f.name for f in fields(DialoguePurposePolicy)},
            "DIALOGUE_PURPOSE_INVALID",
        )
        value["expires_at"] = datetime.fromisoformat(value["expires_at"])
        result = DialoguePurposePolicy(**value)
        require(
            result.policy_digest == self.metadataPurposeDigest,
            "DIALOGUE_PURPOSE_CHANGED",
        )
        return result


def load(path):
    path = Path(path)
    require(
        path.is_absolute()
        and path.is_file()
        and not path.is_symlink()
        and not path.stat().st_mode & 0o077,
        "DIALOGUE_POLICY_PRIVATE_FILE_REQUIRED",
    )
    import json

    if (
        json.loads(path.read_text()).get("schemaVersion")
        == "f3-catalogue-test-subject-set.v1"
    ):
        from .test_subject_composition import load_subject_set

        return load_subject_set(path)
    if (
        json.loads(path.read_text()).get("schemaVersion")
        == "f3-catalogue-multisource-admission.v1"
    ):
        from .catalogue_multisource_runtime import load as load_multisource

        return load_multisource(path)
    policy = DialogueAdmissionPolicy.model_validate_json(path.read_text())
    policy.purpose()
    return policy


class DialogueExperience(RelationExperience):
    policy_model = DialogueAdmissionPolicy

    def __init__(self, root, previous, path, configuration):
        super().__init__(root, path, configuration)
        require(
            previous is not None
            and previous.experience.root is root
            and self.routing_document.predecessorRoutingPolicyDigest
            == previous.experience.understanding_policy_digest,
            "DIALOGUE_PREDECESSOR_CHANGED",
        )
        self.dialogue_purpose = self.routing_document.purpose()
        require(
            (
                self.dialogue_purpose.subject,
                self.dialogue_purpose.tenant,
                self.dialogue_purpose.domain,
            )
            == (
                self.document.subjectId,
                self.document.tenantId,
                self.document.securityDomain,
            ),
            "DIALOGUE_PURPOSE_SCOPE_CHANGED",
        )
        require(
            self.dialogue_purpose.profile_revision
            == configuration["profile_revision_id"]
            and self.dialogue_purpose.profile_digest == configuration["profile_digest"],
            "DIALOGUE_PROFILE_CHANGED",
        )

    def _require(self, service, c, context):
        require(
            load(self.routing_path) == self.routing_document, "DIALOGUE_POLICY_CHANGED"
        )
        account, now, expires = super()._require(service, c, context)
        profile = NS(
            profile_revision_id=self.routing_document.configuration.profile_revision_id,
            profile_digest=self.routing_document.configuration.profile_digest,
        )
        require(
            self.dialogue_purpose.permits(context, profile, now)
            and self.dialogue_purpose.expires_at <= expires,
            "DIALOGUE_PURPOSE_CHANGED",
        )
        return account, now, expires


def configure(service, root, previous, grants, authorizer, path):
    require(service.profile.adapter_revision == REVISION, "DIALOGUE_PROFILE_REQUIRED")
    cfg = configured_limits(
        service.profile, service.transport.configuration, service.budget
    )
    admission = ContextCallAdmission(root.delegation, cfg)
    admission.experience = DialogueExperience(root, previous, path, cfg)
    require(
        service.budget.ledger_id == root.configuration["ledger_id"]
        and service.budget.allowance_id == root.experience.document.allowanceId,
        "DIALOGUE_ALLOWANCE_CHANGED",
    )
    service.authorization = GrantAdministrationDraftAuthorization(
        grants, authorizer, clock=grants.clock
    )
    service.authorization.context_admission = admission
    service.budget.context_admission = admission
    service.budget.delegation_configuration = cfg
    return admission


class CatalogueDialogueComposition:
    """Concrete optional app argument, constructed by the pinned normal launcher."""

    def __init__(self, service, policy_path):
        self.service, self.policy_path = service, Path(policy_path)
        self.policy = load(policy_path)
        self.purpose = self.policy.purpose()
        self.owner = None

    def require_configured(self, app):
        require(
            self.owner is not None
            and getattr(app.state, "catalogue_source_selection", None)
            is self.owner.selection
            and getattr(app.state, "conversation_catalogue_input", None)
            is self.service.catalogue_input,
            "DIALOGUE_COMPOSITION_INCOMPLETE",
        )

    def before_routes(
        self,
        root,
        previous_service,
        grants,
        authorizer,
        legacy_binding,
        planning_budget_owner,
    ):
        require(
            previous_service is not None
            and previous_service.profile.adapter_revision
            == "v4-structured-conversation",
            "DIALOGUE_PREDECESSOR_REQUIRED",
        )
        self.root, self.previous, self.authorizer, self.planning_budget_owner = (
            root,
            previous_service,
            authorizer,
            planning_budget_owner,
        )
        self.admission = configure(
            self.service,
            root,
            previous_service.authorization.context_admission,
            grants,
            authorizer,
            self.policy_path,
        )
        self.legacy_binding = legacy_binding

        def bind(*args, **kwargs):
            # No new-profile creation can race a partially configured app.
            require(self.owner is not None, "DIALOGUE_COMPOSITION_INCOMPLETE")
            return self.binding(*args, **kwargs)

        return bind

    def after_actions(self, app, automation, actions):
        require(self.owner is None, "DIALOGUE_ALREADY_CONFIGURED")
        require(hasattr(self, "admission"), "DIALOGUE_COMPOSITION_INCOMPLETE")
        from .conversation_source_access import ConversationSourceAccess

        access = ConversationSourceAccess(
            automation, self.authorizer, actions.records, self.service
        )

        def service_for(ctx, identity):
            value = self.service.repository.get(
                __import__(
                    "agent_console.draft_assistance", fromlist=["DraftScope"]
                ).DraftScope.from_context(ctx),
                identity,
            )
            require(
                value is not None
                and value.profile_revision_id
                == self.service.profile.profile_revision_id,
                "DIALOGUE_PROFILE_UNAVAILABLE",
            )
            return self.service

        reader = DialogueContextReader(
            actions.records,
            service_for,
            allowed_profiles=[self.service.profile.profile_revision_id],
        )
        port = install_dialogue_input(
            app,
            service=self.service,
            predecessor=self.previous,
            access=access,
            policy=self.purpose,
            context_reader=reader,
        )
        require(port is not None, "DIALOGUE_DISABLED")
        import os

        from .owned_business_retained_history import configured_paths

        self.owner, self.binding = compose_catalogue_selection(
            app,
            enabled=True,
            port=port,
            actions=actions,
            root=self.root,
            admission=self.service.authorization.context_admission,
            policy_path=os.environ["OWNED_BUSINESS_ADMISSION_POLICY"],
            legacy_binding=self.legacy_binding,
            planning_budget_owner=self.planning_budget_owner,
            retained_history_paths=configured_paths(
                os.environ.get("OWNED_BUSINESS_RETAINED_HISTORY_POLICIES")
            ),
        )
        automation.owned_business = self.owner


def reader_spec(path):
    policy = load(path)
    if policy.schemaVersion == "f3-catalogue-multisource-admission.v1":
        from .catalogue_multisource_runtime import reader_spec as multisource_spec

        return multisource_spec(path)
    return NS(
        configuration=policy.configuration.model_dump(),
        experience=NS(
            understanding_policy_digest=digest(policy.model_dump(mode="json"))
        ),
    )


def catalogue_work_reader(
    path, authorization, generation, recovery_epoch, *, context_policy_path, **kwargs
):
    from .catalogue_business_work_reader import CatalogueBusinessWorkReader

    return CatalogueBusinessWorkReader(
        path,
        authorization,
        generation,
        recovery_epoch,
        catalogue_admission=reader_spec(context_policy_path),
        selection=None,
        **kwargs,
    )
