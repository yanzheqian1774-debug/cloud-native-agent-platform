"""Explicit normal parser/transport owner and closed v3 selection boundary."""

import json
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from agent_console import draft_assistance_bootstrap as factory
from agent_console.catalogue_multisource_adapter import (
    MultisourceCredentialResolver,
    MultisourceUnderstandingTransport,
)
from agent_console.catalogue_multisource_composition import policy_digest
from agent_console.catalogue_multisource_protocol import REVISION, WIRE
from agent_console.catalogue_multisource_selection import (
    INFERENCE_VERSION,
    MultisourceSourceSelection,
    stored_selection,
)
from agent_console.catalogue_understanding_service import (
    CatalogueDraftAssistanceService,
)
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.private_conversation import digest
from test_catalogue_multisource import build, decoded  # noqa: F401
from test_catalogue_normal_startup import mock_owners, runtime_file
from test_structured_understanding_adapter import prepared  # noqa: F401


def test_explicit_normal_factory_builds_actual_v6_codec_and_no_implicit_fallback(
    tmp_path, monkeypatch
):
    path = runtime_file(tmp_path)
    document = json.loads(path.read_text())
    document["adapter"]["revision"] = REVISION
    document["outputSchemaVersion"] = WIRE
    document["policyDigest"] = policy_digest()
    path.write_text(json.dumps(document))
    owners = mock_owners(monkeypatch)
    with pytest.raises(DraftAssistanceError):
        factory.build_draft_assistance_composition(
            database_url="no-connection",
            runtime_configuration_path=path,
            migrations_path=tmp_path,
            catalogue_dialogue=True,
        )
    assert owners == []
    actual = factory.build_draft_assistance_composition(
        database_url="no-connection",
        runtime_configuration_path=path,
        migrations_path=tmp_path,
        catalogue_multisource=True,
    )
    service = actual.service
    assert isinstance(service, CatalogueDraftAssistanceService)
    assert isinstance(service.transport, MultisourceUnderstandingTransport)
    assert isinstance(service.credentials, MultisourceCredentialResolver)
    assert (
        service.profile.adapter_revision,
        service.profile.output_schema_version,
    ) == (REVISION, WIRE)
    assert service.transport.configuration.maximum_input_tokens == 65536
    assert service.transport.configuration.maximum_output_tokens == 8192
    actual.close()
    assert len(owners) == 5 and all(o.close.call_count == 1 for o in owners)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "UNCERTAIN",
        "PARTIAL",
        "WRONG_FRAME",
        "REUSED_OLD_CODEC",
        "TAMPERED_SPAN",
        "TAMPERED_METADATA",
    ],
)
def test_v3_selection_requires_real_complete_all_compared_unique_match(build, fault):  # noqa: F811
    c = build(16)
    _, _, _, _, _, decision = decoded(c)
    value = NS(
        snapshot=NS(adapter_revision=REVISION),
        conversation_route={"sourceDecision": decision},
    )
    binding = replace(
        c.binding, dialogue={"dialogueDigest": decision["dialogueDigest"]}
    )
    command = dict(
        version=INFERENCE_VERSION,
        sourceDecisionDigest=decision["decisionDigest"],
        candidateToken=decision["token"],
        basis="SYSTEM_INFERENCE_NOT_USER_CONFIRMATION",
    )
    if fault == "UNCERTAIN":
        decision["verifiedComparisons"][1]["match"] = "UNCERTAIN"
        decision["decisionDigest"] = digest(
            {k: v for k, v in decision.items() if k != "decisionDigest"}
        )
        command["sourceDecisionDigest"] = decision["decisionDigest"]
    elif fault in {"TAMPERED_SPAN", "TAMPERED_METADATA"}:
        if fault == "TAMPERED_SPAN":
            decision["verifiedComparisons"][0]["verifiedEvidence"][0]["start"] += 1
        else:
            decision["verifiedMetadataEvidence"][0]["valueDigest"] = "0" * 64
        decision["decisionDigest"] = digest(
            {k: v for k, v in decision.items() if k != "decisionDigest"}
        )
        command["sourceDecisionDigest"] = decision["decisionDigest"]
    elif fault == "PARTIAL":
        binding.frame["complete"] = False
    elif fault == "WRONG_FRAME":
        command["candidateToken"] = "f" * 64
    elif fault == "REUSED_OLD_CODEC":
        value.snapshot.adapter_revision = "v5-catalogue-dialogue"
    selection = MultisourceSourceSelection(
        NS(service=None, access=NS(records=None)), None
    )
    if fault:
        with pytest.raises(
            DraftAssistanceError, match="MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE"
        ):
            selection._inference(value, binding, command)
    else:
        selection._inference(value, binding, command)


def test_v3_stored_receipt_cannot_relabel_old_v5_invocation():
    with pytest.raises(DraftAssistanceError, match="MULTISOURCE_PROFILE_REQUIRED"):
        stored_selection(
            NS(execute=lambda *a: pytest.fail("must not read any rows")),
            NS(),
            NS(snapshot=NS(adapter_revision="v5-catalogue-dialogue")),
            {},
        )


@pytest.mark.parametrize("fault", [None, "ORIGINATOR", "DOMAIN"])
def test_admin_read_v3_originator_validation_is_not_viewer_impersonation(build, fault):  # noqa: F811
    from agent_console.catalogue_administrator_read import _record
    from agent_console.catalogue_dialogue_context import DialogueContextReader
    from agent_console.catalogue_multisource_provenance import (
        CONTEXT_KEY,
        CONTEXT_VERSION,
        KEY,
        provenance,
    )

    c = build(16)
    ctx = c.binding.context
    proof = DialogueContextReader._proof(
        ctx,
        "chat",
        "1",
        None,
        {"version": 0, "state": None},
        c.user,
        root="1",
        prior=None,
        selection=None,
        messages=[c.user],
    )
    proof["version"] = CONTEXT_VERSION
    proof["dialogueDigest"] = digest(
        {k: v for k, v in proof.items() if k != "dialogueDigest"}
    )
    data = provenance(replace(c.binding, dialogue=proof))
    value = NS(
        initiating_principal_id=ctx.principal_id,
        scope=NS(
            namespace=ctx.scope.tenant_id, security_domain=ctx.scope.security_domain
        ),
        input_source=None,
        state=NS(value="SUCCEEDED"),
        conversation_context={KEY: data, CONTEXT_KEY: proof},
        conversation_route=dict(
            candidateFrameDigest=data["frameDigest"],
            candidateDependenciesDigest=data["dependenciesDigest"],
            dialogueDigest=proof["dialogueDigest"],
        ),
    )
    if fault == "ORIGINATOR":
        value.initiating_principal_id = "unrelated-viewer"
    elif fault == "DOMAIN":
        value.scope.security_domain = "another-domain"
    if fault:
        with pytest.raises(DraftAssistanceError):
            _record(value)
    else:
        actual, original, inputs = _record(value)
        assert actual == data and original == proof and len(inputs) == 16
        assert value.initiating_principal_id == "actor"
