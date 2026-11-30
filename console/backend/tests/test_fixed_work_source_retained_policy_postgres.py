"""Own disposable PG: immutable old admission plus current fixed-source grants.

Existing controlled-output fixture runs no real provider. Prior adoption/source,
current authoring, grant administration and BIND storage/UoW are actual owners.
"""

# ruff: noqa: F401,F811,E501 -- Existing isolated fixtures and explicit SQL contracts.
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.grant_administration_application import GrantRevocationCommand
from agent_console.owned_business_admission import OwnedBusinessAdmission
from agent_console.workbench_owner_authorization import WorkbenchOwnerError
from agent_console.workbench_prepared_resources import reference
from fixed_work_binding_support import setup as binding_setup
from test_fixed_work_source_binding_postgres import (
    activate_created,
    adopted,
    cleanup_consumer_resources,
    configure_scope,
    env,
    link,
    ordinary,
    owned_created,
    owned_ready,
    prepare_source,
    pytestmark,
    request_row,
    routed,
    setup,
)


def successor(e, tmp_path, *, name, changed_skill=False):
    prior = e.business_owner
    document = prior.policy.model_dump(mode="json")
    document.update(
        schemaVersion="owned-business-admission.v2",
        policyVersion=name,
        retainedReadPolicyDigests=[prior.policy.digest],
    )
    if changed_skill:
        document["scopes"][0]["skills"][0]["digest"] = "f" * 64
    path = tmp_path / (name + ".json")
    path.write_text(json.dumps(document))
    path.chmod(0o600)
    return OwnedBusinessAdmission(prior.root, path, retained_history_paths=[prior.path])


