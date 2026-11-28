"""Existing budget-extension evidence for publication, never context admission."""

from .draft_provider_budget_postgres import _digest
from .model_policy_approval import require
from .provider_budget_extension import (
    Extension,
    _validate_activation,
)
from .provider_budget_extension import (
    require as require_extension,
)


def _records(c, policy):
    selected = policy.budgetExtension.selection
    scope = (policy.namespace, policy.securityDomain, policy.ledgerId)
    row = c.execute(
        "SELECT extension_id,allowance_id,record,digest FROM "
        "draft_provider_budget.extensions WHERE namespace=%s AND "
        "security_domain=%s AND ledger_id=%s AND extension_id=%s",
        (*scope, selected.extensionId),
    ).fetchone()
    require(row is not None, "EXTENSION_HISTORY_MISSING")
    value = Extension.model_validate(row["record"])
    require(
        row["digest"] == _digest(row["record"]) == selected.extensionDigest
        and row["extension_id"] == value.extensionId == selected.extensionId
        and row["allowance_id"] == value.allowanceId == selected.allowanceId
        and (value.namespace, value.securityDomain, value.ledgerId) == scope
        and value.allowanceDigest == policy.allowanceDigest
        and value.authorizationEvidenceDigest == selected.authorizationEvidenceDigest
        and value.expiresAt == policy.expiresAt
        and value.callCap == policy.cumulativeCallCap
        and value.totalCostCapMicrousd == policy.cumulativeCostMicrousd,
        "EXTENSION_HISTORY_INVALID",
    )
    activation = c.execute(
        "SELECT allowance_id,extension_id,command_id,record,digest FROM "
        "draft_provider_budget.extension_activations WHERE namespace=%s "
        "AND security_domain=%s AND ledger_id=%s AND allowance_id=%s",
        (*scope, policy.allowanceId),
    ).fetchone()
    _validate_activation(activation, selected, value)
    require(
        activation["command_id"] == policy.budgetExtension.activationCommandId,
        "EXTENSION_ACTIVATION_CHANGED",
    )
    return value, activation


def active_budget(c, owner, policy):
    owner.budget_extension = policy.budgetExtension.selection.model_dump(mode="json")
    # Original require validates parent root/allowance, active window and no
    # deactivation. Same transaction holds the root policy FOR SHARE, excluding
    # the operator activation/deactivation FOR UPDATE until publication commits.
    current = require_extension(c, owner, lock=True)
    value, activation = _records(c, policy)
    require(current == value, "EXTENSION_CHANGED")
    return dict(
        extensionDigest=policy.budgetExtension.selection.extensionDigest,
        extensionActivationDigest=activation["digest"],
        extensionActivationCommandId=activation["command_id"],
    )


def historical_budget(c, policy, budget, occurred_at):
    # Immutable records, not current require(): expiry/deactivation must not
    # retroactively revoke a legitimate historical model publication.
    value, activation = _records(c, policy)
    require(
        value.notBefore <= occurred_at < value.expiresAt
        and budget.get("extensionDigest")
        == policy.budgetExtension.selection.extensionDigest
        and budget.get("extensionActivationDigest") == activation["digest"]
        and budget.get("extensionActivationCommandId") == activation["command_id"]
        and budget.get("ledgerId") == policy.ledgerId
        and budget.get("allowanceId") == policy.allowanceId
        and budget.get("expiresAt") == policy.expiresAt.isoformat(),
        "EXTENSION_DECISION_INVALID",
    )
