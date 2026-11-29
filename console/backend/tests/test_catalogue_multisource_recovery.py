# ruff: noqa: F401,F811 -- Reuse original real browser and isolated PG owner graph.
"""Fresh-turn subset decisions, real current authority, no model or BFF calls."""

import copy
import json
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.catalogue_multisource_reader import discover
from agent_console.catalogue_multisource_recovery import (
    prepare_discovery_reads,
    scoped_heads,
)
from agent_console.fixed_chat_grants import grants_on_connection
from agent_console.plan_suggestion_domain import ExactReference
from agent_console.private_conversation import digest
from agent_console.resource_policy_contract import PolicyReview
from agent_console.test_resource_read_access import prepare
from agent_console.workbench_prepared_resources import reference
from catalogue_history_stored_support import stored
from test_catalogue_history_exact_recovery import recovery
from test_development_administrator import setup
from test_native_document_tools import SOURCE


@pytest.fixture
def eleven(recovery):
    e = recovery
    targets = list(e.read_policy.targets)
    for i in range(10):
        v = e.lifecycle.create(
            e.scope,
            e.owner.principal_id,
            f"Synthetic readable {i}",
            dict(
                sourceId=f"synthetic:multi:{i}",
                documentId=f"d{i}",
                provenance="synthetic:isolated-multisource",
                content=json.dumps(SOURCE),
            ),
        )["knowledge"]
        kid = v["knowledgeId"]
        v = e.lifecycle.validate(e.scope, kid, e.owner.principal_id, 1)["knowledge"]
        h = v["revisions"][-1]["digest"]
        basis = PolicyReview(
            "synthetic:fixture",
            "1",
            "a" * 64,
            "synthetic:multi",
            "service:fixture",
            e.owner.principal_id,
            "b" * 64,
        )
        e.lifecycle.review(e.scope, kid, basis.issuer, 2, h, policy_basis=basis)
        v = e.lifecycle.publish(e.scope, kid, basis.issuer, 3, h)["knowledge"]
        targets.append(
            e.read_policy.targets[0].model_copy(
                update=dict(
                    resource=reference("knowledge", kid, v["publishedRevisionId"]),
                    digest=h,
                )
            )
        )
    e.policy = e.read_policy.model_copy(update=dict(targets=tuple(targets)))
    with e.repo.connection_scope() as c:
        prepare(e.policy, e.grants, e.owner, c, "initial-eleven")
        c.execute(
            "UPDATE authorization_admin.grants SET not_before=now()-"
            "interval '2 hours', expires_at=now()-interval '1 hour' "
            "WHERE owner='KNOWLEDGE'"
        )
    return e


def call_for(e, c, *, unknown=False):
    bound = grants_on_connection(e.grants, c)

    def current(probes):
        if unknown:
            raise AuthorityError("AUTHORIZATION_STATE_UNAVAILABLE")
        return bound.authorization.has_current_grants(
            e.owner,
            probes,
            now=bound.clock(),
            generation=bound.generation.generation,
            recovery_epoch=bound.recovery_epoch,
            require_available=True,
        )

    def require(principal, owner, action, resource):
        from agent_console.authority_contracts import ExactGrant

        assert principal.principal_id == e.owner.principal_id
        if not current((ExactGrant(owner, action, resource),))[0]:
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")

    return NS(
        context=e.owner,
        connection=c,
        authority=NS(current_action_grants=current, require=require),
    )


def counts(c):
    return tuple(
        c.execute("SELECT count(*) n FROM authorization_admin." + t).fetchone()["n"]
        for t in ("grant_requests", "grant_decisions", "grants")
    )


def test_eleven_expired_reads_get_zero_writes_post_exact_subset_restores(eleven):
    e = eleven
    automation = NS(grants=e.grants, bound_app=lambda call: NS(scope=lambda p: e.scope))
    with e.repo.connection_scope() as c:
        call = call_for(e, c)
        rows, obs = scoped_heads(c, e.owner, e.policy, 64)
        before = counts(c)
        items, old = discover(
            automation,
            call,
            NS(maximum_scan_rows=64),
            scoped_rows=[r for r, t in rows],
            scope_observation=obs,
        )
        assert items == [] and old["scanComplete"] is False
        assert old["readEligibilityUnknownCount"] == 11 and counts(c) == before
        rows, obs, result = prepare_discovery_reads(
            automation, call, e.policy, limit=64, turn_key="actual-fresh-turn"
        )
        assert len(result) == 11 and {r["state"] for r in result} == {"APPROVED"}
        items, actual = discover(
            automation,
            call,
            NS(maximum_scan_rows=64),
            scoped_rows=rows,
            scope_observation=obs,
        )
        assert len(items) == 11 and actual["scanComplete"]
        assert actual["scopeBasis"]["policyDigest"] == e.policy.digest
        assert actual["enumerationCoverage"] == dict(
            configuredCount=11, inspectedCount=11, currentHeadCount=11
        )
        after = counts(c)
        assert tuple(a - b for a, b in zip(after, before, strict=True)) == (11, 11, 11)
        _, _, replay = prepare_discovery_reads(
            automation, call, e.policy, limit=64, turn_key="actual-fresh-turn"
        )
        assert {r["state"] for r in replay} == {"EFFECTIVE"} and counts(c) == after
    assert e.value.state.value == "SUCCEEDED"  # old invocation never rewritten/replayed


