# ruff: noqa: RUF001 -- Actual Chinese conversation fragments.
"""Real canonical facts/Goal helpers; prior READ boundary uses existing fixture."""

import copy
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_dialogue_context import (
    DialogueContextReader,
    validate_proof,
)
from agent_console.conversation_actions import reference
from agent_console.draft_assistance import (
    DraftAssistanceError,
    DraftInvocationState,
    DraftResponse,
    DraftResultKind,
)
from agent_console.draft_assistance_api import _payload
from test_catalogue_derived_read import guarded  # noqa: F401
from test_catalogue_invocation_provenance import saved  # noqa: F401
from test_conversation_catalogue_input import owner  # noqa: F401
from test_conversation_source_reads import readable_source  # noqa: F401


@pytest.fixture
def conversation(guarded):  # noqa: F811
    g = guarded
    db = NS(
        value=replace(g.value, result_kind=DraftResultKind.NEEDS_DATA),
        changed=False,
        journal={
            "version": 4,
            "state": {
                "phase": "CLARIFY",
                "key": "original-goal",
                "draft": {"invocationId": g.value.invocation_id},
            },
        },
    )
    g.service._read_receipt = lambda *a: DraftResponse(db.value)
    g.service.repository.get_context_head = lambda *a: db.value
    source = reference("DRAFT", _payload(DraftResponse(db.value))["result"])
    db.fact = {
        "assistantResponse": True,
        "state": "SUCCEEDED",
        "source": source,
        "userMessageId": "message",
        "requestKey": "original",
        "invokedBy": g.e.owner.context.principal_id,
        "response": dict(
            resultKind="NEEDS_DATA",
            answer=None,
            dataNeeds=["请确认本次核对期间。"],
            clarificationQuestion=None,
            draft=None,
            understanding=None,
            conversationRoute=db.value.conversation_route,
        ),
    }
    texts = {"message": "交接材料帮我看看。", "followup": "不是这份，先看上个月。"}
    stamp = datetime(2026, 11, 28, tzinfo=UTC)

    class C:
        def execute(self, sql, args=()):
            row = None
            rows = []
            if "to_regclass" in sql:
                row = {"t": None}
            elif "SELECT author_id FROM private_conversation.messages" in sql:
                row = {"author_id": g.e.owner.context.principal_id}
            elif "SELECT version,state FROM private_conversation.journeys" in sql:
                row = db.journal
            elif "SELECT m.content,m.message_id" in sql:
                mid = args[-2]
                row = dict(content=texts[mid], message_id=mid, created_at=stamp)
            elif (
                "SELECT message_id,facts FROM private_conversation.message_facts" in sql
            ):
                rows = [{"message_id": "assistant-original", "facts": db.fact}]
            elif "context_call_requests" in sql:
                row = dict(
                    tenant_id=g.e.owner.context.scope.tenant_id,
                    security_domain=g.e.owner.context.scope.security_domain,
                    context_id=db.value.context_id,
                    subject_id=g.e.owner.context.principal_id,
                    record=dict(
                        conversation_id="chat", first_user_message_id="message"
                    ),
                )
            elif "SELECT 1 FROM draft_assistance" in sql:
                pass
            else:
                pytest.fail("unexpected canonical-read SQL " + sql)
            return NS(
                fetchone=lambda: copy.deepcopy(row),
                fetchall=lambda: copy.deepcopy(rows),
            )

    c = C()
    g.e.owner.f.call.connection = c
    records = g.e.owner.access.records
    records.owned = lambda *a, **k: dict(
        owner_id=g.e.owner.context.principal_id, archived_at=None
    )
    records.scope = lambda ctx: (ctx.scope.tenant_id, ctx.scope.security_domain)

    @contextmanager
    def connect():
        yield c

    records.connect = connect
    reader = DialogueContextReader(
        records,
        lambda *a: g.service,
        allowed_profiles=[g.service.profile.profile_revision_id],
    )
    return NS(g=g, db=db, texts=texts, reader=reader, context=g.e.owner.context)


def test_same_goal_current_user_and_real_question_never_become_fabricated_confirmation(
    conversation,
):
    e = conversation
    snap, proof = e.reader.prepare(e.context, "chat", "followup")
    validate_proof(proof, e.context)
    assert snap["target"]["kind"] == "UNDERSTANDING"
    assert snap["input"]["currentQuestion"] == "请确认本次核对期间。"
    assert snap["input"]["goal"] == e.texts["message"]
    assert snap["input"]["serverUserMessages"] == [
        {"id": "server-message:message", "text": e.texts["message"]}
    ]
    assert (
        snap["input"]["priorUnderstanding"]["kind"]
        == "SERVER_CANONICAL_PRIOR_MODEL_OBSERVATION"
    )
    assert (
        proof["userMessageIds"] == ["message", "followup"]
        and proof["rootMessageId"] == "message"
    )
    assert proof["priorDrafts"] == [proof["prior"]] and proof["priorInputs"]
    assert not any(key in str(proof) for key in ("交接材料", "上个月", "请确认"))
    assert e.reader.reconstruct(e.context, proof) == snap


