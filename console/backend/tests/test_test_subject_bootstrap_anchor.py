"""Default startup handle is a configured leaf, never an authorization fallback."""

from types import SimpleNamespace as NS

import pytest
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.test_subject_composition import configured_representative


@pytest.mark.parametrize(
    "changed", [None, "profile", "configuration", "pool", "repository"]
)
def test_exact_startup_representative(changed):
    pool, repository = object(), object()
    template = NS(
        profile="p",
        transport=NS(configuration="c"),
        budget=NS(pool=pool),
        repository=repository,
    )
    representative = NS(
        profile="p",
        transport=NS(configuration="c"),
        budget=NS(pool=pool),
        repository=repository,
    )
    if changed == "profile":
        representative.profile = "other"
    if changed == "configuration":
        representative.transport.configuration = "other"
    if changed == "pool":
        representative.budget.pool = object()
    if changed == "repository":
        representative.repository = object()
    children = [
        (NS(principal="human:demo323-approver"), object(), NS(service=representative))
    ]
    before = vars(template).copy()
    if changed:
        with pytest.raises(
            DraftAssistanceError, match="TEST_SUBJECT_REPRESENTATIVE_CHANGED"
        ):
            configured_representative(template, children)
    else:
        assert configured_representative(template, children) is representative
    assert vars(template) == before
