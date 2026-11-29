"""Closed four-leaf DI routing, never actor substitution or dispatch authority."""

from dataclasses import replace

import pytest
from agent_console.test_subject_identity import DOMAIN, NAMESPACE, TEST_SUBJECTS
from agent_operator.native_host_policy_set import (
    V2,
    DiscoveryLeaf,
    LeafKind,
    PolicySetDiscovery,
)
from test_native_host_policy_set import ControlledDiscovery


def leaves():
    result = []
    for principal in [*TEST_SUBJECTS, "service:original-fixed-work"]:
        value = ControlledDiscovery(principal, service=principal.startswith("service:"))
        value.scope = (NAMESPACE, DOMAIN, principal)
        value.item.update(namespace=NAMESPACE, securityDomain=DOMAIN)
        result.append(
            DiscoveryLeaf(
                LeafKind.BOUND_SERVICE if value.service else LeafKind.HUMAN_OWNED, value
            )
        )
    return result


def test_three_humans_keep_exact_owner_and_service_identity_on_fair_page():
    values = leaves()
    router = PolicySetDiscovery(values, version=V2)
    assert len(router.page()) == 4
    for leaf in values:
        assert router.current(leaf.discovery.item) is leaf.discovery.item
        assert leaf.discovery.calls[-1] == ("current", leaf.discovery.item)
    for _ in range(4):
        assert len(router.page(1)) == 1
    assert all(sum(x == ("page", 1) for x in v.discovery.calls) == 1 for v in values)
    outsider = {**values[0].discovery.item, "principalId": "human:unregistered"}
    with pytest.raises(ValueError, match="NO_MATCH"):
        router.current(outsider)
    values[1].discovery.observation = values[0].discovery.item
    with pytest.raises(ValueError, match="SCOPE_CHANGED"):
        router.current(
            {
                **values[0].discovery.item,
                "principalId": values[1].discovery.scope[2],
            }
        )


@pytest.mark.parametrize(
    "fault",
    [
        "legacy",
        "missing",
        "duplicate",
        "outsider",
        "domain",
        "second-service",
        "version",
    ],
)
def test_v2_does_not_generalize_leaf_kind_or_allow_arbitrary_principal(fault):
    values = leaves()
    version = V2
    if fault == "legacy":
        version = "native-exact-host-policy-set.v1"
    elif fault == "missing":
        values = values[:-1]
    elif fault == "duplicate":
        values[1] = values[0]
    elif fault == "outsider":
        values[0].discovery.scope = (NAMESPACE, DOMAIN, "human:other")
    elif fault == "domain":
        values[0].discovery.scope = (NAMESPACE, "other", values[0].discovery.scope[2])
    elif fault == "second-service":
        values[0] = replace(values[0], kind=LeafKind.BOUND_SERVICE)
    else:
        version = "future"
    with pytest.raises(ValueError):
        PolicySetDiscovery(values, version=version)
