"""Finite real-context selection using the original persistent planning owner."""

from types import MappingProxyType

from .conversation_catalogue_input import require
from .conversation_planning_admission import ConversationPlanningAdmission
from .test_subject_identity import DOMAIN, NAMESPACE


class SubjectPlanningExperience:
    def __init__(self, chains, configuration):
        self.leaves = MappingProxyType(
            {
                principal: ConversationPlanningAdmission(chain.root, configuration)
                for principal, chain in chains.items()
            }
        )

    def for_context(self, context):
        require(
            (context.scope.tenant_id, context.scope.security_domain)
            == (NAMESPACE, DOMAIN),
            "TEST_SUBJECT_SCOPE_DENIED",
        )
        value = self.leaves.get(context.principal_id)
        require(value is not None, "TEST_SUBJECT_NOT_CONFIGURED")
        return value

    def contains(self, context):
        return context.principal_id in self.leaves and (
            context.scope.tenant_id,
            context.scope.security_domain,
        ) == (NAMESPACE, DOMAIN)

    def prepare(self, service, c, context, request, record):
        if not self.contains(context):
            return None  # Original unrelated/service admission remains responsible.
        return self.for_context(context).prepare(service, c, context, request, record)

    def require(self, service, c, context, row):
        return self.for_context(context).require(service, c, context, row)

    def require_source(self, service, c, context, problem):
        return self.for_context(context).require_source(service, c, context, problem)


class SubjectWorkAuthorization:
    """Run the original work owner against the caller's real planning/root pair."""

    def __init__(self, planning, adapter):
        import copy

        from .conversation_work_authorization import ConversationWorkAuthorization

        self.adapter = adapter
        self.leaves = {}
        for principal, original in adapter.leaves.items():
            scoped = copy.copy(planning)
            scoped.conversation_experience = original
            self.leaves[principal] = ConversationWorkAuthorization(scoped)
        self.leaves = MappingProxyType(self.leaves)

    def before(self, context, operation, payload, path, grants):
        if not self.adapter.contains(context):
            return None
        self.adapter.for_context(context)
        return self.leaves[context.principal_id].before(
            context, operation, payload, path, grants
        )

    def after(self, context, operation, payload, result):
        if not self.adapter.contains(context):
            return None
        self.adapter.for_context(context)
        return self.leaves[context.principal_id].after(
            context, operation, payload, result
        )
