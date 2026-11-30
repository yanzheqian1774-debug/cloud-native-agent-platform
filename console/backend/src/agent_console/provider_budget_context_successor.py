"""One explicit v5-adopted → v6 basis append, not quota or invocation renewal."""

import json
from dataclasses import replace
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .draft_provider_budget_postgres import _digest
from .model_governance import ModelGovernanceError
from .model_policy_approval import ExactModel, PinnedFile
from .provider_budget_allowance import scope
from .provider_budget_context_adoption import SCHEMA, Adoption, require, validate_root

SCHEMA_V2 = "provider-budget-context-adoption.v2"
COMMAND_V2 = "provider-budget-context-adoption-command.v2"


class AdoptedPredecessor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    commandId: str = Field(min_length=1, max_length=200)
    recordDigest: str = Field(pattern="^[a-f0-9]{64}$")
    record: PinnedFile


class AdoptionV2(Adoption):
    schemaVersion: Literal["provider-budget-context-adoption-command.v2"]
    predecessor: AdoptedPredecessor


class ByteCapTransition(BaseModel):
    """Versioned private declaration; not a grant or additional token allowance."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    schemaVersion: Literal["v6-runtime-byte-cap.v1"]
    previousMaximumInputBytes: Literal[16384]
    maximumInputBytes: Literal[65536]
    oldRuntime: PinnedFile
    newRuntime: PinnedFile
    oldModel: ExactModel
    newModel: ExactModel
    codecDigest: str = Field(pattern="^[a-f0-9]{64}$")


class BoundedAdoptionV2(AdoptionV2):
    byteCapTransition: ByteCapTransition


def parse_v2(document):
    # No added default field in legacy models/records or historical digests.
    if "timeoutTransition" in document:
        from .provider_budget_timeout_successor import TimeoutAdoptionV2

        return TimeoutAdoptionV2.model_validate(document)
    cls = BoundedAdoptionV2 if "byteCapTransition" in document else AdoptionV2
    return cls.model_validate(document)


def bounded_profile_perimeter(command, old, new, old_doc, new_doc):
    """Normalize exactly one declared byte field, then call the original guard."""
    from .catalogue_multisource_composition import policy_digest
    from .provider_budget_context_adoption import profile_perimeter
    from .provider_budget_timeout_successor import TimeoutAdoptionV2, validate_profiles

    if isinstance(command, TimeoutAdoptionV2):
        return validate_profiles(command, old, new, old_doc, new_doc)
    if not isinstance(command, BoundedAdoptionV2):
        return profile_perimeter(old, new, old_doc, new_doc)
    transition = command.byteCapTransition
    require(
        (command.selection.namespace, command.selection.securityDomain)
        == ("s5-323-demo", "isolated-real-demo")
        and command.subjectId == "human:demo323-approver"
        and command.authorizationDigest
        == "c59064288262b1227c0280bf504d463d58f1146d85cedeb289694402c1f29a6c",
        "BYTE_CAP_SCOPE_CHANGED",
    )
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
        and old.binding.resource_id == "model:f3-conversation-experience:20261112"
        and old.binding.revision_id
        == "model-revision:f3-natural-dialogue:v1:20261129-r1",
        "BYTE_CAP_MODEL9_BINDING_CHANGED",
    )
    require(
        old.adapter_revision == "v5-catalogue-dialogue"
        and new.adapter_revision == "v6-catalogue-multisource"
        and transition.codecDigest == policy_digest() == new_doc["policyDigest"]
        and old.maximum_input_bytes == old_doc["maximumInputBytes"] == 16384
        and new.maximum_input_bytes == new_doc["maximumInputBytes"] == 65536,
        "BYTE_CAP_CODEC_OR_LIMIT_CHANGED",
    )
    # This is not a replacement runtime. It is solely the unchanged comparator's
    # argument; persisted runtime/profile and command retain their exact bytes.
    return profile_perimeter(
        old, replace(new, maximum_input_bytes=16384), old_doc, new_doc
    )


def validate_predecessor(c, owner, command, value, activation):
    """Recheck the authoritative old BASIS, never a finished context's call lease."""
    require(command.commandId != command.predecessor.commandId, "PREDECESSOR_CYCLE")
    require(
        (
            value.previousCallCap,
            value.previousCostCapMicrousd,
            value.callCap,
            value.totalCostCapMicrousd,
        )
        == (100, 10_000_000, 200, 20_000_000),
        "SUCCESSOR_CAPS_CHANGED",
    )
    found = c.execute(
        "SELECT extension_id,subject_id,authorization_digest,"
        "configuration_digest,record,digest,prepared_at,expires_at "
        "FROM draft_provider_budget.extension_context_adoptions WHERE namespace=%s "
        "AND security_domain=%s AND ledger_id=%s AND command_id=%s FOR SHARE",
        (*scope(owner), command.predecessor.commandId),
    ).fetchone()
    require(found is not None, "PREDECESSOR_NOT_FOUND")
    try:
        receipt = command.predecessor.record.read()
    except (OSError, ValueError, ModelGovernanceError):
        require(False, "PREDECESSOR_RECEIPT_CHANGED")
    require(
        found["digest"] == command.predecessor.recordDigest == _digest(found["record"])
        and receipt == found["record"]
        and receipt.get("schemaVersion")
        == ("provider-budget-context-adoption.v2" if is_timeout(command) else SCHEMA),
        "PREDECESSOR_RECORD_CHANGED",
    )
    if is_timeout(command):
        from .provider_budget_context_adoption import parse_command, validate_command

        prior = parse_command(receipt["command"])
        require(
            isinstance(prior, BoundedAdoptionV2),
            "TIMEOUT_PREDECESSOR_NOT_BOUNDED_V6",
        )
        validate_command(c, owner, prior, value, activation)
    else:
        prior = Adoption.model_validate(receipt["command"])
        validate_root(prior, value, activation)
    prepared = datetime.fromisoformat(receipt["preparedAt"])
    now = c.execute("SELECT clock_timestamp() now").fetchone()["now"]
    require(
        found["extension_id"] == value.extensionId
        and found["subject_id"] == prior.subjectId == command.subjectId
        and found["authorization_digest"]
        == prior.authorizationDigest
        == command.authorizationDigest
        and found["configuration_digest"] == prior.basis().configurationDigest
        and found["prepared_at"] == prepared <= now < found["expires_at"]
        and found["expires_at"]
        == prior.expiresAt
        == command.expiresAt
        == value.expiresAt,
        "PREDECESSOR_NOT_EFFECTIVE",
    )
    require(
        prior.selection == command.selection
        and prior.activationCommandId
        == command.activationCommandId
        == activation["command_id"]
        and prior.activationDigest == command.activationDigest == activation["digest"]
        and prior.originalAuthorizationEvidence == command.originalAuthorizationEvidence
        and prior.newConfiguration == command.oldConfiguration
        and prior.newRuntime == command.oldRuntime
        and command.basis() not in value.contextBases
        and command.basis() != prior.basis()
        and receipt["evidence"]["runtimeProfileDigest"]
        == prior.newConfiguration.profile_digest
        and receipt["evidence"]["publicationDecisionDigest"]
        == prior.publicationDecisionDigest,
        "PREDECESSOR_BINDING_CHANGED",
    )
    return prior


