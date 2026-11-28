"""Closed v5 variant, original v1 and missing opt-in behavior."""

from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_selection_composition import compose_catalogue_selection
from agent_console.catalogue_source_selection import VERSION
from agent_console.understanding_adoption_api import install
from fastapi import FastAPI
from fastapi.testclient import TestClient


def client(*, enabled=True):
    app = FastAPI()
    calls = []
    app.state.understanding_adoption = NS(
        apply=lambda *a: calls.append(("legacy", a)) or {"legacy": True},
        read=lambda *a: calls.append(("legacy-read", a)) or {"legacy": True},
    )
    if enabled:
        app.state.catalogue_source_selection = NS(
            apply=lambda *a: (
                calls.append(("v5", a)) or {"selection": "actual-owner-result"}
            ),
            read=lambda *a: (
                calls.append(("v5-read", a)) or {"selection": "saved-owner-result"}
            ),
        )
    install(
        app, lambda request: ("session", "actor"), lambda *a: calls.append(("csrf", a))
    )
    return TestClient(app), calls


def body():
    return dict(
        version=VERSION,
        requestKey="choose",
        invocationId="invocation",
        expectedInvocationVersion=3,
        frameDigest="a" * 64,
        candidateToken="token",
        expectedJournalVersion=4,
        expectedGoalId=None,
        expectedPreviousSelectionDigest=None,
    )


PATH = "/api/workbench/v1/conversations/chat/understanding-results/message/adoption"


def test_existing_request_and_get_stay_legacy_and_new_command_is_explicit():
    c, calls = client()
    assert c.post(PATH, json={"requestKey": "old"}).json() == {
        "result": {"legacy": True}
    }
    assert calls[-1] == ("legacy", ("actor", "chat", "message", "old"))
    assert c.get(PATH, params={"requestKey": "old"}).json() == {
        "result": {"legacy": True}
    }
    assert c.post(PATH, json=body()).json() == {
        "result": {"selection": "actual-owner-result"}
    }
    assert calls[-1][0] == "v5" and calls[-1][1][-1] == body()
    result = c.get(PATH, params={"requestKey": "choose", "selectionVersion": VERSION})
    assert result.json() == {"result": {"selection": "saved-owner-result"}}
    assert calls[-1][0] == "v5-read"


@pytest.mark.parametrize(
    "fault",
    [
        {"actor": "other"},
        {"version": "v4"},
        {"expectedJournalVersion": -1},
        {"frameDigest": "bad"},
    ],
)
def test_closed_command_rejects_injected_identity_and_bad_contract(fault):
    c, calls = client()
    assert c.post(PATH, json={**body(), **fault}).status_code == 422
    assert calls == []


def test_absent_opt_in_never_falls_back_to_legacy_adoption():
    c, calls = client(enabled=False)
    assert c.post(PATH, json=body()).status_code == 404
    assert not any(kind.startswith("legacy") for kind, _ in calls)


def test_disabled_composition_does_not_read_resources_or_mutate_state():
    app = FastAPI()
    binder = object()
    owner, actual = compose_catalogue_selection(
        app,
        enabled=False,
        port=None,
        actions=None,
        root=None,
        admission=None,
        policy_path=None,
        legacy_binding=binder,
        planning_budget_owner=None,
    )
    assert (
        owner is None
        and actual is binder
        and not hasattr(app.state, "catalogue_source_selection")
    )


def test_availability_is_false_for_old_server_and_core_only_no_selection_owner():
    from agent_console.catalogue_business_admission import CatalogueBusinessAdmission
    from agent_console.catalogue_source_selection import CatalogueSourceSelection
    from agent_console.draft_assistance_api import install_draft_assistance_routes

    app = FastAPI()
    service = NS(profile=NS(adapter_revision="v4-structured-conversation"))
    install_draft_assistance_routes(service)(app, lambda req: (None, NS()), None, None)
    c = TestClient(app)
    path = "/api/workbench/v1/draft-assistance/capabilities"
    assert c.get(path).json()["result"]["catalogueSourceSelection"] is False
    port = NS(policy=NS(enabled=True))
    app.state.conversation_catalogue_input = port
    assert c.get(path).json()["result"]["catalogueSourceSelection"] is False
    selection = object.__new__(CatalogueSourceSelection)
    selection.port = port
    business = object.__new__(CatalogueBusinessAdmission)
    business.policy = NS(enabled=True)
    selection.business_owner = business
    app.state.catalogue_source_selection = selection
    assert c.get(path).json()["result"]["catalogueSourceSelection"] is True
    business.policy.enabled = False
    assert c.get(path).json()["result"]["catalogueSourceSelection"] is False
