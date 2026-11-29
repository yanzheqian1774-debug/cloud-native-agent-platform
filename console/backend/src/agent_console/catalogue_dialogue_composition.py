"""Explicit integration port; missing configuration leaves existing services alone."""

from dataclasses import replace

from .catalogue_dialogue_adapter import (
    DialogueCredentialResolver,
    DialogueUnderstandingTransport,
)
from .catalogue_dialogue_input import DialogueMetadataPort
from .catalogue_dialogue_protocol import REVISION
from .catalogue_dialogue_protocol import WIRE as VERSION
from .catalogue_dialogue_wire import (
    INSTRUCTIONS,
)
from .catalogue_dialogue_wire import (
    template_schema as dialogue_template_schema,
)
from .conversation_catalogue_input import require
from .draft_assistance_policy import policy_for
from .private_conversation import digest
from .structured_understanding_wire import template_schema


def policy_digest():
    return digest(
        {
            "revision": REVISION,
            "version": VERSION,
            "instructions": INSTRUCTIONS,
            "predecessorSchema": template_schema(),
            "dialogueTemplateSchema": dialogue_template_schema(),
            "frameVersion": "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V2_DIALOGUE",
            "decoder": "catalogue-dialogue-v1-canonical-context-and-intent",
        }
    )


def parse_registered_profile(document, *, allow_local_https_mock=False):
    """Validate a separately registered runtime document, never register/publish it.

    Keep model/endpoint/prices/limits exactly the supplied owner's values. The
    private projection below only reuses its existing structural parser.
    """
    from .draft_assistance_bootstrap import _profile

    require(
        document.get("adapter")
        == {"id": "openai-responses-draft", "revision": REVISION},
        "CATALOGUE_PROFILE_REQUIRED",
    )
    require(
        document.get("outputSchemaVersion") == VERSION
        and document.get("policyDigest") == policy_digest(),
        "DRAFT_POLICY_MISMATCH",
    )
    projected = {
        **document,
        "adapter": {
            "id": "openai-responses-draft",
            "revision": "v4-structured-conversation",
        },
        "outputSchemaVersion": "conversation-understanding-wire.v4",
        "policyDigest": policy_for(
            "v4-structured-conversation", "conversation-understanding-wire.v4"
        ).digest,
    }
    profile, pepper, transport, budget = _profile(
        projected, allow_local_https_mock=allow_local_https_mock
    )
    return (
        replace(profile, adapter_revision=REVISION, output_schema_version=VERSION),
        pepper,
        transport,
        budget,
    )


def install_dialogue_input(
    app, *, service, predecessor, access, policy, context_reader
):
    """Called only by an explicit normal-owner successor composition.

    Caller composes the new registered service/admission and pricing ownership;
    this port never copies old execution rights or rewrites a live service.
    """
    if not policy.enabled:
        return None
    from .catalogue_understanding_service import CatalogueDraftAssistanceService

    require(
        isinstance(service, CatalogueDraftAssistanceService),
        "CATALOGUE_SERVICE_REQUIRED",
    )
    require(
        isinstance(service.transport, DialogueUnderstandingTransport)
        and isinstance(service.credentials, DialogueCredentialResolver),
        "CATALOGUE_TRANSPORT_REQUIRED",
    )
    require(service.transport.isolation_enabled is True, "CATALOGUE_ISOLATION_REQUIRED")
    require(predecessor.profile.adapter_revision == "v4-structured-conversation")
    require(
        service.profile.profile_revision_id != predecessor.profile.profile_revision_id
    )
    require(
        service.profile.scope == predecessor.profile.scope
        and service.profile.binding.resource_id
        == predecessor.profile.binding.resource_id
    )
    require(
        service.transport.configuration == predecessor.transport.configuration,
        "CATALOGUE_MODEL_CONFIGURATION_CHANGED",
    )
    for key in (
        "maximum_input_bytes",
        "maximum_output_tokens",
        "total_timeout_seconds",
    ):
        require(
            getattr(service.profile, key) <= getattr(predecessor.profile, key),
            "CATALOGUE_LIMIT_INCREASE",
        )
    for key in ("ledger_id", "allowance_id", "call_cap", "total_cost_cap_microusd"):
        require(
            hasattr(service.budget, key)
            and getattr(service.budget, key) == getattr(predecessor.budget, key),
            "CATALOGUE_BUDGET_CHANGED",
        )
    require(
        getattr(service.authorization, "context_admission", None) is not None,
        "CATALOGUE_ADMISSION_REQUIRED",
    )
    require(
        policy.profile_revision == service.profile.profile_revision_id
        and policy.profile_digest == service.profile.profile_digest,
        "CATALOGUE_PROFILE_REQUIRED",
    )
    port = DialogueMetadataPort(
        access, policy, service, context_reader, clock=service.clock
    )
    from .catalogue_dialogue_admission import DialogueDispatchAdmission

    original_admission = service.authorization.context_admission
    # Both dispatch owners must be the same precomposed registered context owner.
    require(
        getattr(service.budget, "context_admission", None) is original_admission,
        "DIALOGUE_BUDGET_ADMISSION_CHANGED",
    )
    guarded = DialogueDispatchAdmission(original_admission, port)
    service.authorization.context_admission = guarded
    service.budget.context_admission = guarded
    require(
        getattr(app.state, "conversation_catalogue_input", None) is None,
        "CATALOGUE_ALREADY_CONFIGURED",
    )
    from .catalogue_invocation_provenance import CatalogueInvocationRepository

    require(
        not isinstance(service.repository, CatalogueInvocationRepository),
        "CATALOGUE_ALREADY_CONFIGURED",
    )
    service.repository = CatalogueInvocationRepository(
        service.repository, service.profile.profile_revision_id
    )
    service.catalogue_input = port
    app.state.conversation_catalogue_input = port
    app.state.catalogue_dialogue_protocol = "catalogue-dialogue.v1"
    return port


def dialogue_capabilities(app, context):
    from .test_subject_dispatch import catalogue_input_for

    port = catalogue_input_for(app, context)
    if getattr(port, "protocol", None) == "catalogue-multisource.v1":
        from .catalogue_multisource_owner import capabilities

        return capabilities(app, context)
    port = catalogue_input_for(app, context)
    if not isinstance(port, DialogueMetadataPort) or not port.policy.enabled:
        return None
    return {
        "protocol": "catalogue-dialogue.v1",
        "adapterRevision": REVISION,
        "wireVersion": VERSION,
        "observationVersion": "catalogue-observation.v2-dialogue",
        "singleUnderstandingPerUserTurn": True,
        "purposeScopeEligible": port.policy.permits(
            context, port.service.profile, port.clock()
        ),
        "sourceSelectionVersions": [
            "catalogue-source-selection.v1",
            "catalogue-source-selection.v2-inference",
        ],
    }
