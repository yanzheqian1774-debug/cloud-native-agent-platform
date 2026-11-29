"""One old-profile to current-profile turn; original keys never re-invoked."""

from agent_console.workbench_bff import PREFIX, SESSION_COOKIE
from fastapi.testclient import TestClient
from test_openai_responses_draft_adapter import _completed, _ResponsesHandler
from test_subject_transport_support import one_turn, response_for


def cross_profile_turn(client, e, group, app, sessions, reviewer):
    """Old v5 exact READ, then real new message selects current v6 in same chat."""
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
    port = install_dialogue_input(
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
        bound = port.prepare(reviewer.context, chat, message)
        raw = response_for(bound, message, utterance)
        raw.pop("candidateComparisons")
        raw["sourceDecision"]["version"] = (
            "catalogue-source-intent.v2-business-inference"
        )
        _ResponsesHandler.response = _completed(raw)
        _ResponsesHandler.response["model"] = "gpt-6.1-sol"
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
        assert len(_ResponsesHandler.requests) == 1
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
    assert len(_ResponsesHandler.requests) == 1

    old_rows = None
    with e.repo.connection_scope() as c:
        old_rows = c.execute(
            "SELECT aggregate_version,state,record FROM "
            "draft_assistance.invocation_versions WHERE invocation_id=%s "
            "ORDER BY aggregate_version",
            (result["invocationId"],),
        ).fetchall()
    page = client.get(PREFIX + f"/conversations/{chat}/messages")
    assert page.status_code == 200, page.text
    version = page.json()["result"]["conversation"]["version"]
    newer, _body, _message = one_turn(
        client,
        reviewer.context,
        reviewer.headers,
        group,
        chat,
        version,
        "v5-to-v6-real-new-turn",
        2,
    )
    current = group.registry.for_context(reviewer.context).current
    row = current.repository.get(current.profile.scope, newer["invocationId"])
    assert row.profile_revision_id == current.profile.profile_revision_id
    assert newer["invocationId"] != result["invocationId"]
    with e.repo.connection_scope() as c:
        assert (
            c.execute(
                "SELECT aggregate_version,state,record FROM "
                "draft_assistance.invocation_versions WHERE invocation_id=%s "
                "ORDER BY aggregate_version",
                (result["invocationId"],),
            ).fetchall()
            == old_rows
        )
        held = c.execute(
            "SELECT * FROM draft_provider_budget.reservations WHERE reservation_id=%s",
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
    assert len(_ResponsesHandler.requests) == 2