def test_unknown_authority_keeps_scope_partial_and_no_names(eleven):
    e = eleven
    automation = NS(grants=e.grants, bound_app=lambda call: NS(scope=lambda p: e.scope))
    with e.repo.connection_scope() as c:
        call = call_for(e, c, unknown=True)
        rows, obs = scoped_heads(c, e.owner, e.policy, 64)
        before = counts(c)
        items, actual = discover(
            automation,
            call,
            NS(maximum_scan_rows=64),
            scoped_rows=[r for r, t in rows],
            scope_observation=obs,
        )
        assert (
            not items
            and actual["authorityState"] == "UNAVAILABLE"
            and not actual["scanComplete"]
        )
        assert counts(c) == before


def test_missing_policy_and_wrong_digest_do_not_grant_or_disclose(eleven):
    e = eleven
    automation = NS(grants=e.grants)
    with e.repo.connection_scope() as c:
        before = counts(c)
        with pytest.raises(AuthorityError, match="POLICY_UNAVAILABLE"):
            prepare_discovery_reads(
                automation, call_for(e, c), None, limit=64, turn_key="missing"
            )
        targets = list(e.policy.targets)
        targets[0] = targets[0].model_copy(update=dict(digest="f" * 64))
        rows, obs = scoped_heads(
            c, e.owner, e.policy.model_copy(update=dict(targets=tuple(targets))), 64
        )
        assert (
            len(rows) == 10
            and not obs["scanComplete"]
            and obs["sourceUnavailableCount"] == 1
        )
        assert counts(c) == before


@pytest.mark.parametrize("blocked", ["REVOKED", "DENIED", "DISABLED"])
def test_expired_lease_cannot_override_existing_negative_owner_facts(recovery, blocked):
    from agent_console.grant_administration_application import (
        GrantDecisionCommand,
        GrantRequestCommand,
        GrantRevocationCommand,
    )

    e = recovery
    if blocked == "REVOKED":
        with e.repo.connection_scope() as c:
            gid = c.execute(
                "SELECT grant_id FROM authorization_admin.grants"
            ).fetchone()["grant_id"]
        e.grants.revoke_grant(
            e.owner,
            GrantRevocationCommand(gid, "USER_REQUESTED", "multisource-revoke", True),
        )
    elif blocked == "DENIED":
        t = e.read_policy.targets[0]
        issuer, _ = e.read_policy.authenticate(e.grants, e.owner)
        req = e.grants.submit_request(
            e.owner, GrantRequestCommand(t.purpose, (t.grant,), "multisource-deny")
        )
        e.grants.decide_request(
            issuer,
            GrantDecisionCommand(
                req.request_id,
                False,
                "CONTROLLED_REVIEW",
                "POLICY",
                "synthetic:deny",
                None,
                None,
                "multi-deny",
                expected_version=1,
            ),
        )
    else:
        with e.repo.connection_scope() as c:
            c.execute(
                "UPDATE knowledge_operation.knowledge SET record=jsonb_s"
                "et(record,'{enabled}','false')"
            )
    automation = NS(grants=e.grants, bound_app=lambda call: NS(scope=lambda p: e.scope))
    with e.repo.connection_scope() as c:
        before = counts(c)
        call = call_for(e, c)
        rows, obs, result = prepare_discovery_reads(
            automation, call, e.read_policy, limit=64, turn_key="blocked"
        )
        assert counts(c) == before
        assert (
            [r["state"] for r in result] == [blocked]
            if blocked != "DISABLED"
            else result == []
        )
        items, actual = discover(
            automation,
            call,
            NS(maximum_scan_rows=64),
            scoped_rows=rows,
            scope_observation=obs,
        )
        assert items == [] and counts(c) == before
        # Actual negative fact is an eligibility exclusion, not a model NOT_MATCH.
        assert actual["scanComplete"]


def test_static_scope_ignores_unconfigured_heads_without_disclosing_them(eleven):
    e = eleven
    policy = e.policy.model_copy(update=dict(targets=e.policy.targets[:1]))
    with e.repo.connection_scope() as c:
        before = counts(c)
        rows, obs = scoped_heads(c, e.owner, policy, 64)
        assert len(rows) == 1 and obs["scanComplete"]
        assert obs["enumerationCoverage"]["configuredCount"] == 1
        assert all("name" not in row and "content" not in row for row, t in rows)
        assert counts(c) == before
        rows, partial = scoped_heads(c, e.owner, e.policy, 4)
        assert len(rows) == 4 and not partial["scanComplete"]
        assert partial["truncationReasons"] == ["CONFIGURED_ENUMERATION_LIMIT"]
