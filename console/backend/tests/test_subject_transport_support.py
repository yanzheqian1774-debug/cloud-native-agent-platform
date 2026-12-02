"""Actual v6 worker/local TLS per true user turn; no real provider service."""

import json
from types import SimpleNamespace as NS

from agent_console.catalogue_multisource_wire import INTENT_VERSION, prepared_parts
from agent_console.test_subject_identity import TEST_SUBJECTS
from agent_console.workbench_bff import PREFIX, SESSION_COOKIE
from fastapi.testclient import TestClient
from test_local_accounts_postgres import login
from test_openai_responses_draft_adapter import _completed, _ResponsesHandler
from test_structured_understanding_wire import draft


def response_for(bound, message, utterance):
    value = draft()
    value.update(
        kind="DIRECT_ANSWER",
        intent="ANSWER",
        understanding=[],
        title=None,
        description=None,
        answer="A source-independent synthetic explanation.",
        relation="INDEPENDENT",
        currentQuestionToken=None,
    )
    return dict(
        result=value,
        candidateSuggestions=[],
        candidateComparisons=[],
        sourceDecision=dict(
            version=INTENT_VERSION,
            intent="NONE",
            token=None,
            frameDigest=bound.frame["frameDigest"],
            dialogueDigest=bound.dialogue["dialogueDigest"],
            userMessageDigest=bound.dialogue["userMessageDigest"],
            evidence=[],
            relevance="UNDETERMINED",
            metadataEvidence=[],
            criticalUnknowns=[],
            selectionReason="",
        ),
    )


def response_for_request(payload, message, utterance):
    """The local provider answers the transmitted frame, not an earlier read.

    Discovery may legitimately change between the helper's authorization/read
    preparation and the cold application's real request. Decoder bindings remain
    strict; this synthetic provider only sees the same input a real model sees.
    """
    format_name = payload["text"]["format"]["name"]
    if format_name == "catalogue_dialogue_v5":
        from agent_console.catalogue_dialogue_wire import (
            prepared_parts as legacy_prepared_parts,
        )

        _, frame, base = legacy_prepared_parts(json.dumps(payload).encode())
    else:
        assert format_name == "catalogue_multisource_v6"
        _, frame, base = prepared_parts(json.dumps(payload).encode())
    snapshot = json.loads(base["input"][-1]["content"][0]["text"])
    bound = NS(
        frame=frame,
        dialogue={
            "dialogueDigest": snapshot["dialogueDigest"],
            "userMessageDigest": snapshot["dialogueUserMessageDigest"],
        },
    )
    result = response_for(bound, message, utterance)
    if format_name == "catalogue_dialogue_v5":
        result.pop("candidateComparisons")
        result["sourceDecision"]["version"] = (
            "catalogue-source-intent.v2-business-inference"
        )
    response = _completed(result)
    response["model"] = "gpt-6.1-sol"
    return response


def exercise_three_subject_bff(e, group, app, sessions, tmp):
    identities = {}
    with TestClient(app, base_url="https://testserver") as client:
        for principal, account in TEST_SUBJECTS.items():
            secret = login(sessions, account.removeprefix("local-account:"))
            session, context = sessions.authenticate_session(secret.value)
            headers = {
                "origin": "https://testserver",
                "x-csrf-token": sessions.issue_csrf(session),
            }
            client.cookies.set(SESSION_COOKIE, secret.value)
            made = client.post(
                PREFIX + "/conversations",
                json=dict(
                    title="Own synthetic conversation", idempotencyKey="own-three"
                ),
                headers=headers,
            )
            assert made.status_code == 200, made.text
            chat = made.json()["result"]["conversation_id"]
            result, body, message = one_turn(
                client, context, headers, group, chat, 0, "first", 1 + len(identities)
            )
            identities[principal] = NS(
                secret=secret,
                headers=headers,
                context=context,
                chat=chat,
                result=result,
                body=body,
                message=message,
            )
        reviewer = identities["human:demo323-approver"]
        client.cookies.set(SESSION_COOKIE, reviewer.secret.value)
        page = client.get(PREFIX + f"/conversations/{reviewer.chat}/messages")
        assert page.status_code == 200, page.text
        version = page.json()["result"]["conversation"]["version"]
        second, _, _ = one_turn(
            client,
            reviewer.context,
            reviewer.headers,
            group,
            reviewer.chat,
            version,
            "new-turn",
            4,
        )
        assert second["invocationId"] != reviewer.result["invocationId"]
        demo = identities["human:demo323-requester"]
        client.cookies.set(SESSION_COOKIE, demo.secret.value)
        denied = client.post(
            PREFIX + "/draft-assistance/invocations",
            json={**reviewer.body, "idempotencyKey": "foreign-attempt"},
            headers=demo.headers,
        )
        assert denied.status_code in (403, 404, 409), denied.text
        denied_read = client.get(
            PREFIX + "/draft-assistance/invocations/" + reviewer.result["invocationId"]
        )
        assert denied_read.status_code in (403, 404), denied_read.text
        assert len(_ResponsesHandler.requests) == 4
        with e.repo.connection_scope() as c:
            held = c.execute(
                "SELECT * FROM draft_provider_budget.reservations "
                "WHERE reservation_id=%s",
                (e.combined_budget.held,),
            ).fetchone()
            assert held == e.combined_budget.held_rows["reservations"][0]
            assert (
                c.execute(
                    "SELECT count(*) n FROM draft_provider_budget.settlements "
                    "WHERE reservation_id=%s",
                    (e.combined_budget.held,),
                ).fetchone()["n"]
                == 0
            )
            assert (
                c.execute(
                    "SELECT count(*) n FROM draft_provider_budget.reservations"
                ).fetchone()["n"]
                == 5
            )
            assert (
                c.execute(
                    "SELECT count(*) n FROM draft_provider_budget.settlements"
                ).fetchone()["n"]
                == 4
            )
        legacy_v5_then_exact_group_read(client, e, group, app, sessions, reviewer)
    return identities