def is_timeout(command):
    from .provider_budget_timeout_successor import TimeoutAdoptionV2

    return isinstance(command, TimeoutAdoptionV2)


def parse_runtimes(command, old_doc, new_doc):
    if is_timeout(command):
        from .provider_budget_timeout_successor import (
            parse_runtimes as timeout_runtimes,
        )

        return timeout_runtimes(command, old_doc, new_doc)

    from .catalogue_dialogue_composition import parse_registered_profile as v5
    from .catalogue_multisource_composition import parse_registered_profile as v6

    require(
        old_doc.get("adapter")
        == {"id": "openai-responses-draft", "revision": "v5-catalogue-dialogue"}
        and new_doc.get("adapter")
        == {"id": "openai-responses-draft", "revision": "v6-catalogue-multisource"},
        "SUCCESSOR_RUNTIME_INVALID",
    )
    old, _, old_cfg, old_budget = v5(old_doc)
    new, _, new_cfg, new_budget = v6(new_doc)
    predecessor = command.predecessor.record.read()
    require(
        predecessor["evidence"]["model"] == old.binding.resource_id
        and predecessor["evidence"]["revision"] == old.binding.revision_id
        and predecessor["evidence"]["digest"] == old.binding.digest,
        "PREDECESSOR_MODEL_CHANGED",
    )
    return old, old_cfg, old_budget, new, new_cfg, new_budget


def lock_model_revisions(c, scope, old, new):
    """Original Model lifecycle308 keys; no nested owner/pool or provider call."""
    for model, revision in sorted(
        {(p.binding.resource_id, p.binding.revision_id) for p in (old, new)}
    ):
        c.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,308))",
            (json.dumps([*scope, model, revision]),),
        )
