"""Actual activity-step definitions; old canonical records never gain defaults."""

from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.business_process_definition import (
    BusinessProcessContent,
    definition_issues,
)
from agent_console.execution_domain import record_digest
from agent_console.workbench_business_process import SaveBusinessProcess
from agent_console.workbench_business_process_references import (
    BusinessProcessReferences,
)
from agent_console.workbench_owner_authorization import (
    AuthorizedOwnerCall,
    WorkbenchOwnerError,
)
from pydantic import ValidationError
from test_business_process_definition import architecture, content


def step_content():
    value = content().model_dump(mode="json")
    value["handoffs"][1]["handoff_id"] = "return:analysis"
    activity = value["activities"][1]
    activity.update(
        support_mode="AI_ASSISTED",
        support_summary="Rule calculation, AI explanation, retained human review",
        resources=[
            dict(
                binding_id="binding:rule",
                kind="TOOL",
                reference=dict(
                    resource_id="tool:fixed",
                    revision_id="tool-revision:old",
                    digest="a" * 64,
                ),
                purpose="Read-only definition input check",
            )
        ],
        steps=[
            dict(
                step_id="step:rule",
                name="Check source fields",
                processing_type="RULE",
                inputs=["Supplied source"],
                outputs=["Known gaps"],
                completion_conditions=["No invented missing facts"],
                failure_handling="Return for missing information",
                failure_handoff_id="return:analysis",
                resource_binding_ids=["binding:rule"],
            ),
            dict(
                step_id="step:human",
                name="Review gaps",
                processing_type="HUMAN",
                responsible_role="Business reviewer",
                inputs=["Known gaps"],
                outputs=["Review note"],
                completion_conditions=["Record explicit review"],
                failure_handling="Keep unresolved",
            ),
        ],
    )
    return BusinessProcessContent.model_validate(value)


def test_old_exact_content_and_owner_command_payload_match_prechange_golden():
    # Computed from the 1c401eab original module, not regenerated from new code.
    old = content().model_dump(mode="json")
    assert (
        record_digest({"content": old})
        == "2098521faf6cacfa5604800e06592af24e86b7a6305858d2429dcb7515bc33a5"
    )
    request = dict(
        kind="PROCESS",
        objectId="business-process:legacy",
        content=old,
        expectedVersion=0,
        actorId="human:legacy",
    )
    assert (
        record_digest(request)
        == "5e351ad68061b03f806a36f96fb20e2aa209d2c15dca07099cba85d3a41d6200"
    )
    assert all(
        not {"steps", "resources", "support_mode", "support_summary"} & a.keys()
        for a in old["activities"]
    )
    assert (
        content().activities[0].steps == ()
        and content().activities[0].support_mode is None
    )


def test_multi_activity_steps_roundtrip_real_definition_and_original_owner_dto():
    value = step_content()
    record = value.model_dump(mode="json")
    assert record["activities"][1]["steps"][0]["processing_type"] == "RULE"
    assert (
        record["activities"][1]["resources"][0]["reference"]["revision_id"]
        == "tool-revision:old"
    )
    assert BusinessProcessContent.model_validate(record) == value
    assert definition_issues(value, architecture()) == ()
    dto = SaveBusinessProcess.model_validate(
        dict(
            kind="PROCESS",
            objectId="process:one",
            expectedVersion=1,
            commandId="revise:steps",
            content=record,
        )
    )
    assert dto.content == record and "steps" not in record["activities"][0]
    assert (
        record_digest({"content": record})
        != "2098521faf6cacfa5604800e06592af24e86b7a6305858d2429dcb7515bc33a5"
    )


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate-step",
        "duplicate-binding",
        "cross-activity-binding",
        "duplicate-step-binding",
        "bad-type",
        "unknown-field",
        "wrong-handoff",
        "completed-handoff",
        "foreign-handoff-origin",
    ],
)
def test_definition_identity_and_explicit_reference_fail_closed(fault):
    data = step_content().model_dump(mode="json")
    a = data["activities"][1]
    s = a["steps"][0]
    if fault == "duplicate-step":
        a["steps"].append(deepcopy(s))
    elif fault == "duplicate-binding":
        a["resources"].append(deepcopy(a["resources"][0]))
    elif fault == "cross-activity-binding":
        s["resource_binding_ids"] = ["other-activity:binding"]
    elif fault == "duplicate-step-binding":
        s["resource_binding_ids"] *= 2
    elif fault == "bad-type":
        s["processing_type"] = "WORKFLOW"
    elif fault == "unknown-field":
        s["run_succeeded"] = True
    elif fault == "wrong-handoff":
        s["failure_handoff_id"] = "not-in-process"
    elif fault == "completed-handoff":
        data["handoffs"][1]["event"] = "COMPLETED"
    else:
        data["handoffs"][1]["from_activity_id"] = "collect"
    with pytest.raises(ValidationError):
        BusinessProcessContent.model_validate(data)


