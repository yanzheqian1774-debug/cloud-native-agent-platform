"""Default-OFF port before normal owner-route composition; no runtime mutations."""

from .catalogue_business_admission import CatalogueBusinessAdmission
from .catalogue_source_selection import CatalogueSourceSelection
from .conversation_catalogue_input import require
from .owned_business_admission import bind_created_object


def compose_catalogue_selection(
    app,
    *,
    enabled,
    port,
    actions,
    root,
    admission,
    policy_path,
    legacy_binding,
    planning_budget_owner,
    retained_history_paths=(),
):
    if not enabled:
        return None, legacy_binding
    require(
        port is getattr(app.state, "conversation_catalogue_input", None),
        "CATALOGUE_INPUT_NOT_CONFIGURED",
    )
    require(
        getattr(app.state, "catalogue_source_selection", None) is None,
        "CATALOGUE_ALREADY_CONFIGURED",
    )
    selection = CatalogueSourceSelection(port, actions)
    owner = CatalogueBusinessAdmission(
        root,
        policy_path,
        selection=selection,
        admission=admission,
        retained_history_paths=retained_history_paths,
    )
    require(owner.policy.enabled, "CATALOGUE_BUSINESS_POLICY_DISABLED")
    # Normal registered v5 context admission must already exist. This function
    # does not register a profile/context, migrate, issue grants, or start hosts.
    selection.business_owner = owner
    root.owned_business = owner
    planning_budget_owner.owned_business = owner.work_reader
    app.state.catalogue_source_selection = selection
    return owner, bind_created_object(owner, legacy_binding)


def selection_available(app, context=None):
    from .test_subject_dispatch import (
        catalogue_input_for,
        configured_services,
        selection_for,
    )

    if configured_services(app) is not None and context is None:
        return False
    owner = (
        selection_for(app, context)
        if context is not None
        else getattr(app.state, "catalogue_source_selection", None)
    )
    business = getattr(owner, "business_owner", None)
    return bool(
        isinstance(owner, CatalogueSourceSelection)
        and isinstance(business, CatalogueBusinessAdmission)
        and owner.port
        is (
            catalogue_input_for(app, context)
            if context is not None
            else getattr(app.state, "conversation_catalogue_input", None)
        )
        and owner.port.policy.enabled
        and business.policy.enabled
    )
