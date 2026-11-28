# ruff: noqa: F401,F811 -- Original immutable fact fixture, no permissions simulated.
"""Catalogue v2 may inherit an exact trusted plan, never reinterpret its origin."""

from copy import deepcopy

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.owned_business_admission_successor import read_exact
from agent_console.resource_use_domain import canonical_digest
from test_owned_business_successor_facts import Facts, facts


def catalogue_facts(facts):
    fact, old = deepcopy(facts)
    for record in (fact["admission"], old["record"]):
        record.update(
            schemaVersion="owned-business-admission.v2-catalogue",
            modelInputSource=None,
            selectedBusinessSource=record["inputSource"],
            modelEvidence=(
                "AS_SENT_CATALOGUE_AND_CANONICAL_DIALOGUE_NOT_NEW_SOURCE_BODY"
            ),
            catalogueSelection={
                "receipt": {
                    "modelEvidence": (
                        "AS_SENT_CATALOGUE_AND_CANONICAL_DIALOGUE_NOT_NEW_SOURCE_BODY"
                    )
                }
            },
        )
    old["record_digest"] = canonical_digest(old["record"])
    fact["previous"]["recordDigest"] = old["record_digest"]
    fact["recordDigest"] = canonical_digest(fact["admission"])
    return fact, old


def test_v2_selection_origin_preserved_in_trusted_successor(facts):
    fact, old = catalogue_facts(facts)
    result = read_exact(Facts(fact, old), fact["identity"], "tenant", "domain", "actor")
    assert result["record"]["modelInputSource"] is None
    assert result["record"]["catalogueSelection"] == old["record"]["catalogueSelection"]
    assert result["record"]["inputSource"] == old["record"]["inputSource"]
    assert (
        result["record"]["understandingBindings"]
        == old["record"]["understandingBindings"]
    )


@pytest.mark.parametrize(
    "fault", ["source", "pretend-body", "receipt", "grant", "unknown-profile"]
)
def test_rehashed_v2_cannot_change_original_selection_or_model_evidence(facts, fault):
    fact, old = catalogue_facts(facts)
    record = fact["admission"]
    if fault == "source":
        record["selectedBusinessSource"] = {"source": "other"}
    elif fault == "pretend-body":
        record["modelInputSource"] = record["inputSource"]
    elif fault == "receipt":
        record["catalogueSelection"]["receipt"]["modelEvidence"] = "BODY_READ"
    elif fault == "grant":
        record["catalogueSelection"]["receipt"]["execute"] = True
    else:
        record["understandingBindings"][0]["configuration"]["profile_revision_id"] = (
            "unregistered-other"
        )
    fact["recordDigest"] = canonical_digest(record)
    with pytest.raises(AuthorityError):
        read_exact(Facts(fact, old), fact["identity"], "tenant", "domain", "actor")
