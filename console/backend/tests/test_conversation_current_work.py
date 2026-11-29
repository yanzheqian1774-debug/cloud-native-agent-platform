# ruff: noqa: F811 -- Imported disposable PostgreSQL fixture injection.
"""Current work metadata is not client authority or a new domain admission."""

import os
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from agent_console.conversation_current_work import projection
from agent_console.conversation_journey import install
from agent_console.draft_assistance import DraftResponse
from agent_console.draft_assistance_api import _payload
from agent_console.private_conversation import ConversationError
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_catalogue_administrator_read import stored  # noqa: F401
from test_development_administrator import setup  # noqa: F401


class Connection:
    def __init__(self, actors):
        self.actors = actors
        self.sql = []

    def execute(self, sql, params=()):
        assert not any(word in sql for word in ("INSERT", "UPDATE", "DELETE"))
        self.sql.append((sql, params))
        return NS(
            fetchone=lambda: (
                {"author_id": self.actors.get(params[-1])}
                if self.actors.get(params[-1])
                else None
            )
        )


def test_unknown_and_conflicting_human_references_are_read_only_without_owner_guess():
    records = NS(scope=lambda ctx: ("tenant", "domain"))
    ctx = NS(principal_id="owner")
    chat = {"owner_id": "owner", "archived_at": None}
    c = Connection({"original": "owner", "other": "other"})
    assert projection(c, records, ctx, "chat", None, chat=chat)["canContinue"] is True
    unknown = projection(c, records, ctx, "chat", {"phase": "UNDERSTAND"}, chat=chat)
    assert unknown["canContinue"] is False and unknown["originator"] is None
    bad = projection(
        c, records, ctx, "chat", {"userMessageId": ["malformed"]}, chat=chat
    )
    assert bad["canContinue"] is False
    same = projection(c, records, ctx, "chat", {"userMessageId": "original"}, chat=chat)
    assert same["canContinue"] is True and same["originator"] == {
        "principalId": "owner"
    }
    conflict = projection(
        c,
        records,
        ctx,
        "chat",
        {"userMessageId": "other"},
        chat=chat,
        root_message="original",
    )
    assert conflict["canContinue"] is False and conflict["originator"] is None
    archived = projection(
        c,
        records,
        ctx,
        "chat",
        {"userMessageId": "original"},
        chat={**chat, "archived_at": "actual"},
    )
    assert (
        archived["canContinue"] is False
        and archived["reason"] == "CONVERSATION_ARCHIVED"
    )


def test_malformed_saved_refs_never_grant_current_work_or_crash():
    records = NS(scope=lambda ctx: ("tenant", "domain"))
    ctx = NS(principal_id="owner")
    chat = {"owner_id": "owner", "archived_at": None}
    for bad in [
        {"draft": []},
        {"planning": {"invocation": []}},
        {"planning": {"invocation": {"target": []}}},
        {"problem": []},
    ]:
        result = projection(
            Connection({"original": "owner"}),
            records,
            ctx,
            "chat",
            {"userMessageId": "original", **bad},
            chat=chat,
        )
        assert result["canContinue"] is False
        assert result["originator"] is None


