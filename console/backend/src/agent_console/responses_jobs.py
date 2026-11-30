"""Spawn-safe Responses jobs: no repositories or connection pools cross IPC."""

from dataclasses import asdict, dataclass

from .draft_assistance import DraftAssistanceError


@dataclass
class DraftResponsesJob:
    configuration: object
    invocation_id: str
    request: object
    credential: object
    profile: object

    def run(self, progress):
        from .openai_responses_draft_adapter import OpenAIResponsesDraftTransport

        if self.profile.adapter_revision == "v6-catalogue-multisource":
            from .catalogue_multisource_adapter import MultisourceUnderstandingTransport

            transport = MultisourceUnderstandingTransport(self.configuration)
            transport.worker_child = True
        elif self.profile.adapter_revision == "v5-catalogue-dialogue":
            from .catalogue_dialogue_adapter import DialogueUnderstandingTransport

            transport = DialogueUnderstandingTransport(self.configuration)
            transport.worker_child = True
        elif self.profile.adapter_revision == "v5-catalogue-understanding":
            from .catalogue_understanding_adapter import CatalogueUnderstandingTransport

            transport = CatalogueUnderstandingTransport(self.configuration)
            transport.worker_child = True
        else:
            transport = OpenAIResponsesDraftTransport(self.configuration)
        transport.isolation_enabled = False
        if self.profile.adapter_revision in {
            "v5-catalogue-understanding",
            "v5-catalogue-dialogue",
            "v6-catalogue-multisource",
        }:
            from .response_stream import business_preview_contract

            transport.business_preview_contract = business_preview_contract(
                self.request, self.profile
            )
            transport.progress = lambda value: progress(
                {k: v for k, v in value.items() if k != "preview"}
                if isinstance(value, dict)
                else value
            )
        else:
            transport.progress = progress
        progress("PREPARE")
        return asdict(
            transport.dispatch(
                invocation_id=self.invocation_id,
                request=self.request,
                credential=self.credential,
                profile=self.profile,
            )
        )


@dataclass
class PlanningResponsesJob:
    configuration: object
    transport_profile: object
    request: object
    profile: object
    business_context: dict

    def run(self, progress):
        from .plan_suggestion_runtime import (
            PlanningProviderFailure,
            PlanningResponsesProvider,
            planning_credentials,
        )

        p = self.transport_profile
        credentials = planning_credentials(self.configuration, p)
        provider = PlanningResponsesProvider(self.configuration, p, credentials)
        provider.isolation_enabled = False
        provider.transport.progress = progress
        progress("PREPARE")
        try:
            return provider._suggest_once(
                self.request, self.profile, self.business_context
            )
        except PlanningProviderFailure as exc:
            return {"text": None, "failure": str(exc), "measurement": {}}
        except DraftAssistanceError:
            return {
                "text": None,
                "failure": "PLANNING_CREDENTIAL_UNAVAILABLE",
                "measurement": {},
            }
