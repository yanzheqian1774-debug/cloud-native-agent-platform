"""Revalidate disclosure in the original dispatch UoW; no extra pool/rights."""

from .context_call_admission import ContextCallAdmission
from .conversation_catalogue_input import current_catalogue, require


class DialogueDispatchAdmission(ContextCallAdmission):
    def __init__(self, original, port):
        self.original, self.port = original, port

    def __getattr__(self, key):
        return getattr(self.original, key)

    def require_dispatch_grants(self, c, ctx, invocation):
        self.original.require_dispatch_grants(c, ctx, invocation)
        from .catalogue_dialogue_provenance import provenance
        from .catalogue_invocation_provenance import KEY

        binding = current_catalogue()
        require(
            binding is not None
            and binding.port is self.port
            and (invocation.conversation_context or {}).get(KEY) == provenance(binding),
            "DIALOGUE_DISPATCH_BINDING_CHANGED",
        )

        def read(call):
            from .conversation_source_input import read_selected

            self.port.recheck_context(call, binding.dialogue)
            for source in binding.frame["candidates"]:
                read_selected(
                    self.port.access.automation, call, source, frozen_binding=True
                )

        # Reuse THIS exact budget/authorization transaction and its original
        # generation/revocation lock. Never acquire a nested owner connection.
        self.port.access.execute(
            ctx, binding.dialogue["conversationId"], read, connection=c
        )