def test_incomplete_new_steps_are_drafts_with_precise_definition_gaps():
    data = step_content().model_dump(mode="json")
    s = data["activities"][1]["steps"][0]
    for key in ["inputs", "outputs", "completion_conditions", "resource_binding_ids"]:
        s[key] = []
    s["failure_handling"] = None
    value = BusinessProcessContent.model_validate(data)
    issues = definition_issues(value, architecture())
    assert {i.path for i in issues} == {
        f"activities.1.steps.0.{field}"
        for field in [
            "inputs",
            "outputs",
            "completion_conditions",
            "resource_binding_ids",
            "failure_handling",
        ]
    }
    assert (
        definition_issues(content(), architecture()) == ()
    )  # Old definitions do not gain fake step requirements.


def resource_reader(tools=None):
    context = NS(
        principal_id="human:reader",
        scope=NS(tenant_id="tenant:one", security_domain="test"),
    )
    call = AuthorizedOwnerCall(
        "SAVE_BUSINESS_PROCESS", context, Mock(), {}, {}, {}, (), Mock()
    )
    reader = BusinessProcessReferences(None, {}, tools=tools)
    return reader, call


def test_resource_uses_original_single_binding_exact_reader_and_publication_fact():
    tools = Mock()
    tools.read.return_value = dict(
        toolId="tool:fixed",
        revisionId="tool-revision:old",
        digest="a" * 64,
        record=dict(name="Field checks"),
        publishedRevisionId="tool-revision:new",
    )
    tools.was_published.return_value = True
    reader, call = resource_reader(tools)
    value = step_content()
    reader.validate(call, value, require_published=True)
    assert call.authority.require.call_args.args[1:] == (
        "TOOL",
        "READ",
        "tool:fixed:tool-revision:old",
    )
    assert tools.was_published.call_args.args[-3:] == (
        "tool:fixed",
        "tool-revision:old",
        "a" * 64,
    )
    projected = reader.describe(call, value)["items"][0]
    assert projected == dict(
        kind="tool",
        reference=dict(
            resource_id="tool:fixed", revision_id="tool-revision:old", digest="a" * 64
        ),
        activityId="review",
        bindingId="binding:rule",
        purpose="Read-only definition input check",
        status="AVAILABLE",
        name="Field checks",
    )
    assert not projected.get("executionAuthorized", False)


@pytest.mark.parametrize(
    "fault", ["adapter", "denied", "digest", "tuple", "unpublished"]
)
def test_new_process_resource_never_skips_missing_adapter_or_wrong_exact_reference(
    fault,
):
    tools = Mock()
    tools.read.return_value = dict(
        toolId="tool:fixed",
        revisionId="tool-revision:old",
        digest="a" * 64,
        record=dict(name="Field checks"),
    )
    tools.was_published.return_value = True
    reader, call = resource_reader(None if fault == "adapter" else tools)
    if fault == "denied":
        call.authority.require.side_effect = AuthorityError("REVOKED")
    elif fault == "digest":
        tools.read.return_value["digest"] = "b" * 64
    elif fault == "tuple":
        tools.read.return_value["revisionId"] = "tool-revision:other"
    elif fault == "unpublished":
        tools.was_published.return_value = False
    with pytest.raises(WorkbenchOwnerError):
        reader.validate(call, step_content(), require_published=True)
    if fault != "unpublished":
        projected = reader.describe(call, step_content())["items"][0]
        assert projected["status"] == "UNAVAILABLE" and "name" not in projected


@pytest.mark.parametrize("bad", ["purpose-length", "reference-id", "purpose-control"])
def test_new_resource_declaration_reuses_existing_binding_input_contract(bad):
    data = step_content().model_dump(mode="json")
    binding = data["activities"][1]["resources"][0]
    if bad == "purpose-length":
        binding["purpose"] = "x" * 1001
    elif bad == "purpose-control":
        binding["purpose"] = "read\x00fields"
    else:
        binding["reference"]["resource_id"] = "not a registered identity"
    with pytest.raises(ValidationError):
        BusinessProcessContent.model_validate(data)
