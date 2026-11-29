"""Same real Goal/journal across v5 NEEDS_DATA to a new v6 business turn."""

from agent_console.catalogue_dialogue_composition import install_dialogue_input
from agent_console.catalogue_multisource_selection import VERSION
from agent_console.catalogue_multisource_wire import INTENT_VERSION
from agent_console.draft_assistance_api import install_draft_assistance_routes
from agent_console.private_conversation import digest
from agent_console.workbench_bff import (
    PREFIX,
    SESSION_COOKIE,
    WorkbenchBffPolicy,
    create_workbench_bff,
)
from fastapi.testclient import TestClient
from test_openai_responses_draft_adapter import _completed, _ResponsesHandler
from test_structured_understanding_wire import draft
from test_subject_transport_support import response_for


def ask(client, body, headers, *, fresh=True):
    result = client.post(
        PREFIX + "/draft-assistance/invocations", json=body, headers=headers
    )
    assert result.status_code in (200, 201), result.text
    result = result.json()["result"]
    assert result["state"] == "SUCCEEDED", {
        k: result.get(k) for k in ("state", "reasonCode")
    }
    if fresh:
        assert result["conversationDelivery"]["state"] == "SAVED"
    return result


def clarify_to_current(client, e, group, app, sessions, reviewer):
    leaf = group.registry.for_context(reviewer.context)
    old_service = next(
        s
        for s in leaf.retained
        if s.profile.adapter_revision == "v5-catalogue-dialogue"
    )
    old_port = old_service.catalogue_input
    legacy = create_workbench_bff(
        sessions,
        old_port.access.authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        operations=(),
        conversation_database_url=e.repo.pool.conninfo,
        route_installers=(install_draft_assistance_routes(leaf.root, leaf.routing),),
    )
    port = install_dialogue_input(
        legacy,
        service=old_service,
        predecessor=leaf.routing,
        access=old_port.access,
        policy=old_port.policy,
        context_reader=old_port.reader,
    )
    headers = reviewer.headers
    with TestClient(legacy, base_url="https://testserver") as old:
        old.cookies.set(SESSION_COOKIE, reviewer.secret.value)
        made = old.post(
            PREFIX + "/conversations",
            json=dict(
                title="Synthetic unstarted review",
                idempotencyKey="clarify-version-chat",
            ),
            headers=headers,
        )
        assert made.status_code == 200, made.text
        chat = made.json()["result"]["conversation_id"]
        question = "Check the synthetic notice for this work."
        sent = old.post(
            PREFIX + f"/conversations/{chat}/messages",
            json=dict(content=question, idempotencyKey="old-user", expectedVersion=0),
            headers=headers,
        )
        assert sent.status_code == 200, sent.text
        message = sent.json()["result"]["identity"]
        page = old.get(PREFIX + f"/conversations/{chat}/messages")
        assert page.status_code == 200, page.text
        goal_response = old.post(
            PREFIX + f"/conversations/{chat}/goals",
            json=dict(
                commandId="original-business-goal",
                messageId=message,
                expectedConversationVersion=page.json()["result"]["conversation"][
                    "version"
                ],
            ),
            headers=headers,
        )
        assert goal_response.status_code == 200, goal_response.text
        goal = goal_response.json()["result"]["goalId"]
        bound = port.prepare(reviewer.context, chat, message)
        raw = response_for(bound, message, question)
        raw.pop("candidateComparisons")
        raw["sourceDecision"]["version"] = (
            "catalogue-source-intent.v2-business-inference"
        )
        value = draft()
        value.update(
            kind="NEEDS_DATA",
            relation="INDEPENDENT",
            currentQuestionToken=None,
            title=None,
            description=None,
            dataNeeds=["Which period should this review cover?"],
        )
        for slot in value["understanding"].values():
            if isinstance(slot, dict):
                slot["sourceRefs"] = ["user:" + message]
        value["understanding"] = []  # Exact existing NEEDS_DATA wire contract.
        raw["result"] = value
        _ResponsesHandler.response = _completed(raw)
        _ResponsesHandler.response["model"] = "gpt-6.1-sol"
        old_body = dict(
            idempotencyKey="original-needs-data",
            content=question,
            conversationId=chat,
            conversationMessageId=message,
            conversationProtocol="catalogue-dialogue.v1",
        )
        prior = ask(old, old_body, headers)
        assert prior["resultKind"] == "NEEDS_DATA"
        assert len(_ResponsesHandler.requests) == 1
    endpoint = PREFIX + f"/conversations/{chat}/goals/{goal}/journey"
    state = dict(
        phase="CLARIFY",
        key="original-business-goal",
        userMessageId=message,
        question=question,
        draft=prior,
        conversationProtocol="catalogue-dialogue.v1",
        understandingProtocol=3,
        messages=[dict(id="user:" + message, text=question)],
    )
    saved = client.post(
        endpoint, json=dict(expectedVersion=0, state=state), headers=headers
    )
    assert saved.status_code == 200, saved.text
    with e.repo.connection_scope() as c:
        before = c.execute(
            "SELECT aggregate_version,state,record FROM "
            "draft_assistance.invocation_versions WHERE invocation_id=%s "
            "ORDER BY aggregate_version",
            (prior["invocationId"],),
        ).fetchall()
    old_read = client.get(
        PREFIX + "/draft-assistance/invocations/" + prior["invocationId"]
    )
    assert old_read.status_code == 200, old_read.text
    assert (
        ask(client, old_body, headers, fresh=False)["invocationId"]
        == prior["invocationId"]
    )
    assert len(_ResponsesHandler.requests) == 1
    page = client.get(PREFIX + f"/conversations/{chat}/messages")
    supplement = "Use the current November period and the synthetic review source."
    sent = client.post(
        PREFIX + f"/conversations/{chat}/messages",
        json=dict(
            content=supplement,
            idempotencyKey="real-supplement",
            expectedVersion=page.json()["result"]["conversation"]["version"],
            goalId=goal,
        ),
        headers=headers,
    )
    assert sent.status_code == 200, sent.text
    second_message = sent.json()["result"]["identity"]
    state.update(
        phase="UNDERSTAND",
        pending="understanding",
        userMessageId=second_message,
        conversationProtocol="catalogue-multisource.v1",
        messages=[
            *state["messages"],
            dict(id="user:" + second_message, text=supplement),
        ],
    )
    resumed = client.post(
        endpoint,
        json=dict(expectedVersion=saved.json()["result"]["version"], state=state),
        headers=headers,
    )
    assert resumed.status_code == 200, resumed.text
    current = leaf.current
    bound = current.catalogue_input.prepare(reviewer.context, chat, second_message)
    assert bound.dialogue["goalId"] == goal
    assert bound.dialogue["prior"]["invocationId"] == prior["invocationId"]
    assert bound.dialogue["rootMessageId"] == message
    assert (
        bound.snapshot["input"]["currentQuestion"]
        == "Which period should this review cover?"
    )
    chosen = next(
        c
        for c in bound.frame["candidates"]
        if c["source"] == e.consumer_refs["knowledge"].model_dump(mode="json")
    )
    value = draft()
    value.update(
        relation="CURRENT_UNSTARTED_GOAL",
        currentQuestionToken=bound.snapshot["input"].get("currentQuestionToken"),
    )
    for slot in value["understanding"].values():
        if isinstance(slot, dict):
            slot["sourceRefs"] = ["user:" + second_message]
    evidence = [dict(messageId="user:" + second_message, text=supplement)]
    raw = dict(
        result=value,
        candidateSuggestions=[
            dict(token=chosen["token"], frameDigest=bound.frame["frameDigest"])
        ],
        candidateComparisons=[
            dict(
                token=c["token"],
                frameDigest=bound.frame["frameDigest"],
                match="MATCH" if c is chosen else "NOT_MATCH",
                reason="Controlled fixture comparison, not semantic proof",
                userEvidence=evidence,
                metadataEvidence=[dict(path="name", valueDigest=digest(c["name"]))],
            )
            for c in bound.frame["candidates"]
        ],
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
    _ResponsesHandler.response = _completed(raw)
    _ResponsesHandler.response["model"] = "gpt-6.1-sol"
    body = dict(
        idempotencyKey="new-real-supplement-v6",
        content=supplement,
        conversationId=chat,
        conversationMessageId=second_message,
        conversationProtocol="catalogue-multisource.v1",
    )
    result = ask(client, body, headers)
    assert result["resultKind"] == "DRAFT_READY"
    assert (
        current.repository.get(
            current.profile.scope, result["invocationId"]
        ).profile_revision_id
        == current.profile.profile_revision_id
    )
    assert len(_ResponsesHandler.requests) == 2
    state.update(phase="CLARIFY", pending=None, draft=result)
    saved = client.post(
        endpoint,
        json=dict(expectedVersion=resumed.json()["result"]["version"], state=state),
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    selection = client.post(
        PREFIX
        + f"/conversations/{chat}/understanding-results/{second_message}/adoption",
        json=dict(
            version=VERSION,
            requestKey="explicit-current-source",
            invocationId=result["invocationId"],
            expectedInvocationVersion=result["aggregateVersion"],
            frameDigest=bound.frame["frameDigest"],
            candidateToken=chosen["token"],
            expectedJournalVersion=saved.json()["result"]["version"],
            expectedGoalId=goal,
            expectedPreviousSelectionDigest=None,
        ),
        headers=headers,
    )
    assert selection.status_code == 200, selection.text
    selected = selection.json()["result"]
    assert selected["selection"]["goalId"] == goal
    assert selected["selection"]["selectedBusinessSource"]["source"] == chosen["source"]
    assert selected["selection"]["modelInputSource"] is None
    assert (
        ask(client, body, headers, fresh=False)["invocationId"]
        == result["invocationId"]
    )
    with e.repo.connection_scope() as c:
        assert (
            c.execute(
                "SELECT aggregate_version,state,record FROM "
                "draft_assistance.invocation_versions WHERE invocation_id=%s "
                "ORDER BY aggregate_version",
                (prior["invocationId"],),
            ).fetchall()
            == before
        )
        assert (
            c.execute(
                "SELECT * FROM draft_provider_budget.reservations "
                "WHERE reservation_id=%s",
                (e.combined_budget.held,),
            ).fetchone()
            == e.combined_budget.held_rows["reservations"][0]
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_provider_budget.settlements "
                "WHERE reservation_id=%s",
                (e.combined_budget.held,),
            ).fetchone()["n"]
            == 0
        )
    assert len(_ResponsesHandler.requests) == 2
