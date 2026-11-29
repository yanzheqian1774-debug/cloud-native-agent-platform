"""Optional Goal schema is absent or fully validated; never partially ignored."""

from types import SimpleNamespace as NS

import pytest
from agent_console import conversation_goal_selection as selection
from agent_console.private_conversation import ConversationError

NAMES = (
    "schema_migrations",
    "slots",
    "journals",
    "messages",
    "claimed_messages",
    "result_adoptions",
)
CTX = NS(scope=NS(tenant_id="tenant", security_domain="domain"))


class Rows:
    def __init__(self, present=(), claim=None):
        self.present = set(present)
        self.claim = claim
        self.queries = []

    def execute(self, sql, args=None):
        self.queries.append((sql, args))
        assert sql.startswith("SELECT")
        if "to_regclass" in sql:
            self.row = {
                "t": args[0] if args[0].split(".")[-1] in self.present else None
            }
        else:
            assert "FROM conversation_goals.claimed_messages" in sql
            assert args == ("tenant", "domain", "chat", "message")
            self.row = self.claim
        return self

    def fetchone(self):
        return self.row


def test_legacy_whole_schema_absent_does_not_query_nonexistent_table(monkeypatch):
    c = Rows()
    monkeypatch.setattr(
        selection.goals,
        "require_schema",
        lambda c: pytest.fail("must not validate absent optional schema"),
    )
    assert selection.message_is_unclaimed(c, CTX, "chat", "message")
    assert len(c.queries) == 6 and all("to_regclass" in q for q, _ in c.queries)


def test_explicit_goal_cannot_fall_back_to_legacy():
    with pytest.raises(ConversationError, match="CONVERSATION_GOALS_UNAVAILABLE"):
        selection.message_is_unclaimed(Rows(), CTX, "chat", "message", goal_id="goal")


@pytest.mark.parametrize("present", [(name,) for name in NAMES])
def test_partial_schema_never_becomes_unclaimed(present):
    c = Rows(present)
    with pytest.raises(ConversationError, match="CONVERSATION_GOALS_UNAVAILABLE"):
        selection.message_is_unclaimed(c, CTX, "chat", "message")
    assert all("to_regclass" in q for q, _ in c.queries)


@pytest.mark.parametrize(
    "claim,expected", [(None, True), ({"originalClaim": True}, False)]
)
def test_installed_schema_requires_original_validator_then_exact_claim(
    monkeypatch, claim, expected
):
    c = Rows(NAMES, claim)
    seen = []
    monkeypatch.setattr(
        selection.goals, "require_schema", lambda connection: seen.append(connection)
    )
    assert selection.message_is_unclaimed(c, CTX, "chat", "message") is expected
    assert seen == [c] and len(c.queries) == 7


def test_invalid_installed_schema_never_queries_claim(monkeypatch):
    c = Rows(NAMES)

    def invalid(connection):
        raise ConversationError("CONVERSATION_GOALS_SCHEMA_INVALID", 409)

    monkeypatch.setattr(selection.goals, "require_schema", invalid)
    with pytest.raises(ConversationError, match="CONVERSATION_GOALS_SCHEMA_INVALID"):
        selection.message_is_unclaimed(c, CTX, "chat", "message")
    assert len(c.queries) == 6


def test_v6_recheck_uses_legacy_no_goal_compatibility_without_goal_sql():
    from datetime import UTC, datetime, timedelta

    from agent_console.catalogue_multisource_context import MultisourceContextReader
    from agent_console.catalogue_multisource_owner import MultisourceFrameOwner
    from agent_console.catalogue_multisource_protocol import (
        REVISION,
        WIRE,
        MultisourcePurposePolicy,
    )

    now = datetime.now(UTC)
    ctx = NS(principal_id="actor", scope=CTX.scope)
    user = {
        "messageId": "message",
        "text": "Please review the available handover material.",
        "createdAt": now.isoformat(),
    }
    journal = {
        "version": 1,
        "state": {"phase": "UNDERSTAND", "pending": "understanding"},
    }
    proof = MultisourceContextReader._proof(
        ctx,
        "chat",
        "message",
        None,
        journal,
        user,
        root="message",
        prior=None,
        selection=None,
        messages=[user],
    )

    class LegacyRows(Rows):
        def execute(self, sql, args=None):
            if "SELECT author_id" in sql:
                self.row = {"author_id": "actor"}
            elif "to_regclass('conversation_goals.messages')" in sql:
                self.row = {"t": None}
            elif "SELECT version,state" in sql:
                self.row = journal
            elif "SELECT m.content" in sql:
                self.row = {"content": user["text"], "created_at": now}
            else:
                return super().execute(sql, args)
            self.queries.append((sql, args))
            return self

    c = LegacyRows()
    records = NS(
        scope=lambda ctx: ("tenant", "domain"),
        owned=lambda *a, **kw: {"owner_id": "actor", "archived_at": None},
    )
    policy = MultisourcePurposePolicy(
        True,
        "actor",
        "tenant",
        "domain",
        "profile",
        "1" * 64,
        "2" * 64,
        now + timedelta(hours=1),
    )
    service = NS(
        profile=NS(
            adapter_revision=REVISION,
            output_schema_version=WIRE,
            profile_revision_id="profile",
            profile_digest="1" * 64,
        )
    )
    owner = MultisourceFrameOwner(
        NS(records=records), policy, service, clock=lambda: now
    )
    owner._recheck_context(NS(context=ctx, connection=c), proof, check_unclaimed=True)
    assert all("FROM conversation_goals." not in q for q, _ in c.queries)
