"""Pure exact real Model9 descriptor perimeter; no key reads or registration."""

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from agent_console.catalogue_dialogue_composition import parse_registered_profile as v5
from agent_console.catalogue_multisource_composition import (
    parse_registered_profile as v6,
)
from agent_console.catalogue_multisource_composition import (
    policy_digest,
)
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.provider_budget_context_adoption import (
    parse_command,
    profile_perimeter,
)
from agent_console.provider_budget_context_successor import (
    AdoptionV2,
    BoundedAdoptionV2,
    bounded_profile_perimeter,
)
from pydantic import ValidationError

FIXTURE = Path(__file__).with_name("fixtures") / "v6_bytecap_synthetic.json"


def data():
    fixture = json.loads(FIXTURE.read_bytes())
    old_doc = fixture["runtime"]
    record = {"command": fixture["command"]}
    operation = {
        "runtime": {"path": "/synthetic/old-v5-runtime.json", "sha256": "a" * 64}
    }
    new_doc = copy.deepcopy(old_doc)
    new_doc.update(
        profileRevisionId="pure-unpublished-v6",
        profileDigest="b" * 64,
        adapter={
            "id": "openai-responses-draft",
            "revision": "v6-catalogue-multisource",
        },
        outputSchemaVersion="conversation-understanding-wire.v6-multisource",
        policyDigest=policy_digest(),
        maximumInputBytes=65536,
    )
    new_doc["model"].update(revisionId="pure-unpublished-model10", digest="d" * 64)
    new_doc["provider"].update(revisionId="pure-unpublished-provider6", digest="e" * 64)
    old, _, _, _ = v5(old_doc)
    new, _, _, _ = v6(new_doc)
    document = copy.deepcopy(record["command"])
    document.update(
        schemaVersion="provider-budget-context-adoption-command.v2",
        commandId="pure-bytecap",
        oldConfiguration=record["command"]["newConfiguration"],
        oldRuntime=operation["runtime"],
        newRuntime={"path": "/synthetic/not-published-v6.json", "sha256": "f" * 64},
        predecessor={
            "commandId": record["command"]["commandId"],
            "recordDigest": "a" * 64,
            "record": {
                "path": "/synthetic/adoption-record.json",
                "sha256": "c" * 64,
            },
        },
    )
    document["newConfiguration"] = copy.deepcopy(document["oldConfiguration"])
    document["newConfiguration"].update(
        configuration_digest="f" * 64,
        profile_revision_id=new.profile_revision_id,
        profile_digest=new.profile_digest,
        model_target="pure-unpublished-v6",
    )
    document["byteCapTransition"] = dict(
        schemaVersion="v6-runtime-byte-cap.v1",
        previousMaximumInputBytes=16384,
        maximumInputBytes=65536,
        oldRuntime=copy.deepcopy(document["oldRuntime"]),
        newRuntime=copy.deepcopy(document["newRuntime"]),
        oldModel=dict(
            modelId=old.binding.resource_id,
            revisionId=old.binding.revision_id,
            digest=old.binding.digest,
        ),
        newModel=dict(
            modelId=new.binding.resource_id,
            revisionId=new.binding.revision_id,
            digest=new.binding.digest,
        ),
        codecDigest=policy_digest(),
    )
    return document, old, new, old_doc, new_doc


def test_real_model9_bytes_requires_explicit_typed_transition():
    document, old, new, old_doc, new_doc = data()
    assert old.maximum_input_bytes == 16384 and new.maximum_input_bytes == 65536
    with pytest.raises(DraftAssistanceError, match="RUNTIME_PERIMETER_CHANGED"):
        profile_perimeter(old, new, old_doc, new_doc)
    declared = parse_command(document)
    assert isinstance(declared, BoundedAdoptionV2)
    bounded_profile_perimeter(declared, old, new, old_doc, new_doc)
    assert (
        declared.model_dump(mode="json")["byteCapTransition"]
        == document["byteCapTransition"]
    )
    document.pop("byteCapTransition")
    legacy = parse_command(document)
    assert type(legacy) is AdoptionV2
    with pytest.raises(DraftAssistanceError, match="RUNTIME_PERIMETER_CHANGED"):
        bounded_profile_perimeter(legacy, old, new, old_doc, new_doc)


@pytest.mark.parametrize(
    "fault",
    [
        "scope",
        "subject",
        "authorization",
        "oldRuntime",
        "newRuntime",
        "oldModel",
        "newModel",
        "codec",
        "oldbytes",
        "newbytes",
        "timeout",
        "tokens",
        "endpoint",
        "providerIdentity",
    ],
)
def test_exact_transition_cannot_change_other_perimeters(fault):
    document, old, new, old_doc, new_doc = data()
    if fault == "scope":
        document["selection"]["namespace"] = "other"
    elif fault == "subject":
        document["subjectId"] = "human:other"
    elif fault == "authorization":
        document["authorizationDigest"] = "f" * 64
    elif fault in {"oldRuntime", "newRuntime"}:
        document["byteCapTransition"][fault]["sha256"] = "0" * 64
    elif fault in {"oldModel", "newModel"}:
        document["byteCapTransition"][fault]["digest"] = "0" * 64
    elif fault == "codec":
        document["byteCapTransition"]["codecDigest"] = "0" * 64
    elif fault == "oldbytes":
        old = replace(old, maximum_input_bytes=16385)
    elif fault == "newbytes":
        new = replace(new, maximum_input_bytes=65535)
    elif fault == "timeout":
        new = replace(new, total_timeout_seconds=61)
    elif fault == "tokens":
        new = replace(new, maximum_output_tokens=8191)
    elif fault == "endpoint":
        new = replace(new, endpoint_digest="0" * 64)
    else:
        new = replace(new, provider_id="other-provider")
    with pytest.raises((DraftAssistanceError, ValidationError)):
        bounded_profile_perimeter(parse_command(document), old, new, old_doc, new_doc)


@pytest.mark.parametrize(
    "field,value",
    [
        ("maximumInputBytes", 65537),
        ("previousMaximumInputBytes", 8192),
        ("schemaVersion", "unknown"),
        ("extra", True),
    ],
)
def test_version_and_bounds_are_extra_forbid(field, value):
    document, *_ = data()
    document["byteCapTransition"][field] = value
    with pytest.raises(ValidationError):
        parse_command(document)


@pytest.mark.parametrize(
    "field,value",
    [("calls", 101), ("cost_microusd", 10000001), ("input_tokens", 65537)],
)
def test_byte_cap_declaration_cannot_change_funding_or_token_limits(field, value):
    document, *_ = data()
    document["newConfiguration"][field] = value
    with pytest.raises((DraftAssistanceError, ValidationError)):
        parse_command(document)


def test_subject_donor_reader_uses_same_typed_v2_dispatch():
    """Static callsite closure plus real codec, not an automatic-issuer PG claim."""
    import ast
    import inspect
    import textwrap

    from agent_console.provider_budget_subject_basis import (
        issue_subject_basis_grants,
        validate,
    )

    for function in (validate, issue_subject_basis_grants):
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
        assert any(
            isinstance(node, ast.ImportFrom)
            and node.module == "provider_budget_context_adoption"
            and any(name.name == "parse_command" for name in node.names)
            for node in ast.walk(tree)
        )
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "parse_command"
            for node in ast.walk(tree)
        )
    document, *_ = data()
    parsed = parse_command(document)
    assert isinstance(parsed, BoundedAdoptionV2)
    assert (
        parsed.model_dump(mode="json")["byteCapTransition"]
        == document["byteCapTransition"]
    )
