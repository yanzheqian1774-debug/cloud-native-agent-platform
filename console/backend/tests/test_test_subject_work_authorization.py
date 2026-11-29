"""Original work owners retain exact caller roots; unrelated operations get no grant."""

from types import SimpleNamespace as N

from agent_console.test_subject_identity import DOMAIN, NAMESPACE, TEST_SUBJECTS
from agent_console.test_subject_planning import (
    SubjectPlanningExperience,
    SubjectWorkAuthorization,
)


def test_original_work_owner_uses_real_subject_and_unknown_does_not_borrow():
    roots = {}
    for principal in TEST_SUBJECTS:
        experience = N(
            document=N(configuration=N(calls=100, cost_microusd=10000000)),
            matches=lambda ctx, p=principal: ctx.principal_id == p,
        )
        roots[principal] = N(
            root=N(
                experience=experience,
                configuration=dict(
                    ledger_id="ledger:f3-main-experience:20261112",
                    calls=100,
                    cost_microusd=10000000,
                ),
            )
        )
    cfg = dict(
        ledger_id="ledger:f3-main-experience:20261112",
        calls=100,
        cost_microusd=10000000,
    )
    adapter = SubjectPlanningExperience(roots, cfg)
    planning = N(
        repository=object(),
        delegation=N(grants=object()),
        conversation_experience=adapter,
    )
    owner = SubjectWorkAuthorization(planning, adapter)
    for principal in TEST_SUBJECTS:
        assert owner.leaves[principal].understanding is roots[principal].root
        assert owner.leaves[principal].experience is roots[principal].root.experience
        ctx = N(
            principal_id=principal, scope=N(tenant_id=NAMESPACE, security_domain=DOMAIN)
        )
        assert owner.before(ctx, "UNRELATED_OPERATION", {}, {}, ()) is None
    for principal, domain in [
        ("service:original", DOMAIN),
        ("human:unconfigured", DOMAIN),
        (next(iter(TEST_SUBJECTS)), "other"),
    ]:
        ctx = N(
            principal_id=principal, scope=N(tenant_id=NAMESPACE, security_domain=domain)
        )
        assert (
            owner.before(
                ctx, "CREATE_PROBLEM", {"draftInvocationId": "foreign"}, {}, ()
            )
            is None
        )
        assert (
            owner.after(ctx, "CREATE_PROBLEM", {"draftInvocationId": "foreign"}, {})
            is None
        )
        assert adapter.prepare(N(), None, ctx, N(), {}) is None
