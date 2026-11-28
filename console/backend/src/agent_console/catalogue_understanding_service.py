"""v5 observation owner: recheck proposals after the original dispatch guard."""

from dataclasses import replace

from .conversation_catalogue_input import current_catalogue, dependency_digest, require
from .draft_assistance import DraftAssistanceService, ObservationState


def verify_proposals(binding, observation):
    if observation.state is not ObservationState.SUCCEEDED:
        return observation
    route = dict(observation.conversation_route or {})
    tokens = route.pop("candidateSuggestionTokens", [])
    try:
        require(binding is not None, "CATALOGUE_PURPOSE_BINDING_REQUIRED")
        require(route.get("candidateFrameDigest") == binding.frame["frameDigest"])
        require(
            route.get("candidateDependenciesDigest")
            == dependency_digest(binding.frame["candidates"])
        )
        all_tokens = [item["token"] for item in binding.frame["candidates"]]
        checked_all = (
            binding.port.recheck(binding, all_tokens, all_inputs=True)
            if all_tokens
            else []
        )
        checked = [item for item in checked_all if item["token"] in tokens]
        route.update(
            candidateSuggestions=checked,
            candidateSuggestionState="READ_VERIFIED_AT_OBSERVATION_PROPOSAL_ONLY",
        )
    except Exception:
        # Preserve the original owner result privately. Public projection checks
        # every sent input separately and hides all derived text on loss of READ.
        # No new catalogue, retry or adoption is performed.
        route.update(
            candidateSuggestions=[],
            candidateSuggestionState="UNAVAILABLE_NOT_ADOPTED",
            catalogueDerivedReadability="SOURCE_ACCESS_UNAVAILABLE",
        )
    return replace(observation, conversation_route=route)


class CatalogueDraftAssistanceService(DraftAssistanceService):
    catalogue_input = None

    def _read_receipt(self, context, invocation_id):
        # Internal non-content receipt view, not a public result projection.
        return super().read(context, invocation_id)

    def read(self, context, invocation_id):
        from .catalogue_derived_read import require_derived_read

        response = self._read_receipt(context, invocation_id)
        value = response.invocation
        if value.state.value == "SUCCEEDED" or value.terminal_observation_id:
            require_derived_read(self.catalogue_input, context, value)
            return response
        # In-flight receipt polling has no derived body. Do not nest a source
        # connection under an active model guard or disclose selected names.
        return replace(
            response,
            invocation=replace(value, input_source=None, conversation_route=None),
        )

    def authorize_stream(self, context, invocation_id):
        from .catalogue_derived_read import require_derived_read
        from .draft_assistance import DraftInvocationState, DraftScope

        super().authorize_stream(context, invocation_id)
        value = self.repository.get(DraftScope.from_context(context), invocation_id)
        if value is not None and value.state is DraftInvocationState.SUCCEEDED:
            require_derived_read(self.catalogue_input, context, value)

    def _record_observation(self, invocation, observation):
        # The base _dispatch calls this only after leaving dispatch_context_guard.
        # Never acquire a second owner connection from inside that guard.
        checked = verify_proposals(current_catalogue(), observation)
        return super()._record_observation(invocation, checked)