def test_new_legal_turn_may_start_from_ready_without_fabricating_a_pending_question(
    conversation,
):
    e = conversation
    e.db.value = replace(e.db.value, result_kind=DraftResultKind.DRAFT_READY)
    e.db.fact["response"].update(
        resultKind="DRAFT_READY",
        dataNeeds=[],
        draft={"title": "核对", "description": "核对说明"},
    )
    snap, proof = e.reader.prepare(e.context, "chat", "followup")
    assert snap["input"]["currentQuestion"] is None
    assert snap["target"]["kind"] == "UNSTARTED_GOAL"
    assert proof["prior"]["invocationId"] == e.db.value.invocation_id


@pytest.mark.parametrize(
    "fault",
    [
        "unknown",
        "problem",
        "run",
        "pending_execution",
        "wrong_fact",
        "wrong_user",
        "unreadable",
        "wrong_kind",
    ],
)
def test_unknown_existing_work_or_wrong_canonical_origin_is_not_rebound(
    conversation, fault
):
    e = conversation
    if fault == "unknown":
        e.db.value = replace(e.db.value, state=DraftInvocationState.OUTCOME_UNKNOWN)
    elif fault == "problem":
        e.db.journal["state"]["problem"] = {"business_problem_id": "actual"}
    elif fault == "run":
        e.db.journal["state"]["execution"] = {"run_id": "actual"}
    elif fault == "pending_execution":
        e.db.journal["state"]["pending"] = "execution"
    elif fault == "wrong_fact":
        e.db.fact["source"]["invocationId"] = "other"
    elif fault == "wrong_user":
        e.db.fact["userMessageId"] = "other"
    elif fault == "unreadable":
        e.g.e.owner.f.allowed.clear()
    else:
        e.db.fact["response"]["resultKind"] = "DIRECT_ANSWER"
    with pytest.raises((DraftAssistanceError, ValueError)):
        e.reader.prepare(e.context, "chat", "followup")
    assert e.db.fact.get("assistantResponse") is True


def test_pending_restore_does_not_take_current_journal_or_new_directory(conversation):
    e = conversation
    snap, proof = e.reader.prepare(e.context, "chat", "followup")
    e.db.journal = {"version": 5, "state": {"phase": "CREATE", "key": "different"}}
    with pytest.raises(DraftAssistanceError, match="JOURNAL_CHANGED"):
        e.reader.reconstruct(e.context, proof)
    # Historical exact read uses original provenance, not a generation admission.
    assert e.reader.reconstruct(e.context, proof, read_only=True) == snap


def test_source_withdrawal_masks_prior_derived_context_without_deleting_fact(
    conversation,
):
    e = conversation
    _, proof = e.reader.prepare(e.context, "chat", "followup")
    before = copy.deepcopy(e.db.fact)
    e.g.e.owner.f.allowed.clear()
    with pytest.raises(DraftAssistanceError, match="SOURCE_NOT_READABLE"):
        e.reader.reconstruct(e.context, proof, read_only=True)
    assert e.db.fact == before


def test_direct_answer_prior_retains_canonical_qa_without_a_task_or_fake_question(
    conversation,
):
    e = conversation
    e.db.value = replace(e.db.value, result_kind=DraftResultKind.DIRECT_ANSWER)
    e.db.fact["response"].update(
        resultKind="DIRECT_ANSWER", answer="审批是对业务事项作决定。", dataNeeds=[]
    )
    e.texts.update(message="审批是什么意思？", followup="那审核呢？")
    snap, proof = e.reader.prepare(e.context, "chat", "followup")
    assert proof["goalId"] is None and proof["rootMessageId"] == "message"
    assert snap["input"]["goal"] is None
    assert snap["input"]["stage"] == "CONVERSATION_CONTINUATION"
    assert snap["target"]["kind"] == "CONVERSATION_CONTEXT"
    assert snap["input"]["currentQuestion"] is None
    assert snap["input"]["priorUnderstanding"]["answer"] == "审批是对业务事项作决定。"
    assert e.reader.reconstruct(e.context, proof) == snap
    e.g.e.owner.f.allowed.clear()
    with pytest.raises(DraftAssistanceError, match="SOURCE_NOT_READABLE"):
        e.reader.prepare(e.context, "chat", "followup")
