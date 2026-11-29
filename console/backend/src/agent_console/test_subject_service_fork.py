"""Per-subject owner state, borrowed normal I/O handles; no new pools or authority."""

import copy
from dataclasses import dataclass

from .conversation_catalogue_input import require
from .draft_assistance import DraftAssistanceService
from .draft_assistance_bootstrap import GovernedProfileModelResolver
from .draft_provider_budget_postgres import PostgresProviderCallBudget

# Only immutable funding/profile and the original connection pool are borrowed.
# Context/basis/business state is installed anew by the normal actor composition.
BUDGET_SHARED = frozenset(
    {
        "allowance_id",
        "budget_extension",
        "profile_pricing_root_digest",
        "migration_path",
        "profile",
        "ledger_id",
        "call_cap",
        "total_cost_cap_microusd",
        "input_price",
        "output_price",
        "pool",
        "budget_extension_policy_digest",
    }
)


def fork_normal_service(original):
    require(
        isinstance(original, DraftAssistanceService)
        and isinstance(original.model_resolver, GovernedProfileModelResolver)
        and isinstance(original.budget, PostgresProviderCallBudget),
        "TEST_SUBJECT_NORMAL_OWNERS_REQUIRED",
    )
    service = copy.copy(original)
    budget = copy.copy(original.budget)
    for name in tuple(vars(budget)):
        if name not in BUDGET_SHARED:
            delattr(budget, name)
    require(
        budget.pool is original.budget.pool and budget.profile == original.profile,
        "TEST_SUBJECT_BORROWED_IO_CHANGED",
    )
    service.budget = budget
    service.authorization = None
    service.transport = type(original.transport)(original.transport.configuration)
    # Resolvers carry only exact server profile/secret-reference constraints;
    # they are not a caller credential and still resolve per real invocation.
    service.credentials = copy.copy(original.credentials)
    if hasattr(service.credentials, "exact_resolver"):
        service.credentials.exact_resolver = copy.copy(
            original.credentials.exact_resolver
        )
    for name in ("catalogue_input", "retained_catalogue_services"):
        if name in vars(service):
            delattr(service, name)
    return service


@dataclass(frozen=True)
class BorrowedServiceComposition:
    service: object

    def close(self):
        # Actual normal factory remains the single I/O owner; no refcount or
        # cancellation/close of another actor's active connection occurs here.
        return None
