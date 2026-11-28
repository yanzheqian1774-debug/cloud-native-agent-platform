"""Normal opt-in, actual codecs and cleanup; no DB/provider."""

import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console import draft_assistance_bootstrap as factory
from agent_console.catalogue_dialogue_composition import policy_digest
from agent_console.catalogue_dialogue_protocol import (
    REVISION,
    WIRE,
    DialoguePurposePolicy,
)
from agent_console.catalogue_dialogue_runtime import (
    POLICY_ENV,
    RUNTIME_ENV,
    configured_paths,
)
from agent_console.draft_assistance import DraftAssistanceError
from test_openai_responses_draft_adapter import _real_runtime_document


def policy_file(tmp_path):
    purpose = DialoguePurposePolicy(
        True,
        "actor",
        "tenant",
        "domain",
        "profile",
        "a" * 64,
        "b" * 64,
        datetime.now(UTC) + timedelta(hours=1),
    )
    value = {
        "schemaVersion": "f3-catalogue-dialogue-admission.v1",
        "predecessorUnderstandingPolicyDigest": "c" * 64,
        "predecessorRoutingPolicyDigest": "d" * 64,
        "sharedAllowanceId": "allowance:original",
        "configuration": {
            "ledger_id": "ledger",
            "configuration_digest": "e" * 64,
            "profile_revision_id": "profile",
            "profile_digest": "a" * 64,
            "model_target": "model:exact",
            "calls": 20,
            "input_tokens": 65536,
            "output_tokens": 8192,
            "cost_microusd": 1000000,
        },
        "externalWrites": False,
        "scopeMode": "INITIAL_AND_UNSTARTED_GOAL_DIALOGUE",
        "metadataPurpose": {
            **asdict(purpose),
            "expires_at": purpose.expires_at.isoformat(),
        },
        "metadataPurposeDigest": purpose.policy_digest,
    }
    path = tmp_path / "purpose.json"
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path


def runtime_file(tmp_path, *, dialogue=True):
    from agent_console.draft_assistance_policy import policy_for

    document = _real_runtime_document(NS(server_port=1), tmp_path / "unused", tmp_path)
    document.update(
        executionClass="REAL_PROVIDER",
        responsesUrl="https://provider.example/v1/responses",
        nativeModelId="synthetic-test-model",
        maximumInputTokens=65536,
        maximumOutputTokens=8192,
        totalTimeoutSeconds=60,
        connectTimeoutSeconds=5,
        readTimeoutSeconds=55,
        outputSchemaVersion=WIRE if dialogue else "conversation-understanding-wire.v4",
        policyDigest=policy_digest()
        if dialogue
        else policy_for(
            "v4-structured-conversation", "conversation-understanding-wire.v4"
        ).digest,
        tls={"caFile": None},
    )
    document["adapter"]["revision"] = (
        REVISION if dialogue else "v4-structured-conversation"
    )
    document["budget"].update(
        callCap=20,
        totalCostCapMicrousd=1000000,
        allowanceId="allowance:original",
        profilePricingRootDigest="a" * 64,
    )
    from pathlib import Path

    Path(document["pepperFile"]).write_bytes(b"synthetic-private-pepper-32-bytes!!")
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(document))
    path.chmod(0o600)
    return path


@pytest.mark.parametrize(
    "case",
    [
        "off",
        "runtime-only",
        "policy-only",
        "public",
        "symlink",
        "wrong-purpose",
        "valid",
    ],
)
def test_paired_normal_configuration(tmp_path, case):
    runtime = runtime_file(tmp_path)
    policy = policy_file(tmp_path)
    env = {RUNTIME_ENV: str(runtime), POLICY_ENV: str(policy)}
    if case == "off":
        assert configured_paths({}) is None
        return
    if case == "runtime-only":
        env.pop(POLICY_ENV)
    elif case == "policy-only":
        env.pop(RUNTIME_ENV)
    elif case == "public":
        policy.chmod(0o644)
    elif case == "symlink":
        link = tmp_path / "linked.json"
        link.symlink_to(policy)
        env[POLICY_ENV] = str(link)
    elif case == "wrong-purpose":
        value = json.loads(policy.read_text())
        value["metadataPurposeDigest"] = "0" * 64
        policy.write_text(json.dumps(value))
    if case == "valid":
        assert configured_paths(env) == (runtime, policy)
    else:
        with pytest.raises(ValueError):
            configured_paths(env)


