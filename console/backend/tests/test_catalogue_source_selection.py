"""Pure selection owner + original receipt insertion, no DB/provider/server."""

import copy
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.catalogue_source_selection import (
    VERSION,
    CatalogueSourceSelection,
    stored_selection,
)
from agent_console.conversation_actions import ConversationActions
from agent_console.draft_assistance import (
    DraftAssistanceError,
    DraftInvocationState,
    DraftResponse,
    DraftResultKind,
)
from agent_console.private_conversation import digest
from test_catalogue_invocation_provenance import saved  # noqa: F401
from test_conversation_catalogue_input import owner  # noqa: F401
from test_conversation_source_reads import readable_source  # noqa: F401


@pytest.fixture
def selection(saved, monkeypatch):  # noqa: F811
    from agent_console import catalogue_source_selection as mod
    from agent_console import draft_assistance_postgres

    e = saved
    frame = copy.deepcopy(e.binding.frame)
    second = copy.deepcopy(frame["candidates"][0])
    second["source"]["revision_id"] = "2"
    second["token"] = "b" * 64
    frame["candidates"].append(second)
    value = replace(
        e.recorded,
        state=DraftInvocationState.SUCCEEDED,
        result_kind=DraftResultKind.DRAFT_READY,
        snapshot=NS(adapter_revision="v5-catalogue-understanding"),
        conversation_route={"candidateFrameDigest": frame["frameDigest"]},
    )
    md = copy.deepcopy(value.conversation_context)
    md["catalogueInputProvenance"]["candidates"].append(
        {
            k: second[k]
            for k in ("source", "sourceContentDigest", "sourceSchema", "token")
        }
    )
    value = replace(value, conversation_context=md)
    binding = replace(e.binding, frame=frame)
    # Core restore and signed frame reconstruction have their own exact tests.
    monkeypatch.setattr(mod, "restore", lambda *a, **k: binding)
    db = NS(
        rows={},
        unknown=False,
        bound=False,
        value=value,
        journal={
            "version": 4,
            "state": {
                "phase": "CREATE",
                "key": "original",
                "draft": {"invocationId": value.invocation_id, "inputSource": None},
            },
        },
    )
    chat = {
        "conversation_id": "chat",
        "owner_id": e.owner.context.principal_id,
        "archived_at": None,
        "version": 10,
    }

    class C:
        def execute(self, sql, args=()):
            result = None
            if "to_regclass" in sql:
                result = {"t": None}
            elif "SELECT author_id FROM private_conversation.messages" in sql:
                result = {"author_id": e.owner.context.principal_id}
            elif "SELECT version,state FROM private_conversation.journeys" in sql:
                result = db.journal
            elif "SELECT m.request_digest" in sql or "SELECT f.facts" in sql:
                result = db.rows.get(args[-1])
            elif "context_call_requests" in sql:
                result = dict(
                    tenant_id="tenant",
                    security_domain="domain",
                    context_id=value.context_id,
                )
            elif sql.startswith("SELECT 1 FROM draft_assistance"):
                result = {"exists": True} if db.unknown else None
            elif sql.startswith(
                "SELECT 1 FROM authorization_admin.context_call_objects"
            ):
                result = {"exists": True} if db.bound else None
            elif sql.startswith("INSERT INTO private_conversation.messages"):
                db.pending = dict(
                    request_digest=args[-1], message_id=args[3], key=args[-2]
                )
            elif sql.startswith("INSERT INTO private_conversation.message_facts"):
                assert args[-2] == "OWNER_RECEIPT"
                db.pending["facts"] = args[-1].obj
                db.rows[db.pending["key"]] = db.pending.copy()
            elif sql.startswith("UPDATE private_conversation.journeys"):
                assert args[-1] == db.journal["version"]
                db.journal = dict(version=db.journal["version"] + 1, state=args[0].obj)
                result = dict(version=db.journal["version"])
            elif (
                sql.startswith("UPDATE private_conversation.conversations")
                or "pg_advisory_xact_lock" in sql
            ):
                pass
            else:
                pytest.fail("unexpected fixture SQL: " + sql)
            return NS(fetchone=lambda: copy.deepcopy(result))

    monkeypatch.setattr(
        draft_assistance_postgres.PostgresDraftAssistanceRepository,
        "_latest",
        lambda *a: db.value,
    )
    c = C()
    e.owner.f.call.connection = c
    records = e.owner.access.records
    records.owned = lambda *a, **k: chat
    records.scope = lambda ctx: (ctx.scope.tenant_id, ctx.scope.security_domain)

    @contextmanager
    def connect():
        yield c

    records.connect = connect
    service = NS(
        read=lambda *a: DraftResponse(db.value), profile=e.owner.service.profile
    )
    e.owner.port.service = service
    op = CatalogueSourceSelection(
        e.owner.port, ConversationActions(records, lambda *a: None, None)
    )
    command = dict(
        version=VERSION,
        requestKey="pick",
        invocationId=value.invocation_id,
        expectedInvocationVersion=value.aggregate_version,
        frameDigest=frame["frameDigest"],
        candidateToken=frame["candidates"][0]["token"],
        expectedJournalVersion=4,
        expectedGoalId=None,
        expectedPreviousSelectionDigest=None,
    )
    return NS(e=e, op=op, db=db, c=c, command=command, frame=frame)


