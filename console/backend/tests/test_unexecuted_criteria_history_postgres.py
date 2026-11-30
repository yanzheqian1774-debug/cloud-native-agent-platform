"""Real normal source/history owners; controlled setup, never a deployed provider."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from agent_console.authority_contracts import AuthorityError, ExactGrant
from agent_console.context_call_admission import request_row
from agent_console.conversation_actions import reference
from agent_console.conversation_history_access import prepare as prepare_history
from agent_console.grant_administration_application import GrantRevocationCommand
from agent_console.private_conversation import digest
from agent_console.workbench_owner_authorization import WorkbenchOwnerError
from fixed_work_binding_support import setup as binding_setup
from owned_business_consumer_support import configure_scope, prepare_source
from owned_business_planning_support import activate_created
from psycopg import Error as PsycopgError
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from test_conversation_work_history import snapshot
from test_fixed_work_source_binding_postgres import (
    adopted as adopted,
)
from test_fixed_work_source_binding_postgres import (
    cleanup_consumer_resources as cleanup_consumer_resources,
)
from test_fixed_work_source_binding_postgres import (
    env as env,
)
from test_fixed_work_source_binding_postgres import (
    ordinary as ordinary,
)
from test_fixed_work_source_binding_postgres import (
    owned_created as owned_created,
)
from test_fixed_work_source_binding_postgres import (
    owned_ready as owned_ready,
)
from test_fixed_work_source_binding_postgres import (
    routed as routed,
)
from test_fixed_work_source_binding_postgres import (
    setup as setup,
)
from test_owned_business_result_link import link

pytestmark = [
    pytest.mark.skipif(
        not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
        reason="exclusive PostgreSQL required",
    ),
    pytest.mark.parametrize("adopted", ["NEEDS_DATA"], indirect=True),
    pytest.mark.parametrize(
        "owned_ready",
        [
            dict(
                mode="SOURCE_SUCCESSOR",
                prepare_source=prepare_source,
                configure_scope=configure_scope,
            )
        ],
        indirect=True,
    ),
]


@pytest.fixture(scope="module", autouse=True)
def isolated_database_scope():
    """Private run can pin Root's exact own-PG authorization; normal CI stays normal."""
    path = os.environ.get("CRITERIA_READ_TEST_PG_AUTHORIZATION")
    if path:
        authorization = json.loads(Path(path).read_bytes())
        assert authorization["state"] == "ROOT_TASK_OWNED_ISOLATED_PG_AUTHORIZED"
        expected_port = str(authorization["port"])
        assert expected_port == "65280"
        for key, value in os.environ.items():
            if key.endswith("TEST_DATABASE_URL"):
                info = conninfo_to_dict(value)
                assert info["host"] == "127.0.0.1" and info["port"] == expected_port
                assert info.get("hostaddr", "127.0.0.1") == "127.0.0.1"