def mock_owners(monkeypatch, *, broken=False):
    values = []

    def owner(*args, **kwargs):
        result = NS(migrate=Mock(), migrate_and_configure=Mock(), close=Mock())
        values.append(result)
        return result

    for name in (
        "PostgresModelGovernanceRepository",
        "PostgresDraftAssistanceRepository",
        "PostgresContextualResourceUseOwner",
        "PostgresDraftEvidenceOwner",
        "PostgresProviderCallBudget",
    ):
        monkeypatch.setattr(factory, name, owner)
    from agent_console import provider_budget_extension

    monkeypatch.setattr(
        provider_budget_extension, "configure_from_environment", lambda budget: None
    )
    if broken:
        from agent_console import catalogue_dialogue_adapter

        def transport(configuration):
            values[-1].close.side_effect = RuntimeError("cleanup failure")
            raise ValueError("initial transport failure")

        monkeypatch.setattr(
            catalogue_dialogue_adapter, "DialogueUnderstandingTransport", transport
        )
    return values


@pytest.mark.parametrize("dialogue", [False, True])
def test_factory_actual_registered_parser_service_credentials_transport(
    tmp_path, monkeypatch, dialogue
):
    from agent_console.catalogue_dialogue_adapter import (
        DialogueCredentialResolver,
        DialogueUnderstandingTransport,
    )
    from agent_console.catalogue_understanding_service import (
        CatalogueDraftAssistanceService,
    )

    values = mock_owners(monkeypatch)
    composition = factory.build_draft_assistance_composition(
        database_url="unused-no-connection",
        runtime_configuration_path=runtime_file(tmp_path, dialogue=dialogue),
        migrations_path=tmp_path,
        catalogue_dialogue=dialogue,
    )
    assert isinstance(composition.service, CatalogueDraftAssistanceService) is dialogue
    assert (
        isinstance(composition.service.transport, DialogueUnderstandingTransport)
        is dialogue
    )
    assert (
        isinstance(composition.service.credentials, DialogueCredentialResolver)
        is dialogue
    )
    assert composition.service.profile.adapter_revision == (
        REVISION if dialogue else "v4-structured-conversation"
    )
    assert len(values) == 5
    composition.close()
    assert all(value.close.call_count == 1 for value in values)


def test_new_profile_never_silently_uses_old_factory(tmp_path, monkeypatch):
    values = mock_owners(monkeypatch)
    with pytest.raises(DraftAssistanceError):
        factory.build_draft_assistance_composition(
            database_url="unused",
            runtime_configuration_path=runtime_file(tmp_path),
            migrations_path=tmp_path,
        )
    assert not values


def test_factory_cleanup_attempts_all_owners_preserves_initial_failure(
    tmp_path, monkeypatch
):
    values = mock_owners(monkeypatch, broken=True)
    with pytest.raises(ValueError, match="initial transport failure") as caught:
        factory.build_draft_assistance_composition(
            database_url="unused",
            runtime_configuration_path=runtime_file(tmp_path),
            migrations_path=tmp_path,
            catalogue_dialogue=True,
        )
    assert len(values) == 5 and all(value.close.call_count == 1 for value in values)
    assert "RuntimeError" in str(caught.value.__notes__)


