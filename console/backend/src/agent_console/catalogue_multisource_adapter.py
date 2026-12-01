"""One Responses request, original deadline/usage owner, explicit v6 decoder."""

import json
from dataclasses import replace

from .catalogue_multisource_protocol import REVISION
from .catalogue_multisource_protocol import WIRE as VERSION
from .catalogue_multisource_wire import (
    INSTRUCTIONS,
    decode,
    packed_schema,
    prepared_parts,
    schema,
)
from .conversation_catalogue_input import (
    current_catalogue,
    dependency_digest,
    require,
)
from .conversation_relation_context import bind_snapshot
from .draft_assistance import (
    DraftAssistanceError,
    ObservationState,
    PreparedProviderRequest,
    ProviderBudgetQuote,
)
from .draft_assistance_policy import conversation_context_references
from .openai_responses_draft_adapter import OpenAIResponsesDraftTransport
from .understanding_adoption_policy import server_references


def predecessor_profile(profile):
    require(
        (profile.adapter_revision, profile.output_schema_version)
        == (REVISION, VERSION),
        "CATALOGUE_PROFILE_REQUIRED",
    )
    return replace(
        profile,
        adapter_revision="v4-structured-conversation",
        output_schema_version="conversation-understanding-wire.v4",
    )


class MultisourceCredentialResolver:
    """Only transport validation is projected; actual registered model stays v5."""

    def __init__(self, exact_resolver):
        self.exact_resolver = exact_resolver

    def resolve(self, profile, invocation_id):
        return self.exact_resolver.resolve(predecessor_profile(profile), invocation_id)


class MultisourceUnderstandingTransport(OpenAIResponsesDraftTransport):
    worker_child = False

    def prepare(self, *, invocation_id, content, profile):
        binding = current_catalogue()
        require(binding is not None, "CATALOGUE_PURPOSE_BINDING_REQUIRED")
        require(content == binding.content, "DIALOGUE_CANONICAL_CONTENT_REQUIRED")
        require(
            binding.port.policy.permits(binding.context, profile, binding.port.clock()),
            "CATALOGUE_PURPOSE_CHANGED",
        )
        with bind_snapshot(binding.snapshot):
            base = super().prepare(
                invocation_id=invocation_id,
                content=content,
                profile=predecessor_profile(profile),
            )
        document = json.loads(base.payload)
        document["input"].insert(
            1,
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": json.dumps(
                            binding.frame,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    }
                ],
            },
        )
        document["input"][-1]["content"][0]["text"] = json.dumps(
            json.loads(document["input"][-1]["content"][0]["text"]),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        document["instructions"] = INSTRUCTIONS
        document["text"]["format"]["name"] = "catalogue_multisource_v6"
        document["text"]["format"]["schema"] = packed_schema(
            schema(binding.snapshot["input"], binding.frame)
        )
        payload = json.dumps(
            document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
        require(
            len(payload) <= self.configuration.maximum_input_tokens,
            "PROVIDER_INPUT_BOUND_EXCEEDED",
        )
        quote = ProviderBudgetQuote(
            len(payload),
            self.configuration.maximum_output_tokens,
            self._cost(
                len(payload), self.configuration.input_price_microusd_per_million_tokens
            )
            + self._cost(
                self.configuration.maximum_output_tokens,
                self.configuration.output_price_microusd_per_million_tokens,
            ),
        )
        return PreparedProviderRequest(payload, quote)

    def _dispatch_observation(self, *, invocation_id, request, credential, profile):
        _, frame, base = prepared_parts(request.payload)
        predecessor = predecessor_profile(profile)
        # Exactly one original HTTP exchange. Reuse the old decoder/measurement
        # owner on that same already-returned response; never a second request.
        status, body, correlation, latency = self.exchange(
            invocation_id=invocation_id, request=request, credential=credential
        )
        suggestions = []
        actual_relation, source_decision, decoded_intent = None, None, None
        try:
            response = json.loads(body)
            texts = [
                p
                for item in response.get("output", [])
                if item.get("type") == "message"
                for p in item.get("content", [])
                if p.get("type") == "output_text"
            ]
            if (
                200 <= status < 300
                and response.get("status") == "completed"
                and len(texts) == 1
            ):
                refs = conversation_context_references(
                    base["input"][0]["content"][0]["text"]
                ) | server_references(json.dumps(base))
                try:
                    decoded, suggestions, text, _, actual_relation, source_decision = (
                        decode(texts[0]["text"], request.payload, refs)
                    )
                    decoded_intent = decoded["intent"]
                    texts[0]["text"] = text
                except (ValueError, KeyError, TypeError, DraftAssistanceError):
                    texts[0]["text"] = "{}"  # Old failure owner retains actual usage.
            body = json.dumps(response).encode()
        except (ValueError, KeyError, TypeError):
            pass  # Original response/refusal/transport failure semantics.
        original = OpenAIResponsesDraftTransport(self.configuration)
        original.exchange = lambda **_: (status, body, correlation, latency)
        observation = original._dispatch_observation(
            invocation_id=invocation_id,
            request=PreparedProviderRequest(json.dumps(base).encode(), request.quote),
            credential=credential,
            profile=predecessor,
        )
        self._measurement = original._measurement
        if observation.state is ObservationState.SUCCEEDED:
            return replace(
                observation,
                conversation_route={
                    **(observation.conversation_route or {}),
                    "relation": actual_relation,
                    "intent": decoded_intent,
                    "sourceDecision": source_decision,
                    "dialogueDigest": json.loads(
                        base["input"][-1]["content"][0]["text"]
                    )["dialogueDigest"],
                    "candidateFrameDigest": frame["frameDigest"],
                    "candidateDependenciesDigest": dependency_digest(
                        frame["candidates"]
                    ),
                    "candidateSuggestionTokens": suggestions,
                    "candidateSuggestionState": "PROPOSAL_ONLY_NOT_ADOPTED",
                },
            )
        return observation

    def dispatch(self, *, invocation_id, request, credential, profile):
        if not self.worker_child:
            binding = current_catalogue()
            require(binding is not None, "CATALOGUE_PURPOSE_BINDING_REQUIRED")
            require(
                binding.port.policy.permits(
                    binding.context, profile, binding.port.clock()
                ),
                "CATALOGUE_PURPOSE_CHANGED",
            )
            require(
                binding.frame["purposePolicyDigest"]
                == binding.port.policy.policy_digest,
                "CATALOGUE_PURPOSE_CHANGED",
            )
            require(
                prepared_parts(request.payload)[1] == binding.frame,
                "CATALOGUE_PREPARED_BINDING_CHANGED",
            )
        observation = super().dispatch(
            invocation_id=invocation_id,
            request=request,
            credential=credential,
            profile=profile,
        )
        if self.worker_child or observation.state is not ObservationState.SUCCEEDED:
            return observation
        # Current READ recheck belongs to the versioned service's observation owner,
        # AFTER the original budget/context dispatch guard has exited.
        return observation