def test_expired_unexecuted_criteria_normal_restore_and_denial_guards(
    owned_created, tmp_path, record_property
):
    e = owned_created

    def stage(name):
        print("CRITERIA_HISTORY_STAGE", datetime.now(UTC).isoformat(), name, flush=True)

    stage("fixture_ready")
    info = conninfo_to_dict(e.repo.pool.conninfo)
    assert info["dbname"].startswith("accounts324_")
    assert e.repo.pool.max_size == 4
    record_property("fixture_database", info["dbname"])
    stage("activate_begin")
    link(e)
    activate_created(e)
    stage("activate_complete")
    revision = e.created["revision"]
    with e.repo.connection_scope() as c:
        *_, actual, ancestry = e.business_owner._source_evidence(
            c, e.context, e.business_result["invocationId"]
        )
        assert ancestry
        origin = request_row(c, ancestry[-1]["target"]["original_context_id"])
        original = c.execute(
            "SELECT message_id,content FROM private_conversation.messages "
            "WHERE tenant_id=%s AND security_domain=%s AND conversation_id=%s "
            "AND author_id=%s AND message_id=%s",
            (
                e.context.scope.tenant_id,
                e.context.scope.security_domain,
                e.conv,
                e.context.principal_id,
                origin["record"]["first_user_message_id"],
            ),
        ).fetchone()
    assert original
    state = dict(
        problem=revision,
        userMessageId=ancestry[0]["target"]["message_id"],
        question=original["content"],
        key=ancestry[0]["target"]["journey_key"],
        phase="PLAN",
        criterion=e.business_criterion["revision"]["revision_id"],
    )
    # Explicit fixture preparation: normal authoring owner saves the draft and
    # the established helper retains the no-execution journal/handoff.
    invoke, _, grants, _ = binding_setup(e, tmp_path, state, original["content"])
    # Explicit isolated-fixture preparation only: the inherited adoption-only
    # BFF has no READ_PROBLEM route. Preserve a canonical pre-existing Problem
    # link using the same repository row contract; this does not test link UI.
    target = reference("PROBLEM", e.created)["target"]
    with e.repo.connection_scope() as c:
        if not c.execute(
            "SELECT 1 FROM private_conversation.links WHERE tenant_id=%s "
            "AND security_domain=%s AND conversation_id=%s AND target=%s",
            (
                e.context.scope.tenant_id,
                e.context.scope.security_domain,
                e.conv,
                Jsonb(target),
            ),
        ).fetchone():
            c.execute(
                "INSERT INTO private_conversation.links "
                "(tenant_id,security_domain,conversation_id,link_id,target,"
                "created_by,request_key,request_digest) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    e.context.scope.tenant_id,
                    e.context.scope.security_domain,
                    e.conv,
                    str(uuid4()),
                    Jsonb(target),
                    e.context.principal_id,
                    "criteria-history-existing-link",
                    digest(target),
                ),
            )
    stage("fixture_link_ready")
    stage("baseline_source_read_begin")
    baseline = invoke("READ_FIXED_WORK_SOURCE")
    assert baseline["state"] == "READY_TO_CONFIRM"
    stage("baseline_source_read_complete")
    criterion = e.business_criterion["revision"]["revision_id"]
    members = (
        ExactGrant(
            "SUCCESS_CRITERIA_SET",
            "READ",
            "success-criteria-set:" + revision["business_problem_id"],
        ),
        ExactGrant(
            "SUCCESS_CRITERION", "READ", "success-criterion:revision:" + criterion
        ),
    )
    anchor = datetime.now(UTC)
    with e.repo.connection_scope() as c:
        rows = c.execute(
            "SELECT grant_id,owner,exact_resource FROM authorization_admin.grants "
            "WHERE tenant_id=%s AND security_domain=%s AND subject_principal_id=%s "
            "AND action='READ' AND exact_resource=ANY(%s)",
            (
                e.context.scope.tenant_id,
                e.context.scope.security_domain,
                e.context.principal_id,
                [g.exact_resource for g in members],
            ),
        ).fetchall()
        assert {r["exact_resource"] for r in rows} == {
            g.exact_resource for g in members
        }
        # Only this disposable fixture's original criteria READ windows expire.
        c.execute(
            "UPDATE authorization_admin.grants SET not_before=%s,expires_at=%s "
            "WHERE grant_id=ANY(%s)",
            (
                anchor - timedelta(hours=2),
                anchor - timedelta(hours=1),
                [r["grant_id"] for r in rows],
            ),
        )
    stage("criteria_expired")
    with pytest.raises(
        (AuthorityError, WorkbenchOwnerError), match="AUTHORIZATION_NOT_FOUND"
    ):
        invoke("READ_FIXED_WORK_SOURCE")
    stage("expired_source_read_refused")
    before = snapshot(e)
    model_calls = len(e.calls)
    records = e.adoption_client.app.state.conversation_actions.records

    def recover():
        with (
            e.draft.authorization.owner_authorization.controller.protected_request(),
            e.admission.repository.connection_scope() as c,
        ):
            return prepare_history(e.admission, records, e.context, e.conv, c)

    stage("normal_history_prepare_begin")
    response = recover()
    stage("normal_history_prepare_complete")
    assert response["available"] is True
    assert all(x["state"] in {"APPROVED", "EFFECTIVE"} for x in response["items"])
    stage("restored_source_read_begin")
    assert invoke("READ_FIXED_WORK_SOURCE") == baseline
    stage("restored_source_read_complete")
    with e.repo.connection_scope() as c:
        renewed = c.execute(
            "SELECT grant_id,owner,action,exact_resource "
            "FROM authorization_admin.grants "
            "WHERE issuer_principal_id='policy:f3-conversation-history-read' "
            "AND subject_principal_id=%s AND exact_resource=ANY(%s)",
            (e.context.principal_id, [g.exact_resource for g in members]),
        ).fetchall()
        assert {(r["owner"], r["action"], r["exact_resource"]) for r in renewed} == {
            (g.owner, g.action, g.exact_resource) for g in members
        }
        grant_count = c.execute(
            "SELECT count(*) n FROM authorization_admin.grants"
        ).fetchone()["n"]
    assert snapshot(e) == before
    assert len(e.calls) == model_calls

    # Ordinary subject surrender is irreversible and must not be renewed.
    with e.repo.connection_scope() as c:
        criterion_grants = c.execute(
            "SELECT grant_id FROM authorization_admin.grants WHERE tenant_id=%s "
            "AND security_domain=%s AND subject_principal_id=%s "
            "AND owner='SUCCESS_CRITERION' AND action='READ' AND exact_resource=%s",
            (
                e.context.scope.tenant_id,
                e.context.scope.security_domain,
                e.context.principal_id,
                members[1].exact_resource,
            ),
        ).fetchall()
    assert criterion_grants
    for row in criterion_grants:
        grants.revoke_grant(
            e.context,
            GrantRevocationCommand(
                row["grant_id"],
                "TEST_SURRENDER",
                "criteria-history-revoke-" + row["grant_id"],
                True,
            ),
        )
    stage("criterion_surrender_complete")
    refused = recover()
    assert any(x["state"] == "REVOKED" for x in refused["items"])
    with pytest.raises(
        (AuthorityError, WorkbenchOwnerError), match="AUTHORIZATION_NOT_FOUND"
    ):
        invoke("READ_FIXED_WORK_SOURCE")
    stage("revoked_read_not_restored")

    # Corrupting the original context is not reachable through a normal API.
    # The real immutable-fact trigger must reject even this isolated fixture write.
    with e.repo.connection_scope() as c:
        binding_before = c.execute(
            "SELECT context_id,invocation_id "
            "FROM authorization_admin.context_call_objects "
            "WHERE tenant_id=%s AND security_domain=%s AND owner='SUCCESS_CRITERION' "
            "AND resource_id=%s",
            (e.context.scope.tenant_id, e.context.scope.security_domain, criterion),
        ).fetchone()
        assert binding_before["context_id"] == actual.context_id
        assert e.original["contextId"] != actual.context_id
        with (
            pytest.raises(PsycopgError, match="TASK_DELEGATION_IMMUTABLE"),
            c.transaction(),
        ):
            c.execute(
                "UPDATE authorization_admin.context_call_objects SET context_id=%s "
                "WHERE tenant_id=%s AND security_domain=%s "
                "AND owner='SUCCESS_CRITERION' AND resource_id=%s",
                (
                    e.original["contextId"],
                    e.context.scope.tenant_id,
                    e.context.scope.security_domain,
                    criterion,
                ),
            )
        binding_after = c.execute(
            "SELECT context_id,invocation_id "
            "FROM authorization_admin.context_call_objects "
            "WHERE tenant_id=%s AND security_domain=%s AND owner='SUCCESS_CRITERION' "
            "AND resource_id=%s",
            (e.context.scope.tenant_id, e.context.scope.security_domain, criterion),
        ).fetchone()
        assert binding_after == binding_before
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == grant_count
        )
    assert snapshot(e) == before
    assert len(e.calls) == model_calls
    record_property("model_calls_before", model_calls)
    record_property("model_calls_after", len(e.calls))
    record_property("cross_context_boundary", "REAL_IMMUTABLE_TRIGGER_REJECTED")
    stage("business_budget_snapshot_unchanged")
