"""Per-actor dispatch table is not permission; persisted actor never replaces viewer."""

from types import SimpleNamespace as NS

import pytest
from agent_console.draft_assistance import DraftAssistanceError, draft_invocation_target
from agent_console.model_binding_resolution import ExactModelBinding
from agent_console.test_subject_dispatch import ExactSubjectServices, SubjectServices
from agent_console.test_subject_identity import DOMAIN, NAMESPACE, TEST_SUBJECTS


def setup():
    profile = NS(
        scope=NS(namespace=NAMESPACE, security_domain=DOMAIN),
        profile_revision_id="new",
        profile_digest="a" * 64,
        adapter_revision="v6-catalogue-multisource",
        binding=ExactModelBinding("model", "revision", "a" * 64),
    )
    rows = []
    for principal in TEST_SUBJECTS:
        current = NS(profile=profile, actor=principal)
        previous = NS(
            profile=NS(
                **{
                    **vars(profile),
                    "profile_revision_id": "old",
                    "adapter_revision": "v5-catalogue-dialogue",
                }
            ),
            actor=principal,
        )
        rows.append(
            SubjectServices(principal, current, previous, previous, (previous,))
        )
    value = NS(
        initiating_principal_id=rows[0].principal,
        context_id="c",
        turn_id="t",
        invocation_id="actual",
        snapshot_candidate_id="s",
        model_target=draft_invocation_target("c", "t", "actual", "s", profile.binding),
        profile_revision_id="old",
        snapshot=NS(profile_digest="a" * 64, adapter_revision="v5-catalogue-dialogue"),
    )
    repository = NS(get=lambda scope, identity: value if identity == "actual" else None)
    return rows, value, ExactSubjectServices(rows, repository=repository)


def test_context_subject_and_persisted_originator_do_not_replace_viewer():
    rows, value, registry = setup()
    for row in rows:
        ctx = NS(
            principal_id=row.principal,
            scope=NS(tenant_id=NAMESPACE, security_domain=DOMAIN),
        )
        assert registry.for_context(ctx) is row
    admin = NS(
        principal_id="human:development-admin",
        scope=NS(tenant_id=NAMESPACE, security_domain=DOMAIN),
    )
    assert registry.for_invocation(admin, "actual") is rows[0].routing
    assert admin.principal_id == "human:development-admin"
    value.snapshot.adapter_revision = "future"
    with pytest.raises(DraftAssistanceError):
        registry.for_invocation(admin, "actual")


@pytest.mark.parametrize("fault", ["actor", "domain", "missing", "duplicate"])
def test_unknown_actor_scope_or_ambiguous_leaf_never_borrows_reviewer(fault):
    rows, value, registry = setup()
    ctx = NS(
        principal_id=rows[0].principal,
        scope=NS(tenant_id=NAMESPACE, security_domain=DOMAIN),
    )
    if fault == "actor":
        ctx.principal_id = "human:anyone"
    elif fault == "domain":
        ctx.scope.security_domain = "other"
    elif fault == "missing":
        value.initiating_principal_id = "human:other"
    else:
        with pytest.raises(DraftAssistanceError):
            ExactSubjectServices(
                [rows[0], rows[0], rows[2]], repository=registry.repository
            )
        return
    with pytest.raises(DraftAssistanceError):
        registry.for_invocation(
            ctx, "actual"
        ) if fault == "missing" else registry.for_context(ctx)


@pytest.mark.parametrize("wrong_target", [False, True])
def test_pending_without_snapshot_is_readable_only_for_exact_persisted_model_target(
    wrong_target,
):
    rows, value, registry = setup()
    value.snapshot = None
    ctx = NS(
        principal_id=rows[0].principal,
        scope=NS(tenant_id=NAMESPACE, security_domain=DOMAIN),
    )
    if wrong_target:
        value.model_target += ":forged"
        with pytest.raises(DraftAssistanceError):
            registry.for_invocation(ctx, "actual")
    else:
        assert registry.for_invocation(ctx, "actual") is rows[0].routing
        assert value.snapshot is None