def test_select_correct_and_replay_preserve_model_input_and_old_facts(selection):
    s = selection
    first = s.op.apply(s.e.owner.context, "chat", "message", s.command)
    assert first["journal"]["version"] == 5
    assert first["selection"]["modelInputSource"] is None
    assert (
        first["selection"]["modelEvidence"]
        == "AS_SENT_CATALOGUE_METADATA_NOT_SOURCE_BODY"
    )
    assert (
        s.db.value.input_source is None
        and s.db.journal["state"]["draft"]["inputSource"] is None
    )
    assert s.op.apply(s.e.owner.context, "chat", "message", s.command)["replayed"]
    second = {
        **s.command,
        "requestKey": "correct",
        "expectedJournalVersion": 5,
        "expectedPreviousSelectionDigest": first["recordDigest"],
        "candidateToken": s.frame["candidates"][1]["token"],
    }
    changed = s.op.apply(s.e.owner.context, "chat", "message", second)
    assert changed["journal"]["version"] == 6 and len(s.db.rows) == 2
    assert changed["selection"]["previousSelectionDigest"] == first["recordDigest"]
    assert (
        changed["selection"]["selectedBusinessSource"]["source"]["revision_id"] == "2"
    )
    assert (
        s.db.rows["catalogue-selection:pick"]["facts"]["catalogueSelection"]
        == first["selection"]
    )
    assert (
        stored_selection(
            s.c,
            s.e.owner.context,
            s.db.value,
            s.db.journal["state"]["catalogueSelection"],
        )
        == changed["selection"]
    )


@pytest.mark.parametrize(
    "fault",
    [
        "journal",
        "goal",
        "token",
        "frame",
        "previous",
        "bound",
        "unknown",
        "pending",
        "revoke",
        "purpose",
        "result",
        "actor",
    ],
)
def test_refuse_wrong_binding_or_unknown_before_any_write(selection, fault):
    s = selection
    cmd = dict(s.command)
    if fault == "journal":
        cmd["expectedJournalVersion"] += 1
    elif fault == "goal":
        cmd["expectedGoalId"] = "other"
    elif fault == "token":
        cmd["candidateToken"] = "unknown"
    elif fault == "frame":
        cmd["frameDigest"] = "0" * 64
    elif fault == "previous":
        cmd["expectedPreviousSelectionDigest"] = "0" * 64
    elif fault == "bound":
        s.db.bound = True
    elif fault == "unknown":
        s.db.unknown = True
    elif fault == "pending":
        s.db.journal["state"]["pending"] = "execute"
    elif fault == "revoke":
        s.e.owner.f.allowed.clear()
    elif fault == "actor":
        s.e.owner.context.principal_id = "other"
    elif fault == "purpose":
        s.e.owner.port.policy = replace(s.e.owner.port.policy, enabled=False)
    else:
        s.db.value = replace(s.db.value, state=DraftInvocationState.OUTCOME_UNKNOWN)
    with pytest.raises((AuthorityError, DraftAssistanceError)):
        s.op.apply(s.e.owner.context, "chat", "message", cmd)
    assert not s.db.rows and s.db.journal["version"] == 4


def test_forged_browser_journal_is_not_authority(selection):
    s = selection
    first = s.op.apply(s.e.owner.context, "chat", "message", s.command)
    fake = copy.deepcopy(first["selection"])
    fake["selectedBusinessSource"]["source"]["revision_id"] = "evil"
    with pytest.raises(DraftAssistanceError, match="SELECTION_CHANGED"):
        stored_selection(
            s.c,
            s.e.owner.context,
            s.db.value,
            {"recordDigest": digest(fake), "receipt": fake},
        )
