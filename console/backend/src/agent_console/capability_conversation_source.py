"""Exact published capability preparation; no model or execution admission."""

from pydantic import BaseModel, ConfigDict, Field

from .business_process_definition import (
    BusinessCapabilityRelation,
    BusinessProcessContent,
    FixedBusinessReference,
)
from .private_conversation import ConversationError


def verify_work_association(call, resolved, target):
    from psycopg.types.json import Jsonb

    from .workbench_owner_authorization import WorkbenchOwnerError

    contract = resolved["contract"]
    owner_ref = {
        "kind": "PROBLEM",
        "target": {
            "problemId": target["resource_id"],
            "revisionId": target["revision_id"],
            "problemDigest": target["digest"],
        },
    }
    rows = call.connection.execute(
        "SELECT intent_id FROM private_conversation.action_intents WHERE "
        "tenant_id=%s AND security_domain=%s AND conversation_id=%s "
        "AND message_id=%s AND action='CREATE_PROBLEM' AND claimed_at IS NOT NULL "
        "AND owner_ref=%s",
        (
            call.context.scope.tenant_id,
            call.context.scope.security_domain,
            contract["conversationId"],
            contract["sourceMessageId"],
            Jsonb(owner_ref),
        ),
    ).fetchall()
    if len(rows) != 1:
        raise WorkbenchOwnerError("CAPABILITY_WORK_ASSOCIATION_REQUIRED", 409)


class CapabilityActivitySource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    process: FixedBusinessReference
    activityId: str = Field(strict=True, min_length=1, max_length=200)
    relation: FixedBusinessReference


class CapabilityConversationTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    capabilityId: str = Field(min_length=1, max_length=200)
    revisionId: str = Field(min_length=1, max_length=200)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    objective: str = Field(min_length=1, max_length=2000)
    inputNotes: str = Field(min_length=1, max_length=6000)
    activitySource: CapabilityActivitySource | None = None


def read_activity_source(context, target, owner_read):
    """Original owner READs prove a navigation origin, not execution admission."""
    source = target.activitySource
    if source is None:
        return None
    relation = owner_read(
        context,
        "READ_BUSINESS_RELATION",
        {
            "relation_id": source.relation.resource_id,
            "relation_revision_id": source.relation.revision_id,
        },
    )
    record = BusinessCapabilityRelation.model_validate(relation["record"])
    capability = FixedBusinessReference(
        resource_id=target.capabilityId,
        revision_id=target.revisionId,
        digest=target.digest,
    )
    if (
        relation.get("digest") != source.relation.digest
        or record.relation_id != source.relation.resource_id
        or record.relation_revision_id != source.relation.revision_id
        or record.process != source.process
        or record.capability != capability
        or source.activityId not in record.activity_ids
    ):
        raise ConversationError("CAPABILITY_ACTIVITY_SOURCE_MISMATCH", 409)
    if relation.get("withdrawal") is not None:
        raise ConversationError("CAPABILITY_ACTIVITY_SOURCE_WITHDRAWN", 409)
    process = owner_read(
        context,
        "READ_BUSINESS_PROCESS",
        {"process_id": source.process.resource_id},
        {"revision": source.process.revision_id},
    )
    if (
        process.get("objectId") != source.process.resource_id
        or process.get("revisionId") != source.process.revision_id
        or process.get("digest") != source.process.digest
    ):
        raise ConversationError("CAPABILITY_ACTIVITY_SOURCE_MISMATCH", 409)
    content = BusinessProcessContent.model_validate(process["record"]["content"])
    if source.activityId not in {
        activity.activity_id for activity in content.activities
    }:
        raise ConversationError("CAPABILITY_ACTIVITY_SOURCE_MISMATCH", 409)
    publication = process.get("publicationState") or {}
    if publication.get("objectId") != source.process.resource_id or publication.get(
        "selectedState"
    ) not in {"CURRENT_PUBLISHED", "HISTORICAL_PUBLISHED", "PUBLISHED_VERSION"}:
        raise ConversationError("CAPABILITY_ACTIVITY_SOURCE_NOT_PUBLISHED", 409)
    # Current pointers may move. Keep the selected immutable published versions.
    return source.model_dump(mode="json")


def read_capability_source(context, source, owner_read):
    target = CapabilityConversationTarget.model_validate(source["target"])
    value = owner_read(
        context,
        "READ_CAPABILITY_REVISION",
        {"capability_id": target.capabilityId, "revision_id": target.revisionId},
    )
    revision = value["revision"]
    if (
        revision["capability_id"] != target.capabilityId
        or revision["revision_id"] != target.revisionId
        or value["digest"] != target.digest
    ):
        raise ConversationError("CONVERSATION_SOURCE_MISMATCH")
    if value["state"] != "PUBLISHED":
        raise ConversationError("CAPABILITY_SOURCE_NOT_PUBLISHED", 409)
    activity_source = read_activity_source(context, target, owner_read)
    return {
        **({"activitySource": activity_source} if activity_source is not None else {}),
        "title": revision["title"],
        "state": "PREPARED_NOT_EXECUTED",
        "receiptState": "NOT_STARTED",
        "executionAuthorized": False,
        "objective": target.objective,
        "inputNotes": target.inputNotes,
        "capability": {
            "capabilityId": target.capabilityId,
            "revisionId": target.revisionId,
            "digest": target.digest,
            "inputs": revision["inputs"],
            "outputs": revision["outputs"],
            "acceptanceCriteria": revision["acceptance_criteria"],
            "manualInvolvement": revision["manual_involvement"],
            "exclusions": revision["exclusions"],
            "businessScope": revision["business_scope"],
            "knownLimitations": revision["known_limitations"],
            "bindings": revision["bindings"],
            "members": value.get("members", []),
        },
    }


def execution_contract(context, conversation_id, message_id, source, observation):
    """Resolved immutable constraints, never admission or a runtime receipt."""
    from .private_conversation import digest

    if source.get("kind") != "CAPABILITY":
        raise ConversationError("CAPABILITY_SOURCE_REQUIRED", 409)
    target = CapabilityConversationTarget.model_validate(source["target"])
    capability = observation["capability"]
    contract = {
        "schemaVersion": "capability-execution-constraints.v1",
        "scope": {
            "tenantId": context.scope.tenant_id,
            "securityDomain": context.scope.security_domain,
        },
        "conversationId": conversation_id,
        "sourceMessageId": message_id,
        "capability": {
            "resource_id": target.capabilityId,
            "revision_id": target.revisionId,
            "digest": target.digest,
        },
        "objective": target.objective,
        "inputNotes": target.inputNotes,
        "inputs": capability["inputs"],
        "outputs": capability["outputs"],
        "acceptanceCriteria": capability["acceptanceCriteria"],
        "businessScope": capability["businessScope"],
        "exclusions": capability["exclusions"],
        "manualInvolvement": capability["manualInvolvement"],
        "knownLimitations": capability["knownLimitations"],
        "bindings": capability["bindings"],
    }
    if target.activitySource is not None:
        expected_source = target.activitySource.model_dump(mode="json")
        if observation.get("activitySource") != expected_source:
            raise ConversationError("CAPABILITY_ACTIVITY_SOURCE_MISMATCH", 409)
        contract["activitySource"] = expected_source
    resolved = {
        "contract": contract,
        "contractDigest": digest(contract),
        "admissionState": "NOT_ADMITTED",
        "executionAuthorized": False,
        "executionStarted": False,
    }
    from .capability_work_input import work_input

    return {**resolved, "workInput": work_input(resolved)}
