"""Only the existing explicit scope can authorize capability-origin preparation."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.business_problem_application import BusinessProblemApplication
from agent_console.business_problem_schemas import CreateBusinessProblem
from agent_console.capability_planning_admission import preparation_scope
from agent_console.plan_suggestion_domain import ExactReference
from agent_console.resource_automation_policy import WorkScope
from agent_console.workbench_business_problem import OwnerPrincipal


def ref(identity):
    return ExactReference(resource_id=identity, revision_id="r1", digest="a" * 64)


def fixture(monkeypatch):
    from agent_console import capability_planning_admission as module
    from agent_console import planning_candidates

    principal = OwnerPrincipal("human:test", "tenant", "domain")
    ctx = NS(
        principal_id=principal.principal_id,
        scope=NS(tenant_id="tenant", security_domain="domain"),
    )
    cap, employee, knowledge, skill, runtime, agent = map(
        ref, ("cap", "employee", "kb", "skill", "runtime", "agent")
    )
    bindings = [
        {"kind": kind, "reference": value.model_dump(mode="json")}
        for kind, value in (
            ("EMPLOYEE", employee),
            ("KNOWLEDGE", knowledge),
            ("SKILL", skill),
        )
    ]
    contract = dict(
        objective="Review documents",
        conversationId="chat",
        sourceMessageId="message",
        capability=cap.model_dump(mode="json"),
        bindings=bindings,
    )
    resolved = dict(contract=contract, contractDigest="b" * 64)
    key = "capability:" + resolved["contractDigest"] + ":problem"
    command = CreateBusinessProblem(
        title=contract["objective"],
        description=contract["objective"],
        ownerId=principal.principal_id,
        idempotencyKey=key,
    )
    problem = ref(BusinessProblemApplication.identity(principal, "CREATE_PROBLEM", key))
    current = dict(target=dict(problem=problem.model_dump(mode="json")))
    rows = [
        dict(
            payload=command.model_dump(mode="json"),
            owner_request_key=key,
            confirmed_by=principal.principal_id,
        )
    ]
    connection = NS(execute=lambda sql, params: NS(fetchall=lambda: rows))
    receipt = NS(
        originating_command_idempotency_key=key,
        originating_command_payload_digest=BusinessProblemApplication.payload(command),
        revision_id=problem.revision_id,
        revision_digest=problem.digest,
        business_problem_id=problem.resource_id,
    )
    selected = NS(
        capability=cap,
        employees=(employee,),
        agents=(agent,),
        skills=(skill,),
        runtimes=(runtime,),
        source=knowledge,
        sourceContentDigest="c" * 64,
        documentRules=None,
        scopeId="explicit-document",
        case="document",
    )
    expires = datetime.now(UTC) + timedelta(minutes=10)
    policy = NS(scopes=(selected,), digest="d" * 64)
    owner = NS(
        policy=policy,
        _policy=lambda c, context: (
            {"account_id": "account"},
            datetime.now(UTC),
            expires,
        ),
    )
    app = NS(problems=NS(get_creator_receipt_for_problem=lambda *args, **kw: receipt))
    automation = NS(owned_business=owner, planning=app)
    call = NS(context=ctx, connection=connection, authority=object())
    reads = []
    monkeypatch.setattr(module, "verify_current", lambda *args: None)
    monkeypatch.setattr(module, "verify_work_association", lambda *args: None)
    monkeypatch.setattr(
        planning_candidates,
        "require_read",
        lambda authority, p, kind, r: reads.append((kind, r)),
    )
    members = [
        dict(kind=k, **r.model_dump(mode="json"))
        for k, r in (
            ("AGENT", agent),
            ("SKILL", skill),
            ("RUNTIME_PROFILE", runtime),
            ("KNOWLEDGE", knowledge),
        )
    ]
    monkeypatch.setattr(
        planning_candidates,
        "read_published",
        lambda *args: ({"members": members}, "employee"),
    )
    monkeypatch.setattr(
        planning_candidates,
        "read_employee_member",
        lambda *args: (
            {
                "documents": [
                    {
                        "chunks": [
                            {
                                "content": __import__("json").dumps(
                                    dict(
                                        schemaVersion="document-review-source.v1",
                                        synthetic=True,
                                    )
                                )
                            }
                        ]
                    }
                ]
            },
            "source",
        ),
    )
    monkeypatch.setattr(
        "agent_console.resource_automation_policy.source_digest",
        lambda content: "c" * 64,
    )
    return NS(
        automation=automation,
        call=call,
        resolved=resolved,
        current=current,
        rows=rows,
        receipt=receipt,
        selected=selected,
        reads=reads,
        members=members,
    )


def test_explicit_scope_creates_only_readonly_work_on_same_connection(monkeypatch):
    e = fixture(monkeypatch)
    before = deepcopy(e.resolved)
    work, proof, *_ = preparation_scope(e.automation, e.call, e.resolved, e.current)
    assert type(work) is WorkScope
    assert work.problem == ExactReference.model_validate(e.current["target"]["problem"])
    assert work.sourceContentDigests == ("c" * 64,)
    assert proof["scopeId"] == "explicit-document"
    assert {kind for kind, _ in e.reads} == {
        "EMPLOYEE",
        "AGENT",
        "SKILL",
        "RUNTIME",
        "KNOWLEDGE",
    }
    assert e.resolved == before and not hasattr(work, "admissionId")


@pytest.mark.parametrize(
    "mode",
    [
        "no-policy",
        "scope",
        "creator",
        "payload",
        "revision",
        "source",
        "member",
        "read-denied",
        "skill-undeclared",
    ],
)
def test_scope_creator_fixed_source_and_current_reads_fail_closed(monkeypatch, mode):
    e = fixture(monkeypatch)
    if mode == "no-policy":
        e.automation.owned_business = None
    elif mode == "scope":
        e.selected.capability = ref("different-cap")
    elif mode == "creator":
        e.rows[0]["confirmed_by"] = "other"
    elif mode == "payload":
        e.receipt.originating_command_payload_digest = "f" * 64
    elif mode == "revision":
        e.receipt.revision_id = "new"
    elif mode == "source":
        e.selected.sourceContentDigest = "e" * 64
    elif mode == "member":
        e.members[0]["resource_id"] = "unconfigured-agent"
    elif mode == "skill-undeclared":
        e.resolved["contract"]["bindings"] = [
            b for b in e.resolved["contract"]["bindings"] if b["kind"] != "SKILL"
        ]
    else:

        def denied(*args):
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")

        monkeypatch.setattr("agent_console.planning_candidates.require_read", denied)
    with pytest.raises(AuthorityError):
        preparation_scope(e.automation, e.call, e.resolved, e.current)


@pytest.mark.parametrize("mode", ["missing", "changed", "typed-current"])
def test_other_subjects_must_reuse_the_existing_readonly_basis(monkeypatch, mode):
    e = fixture(monkeypatch)
    owner = e.automation.owned_business
    owner.policy.subjectAuthorizationDigest = "9" * 64
    owner.root = NS(configuration={"exact": "current"})
    if mode != "missing":
        owner.root.subject_basis_budget_owner = object()
    seen = []

    def read_basis(connection, budget, context, configuration):
        assert connection is e.call.connection and context is e.call.context
        assert configuration == owner.root.configuration
        seen.append("read-only-basis")
        return NS(
            record_fields=lambda: {
                "subject_authorization_digest": "8" * 64
                if mode == "changed"
                else "9" * 64
            }
        )

    monkeypatch.setattr(
        "agent_console.provider_budget_subject_basis.context_fields", read_basis
    )
    if mode == "typed-current":
        assert (
            preparation_scope(e.automation, e.call, e.resolved, e.current)[1]["scopeId"]
            == "explicit-document"
        )
        assert seen == ["read-only-basis"]
    else:
        with pytest.raises(AuthorityError):
            preparation_scope(e.automation, e.call, e.resolved, e.current)
