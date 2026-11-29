"""Real source projection with exact READ boundary; no DB/provider/clock sleep."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console import conversation_sources
from agent_console.authority_contracts import AuthorityError
from agent_console.catalogue_dialogue_input import DialogueMetadataPort
from agent_console.catalogue_dialogue_protocol import (
    REVISION,
    WIRE,
    DialoguePurposePolicy,
)
from agent_console.conversation_catalogue_input import identity
from agent_console.private_conversation import digest
from test_conversation_source_reads import readable_source  # noqa: F401


def source_reader(read):
    def read_owned(c, scope, work, kind, ref):
        assert work is None
        return read(c, scope, kind, ref)

    return read_owned


@pytest.fixture
def scan(readable_source, monkeypatch):  # noqa: F811
    f = readable_source
    f.allowed.add("human:ordinary")
    f.call.operation = "READ_OWNED_CONVERSATION_SOURCES"
    rows = [
        dict(identity="knowledge:039-sales", revision="r1", digest="a" * 64),
        dict(identity="knowledge:a009-handover", revision="r1", digest="b" * 64),
        dict(identity="knowledge:water", revision="r1", digest="c" * 64),
    ]
    counter = {"time": 0.0}
    limits = []

    def identities(c, scope, kind, limit=200):
        assert c is f.call.connection and kind == "KNOWLEDGE"
        limits.append(limit)
        return rows[:limit]

    def read(c, scope, kind, ref, **kwargs):
        assert c is f.call.connection and kind == "KNOWLEDGE"
        f.loaded.append(ref)
        counter["time"] += (
            1.0  # Each permitted row alone exceeds the old whole-scan budget.
        )
        return deepcopy(f.content), ref.resource_id

    monkeypatch.setattr(conversation_sources, "identities", identities)
    monkeypatch.setattr(
        conversation_sources, "read_owned_published", source_reader(read)
    )
    monkeypatch.setattr(conversation_sources.time, "monotonic", lambda: counter["time"])
    return NS(f=f, rows=rows, time=counter, limits=limits, read=read)


def forbidden(*args, **kwargs):
    raise AssertionError("METADATA_MUST_NOT_SCAN_MEMBER_CAPABILITIES")


def metadata(scan, monkeypatch):
    import agent_console.question_member_capabilities as capabilities

    monkeypatch.setattr(capabilities, "observe", forbidden)
    monkeypatch.setattr(conversation_sources, "source_scope_observation", forbidden)
    observation = {"registeredSchemaScan": True}
    result = conversation_sources.sources(
        scan.f.automation,
        scan.f.call,
        catalogue_limit=65,
        catalogue_observation=observation,
    )
    return result, observation


def port(scan, monkeypatch, **policykw):
    import agent_console.catalogue_dialogue_input as module

    f = scan.f
    now = datetime(2026, 11, 29, tzinfo=UTC)
    user = dict(
        messageId="message",
        text="Please check the materials.",
        createdAt=now.isoformat(),
    )
    proof = dict(
        journalVersion=3,
        dialogueDigest="d" * 64,
        prior=None,
        userMessageIds=["message"],
        userMessageDigest=digest(user),
    )

    @contextmanager
    def connect():
        yield f.call.connection

    executed = []

    class Connection:
        def execute(self, sql, args=()):
            assert sql.startswith("SELECT set_config")
            executed.append((sql, args))

    f.call.connection = Connection()
    records = NS(connect=connect)
    service = NS(
        profile=NS(
            adapter_revision=REVISION,
            output_schema_version=WIRE,
            profile_revision_id="dialogue",
            profile_digest="f" * 64,
        )
    )
    policy = DialoguePurposePolicy(
        enabled=True,
        subject="human:ordinary",
        tenant="tenant",
        domain="domain",
        profile_revision="dialogue",
        profile_digest="f" * 64,
        authorization_reference_digest="e" * 64,
        expires_at=now + timedelta(hours=1),
        **policykw,
    )
    reader = NS(prepare=lambda *a: ({"input": {}, "contextDigest": "b" * 64}, proof))
    access = NS(
        automation=f.automation,
        records=records,
        execute=lambda ctx, chat, handler: handler(f.call),
    )
    actual = DialogueMetadataPort(access, policy, service, reader, clock=lambda: now)
    checks = []
    actual.recheck_context = lambda call, p: checks.append(p)
    monkeypatch.setattr(module, "human", lambda *a: user)
    return actual, checks, executed


def test_metadata_scan_keeps_all_exact_reads_without_member_work(scan, monkeypatch):
    result, observation = metadata(scan, monkeypatch)
    assert [x["source"]["resource_id"] for x in result] == [
        x["identity"] for x in scan.rows
    ]
    assert len(scan.f.calls) == len(scan.rows) == len(scan.f.loaded)
    assert all(c[1:3] == ("KNOWLEDGE", "READ_RESOURCE") for c in scan.f.calls)
    assert observation == dict(
        registeredSchemaScan=True, scanComplete=True, scanLimitReached=False
    )
    assert all("assessment" not in x and "businessEligibility" not in x for x in result)


def test_dialogue_per_sql_timeout_does_not_cut_whole_scan_after_first_row(
    scan, monkeypatch
):
    metadata(scan, monkeypatch)
    scan.f.calls.clear()
    scan.f.loaded.clear()
    scan.time["time"] = 0
    actual, checks, sql = port(scan, monkeypatch, statement_timeout_ms=250)
    result = actual.prepare(scan.f.call.context, "chat", "message")
    assert scan.time["time"] == 3.0 and len(result.frame["candidates"]) == 3
    assert result.frame["complete"] is True and result.frame["truncated"] is False
    assert len(scan.f.calls) == 3 and len(checks) == 2
    assert sql == [("SELECT set_config('statement_timeout', %s, true)", ("250",))]
    assert scan.limits[-1] == 65
    assert result.frame["binding"] == identity(
        scan.f.call.context, "chat", "message", 3
    )


def test_exact_deny_and_later_revoke_do_not_read_or_disclose_source(scan, monkeypatch):
    original = scan.f.call.authority.require

    def deny(principal, owner, action, resource):
        if "knowledge:a009-handover" in resource:
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")
        return original(principal, owner, action, resource)

    scan.f.call.authority.require = deny
    result, obs = metadata(scan, monkeypatch)
    assert len(result) == 2 and all(
        x.resource_id != "knowledge:a009-handover" for x in scan.f.loaded
    )
    assert obs["scanComplete"] is False
    scan.f.allowed.clear()
    scan.f.loaded.clear()
    result, obs = metadata(scan, monkeypatch)
    assert result == [] and scan.f.loaded == [] and obs["scanComplete"] is False


def test_non_json_and_non_synthetic_never_enter_registered_frame(scan, monkeypatch):
    import json

    scan.f.content["documents"][0]["chunks"][0]["content"] = "ordinary prose"
    result, _obs = metadata(scan, monkeypatch)
    assert result == []
    raw = {
        "schemaVersion": "document-review-source.v1",
        "synthetic": False,
        "title": "Do not reveal",
    }
    scan.f.content["documents"][0]["chunks"][0]["content"] = json.dumps(raw)
    result, _obs = metadata(scan, monkeypatch)
    assert result == []


def test_explicit_legacy_deadline_still_reports_partial(scan):
    obs = {}
    assert (
        conversation_sources.sources(
            scan.f.automation,
            scan.f.call,
            catalogue_deadline=0,
            catalogue_observation=obs,
        )
        == []
    )
    assert obs["scanComplete"] is False and obs["scanLimitReached"] is True


def test_row_bound_partial_preserves_candidates_and_never_claims_absence(
    scan, monkeypatch
):
    metadata(scan, monkeypatch)
    scan.rows[:] = [
        dict(identity=f"knowledge:{i}", revision="r1", digest="a" * 64)
        for i in range(10)
    ]
    actual, _, _ = port(scan, monkeypatch, maximum_scan_rows=8)
    frame = actual.prepare(scan.f.call.context, "chat", "message").frame
    assert scan.limits[-1] == 9 and len(frame["candidates"]) == 8
    assert frame["complete"] is False and frame["truncated"] is True
    assert frame["status"] == "AVAILABLE" and frame["candidates"]


def test_actual_sql_timeout_is_unavailable_not_empty_catalogue(scan, monkeypatch):
    import psycopg

    metadata(scan, monkeypatch)
    actual, _, _ = port(scan, monkeypatch)

    def timeout(*a, **kw):
        raise psycopg.errors.QueryCanceled("synthetic no secret")

    monkeypatch.setattr(
        conversation_sources, "read_owned_published", source_reader(timeout)
    )
    frame = actual.prepare(scan.f.call.context, "chat", "message").frame
    assert frame["status"] == "UNAVAILABLE" and frame["complete"] is False
    assert frame["candidates"] == []


def test_non_catalogue_retains_scope_and_member_observation_and_label(
    scan, monkeypatch
):
    import agent_console.question_member_capabilities as capabilities

    seen = []

    def scope(*args):
        seen.append("scope")
        return {"state": "SOURCE_SCOPE_MATCHED", "executionReady": False}, "scope"

    def observe(*args, **kwargs):
        assert kwargs["observation_scope"] == "scope"
        seen.append("member")
        return {"state": "NOT_CONFIGURED", "operations": []}

    monkeypatch.setattr(conversation_sources, "source_scope_observation", scope)
    monkeypatch.setattr(capabilities, "observe", observe)
    ordinary = conversation_sources.sources(scan.f.automation, scan.f.call)
    assert seen == ["scope", "member"] * 3
    assert all(
        x["assessment"]["executionReady"] is False
        and x["businessEligibility"]["state"] == "SOURCE_SCOPE_MATCHED"
        for x in ordinary
    )
    exact, _ = metadata(scan, monkeypatch)
    assert [x["label"] for x in ordinary] == [x["label"] for x in exact]


def test_candidate_cap_remains_explicit_partial_after_full_metadata_scan(
    scan, monkeypatch
):
    metadata(scan, monkeypatch)
    actual, _, _ = port(scan, monkeypatch, maximum_candidates=2)
    frame = actual.prepare(scan.f.call.context, "chat", "message").frame
    assert (
        len(frame["candidates"]) == 2
        and frame["truncated"] is True
        and frame["complete"] is False
    )
    assert (
        len(scan.f.loaded) == 6
    )  # Three initial metadata rows, then all three current exact rows.


def test_unpublished_exact_source_is_not_projected(scan, monkeypatch):
    from agent_console.plan_suggestion_domain import PlanningError

    def read(c, scope, kind, ref, **kwargs):
        if ref.resource_id == "knowledge:a009-handover":
            raise PlanningError("CANDIDATE_VERSION_UNAVAILABLE")
        return scan.read(c, scope, kind, ref, **kwargs)

    monkeypatch.setattr(
        conversation_sources, "read_owned_published", source_reader(read)
    )
    result, observation = metadata(scan, monkeypatch)
    assert all(x["source"]["resource_id"] != "knowledge:a009-handover" for x in result)
    assert observation["scanComplete"] is False
