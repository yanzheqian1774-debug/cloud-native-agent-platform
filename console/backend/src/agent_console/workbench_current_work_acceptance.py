"""Verify current delivery acceptance only for an authorized returned page."""

from .ontology_execution import parse_preparation
from .prepared_delivery_acceptance import PreparedDeliveryAcceptance
from .workbench_business_problem import OwnerPrincipal


def acceptance_page(call, rows, page, *, enabled=False):
    if not enabled:
        for item in page["items"]:
            item["deliveryAcceptanceStatus"] = "UNAVAILABLE"
        page["acceptanceCoverage"] = "CURRENT_PAGE_ONLY"
        return page
    principal = OwnerPrincipal(
        call.context.principal_id,
        call.context.scope.tenant_id,
        call.context.scope.security_domain,
    )
    owner = PreparedDeliveryAcceptance(call.connection, principal, call.authority)
    by_id = {row["workflow_run_id"]: row for row in rows}
    for item in page["items"]:
        # Original owner verifies all current artifact/source permissions, bytes,
        # package and append-only acceptance chain in an isolated savepoint.
        # The directory never returns the hydrated package or acceptance actor.
        value = owner.read(
            parse_preparation(by_id[item["workflowRunId"]]["preparation"])
        )
        item["deliveryAcceptanceStatus"] = value["status"]
    page["acceptanceCoverage"] = "CURRENT_PAGE_ONLY"
    return page
