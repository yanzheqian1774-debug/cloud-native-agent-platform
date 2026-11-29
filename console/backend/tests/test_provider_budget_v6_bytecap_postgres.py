# ruff: noqa: F811 -- Shared isolated PostgreSQL fixture injection.
"""Normal publication→pricing→byte-cap basis append in own isolated PG; no calls."""

import copy
from types import SimpleNamespace as NS

import pytest
from agent_console.draft_assistance import (
    DraftAssistanceError,
    ObservationState,
    ProviderBudgetQuote,
    ProviderObservation,
)
from agent_console.provider_budget_context_adoption import prepare
from agent_console.provider_budget_extension import context_limits
from budget_context_successor_fixture import setup_successor
from test_provider_budget_context_successor_postgres import (
    isolated_database,  # noqa: F401
    rows,
)


@pytest.fixture
def bounded(isolated_database, tmp_path, request):
    return setup_successor(
        isolated_database,
        tmp_path,
        request,
        namespace="s5-323-demo",
        domain="isolated-real-demo",
        subject="human:demo323-approver",
        authorization_digest="c59064288262b1227c0280bf504d463d58f1146d85cedeb289694402c1f29a6c",
        source_model9=True,
        byte_cap_transition=True,
    )


def protected(e):
    return {
        name: copy.deepcopy(rows(e.owner, "draft_provider_budget." + name))
        for name in (
            "allowances",
            "extensions",
            "extension_activations",
            "policies",
            "reservations",
            "settlements",
        )
    }


def test_normal_model9_model10_publication_byte_cap_append_unknown_and_read(bounded):
    e = bounded
    old = e.original
    legacy = NS(
        scope=old.original.profile.scope,
        profile_revision_id=old.original.profile.profile_revision_id,
        invocation_id="bytecap-unknown",
    )
    reservation = old.original.reserve(
        "bytecap-unknown", legacy, ProviderBudgetQuote(10, 8192, 81940)
    )
    old.original.record_usage(
        "bytecap-unknown-observation",
        reservation,
        ProviderObservation("bytecap-unknown", ObservationState.UNKNOWN),
    )
    before = protected(e)
    invocation = e.invocation("bytecap")
    with e.owner._connection() as c:
        assert context_limits(
            c, e.owner, old.request_row(c, invocation.context_id)
        ) == (100, 10000000)
    record = prepare(e.owner, e.command)
    assert record["schemaVersion"] == "provider-budget-context-adoption.v2"
    assert record["command"]["byteCapTransition"] == e.command["byteCapTransition"]
    assert prepare(e.owner, e.command) == record
    after = e.invocation("after-bytecap")
    with e.owner._connection() as c:
        assert context_limits(
            c, e.owner, old.request_row(c, invocation.context_id)
        ) == (100, 10000000)  # Old context is never retroactively upgraded.
        assert context_limits(c, e.owner, old.request_row(c, after.context_id)) == (
            200,
            20000000,
        )
    assert protected(e) == before
    bad = copy.deepcopy(e.command)
    bad["commandId"] = "bytecap-bad-codec"
    bad["byteCapTransition"]["codecDigest"] = "0" * 64
    with pytest.raises(DraftAssistanceError):
        prepare(e.owner, bad)
    assert protected(e) == before
    assert len(rows(e.owner, "draft_provider_budget.extension_context_adoptions")) == 2


def test_undeclared_old_v2_rejects_bytes_without_append_or_budget_mutation(bounded):
    e = bounded
    before = protected(e)
    adoptions = rows(e.owner, "draft_provider_budget.extension_context_adoptions")
    undeclared = copy.deepcopy(e.command)
    undeclared.pop("byteCapTransition")
    with pytest.raises(DraftAssistanceError, match="RUNTIME_PERIMETER_CHANGED"):
        prepare(e.owner, undeclared)
    assert (
        rows(e.owner, "draft_provider_budget.extension_context_adoptions") == adoptions
    )
    assert protected(e) == before
