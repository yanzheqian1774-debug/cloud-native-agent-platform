"""Stored originator selection preserves the original viewer authorization."""

from types import SimpleNamespace as N

import pytest
from agent_console.context_call_admission import ContextCallAdmission
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.test_subject_dispatch import SubjectAdmissionOwners
from agent_console.test_subject_identity import TEST_SUBJECTS


def owners():
    children = []
    repository = object()
    for principal in TEST_SUBJECTS:

        def owner(configuration, digest, principal=principal):
            value = ContextCallAdmission(N(repository=repository), configuration)
            value.experience = N(
                document=N(subjectId=principal),
                policy_digest="root-" + principal,
                understanding_policy_digest=digest,
            )
            return value

        root = owner({"model": "root"}, "root-" + principal)
        current = owner({"model": "current"}, "current-" + principal)
        chain = N(
            services={"ROOT": N(authorization=N(context_admission=root))}, root=root
        )
        children.append(
            (
                N(principal=principal),
                chain,
                N(admission=current, retained_compositions=()),
            )
        )
    planning = ContextCallAdmission(N(repository=repository), {"model": "planning"})
    return SubjectAdmissionOwners(children, planning), children


def test_exact_saved_actor_policy_and_phase_without_viewer_replacement():
    registered, children = owners()
    for leaf, chain, child in children:
        row = dict(
            subject_id=leaf.principal,
            record=dict(
                subject_id=leaf.principal,
                configuration=child.admission.configuration,
                owned_understanding_policy_digest=child.admission.experience.understanding_policy_digest,
            ),
        )
        assert registered.for_row(row) is child.admission
        row["record"] = dict(
            subject_id=leaf.principal,
            phase="planning",
            configuration=registered.planning.configuration,
            experience_policy_digest=chain.root.experience.policy_digest,
        )
        assert registered.for_row(row) is registered.planning


@pytest.mark.parametrize("fault", ["actor", "policy", "configuration", "record-actor"])
def test_exact_row_does_not_accept_incoming_or_mismatched_actor_policy(fault):
    registered, children = owners()
    leaf, _, child = children[0]
    row = dict(
        subject_id=leaf.principal,
        record=dict(
            subject_id=leaf.principal,
            configuration=child.admission.configuration,
            owned_understanding_policy_digest=child.admission.experience.understanding_policy_digest,
        ),
    )
    if fault == "actor":
        row["subject_id"] = children[1][0].principal
    elif fault == "policy":
        row["record"]["owned_understanding_policy_digest"] = "forged"
    elif fault == "configuration":
        row["record"]["configuration"] = {"model": "other"}
    else:
        row["record"]["subject_id"] = children[1][0].principal
        with pytest.raises(DraftAssistanceError, match="ADMISSION_CHANGED"):
            registered.for_row(row)
        return
    assert registered.for_row(row) is None
