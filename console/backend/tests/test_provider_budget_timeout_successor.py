"""Strict same-v6 timeout perimeter; no credentials, providers or DB."""

import copy
import json
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_multisource_composition import (
    parse_registered_profile,
    policy_digest,
)
from agent_console.catalogue_multisource_protocol import REVISION, WIRE
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.model_governance import ModelGovernanceError
from agent_console.provider_budget_context_adoption import parse_command, record_schema
from agent_console.provider_budget_context_successor import parse_runtimes
from agent_console.provider_budget_timeout_successor import (
    TimeoutAdoptionV2,
    validate_transport,
)
from agent_console.task_delegation import configured_limits
from pydantic import ValidationError
from test_catalogue_normal_startup import runtime_file
from test_provider_budget_context_adoption import document
from test_provider_budget_context_successor import pin


def timeout_case(tmp_path):
    old = json.loads(runtime_file(tmp_path).read_text())
    old.update(
        nativeModelId="gpt-6.1-sol",
        maximumInputBytes=65536,
        maximumResponseBytes=64000,
        outputSchemaVersion=WIRE,
        policyDigest=policy_digest(),
    )
    old["adapter"]["revision"] = REVISION
    old["budget"]["ledgerId"] = "original"
    new = copy.deepcopy(old)
    new.update(
        profileRevisionId="v6-timeout120",
        profileDigest="8" * 64,
        totalTimeoutSeconds=120,
    )
    new["connectionProfile"].update(revisionId="connection-timeout120", digest="9" * 64)
    new["model"].update(revisionId="model-timeout120", digest="7" * 64)
    a, _, ac, _ = parse_registered_profile(old)
    b, _, bc, _ = parse_registered_profile(new)
    budget = NS(
        allowance_id=None,
        ledger_id="original",
        call_cap=100,
        total_cost_cap_microusd=10000000,
    )
    raw, _ = document(tmp_path)
    raw.update(
        schemaVersion="provider-budget-context-adoption-command.v2",
        commandId="v6-60-to-120",
        oldConfiguration=configured_limits(a, ac, budget),
        newConfiguration=configured_limits(b, bc, budget),
        oldRuntime=pin(tmp_path, "old-v6.json", old),
        newRuntime=pin(tmp_path, "new-v6.json", new),
        predecessor={
            "commandId": "actual-v6-donor",
            "recordDigest": "e" * 64,
            "record": pin(tmp_path, "donor.json", {}),
        },
    )
    raw["timeoutTransition"] = {
        "schemaVersion": "v6-total-timeout-60-to-120.v1",
        "previousTotalTimeoutSeconds": 60,
        "totalTimeoutSeconds": 120,
        "oldRuntime": raw["oldRuntime"],
        "newRuntime": raw["newRuntime"],
        "oldModel": {
            "modelId": a.binding.resource_id,
            "revisionId": a.binding.revision_id,
            "digest": a.binding.digest,
        },
        "newModel": {
            "modelId": b.binding.resource_id,
            "revisionId": b.binding.revision_id,
            "digest": b.binding.digest,
        },
    }
    return raw, old, new


def test_explicit_subtype_keeps_existing_v2_record_and_normal_parsers(tmp_path):
    raw, old, new = timeout_case(tmp_path)
    command = parse_command(raw)
    assert (
        isinstance(command, TimeoutAdoptionV2)
        and record_schema(command) == "provider-budget-context-adoption.v2"
    )
    before, bc, _, after, ac, _ = parse_runtimes(command, old, new)
    assert before.total_timeout_seconds == bc.total_timeout_seconds == 60
    assert after.total_timeout_seconds == ac.total_timeout_seconds == 120