@pytest.mark.parametrize("withdrawal", ["current-read", "original-context"])
def test_real_retained_policy_current_eligibility_and_binding_rollback(
    owned_created, tmp_path, monkeypatch, withdrawal
):
    e = owned_created
    link(e)
    activate_created(e)
    old_owner = e.business_owner
    revision = e.created["revision"]
    with e.repo.connection_scope() as c:
        old_admissions = c.execute(
            "SELECT admission_id,record,record_digest FROM authorization_admin.owned_business_admissions ORDER BY admission_id"
        ).fetchall()
        *_, actual, ancestry = old_owner._source_evidence(
            c, e.context, e.business_result["invocationId"]
        )
        original_id = (
            ancestry[-1]["target"]["original_context_id"]
            if ancestry
            else actual.context_id
        )
        original = request_row(c, original_id)
        message = c.execute(
            "SELECT content FROM private_conversation.messages WHERE conversation_id=%s AND message_id=%s",
            (e.conv, original["record"]["first_user_message_id"]),
        ).fetchone()
    state = {
        "problem": revision,
        "question": message["content"],
        "userMessageId": ancestry[0]["target"]["message_id"],
        "key": ancestry[0]["target"]["journey_key"],
    }
    calls = len(e.calls)
    e.business_owner = successor(e, tmp_path, name="current-scope-policy")
    current_owner = e.business_owner
    assert current_owner.policy.digest != old_owner.policy.digest
    assert old_owner.policy.digest in current_owner.work_reader.retained_history
    invoke, draft, grants, _ = binding_setup(e, tmp_path, state, message["content"])
    ready = invoke("READ_FIXED_WORK_SOURCE")
    assert ready["state"] == "READY_TO_CONFIRM" and ready["executionEnabled"] is False
    command = {
        "conversationId": e.conv,
        "workDigest": draft["digest"],
        "commandId": "retained-source-binding",
        "previewDigest": ready["previewDigest"],
    }
    # setup captures the actual owner; its object is accessible from the closure.
    bound_owner = next(
        cell.cell_contents
        for cell in invoke.__closure__
        if isinstance(
            cell.cell_contents,
            __import__(
                "agent_console.workbench_fixed_work_source",
                fromlist=["FixedWorkSourceOwner"],
            ).FixedWorkSourceOwner,
        )
    )
    changed = successor(
        SimpleNamespace(business_owner=old_owner),
        tmp_path,
        name="changed-skill",
        changed_skill=True,
    )
    with monkeypatch.context() as patch:
        patch.setattr(bound_owner, "owned", changed)
        for operation, payload in [
            ("READ_FIXED_WORK_SOURCE", None),
            ("BIND_FIXED_WORK_SOURCE", command),
        ]:
            with pytest.raises(
                WorkbenchOwnerError, match="CURRENT_SOURCE_SCOPE_OR_EXPIRY_CHANGED"
            ):
                invoke(operation, payload)
    # A controlled clock crosses the real immutable admission expiry. Identity,
    # policy/source evidence and actual database authorization are not replaced.
    current_source = current_owner._source

    def after_old_expiry(*args, **kwargs):
        source = list(current_source(*args, **kwargs))
        source[2] = datetime.fromisoformat(
            old_admissions[0]["record"]["expiresAt"]
        ) + timedelta(microseconds=1)
        return tuple(source)

    with monkeypatch.context() as patch:
        patch.setattr(current_owner, "_source", after_old_expiry)
        with pytest.raises(
            WorkbenchOwnerError, match="CURRENT_SOURCE_SCOPE_OR_EXPIRY_CHANGED"
        ):
            invoke("BIND_FIXED_WORK_SOURCE", command)
    with e.repo.connection_scope() as c:
        before_budget = c.execute(
            "SELECT * FROM draft_provider_budget.reservations ORDER BY reservation_id"
        ).fetchall()
        before_grants = c.execute(
            "SELECT * FROM authorization_admin.grants ORDER BY grant_id"
        ).fetchall()
    with pytest.raises(RuntimeError, match="after-binding-rollback"):
        invoke("BIND_FIXED_WORK_SOURCE", command, fail=True)
    assert invoke("READ_FIXED_WORK_SOURCE")["state"] == "READY_TO_CONFIRM"
    bound = invoke("BIND_FIXED_WORK_SOURCE", command)
    assert bound["state"] == "BOUND" and bound["executionEnabled"] is False
    assert (
        bound["binding"]["record"]["admission"]["id"]
        == old_admissions[0]["admission_id"]
    )
    assert invoke("READ_FIXED_WORK_SOURCE") == bound
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM fixed_work_sources.bindings").fetchone()[
                "n"
            ]
            == 1
        )
        assert (
            c.execute(
                "SELECT admission_id,record,record_digest FROM authorization_admin.owned_business_admissions ORDER BY admission_id"
            ).fetchall()
            == old_admissions
        )
        assert (
            c.execute(
                "SELECT * FROM draft_provider_budget.reservations ORDER BY reservation_id"
            ).fetchall()
            == before_budget
        )
        assert (
            c.execute(
                "SELECT * FROM authorization_admin.grants ORDER BY grant_id"
            ).fetchall()
            == before_grants
        )
    if withdrawal == "current-read":
        selected = current_owner.policy.scopes[0]
        target = reference(
            "knowledge", selected.source.resource_id, selected.source.revision_id
        )
        with e.repo.connection_scope() as c:
            rows = c.execute(
                "SELECT grant_id FROM authorization_admin.grants WHERE subject_principal_id=%s AND owner='KNOWLEDGE' AND action='READ_RESOURCE' AND exact_resource=%s",
                (e.context.principal_id, target),
            ).fetchall()
        assert rows
        for i, row in enumerate(rows):
            grants.revoke_grant(
                e.context,
                GrantRevocationCommand(
                    row["grant_id"],
                    "TEST_SURRENDER",
                    "retained-read-revoke-" + str(i),
                    True,
                ),
            )
    else:
        # Existing authority owner records the revocation; no direct fact update.
        with e.repo.connection_scope() as c:
            admission_id = c.execute(
                "SELECT admission_id FROM authorization_admin.context_call_decisions WHERE context_id=%s ORDER BY ordinal DESC LIMIT 1",
                (original_id,),
            ).fetchone()["admission_id"]
        old_owner.root.revoke(e.context, original_id, admission_id)
    for operation, payload in [
        ("READ_FIXED_WORK_SOURCE", None),
        ("BIND_FIXED_WORK_SOURCE", command),
    ]:
        with pytest.raises((AuthorityError, WorkbenchOwnerError)):
            invoke(operation, payload)
    assert len(e.calls) == calls
