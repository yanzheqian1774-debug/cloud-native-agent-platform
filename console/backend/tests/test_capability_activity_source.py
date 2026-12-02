"""Fixed published activity origins reuse owner READs and old execution contracts."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.business_process_definition import (
    BusinessCapabilityRelation,
    FixedBusinessReference,
)
from agent_console.capability_conversation_source import (
    execution_contract,
    read_capability_source,
)
from agent_console.execution_domain import record_digest
from agent_console.private_conversation import ConversationError, digest
from agent_console.private_conversation_api import SourceReference, _owner_read_query
from agent_console.workbench_business_process import ReadBusinessProcess
from pydantic import ValidationError
from test_business_capability import capability
from test_business_process_definition import content


def sample(with_origin=True):
    cap = replace(
        capability(),
        capability_id="capability:one",
        revision_id="capability-revision:one",
    )
    capvalue = dict(
        revision=cap.canonical_record(),
        digest=cap.content_digest,
        state="PUBLISHED",
        members=[],
    )
    process_record = dict(
        content=content().model_dump(mode="json"),
        architectureReference=dict(revisionId="architecture:one", digest="e" * 64),
    )
    process = dict(
        objectId="process:one",
        revisionId="business-revision:old",
        digest=record_digest(process_record),
        record=process_record,
        publicationState=dict(
            objectId="process:one", selectedState="CURRENT_PUBLISHED"
        ),
    )
    relation = BusinessCapabilityRelation(
        relation_id="relation:one",
        relation_revision_id="relation-revision:one",
        relation_type="SUPPORTS_ACTIVITY",
        process=FixedBusinessReference(
            resource_id="process:one",
            revision_id=process["revisionId"],
            digest=process["digest"],
        ),
        activity_ids=("review",),
        capability=FixedBusinessReference(
            resource_id=cap.capability_id,
            revision_id=cap.revision_id,
            digest=cap.content_digest,
        ),
        coverage_description=(
            "Support the selected review activity; no execution by association"
        ),
    )
    rrecord = relation.model_dump(mode="json")
    rvalue = dict(
        record=rrecord,
        digest=record_digest(rrecord),
        isCurrentRelationRevision=True,
        withdrawal=None,
    )
    source = dict(
        kind="CAPABILITY",
        target=dict(
            capabilityId=cap.capability_id,
            revisionId=cap.revision_id,
            digest=cap.content_digest,
            objective="Review confirmed handover",
            inputNotes="Use authorized original material",
        ),
    )
    if with_origin:
        source["target"]["activitySource"] = dict(
            process=relation.process.model_dump(mode="json"),
            activityId="review",
            relation=dict(
                resource_id=relation.relation_id,
                revision_id=relation.relation_revision_id,
                digest=rvalue["digest"],
            ),
        )
    ctx = NS(
        principal_id="human:one",
        scope=NS(tenant_id="tenant:one", security_domain="domain:one"),
    )

    def read(context, name, path, query=None):
        assert context is ctx
        if name == "READ_CAPABILITY_REVISION":
            assert (
                path
                == dict(capability_id=cap.capability_id, revision_id=cap.revision_id)
                and query is None
            )
            return deepcopy(capvalue)
        if name == "READ_BUSINESS_RELATION":
            assert (
                path
                == dict(
                    relation_id="relation:one",
                    relation_revision_id="relation-revision:one",
                )
                and query is None
            )
            return deepcopy(rvalue)
        assert name == "READ_BUSINESS_PROCESS" and path == dict(
            process_id="process:one"
        )
        assert query == dict(revision="business-revision:old")
        return deepcopy(process)

    return ctx, source, capvalue, process, rvalue, Mock(side_effect=read)


def test_fixed_activity_source_reaches_contract_and_existing_work_input():
    ctx, s, _, _, _, reader = sample()
    observed = read_capability_source(ctx, s, reader)
    r = execution_contract(ctx, "chat:one", "message:one", s, observed)
    assert r["contract"]["activitySource"] == s["target"]["activitySource"]
    assert r["contractDigest"] == digest(r["contract"])
    assert (
        r["workInput"]["criterion"]["applicability"]["capabilityConstraints"][
            "activitySource"
        ]
        == s["target"]["activitySource"]
    )
    assert (
        r["admissionState"] == "NOT_ADMITTED"
        and not r["executionAuthorized"]
        and not r["executionStarted"]
    )
    assert [c.args[1] for c in reader.call_args_list] == [
        "READ_CAPABILITY_REVISION",
        "READ_BUSINESS_RELATION",
        "READ_BUSINESS_PROCESS",
    ]
    assert all(c.args[0] is ctx for c in reader.call_args_list)


@pytest.mark.parametrize(
    "state", ["CURRENT_PUBLISHED", "HISTORICAL_PUBLISHED", "PUBLISHED_VERSION"]
)
def test_exact_historical_published_origin_never_switches_current_pointer(state):
    ctx, s, _, process, relation, reader = sample()
    process["publicationState"]["selectedState"] = state
    relation["isCurrentRelationRevision"] = False
    observed = read_capability_source(ctx, s, reader)
    assert observed["activitySource"] == s["target"]["activitySource"]
    assert reader.call_args.args[-1] == dict(revision="business-revision:old")


@pytest.mark.parametrize(
    "fault",
    [
        "relation-digest",
        "relation-id",
        "relation-revision",
        "process-ref",
        "capability-ref",
        "coverage",
        "withdrawn",
        "process-id",
        "process-revision",
        "process-digest",
        "missing-activity",
        "process-draft",
        "publication-identity",
    ],
)
def test_wrong_or_unpublished_origin_is_not_a_work_source(fault):
    ctx, s, _, p, r, reader = sample()
    if fault == "relation-digest":
        r["digest"] = "f" * 64
    elif fault == "relation-id":
        r["record"]["relation_id"] = "relation:other"
    elif fault == "relation-revision":
        r["record"]["relation_revision_id"] = "relation-revision:other"
    elif fault == "process-ref":
        r["record"]["process"]["digest"] = "f" * 64
    elif fault == "capability-ref":
        r["record"]["capability"]["revision_id"] = "capability-revision:other"
    elif fault == "coverage":
        r["record"]["activity_ids"] = ["collect"]
    elif fault == "withdrawn":
        r["withdrawal"] = dict(state="WITHDRAWN")
    elif fault == "process-id":
        p["objectId"] = "process:other"
    elif fault == "process-revision":
        p["revisionId"] = "business-revision:latest"
    elif fault == "process-digest":
        p["digest"] = "f" * 64
    elif fault == "missing-activity":
        p["record"]["content"]["activities"] = [
            a
            for a in p["record"]["content"]["activities"]
            if a["activity_id"] != "review"
        ]
        p["record"]["content"]["handoffs"] = []
    elif fault == "process-draft":
        p["publicationState"]["selectedState"] = "MODIFICATION_DRAFT"
    else:
        p["publicationState"]["objectId"] = "process:other"
    with pytest.raises(ConversationError):
        read_capability_source(ctx, s, reader)


@pytest.mark.parametrize("denied", ["READ_BUSINESS_RELATION", "READ_BUSINESS_PROCESS"])
def test_capability_read_never_substitutes_independent_process_or_relation_authority(
    denied,
):
    ctx, s, _, _, _, reader = sample()
    read = reader.side_effect

    def authorize(context, name, path, query=None):
        if name == denied:
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")
        return read(context, name, path, query)

    reader.side_effect = authorize
    with pytest.raises(AuthorityError, match="AUTHORIZATION_NOT_FOUND"):
        read_capability_source(ctx, s, reader)


@pytest.mark.parametrize(
    "fault", ["url", "actor", "unbounded", "missing-reference", "wrong-digest"]
)
def test_activity_target_strictly_rejects_untrusted_navigation_or_authority(fault):
    _, s, *_ = sample()
    a = s["target"]["activitySource"]
    if fault == "url":
        a["returnTo"] = "https://untrusted.example"
    elif fault == "actor":
        a["actor"] = "human:admin"
    elif fault == "unbounded":
        a["activityId"] = "x" * 201
    elif fault == "missing-reference":
        a.pop("relation")
    else:
        a["process"]["digest"] = "not-a-digest"
    with pytest.raises(ValidationError):
        SourceReference.model_validate(s)


def test_execution_contract_will_not_accept_unvalidated_origin_projection():
    ctx, s, _, _, _, reader = sample()
    observed = read_capability_source(ctx, s, reader)
    observed.pop("activitySource")
    with pytest.raises(ConversationError, match="CAPABILITY_ACTIVITY_SOURCE_MISMATCH"):
        execution_contract(ctx, "chat:one", "message:one", s, observed)


def test_old_source_literal_shape_and_contract_digest_remain_unchanged():
    ctx, s, _, _, _, reader = sample(False)
    literal = {
        "kind": "CAPABILITY",
        "target": {
            "capabilityId": "capability:one",
            "revisionId": "capability-revision:one",
            "digest": (
                "1df36e846d1264d6b44980aa8fc4b6f187f607e95695f0cfa02d3f608a3523df"
            ),
            "objective": "Review confirmed handover",
            "inputNotes": "Use authorized original material",
        },
    }
    assert s == literal
    assert SourceReference.model_validate(s).model_dump(exclude_none=True) == literal
    explicit = deepcopy(s)
    explicit["target"]["activitySource"] = None
    assert SourceReference.model_validate(explicit).model_dump(exclude_none=True) == s
    observed = read_capability_source(ctx, s, reader)
    r = execution_contract(ctx, "chat:one", "message:one", s, observed)
    assert "activitySource" not in r["contract"] and "activitySource" not in observed
    assert r["contractDigest"] == (
        "ba95e2d42fec7a55d21a37f66f7f408d8b187dd8ae32a3bad8086b851dc59825"
    )
    assert reader.call_count == 1


def test_original_owner_query_defaults_preserved_and_explicit_revision_typed():
    operation = NS(query_model=ReadBusinessProcess)
    assert _owner_read_query(operation, None) == {}
    assert _owner_read_query(operation, dict(revision="business-revision:old")) == dict(
        revision="business-revision:old"
    )
    with pytest.raises(ValidationError):
        _owner_read_query(operation, dict(revision="old", latest=True))
    assert _owner_read_query(NS(query_model=None), None) == {}
    with pytest.raises(ConversationError):
        _owner_read_query(NS(query_model=None), dict(revision="old"))


@pytest.mark.parametrize("tool", [False, True])
def test_verified_origin_preserves_existing_document_planning_gate(monkeypatch, tool):
    from agent_console import capability_planning_input as planning
    from agent_console.capability_work_input import work_input
    from agent_console.workbench_owner_authorization import WorkbenchOwnerError
    from test_capability_planning_input import setup

    automation, call, resolved, current, seen = setup(monkeypatch)
    _, source, *_ = sample()
    resolved["contract"]["activitySource"] = source["target"]["activitySource"]
    if tool:
        resolved["contract"]["bindings"].append({"kind": "TOOL", "reference": {}})
    resolved["contractDigest"] = digest(resolved["contract"])
    call.payload["contractDigest"] = resolved["contractDigest"]
    current["criteria"][0]["applicability"] = work_input(resolved)["criterion"][
        "applicability"
    ]
    before = deepcopy((resolved, current))
    if tool:
        with pytest.raises(
            WorkbenchOwnerError, match="CAPABILITY_PLANNING_ADAPTER_UNAVAILABLE"
        ):
            planning.CapabilityPlanningInput(automation)(call)
        assert "fixed-members" not in seen
    else:
        value = planning.CapabilityPlanningInput(automation)(call)
        assert value["state"] == "CAPABILITY_READY_FOR_GOVERNED_PLANNING"
        assert value["capabilitySource"]["contractDigest"] == resolved["contractDigest"]
        assert (
            current["criteria"][0]["applicability"]["capabilityConstraints"][
                "activitySource"
            ]
            == source["target"]["activitySource"]
        )
        assert value["modelCalls"] == 0 and value["executionStarted"] is False
    assert (resolved, current) == before


def test_activity_identity_is_preserved_exactly_not_trimmed_to_another_activity():
    _, source, *_ = sample()
    source["target"]["activitySource"]["activityId"] = " review"
    parsed = SourceReference.model_validate(source).model_dump(exclude_none=True)
    assert parsed["target"]["activitySource"]["activityId"] == " review"