@pytest.mark.skipif(
    not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
    reason="exclusive PostgreSQL required",
)
def test_persisted_originator_controls_read_projection_and_old_journal_cas(stored):
    e = stored
    app = FastAPI()
    active = [e.owner]

    def safe(_request, operation, write=False):
        try:
            return {"result": operation(active[0])}
        except ConversationError as error:
            return JSONResponse(
                status_code=error.status, content={"reasonCode": error.reason}
            )

    install(app, e.records, safe)
    client = TestClient(app)
    path = "/api/workbench/v1/conversations/" + e.chat + "/journey"
    initial = client.get(path).json()["result"]
    assert initial["state"] is None and initial["currentWork"]["canContinue"] is True
    draft = _payload(DraftResponse(e.value))["result"]
    state = {
        "key": "actual-work",
        "phase": "UNDERSTAND",
        "userMessageId": e.mid,
        "draft": draft,
    }
    saved = client.post(path, json={"expectedVersion": 0, "state": state}).json()[
        "result"
    ]
    assert saved["currentWork"]["canContinue"] is True
    assert saved["currentWork"]["originator"] == {"principalId": e.owner.principal_id}
    admin_message = str(uuid4())
    with e.repo.connection_scope() as c:
        c.execute(
            "INSERT INTO private_conversation.messages(tenant_id,security_domain,"
            "conversation_id,message_id,sequence,author_id,content,disposition,"
            "request_key,request_digest) VALUES(%s,%s,%s,%s,3,%s,%s,%s,%s,%s)",
            (
                *e.records.scope(e.owner),
                e.chat,
                admin_message,
                e.admin.principal_id,
                "Actual administrator message",
                "RECORDED",
                "admin-message",
                "c" * 64,
            ),
        )
    for phase in ["UNDERSTAND", "PLAN", "CREATE", "RUNNING", "CLARIFY"]:
        active[0] = e.owner
        state = {**state, "phase": phase}
        result = client.post(
            path, json={"expectedVersion": saved["version"], "state": state}
        )
        assert result.status_code == 200
        saved = result.json()["result"]
        active[0] = e.admin
        read = client.get(path)
        assert read.status_code == 200
        view = read.json()["result"]
        assert view["state"] == state and view["currentWork"]["canContinue"] is False
        assert view["currentWork"]["originator"] == {
            "principalId": e.owner.principal_id
        }
        forged = {
            "phase": "UNDERSTAND",
            "userMessageId": admin_message,
            "currentWork": {"canContinue": True},
            "actor": e.admin.principal_id,
        }
        reply = client.post(
            path, json={"expectedVersion": saved["version"], "state": forged}
        )
        assert (
            reply.status_code == 403
            and reply.json()["reasonCode"] == "CONVERSATION_CURRENT_WORK_READ_ONLY"
        )
        without_claim = {
            k: v for k, v in forged.items() if k not in {"currentWork", "actor"}
        }
        assert (
            client.post(
                path, json={"expectedVersion": saved["version"], "state": without_claim}
            ).status_code
            == 403
        )
        assert client.get(path).json()["result"]["version"] == saved["version"]
        assert client.get(path).json()["result"]["state"] == state
    active[0] = e.owner
    for key in ["currentWork", "canContinue", "originator", "actor"]:
        assert (
            client.post(
                path,
                json={
                    "expectedVersion": saved["version"],
                    "state": {**state, key: "forged"},
                },
            ).status_code
            == 422
        )
    assert (
        client.post(
            path,
            json={
                "expectedVersion": saved["version"],
                "state": {"userMessageId": admin_message},
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            path,
            json={
                "expectedVersion": saved["version"],
                "state": {"phase": "UNDERSTAND"},
            },
        ).status_code
        == 403
    )
    assert client.get(path).json()["result"]["state"] == state
    assert e.service.read(e.owner, e.value.invocation_id).invocation == e.value
    assert e.service.read(e.admin, e.value.invocation_id).invocation == e.value


@pytest.mark.skipif(
    not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
    reason="exclusive PostgreSQL required",
)
def test_unverified_legacy_work_is_read_only_and_cannot_self_assert_actor(stored):
    e = stored
    app = FastAPI()
    active = [e.owner]

    def safe(_request, operation, write=False):
        try:
            return {"result": operation(active[0])}
        except ConversationError as error:
            return JSONResponse(
                status_code=error.status, content={"reasonCode": error.reason}
            )

    install(app, e.records, safe)
    client = TestClient(app)
    path = "/api/workbench/v1/conversations/" + e.chat + "/journey"
    state = {"phase": "UNDERSTAND", "question": "Historical unbound protocol2 question"}
    reply = client.post(path, json={"expectedVersion": 0, "state": state})
    assert (
        reply.status_code == 200
        and reply.json()["result"]["currentWork"]["canContinue"] is False
    )
    for actor in [e.owner, e.admin]:
        active[0] = actor
        view = client.get(path).json()["result"]
        assert view["state"] == state and view["currentWork"]["originator"] is None
        assert view["currentWork"]["canContinue"] is False
        assert (
            client.post(
                path, json={"expectedVersion": 1, "state": {"userMessageId": e.mid}}
            ).status_code
            == 403
        )


@pytest.mark.skipif(
    not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
    reason="exclusive PostgreSQL required",
)
def test_normal_goal_journal_uses_real_root_message_and_preserves_owner_gate(stored):
    from agent_console import conversation_goal_api as api
    from agent_console import conversation_goal_slots as goals

    e = stored
    app = FastAPI()
    active = [e.owner]

    def safe(_request, operation, write=False):
        try:
            return {"result": operation(active[0])}
        except ConversationError as error:
            return JSONResponse(
                status_code=error.status, content={"reasonCode": error.reason}
            )

    with e.records.connect() as c:
        goals.migrate(c)
    chat = e.records.create(
        e.owner,
        {
            "idempotencyKey": "new-goal-chat",
            "title": "Normal owner goal",
        },
    )["conversation_id"]
    message = e.records.mutate(
        e.owner,
        chat,
        {
            "idempotencyKey": "new-root",
            "expectedVersion": 0,
            "content": "A real new goal after support installation",
            "focusLinkId": None,
        },
        "message",
    )["identity"]
    with e.records.connect() as c:
        head = e.records.head(e.owner, chat)["conversation"]["version"]
        goal = goals.create(
            c,
            e.records,
            e.owner,
            chat,
            goals.CreateGoal(
                commandId="real-goal-origin",
                messageId=message,
                expectedConversationVersion=head,
            ),
        )
    api.install(app, e.records, safe)
    client = TestClient(app)
    path = (
        "/api/workbench/v1/conversations/"
        + chat
        + "/goals/"
        + goal["goalId"]
        + "/journey"
    )
    initial = client.get(path)
    assert initial.status_code == 200
    assert initial.json()["result"]["currentWork"]["canContinue"] is True
    state = {"phase": "UNDERSTAND", "key": "actual-goal"}
    result = client.post(path, json={"expectedVersion": 0, "state": state})
    assert result.status_code == 200
    assert result.json()["result"]["currentWork"]["originator"] == {
        "principalId": e.owner.principal_id,
    }
    active[0] = e.admin
    denied = client.get(path)
    assert denied.status_code == 409
    assert denied.json()["reasonCode"] == "CONVERSATION_GOAL_NOT_AVAILABLE"
    assert (
        client.post(
            path,
            json={
                "expectedVersion": 1,
                "state": {
                    "phase": "CREATE",
                    "currentWork": {"canContinue": True},
                },
            },
        ).status_code
        == 409
    )
    active[0] = e.owner
    read = client.get(path).json()["result"]
    assert read["version"] == 1 and read["state"] == state
