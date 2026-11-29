"""Canonical context identity is not domain authority or a caller actor hint."""

from types import SimpleNamespace as NS

import pytest
from agent_console.conversation_current_work import projection

SCOPE = ("tenant", "domain")


class Connection:
    def __init__(self):
        self.request = {
            "context_id": "context",
            "subject_id": "original",
            "tenant_id": "tenant",
            "security_domain": "domain",
            "conversation_id": "chat",
            "first_user_message_id": "human-message",
        }
        self.value = {
            "scope": list(SCOPE),
            "invocationId": "draft",
            "contextId": "context",
            "initiatingPrincipalId": "original",
            "state": "SUCCEEDED",
            "resultKind": "DRAFT_READY",
        }
        self.creator = None
        self.planner = None
        self.duplicates = False
        self.message_actor = "original"
        self.object_present = True

    def execute(self, sql, params=()):
        assert sql.startswith("SELECT")
        one, many = None, []
        if "to_regclass" in sql:
            one = {"t": params[0]}
        elif "FROM private_conversation.messages" in sql:
            assert params[:3] == (*SCOPE, "chat")
            one = (
                {"author_id": self.message_actor}
                if params[-1] == "human-message"
                else None
            )
        elif "FROM authorization_admin.context_call_objects" in sql:
            assert params == (*SCOPE, "problem")
            if self.object_present:
                many = [
                    {
                        "context_id": "context",
                        "invocation_id": "draft",
                        "subject_id": "original",
                        "record": self.request,
                    }
                ] * (2 if self.duplicates else 1)
        elif "FROM authorization_admin.context_call_requests" in sql:
            assert params == (*SCOPE, "context")
            many = [{"subject_id": "original", "record": self.request}]
        elif "FROM draft_assistance.invocation_versions" in sql:
            assert params == (*SCOPE, "draft")
            one = {"record": self.value}
        elif "creator_receipts" in sql:
            one = {"creator_principal_id": self.creator} if self.creator else None
        elif "workflow_planning.invocations" in sql:
            one = {"actor_id": self.planner}
        else:
            raise AssertionError(sql)
        return NS(fetchone=lambda: one, fetchall=lambda: many)


def read(c, state, actor="original"):
    return projection(
        c,
        NS(scope=lambda _: SCOPE),
        NS(principal_id=actor),
        "chat",
        state,
        chat={"owner_id": "original", "archived_at": None},
    )


def test_real_context_bound_original_work_without_optional_creator_receipt():
    c = Connection()
    state = {
        "problem": {"business_problem_id": "problem"},
        "userMessageId": "human-message",
    }
    assert read(c, state)["canContinue"] is True
    assert read(c, state, "different-reader")["canContinue"] is False
    c.request["expires_at"] = "2000-01-01T00:00:00Z"
    assert read(c, {"draft": {"invocationId": "draft"}})["canContinue"] is True


@pytest.mark.parametrize(
    "fault",
    [
        "context",
        "subject",
        "scope",
        "chat",
        "human",
        "state",
        "kind",
        "invocation",
        "duplicate",
        "metadata",
        "creator",
        "planning",
    ],
)
def test_existing_bad_or_conflicting_original_proof_cannot_fall_back(fault):
    c = Connection()
    state = {
        "problem": {"business_problem_id": "problem"},
        "userMessageId": "human-message",
    }
    if fault == "context":
        c.value["contextId"] = "other"
    elif fault == "subject":
        c.request["subject_id"] = "other"
    elif fault == "scope":
        c.value["scope"] = ["another", "domain"]
    elif fault == "chat":
        c.request["conversation_id"] = "other"
    elif fault == "human":
        c.message_actor = "another"
    elif fault == "state":
        c.value["state"] = "UNKNOWN"
    elif fault == "kind":
        c.value["resultKind"] = "NEEDS_DATA"
    elif fault == "invocation":
        c.value["invocationId"] = "other"
    elif fault == "duplicate":
        c.duplicates = True
    elif fault == "metadata":
        c.value["conversationContext"] = {"conversationId": "another"}
    elif fault == "creator":
        c.creator = "another"
    elif fault == "planning":
        state["planning"] = {"invocation": {"target": {"invocation_id": "plan"}}}
        c.planner = "another"
    if fault not in {"creator", "planning"}:
        c.creator = "original"
    assert read(c, state)["canContinue"] is False


@pytest.mark.parametrize(
    "metadata",
    [
        {"conversationId": "other", "messageId": "human-message"},
        {"conversationId": "chat", "messageId": "unknown"},
        {
            "catalogueInputProvenance": {
                "binding": {"conversation": "other", "message": "human-message"}
            }
        },
    ],
)
def test_legacy_draft_request_and_metadata_must_agree(metadata):
    c = Connection()
    c.value["conversationContext"] = metadata
    assert read(c, {"draft": {"invocationId": "draft"}})["canContinue"] is False