@pytest.mark.parametrize(
    "mode", ["off", "on", "partial", "missing-structured", "build-failure"]
)
def test_normal_app_calls_real_dialogue_composition_port(tmp_path, monkeypatch, mode):
    from agent_console import app as target
    from agent_console import workbench_bootstrap
    from agent_console.catalogue_dialogue_runtime import CatalogueDialogueComposition

    keys = [
        "DRAFT_ASSISTANCE_RUNTIME_FILE",
        "CONVERSATION_ROUTING_RUNTIME_FILE",
        "UNDERSTANDING_ADOPTION_RUNTIME_FILE",
        "UNDERSTANDING_SOURCE_ADOPTION_RUNTIME_FILE",
        "TYPED_QUESTION_ANSWER_RUNTIME_FILE",
        "STRUCTURED_UNDERSTANDING_RUNTIME_FILE",
    ]
    for key in (
        *keys,
        RUNTIME_ENV,
        POLICY_ENV,
        "PLANNING_RUNTIME_FILE",
        "WORKFLOW_RUNTIME_DATABASE_URL",
        "PREPARED_EXECUTION_ENABLED",
        "SALES_GROSS_PROFIT_V2_CANDIDATE",
        "SALES_SUPPLEMENT_CANDIDATE",
    ):
        monkeypatch.delenv(key, raising=False)
    for key in keys:
        monkeypatch.setenv(key, "/controlled/" + key)
    if mode != "off":
        monkeypatch.setenv(RUNTIME_ENV, str(runtime_file(tmp_path)))
        if mode != "partial":
            monkeypatch.setenv(POLICY_ENV, str(policy_file(tmp_path)))
    if mode == "missing-structured":
        monkeypatch.delenv(keys[-1])
    monkeypatch.setenv("WORKBENCH_AUTHORITY_RUNTIME_FILE", "/controlled/authority")
    monkeypatch.setenv("WORKBENCH_ALLOWED_HOST", "test.local")
    monkeypatch.setenv("WORKBENCH_ALLOWED_ORIGIN", "https://test.local")
    monkeypatch.setattr(target, "_business_problem_application", object())
    monkeypatch.setattr(target, "_agent_definition_service", NS(repository=object()))
    monkeypatch.setattr(
        target,
        "_digital_employee_assembly",
        NS(employee_definitions=object(), repository=object()),
    )
    for name in (
        "_workbench_composition",
        "_draft_assistance_composition",
        "_conversation_routing_composition",
        "_understanding_adoption_composition",
        "_understanding_source_adoption_composition",
        "_typed_question_answer_composition",
        "_structured_understanding_composition",
        "_catalogue_dialogue_composition",
        "workbench_app",
        "_workbench_startup_error",
    ):
        monkeypatch.setattr(target, name, None)
    built, calls = [], []

    def compose(**kwargs):
        result = NS(service=object(), model_repository=object(), close=Mock())
        built.append((kwargs, result))
        return result

    def bootstrap(**kwargs):
        calls.append(kwargs)
        if mode == "build-failure":
            raise ValueError("controlled bootstrap failure")
        return NS(application=object())

    monkeypatch.setattr(factory, "build_draft_assistance_composition", compose)
    monkeypatch.setattr(workbench_bootstrap, "build_workbench_composition", bootstrap)
    target._configure_workbench()
    if mode in {"partial", "missing-structured", "build-failure"}:
        assert target.workbench_app is None
        assert all(result.close.call_count == 1 for _, result in built)
        if mode == "partial":
            assert not built and not calls
    else:
        assert target.workbench_app is not None
        binding = calls[0]["catalogue_dialogue_composition"]
        if mode == "off":
            assert binding is None and all(
                "catalogue_dialogue" not in kwargs for kwargs, _ in built
            )
        else:
            assert isinstance(binding, CatalogueDialogueComposition)
            assert binding.service is built[-1][1].service
            assert built[-1][0]["catalogue_dialogue"] is True
            assert built[-1][1] in calls[0]["managed_closeables"]
        assert all(result.close.call_count == 0 for _, result in built)


def test_after_actions_cannot_run_before_registered_context(tmp_path):
    from agent_console.catalogue_dialogue_runtime import CatalogueDialogueComposition

    binding = CatalogueDialogueComposition(object(), policy_file(tmp_path))
    with pytest.raises(DraftAssistanceError, match="DIALOGUE_COMPOSITION_INCOMPLETE"):
        binding.after_actions(NS(), NS(), NS())


def test_readiness_requires_exact_port_and_owner(tmp_path):
    from agent_console.catalogue_dialogue_runtime import CatalogueDialogueComposition

    service = NS(catalogue_input=object())
    binding = CatalogueDialogueComposition(service, policy_file(tmp_path))
    selection = object()
    app = NS(
        state=NS(
            catalogue_source_selection=selection,
            conversation_catalogue_input=service.catalogue_input,
        )
    )
    with pytest.raises(DraftAssistanceError, match="INCOMPLETE"):
        binding.require_configured(app)
    binding.owner = NS(selection=selection)
    binding.require_configured(app)
    app.state.conversation_catalogue_input = object()
    with pytest.raises(DraftAssistanceError, match="INCOMPLETE"):
        binding.require_configured(app)


def test_public_close_still_attempts_remaining_owners():
    owners = [
        NS(close=Mock(side_effect=ValueError("first"))),
        NS(close=Mock(side_effect=RuntimeError("second"))),
        NS(close=Mock()),
    ]
    with pytest.raises(ValueError, match="first"):
        factory.close_composition_owners(owners)
    assert all(owner.close.call_count == 1 for owner in owners)
