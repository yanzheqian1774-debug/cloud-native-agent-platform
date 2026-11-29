"""Normal v3 choice and original v2 business admission; no extra permissions."""

import os

from .catalogue_business_admission import CatalogueBusinessAdmission
from .catalogue_multisource_selection import MultisourceSourceSelection
from .conversation_catalogue_input import require
from .owned_business_admission import bind_created_object
from .owned_business_retained_history import configured_paths


def compose(
    app,
    *,
    port,
    actions,
    root,
    admission,
    legacy_binding,
    planning_budget_owner,
    environment=None,
):
    require(
        port is getattr(app.state, "conversation_catalogue_input", None)
        and getattr(app.state, "catalogue_source_selection", None) is None,
        "MULTISOURCE_INPUT_NOT_CONFIGURED",
    )
    environment = os.environ if environment is None else environment
    selection = MultisourceSourceSelection(port, actions)
    owner = CatalogueBusinessAdmission(
        root,
        environment["OWNED_BUSINESS_ADMISSION_POLICY"],
        selection=selection,
        admission=admission,
        retained_history_paths=configured_paths(
            environment.get("OWNED_BUSINESS_RETAINED_HISTORY_POLICIES")
        ),
    )
    require(owner.policy.enabled, "CATALOGUE_BUSINESS_POLICY_DISABLED")
    selection.business_owner = owner
    root.owned_business = owner
    planning_budget_owner.owned_business = owner.work_reader
    app.state.catalogue_source_selection = selection
    return owner, bind_created_object(owner, legacy_binding)
