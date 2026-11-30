"""One declared same-v6 60→120 second successor, never quota or replay."""

from dataclasses import asdict, replace
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .model_policy_approval import ExactModel, PinnedFile
from .provider_budget_context_adoption import profile_perimeter, require
from .provider_budget_context_successor import AdoptionV2


class TimeoutTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schemaVersion: Literal["v6-total-timeout-60-to-120.v1"]
    previousTotalTimeoutSeconds: Literal[60]
    totalTimeoutSeconds: Literal[120]
    oldRuntime: PinnedFile
    newRuntime: PinnedFile
    oldModel: ExactModel
    newModel: ExactModel


class TimeoutAdoptionV2(AdoptionV2):
    timeoutTransition: TimeoutTransition


def parse_runtimes(command, old_doc, new_doc):
    from .catalogue_multisource_composition import parse_registered_profile

    transition = command.timeoutTransition
    old, _, old_cfg, old_budget = parse_registered_profile(old_doc)
    new, _, new_cfg, new_budget = parse_registered_profile(new_doc)
    require(
        transition.oldRuntime == command.oldRuntime
        and transition.newRuntime == command.newRuntime
        and transition.oldModel.model_dump()
        == dict(
            modelId=old.binding.resource_id,
            revisionId=old.binding.revision_id,
            digest=old.binding.digest,
        )
        and transition.newModel.model_dump()
        == dict(
            modelId=new.binding.resource_id,
            revisionId=new.binding.revision_id,
            digest=new.binding.digest,
        )
        and old.binding.resource_id == new.binding.resource_id
        and old.binding.revision_id != new.binding.revision_id,
        "TIMEOUT_EXACT_MODEL_OR_RUNTIME_CHANGED",
    )
    validate_profiles(command, old, new, old_doc, new_doc)
    validate_transport(old_cfg, new_cfg)
    require(old_budget == new_budget, "TIMEOUT_PRICING_CHANGED")
    return old, old_cfg, old_budget, new, new_cfg, new_budget


def validate_profiles(command, old, new, old_doc, new_doc):
    require(
        old.maximum_input_bytes == new.maximum_input_bytes == 65536
        and old.total_timeout_seconds
        == command.timeoutTransition.previousTotalTimeoutSeconds
        == 60
        and new.total_timeout_seconds
        == command.timeoutTransition.totalTimeoutSeconds
        == 120
        and old.connection_profile_id == new.connection_profile_id
        and old.connection_profile_revision_id != new.connection_profile_revision_id
        and old.connection_profile_digest != new.connection_profile_digest
        and (old.provider_id, old.provider_revision_id, old.provider_digest)
        == (new.provider_id, new.provider_revision_id, new.provider_digest)
        and old_doc["policyDigest"] == new_doc["policyDigest"],
        "TIMEOUT_PROFILE_DELTA_INVALID",
    )
    # Only declared fields are projected for the unchanged shared guard. Persisted
    # profiles, Model references and signed digests always remain their real values.
    projected = replace(
        new,
        total_timeout_seconds=60,
        connection_profile_revision_id=old.connection_profile_revision_id,
        connection_profile_digest=old.connection_profile_digest,
    )
    profile_perimeter(old, projected, old_doc, new_doc)


def validate_transport(old, new):
    require(
        old.total_timeout_seconds == 60
        and new.total_timeout_seconds == 120
        and old.connect_timeout_seconds == new.connect_timeout_seconds == 5
        and old.read_timeout_seconds == new.read_timeout_seconds == 55
        and old.maximum_output_tokens == new.maximum_output_tokens == 8192
        and old.maximum_response_bytes == new.maximum_response_bytes == 64000
        and old.maximum_input_tokens == new.maximum_input_tokens == 65536
        and old.native_model_id == new.native_model_id == "gpt-6.1-sol"
        and asdict(old) == asdict(replace(new, total_timeout_seconds=60)),
        "TIMEOUT_TRANSPORT_DELTA_INVALID",
    )


def validate_connections(models, model_scope, previous, current):
    old = models.resolve_exact(
        model_scope, previous.provider, previous.endpoint, previous.connection_profile
    ).connection_profile
    new = models.resolve_exact(
        model_scope, current.provider, current.endpoint, current.connection_profile
    ).connection_profile
    require(
        old.request_timeout_seconds == 60
        and new.request_timeout_seconds == 120
        and old.connect_timeout_seconds == new.connect_timeout_seconds == 5
        and old.profile_id == new.profile_id
        and old.revision_id != new.revision_id
        and old.digest != new.digest
        and old.scope == new.scope
        and old.endpoint == new.endpoint
        and old.secret_reference == new.secret_reference
        and previous.provider == current.provider,
        "TIMEOUT_CONNECTION_PERIMETER_CHANGED",
    )