def one_turn(client, context, headers, group, chat, version, key, expected_calls):
    utterance = (
        "Explain what a review means."
        if key == "first"
        else "Explain that more simply."
    )
    posted = client.post(
        PREFIX + f"/conversations/{chat}/messages",
        json=dict(content=utterance, idempotencyKey=key, expectedVersion=version),
        headers=headers,
    )
    assert posted.status_code == 200, posted.text
    message = posted.json()["result"]["identity"]
    service = group.registry.for_context(context).current
    _ResponsesHandler.response = lambda payload: response_for_request(
        payload, message, utterance
    )
    body = dict(
        idempotencyKey="understand-" + key,
        content=utterance,
        conversationId=chat,
        conversationMessageId=message,
        conversationProtocol="catalogue-multisource.v1",
    )
    response = client.post(
        PREFIX + "/draft-assistance/invocations", json=body, headers=headers
    )
    assert response.status_code in (200, 201), response.text
    result = response.json()["result"]
    assert result["state"] == "SUCCEEDED", {
        k: result.get(k) for k in ("state", "reasonCode")
    }
    assert result["resultKind"] == "DIRECT_ANSWER"
    assert result["conversationDelivery"]["state"] == "SAVED"
    assert len(_ResponsesHandler.requests) == expected_calls
    assert service.transport.last_deadline["reaped"] is True
    replay = client.post(
        PREFIX + "/draft-assistance/invocations", json=body, headers=headers
    )
    assert replay.status_code in (200, 201), replay.text
    assert replay.json()["result"]["invocationId"] == result["invocationId"]
    assert len(_ResponsesHandler.requests) == expected_calls
    return result, body, message


def legacy_v5_then_exact_group_read(client, e, group, app, sessions, reviewer):
    """Create through normal legacy v5; new v6 registry only reads its old key."""
    from agent_console.catalogue_dialogue_composition import install_dialogue_input
    from agent_console.draft_assistance_api import install_draft_assistance_routes
    from agent_console.workbench_bff import WorkbenchBffPolicy, create_workbench_bff

    leaf = group.registry.for_context(reviewer.context)
    service = next(
        s
        for s in leaf.retained
        if s.profile.adapter_revision == "v5-catalogue-dialogue"
    )
    old_port = service.catalogue_input
    legacy_app = create_workbench_bff(
        sessions,
        old_port.access.authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        operations=(),
        conversation_database_url=e.repo.pool.conninfo,
        route_installers=(install_draft_assistance_routes(leaf.root, leaf.routing),),
    )
    install_dialogue_input(
        legacy_app,
        service=service,
        predecessor=leaf.routing,
        access=old_port.access,
        policy=old_port.policy,
        context_reader=old_port.reader,
    )
    with TestClient(legacy_app, base_url="https://testserver") as old_client:
        old_client.cookies.set(SESSION_COOKIE, reviewer.secret.value)
        made = old_client.post(
            PREFIX + "/conversations",
            json=dict(title="Exact retained v5", idempotencyKey="legacy-v5-chat"),
            headers=reviewer.headers,
        )
        assert made.status_code == 200, made.text
        chat = made.json()["result"]["conversation_id"]
        utterance = "Explain a simple review."
        message = old_client.post(
            PREFIX + f"/conversations/{chat}/messages",
            json=dict(
                content=utterance, idempotencyKey="legacy-v5-user", expectedVersion=0
            ),
            headers=reviewer.headers,
        )
        assert message.status_code == 200, message.text
        message = message.json()["result"]["identity"]
        _ResponsesHandler.response = lambda payload: response_for_request(
            payload, message, utterance
        )
        body = dict(
            idempotencyKey="old-real-v5-key",
            content=utterance,
            conversationId=chat,
            conversationMessageId=message,
            conversationProtocol="catalogue-dialogue.v1",
        )
        result = old_client.post(
            PREFIX + "/draft-assistance/invocations",
            json=body,
            headers=reviewer.headers,
        )
        assert result.status_code in (200, 201), result.text
        result = result.json()["result"]
        assert result["state"] == "SUCCEEDED", {
            k: result.get(k) for k in ("state", "reasonCode")
        }
        assert result["resultKind"] == "DIRECT_ANSWER"
        assert len(_ResponsesHandler.requests) == 5
    client.cookies.set(SESSION_COOKIE, reviewer.secret.value)
    read = client.get(
        PREFIX + "/draft-assistance/invocations/" + result["invocationId"]
    )
    assert read.status_code == 200, read.text
    assert read.json()["result"]["state"] == "SUCCEEDED"
    same = client.post(
        PREFIX + "/draft-assistance/invocations", json=body, headers=reviewer.headers
    )
    assert same.status_code in (200, 201), same.text
    assert same.json()["result"]["invocationId"] == result["invocationId"]
    assert len(_ResponsesHandler.requests) == 5
