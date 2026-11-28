"""Explicit isolated transaction consumers; no provider or runtime invocation."""

import json
import os
from datetime import UTC, datetime

import pytest
from agent_console.authority_contracts import GrantId
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.model_governance import (
    ModelEligibilityState,
    ModelGovernanceError,
    ModelLifecycleAction,
)
from agent_console.provider_budget_allowance import require as require_allowance
from agent_console.provider_budget_extension import activate, deactivate, prepare
from test_model_authorization_postgres import isolated_database as isolated_database
from test_model_policy_approval_postgres import ready as ready
from test_model_publication_extension import v2_document

pytestmark = pytest.mark.skipif(
    not os.environ.get("MODEL_AUTHORIZATION_TEST_DATABASE_URL"),
    reason="existing isolated model authorization PostgreSQL required",
)


def configure(e, tmp_path):
    with e.budget._connection() as c:
        base = require_allowance(c, e.budget)
    document, extension = v2_document(
        tmp_path,
        e.policy,
        dict(
            rootPolicyDigest=base.rootPolicyDigest, notBefore=base.notBefore.isoformat()
        ),
    )
    prepare(e.budget, extension.model_dump(mode="json"))
    e.budget.budget_extension = document["budgetExtension"]["selection"]
    e.path.write_text(json.dumps(document))
    return document


def test_v2_actual_owner_activation_idempotence_and_historical_read(ready, tmp_path):
    e = ready
    document = configure(e, tmp_path)
    with pytest.raises(DraftAssistanceError, match="NOT_ACTIVE"):
        e.owner.publish(e.context, e.exact, "v2", 1)
    assert (
        e.models.read_lifecycle(e.scope, e.exact.modelId, e.exact.revisionId).state
        is ModelEligibilityState.VALIDATED
    )
    activate(e.budget, document["budgetExtension"]["activationCommandId"])
    receipt = e.owner.publish(e.context, e.exact, "v2", 1)
    assert receipt["budget"]["calls"] == 1
    assert receipt["budget"]["reservedOrSettledCostMicrousd"] == 200
    assert receipt["budget"]["allowanceDigest"] == e.policy["allowanceDigest"]
    assert receipt["policy"]["cumulativeCallCap"] == 200
    assert receipt["policy"]["cumulativeCostMicrousd"] == 20000000
    assert receipt["facts"].keys() == {"POLICY_APPROVED", "PUBLISHED"}
    deactivate(e.budget, "a" * 64)
    assert e.owner.publish(e.context, e.exact, "v2", 1) == receipt
    assert e.owner.read_receipt(e.context, e.exact, "v2") == receipt
    assert (
        e.models.read_lifecycle(e.scope, e.exact.modelId, e.exact.revisionId).state
        is ModelEligibilityState.PUBLISHED_ENABLED
    )


def test_v2_actual_owner_rollback_and_current_publish_permission(
    ready, tmp_path, monkeypatch
):
    e = ready
    document = configure(e, tmp_path)
    activate(e.budget, document["budgetExtension"]["activationCommandId"])
    original = e.models._record

    def fail(value):
        if getattr(value, "action", None) is ModelLifecycleAction.PUBLISHED:
            raise RuntimeError("controlled v2 persistence failure")
        return original(value)

    monkeypatch.setattr(e.models, "_record", fail)
    with pytest.raises(RuntimeError, match="controlled v2"):
        e.owner.publish(e.context, e.exact, "v2-rollback", 1)
    with e.models.pool.connection() as c:
        assert (
            c.execute(
                "SELECT count(*) n FROM model_governance.policy_approval_decisions"
            ).fetchone()["n"]
            == 0
        )
    assert (
        e.models.read_lifecycle(e.scope, e.exact.modelId, e.exact.revisionId).state
        is ModelEligibilityState.VALIDATED
    )
    monkeypatch.setattr(e.models, "_record", original)
    assert e.authority.revoke_grant(
        GrantId("grant-0"),
        actor_id="human:admin",
        reason="REVOKED",
        idempotency_key="v2-revoke-publish",
        payload_digest="a" * 64,
        now=datetime.now(UTC),
    )
    with pytest.raises(ModelGovernanceError, match="PUBLISH_DENIED"):
        e.owner.publish(e.context, e.exact, "v2-denied", 1)