@pytest.mark.parametrize(
    "field,value",
    [
        ("totalTimeoutSeconds", 121),
        ("connectTimeoutSeconds", 6),
        ("readTimeoutSeconds", 56),
        ("maximumOutputTokens", 8193),
        ("maximumResponseBytes", 64001),
        ("maximumInputTokens", 65537),
        ("nativeModelId", "another-model"),
        ("policyDigest", "f" * 64),
    ],
)
def test_runtime_changes_outside_declared_total_are_rejected(tmp_path, field, value):
    raw, old, new = timeout_case(tmp_path)
    new[field] = value
    with pytest.raises((DraftAssistanceError, ModelGovernanceError, ValidationError)):
        parse_runtimes(parse_command(raw), old, new)


@pytest.mark.parametrize(
    "fault",
    [
        "profile-id",
        "same-revision",
        "same-digest",
        "provider",
        "model",
        "unknown-field",
        "both-transitions",
        "caps",
        "ledger",
    ],
)
def test_declared_exact_tuple_and_caps_are_closed(tmp_path, fault):
    raw, old, new = timeout_case(tmp_path)
    if fault == "profile-id":
        new["connectionProfile"]["id"] = "different"
    elif fault == "same-revision":
        new["connectionProfile"]["revisionId"] = old["connectionProfile"]["revisionId"]
    elif fault == "same-digest":
        new["connectionProfile"]["digest"] = old["connectionProfile"]["digest"]
    elif fault == "provider":
        new["provider"]["revisionId"] = "changed"
    elif fault == "model":
        raw["timeoutTransition"]["oldModel"]["digest"] = "0" * 64
    elif fault == "unknown-field":
        raw["timeoutTransition"]["retry"] = True
    elif fault == "both-transitions":
        raw["byteCapTransition"] = {}
    elif fault == "caps":
        raw["newConfiguration"]["calls"] = 200
    else:
        raw["newConfiguration"]["ledger_id"] = "other"
    with pytest.raises((DraftAssistanceError, ModelGovernanceError, ValidationError)):
        parse_runtimes(parse_command(raw), old, new)


def test_transport_no_optional_extra_field_escapes_normalization(tmp_path):
    raw, old, new = timeout_case(tmp_path)
    _, a, _, _, b, _ = parse_runtimes(parse_command(raw), old, new)
    with pytest.raises((DraftAssistanceError, ModelGovernanceError, ValidationError)):
        validate_transport(
            a, replace(b, responses_url="https://elsewhere.invalid/v1/responses")
        )


@pytest.mark.parametrize(
    "fault",
    [None, "secret", "endpoint", "profile-id", "connect", "request", "same-revision"],
)
def test_governed_connection_revision_is_only_request60_to120(fault):
    from agent_console.model_governance import SecretReference
    from agent_console.provider_budget_timeout_successor import validate_connections
    from test_model_governance_postgres import records

    scope, _, _, _, connection, model = records("timeout")
    old = replace(connection, connect_timeout_seconds=5, digest="")
    new = replace(old, revision_id="next", request_timeout_seconds=120, digest="")
    if fault == "secret":
        new = replace(new, secret_reference=SecretReference("another", "v1"), digest="")
    elif fault == "endpoint":
        new = replace(new, endpoint=replace(new.endpoint, digest="0" * 64), digest="")
    elif fault == "profile-id":
        new = replace(new, profile_id="another", digest="")
    elif fault == "connect":
        new = replace(new, connect_timeout_seconds=6, digest="")
    elif fault == "request":
        new = replace(new, request_timeout_seconds=121, digest="")
    elif fault == "same-revision":
        new = replace(new, revision_id=old.revision_id, digest="")
    before = replace(model, connection_profile=old.identity, digest="")
    after = replace(
        before, revision_id="next-model", connection_profile=new.identity, digest=""
    )
    reader = NS(
        resolve_exact=lambda scope, provider, endpoint, profile: NS(
            connection_profile=old if profile == old.identity else new
        )
    )
    if fault:
        with pytest.raises(
            (DraftAssistanceError, ModelGovernanceError, ValidationError)
        ):
            validate_connections(reader, scope, before, after)
    else:
        validate_connections(reader, scope, before, after)
