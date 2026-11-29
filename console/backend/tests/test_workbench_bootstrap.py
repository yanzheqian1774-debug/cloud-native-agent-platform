from __future__ import annotations

import json
from dataclasses import dataclass
from inspect import getclosurevars
from types import SimpleNamespace

import pytest
from agent_console import app as console_app
from agent_console import workbench_bootstrap
from agent_console.account_maintenance import AccountMaintenance
from agent_console.authority_contracts import AuthorityError
from fastapi import FastAPI, HTTPException


@dataclass(frozen=True)
class EmptyAccountGeneration:
    local_accounts: tuple[object, ...] = ()


@dataclass(frozen=True)
class CompositionAuthenticator:
    generation: EmptyAccountGeneration


@dataclass(frozen=True)
class CompositionSessions:
    repository: object
    authenticator: CompositionAuthenticator


def capture_default_account_routes(
    foundation, sessions, authorizer, policy, route_installers
):
    assert sessions is foundation.sessions
    assert len(route_installers) == 1
    (installer,) = route_installers
    owner = getclosurevars(installer).nonlocals["owner"]
    assert isinstance(owner, AccountMaintenance)
    assert owner.sessions is foundation.sessions
    assert owner.repository is foundation.repository
    assert owner.authorizer is authorizer
    assert owner.generation is foundation.sessions.authenticator.generation
    assert owner.policy is None
    assert owner.bindings == {}

    def no_request_authority(*_args):
        pytest.fail("composition must not authenticate or authorize a request")

    app = FastAPI()
    installer(app, no_request_authority, no_request_authority, policy)
    assert {
        (method, route.path)
        for route in app.routes
        if route.path.startswith("/api/workbench/v1/")
        for method in route.methods
    } == {
        ("GET", "/api/workbench/v1/local-accounts"),
        ("POST", "/api/workbench/v1/local-accounts/{account_id}/commands"),
        ("GET", "/api/workbench/v1/local-accounts/{account_id}/commands/{command_id}"),
        ("POST", "/api/workbench/v1/account/password"),
    }
    return app


def runtime_file(tmp_path, database_url: str):
    path = tmp_path / "authority-runtime.json"
    path.write_text(
        json.dumps(
            {
                "schemaVersion": "authority-foundation-runtime.v1",
                "databaseUrl": database_url,
                "migrationPath": str(tmp_path / "0018.sql"),
                "generationPath": str(tmp_path / "generation.json"),
                "generationDigest": "a" * 64,
                "csrfSigningKeyPath": str(tmp_path / "csrf.key"),
                "continuationSigningKeyPath": str(tmp_path / "continuation.key"),
                "recoveryControlPath": str(tmp_path / "recovery.json"),
                "databaseFingerprint": "workbench-test",
                "operatorId": "operator:test",
            }
        )
    )
    return path


def test_composition_registers_business_and_read_only_workflow_operations(
    tmp_path, monkeypatch
) -> None:
    captured = {}
    repository = object()
    foundation = SimpleNamespace(
        generation_controller=object(),
        repository=repository,
        grants=SimpleNamespace(
            authorization=object(),
            clock=lambda: None,
            identity_factory=lambda _prefix: "test-id",
        ),
        sessions=CompositionSessions(
            repository, CompositionAuthenticator(EmptyAccountGeneration())
        ),
        continuation_owner=SimpleNamespace(signing_key=b"k" * 32),
        close=lambda: None,
    )
    monkeypatch.setattr(
        workbench_bootstrap,
        "build_authority_foundation",
        lambda *args, **kwargs: foundation,
    )

    def capture(
        _sessions,
        _authorizer,
        _policy,
        *,
        grant_administration,
        operations,
        route_installers=(),
    ):
        captured["grant_administration"] = grant_administration
        captured["operations"] = operations
        return capture_default_account_routes(
            foundation, _sessions, _authorizer, _policy, route_installers
        )

    monkeypatch.setattr(workbench_bootstrap, "create_workbench_bff", capture)
    database_url = "postgresql://db.example/platform"
    composition = workbench_bootstrap.build_workbench_composition(
        runtime_configuration_path=runtime_file(tmp_path, database_url),
        allowed_host="console.example",
        allowed_origin="https://console.example",
        owner_database_url=database_url,
        agent_database_url=database_url,
        workflow_database_url=database_url,
        business_problems=SimpleNamespace(problems=SimpleNamespace()),
        agent_definitions=SimpleNamespace(),
        employee_definitions=SimpleNamespace(),
        digital_employees=SimpleNamespace(),
        workflows=SimpleNamespace(),
    )

    assert composition.foundation is foundation
    assert captured["grant_administration"] is foundation.grants
    operations = captured["operations"]
    assert len(operations) == 31
    assert [(item.name, item.method, item.path) for item in operations[-18:]] == [
        ("LIST_AGENTS", "GET", "/api/workbench/v1/agents"),
        (
            "READ_AGENT_REVISION",
            "GET",
            "/api/workbench/v1/agents/{definition_id}/revisions/{revision_id}",
        ),
        (
            "READ_EMPLOYEE_CAPABILITIES",
            "GET",
            "/api/workbench/v1/employees/capabilities",
        ),
        ("LIST_EMPLOYEES", "GET", "/api/workbench/v1/employees"),
        ("CREATE_EMPLOYEE_REVISION", "POST", "/api/workbench/v1/employees"),
        (
            "READ_EMPLOYEE_REVISION",
            "GET",
            "/api/workbench/v1/employees/{employee_definition_id}/revisions/{revision_id}",
        ),
        (
            "VALIDATE_EMPLOYEE_REVISION",
            "POST",
            "/api/workbench/v1/employees/{employee_definition_id}/revisions/"
            "{revision_id}/validation",
        ),
        (
            "APPROVE_EMPLOYEE_REVISION",
            "POST",
            "/api/workbench/v1/employees/{employee_definition_id}/revisions/"
            "{revision_id}/approvals",
        ),
        (
            "PUBLISH_EMPLOYEE_REVISION",
            "POST",
            "/api/workbench/v1/employees/{employee_definition_id}/revisions/"
            "{revision_id}/publication",
        ),
        (
            "READ_EMPLOYEE_INSTANCE",
            "GET",
            "/api/workbench/v1/instances/{instance_id}",
        ),
        (
            "READ_EMPLOYEE_ASSIGNMENT",
            "GET",
            "/api/workbench/v1/instances/{instance_id}/assignments/{assignment_id}",
        ),
        (
            "READ_EMPLOYEE_PLACEMENT",
            "GET",
            "/api/workbench/v1/instances/{instance_id}/assignments/{assignment_id}/"
            "placements/{placement_id}",
        ),
        (
            "READ_EMPLOYEE_AUTHORING",
            "GET",
            "/api/workbench/v1/employees/{employee_definition_id}/revisions/"
            "{revision_id}/authoring",
        ),
        (
            "READ_EMPLOYEE_HISTORY",
            "GET",
            "/api/workbench/v1/employees/{employee_definition_id}/revisions/"
            "{revision_id}/history",
        ),
        (
            "READ_EMPLOYEE_INSTANCES",
            "GET",
            "/api/workbench/v1/employees/{employee_definition_id}/revisions/"
            "{revision_id}/instances",
        ),
        (
            "READ_INSTANCE_ASSIGNMENTS",
            "GET",
            "/api/workbench/v1/instances/{instance_id}/assignments",
        ),
        ("LIST_WORKFLOWS", "GET", "/api/workbench/v1/workflows"),
        (
            "READ_WORKFLOW_REVISION",
            "GET",
            "/api/workbench/v1/workflows/{workflow_definition_id}/revisions/{revision_id}",
        ),
    ]
    assert not any(
        item.name.startswith(("CREATE_WORKFLOW", "EDIT_WORKFLOW", "PUBLISH_WORKFLOW"))
        for item in operations
    )


@pytest.mark.parametrize("model_enabled", [False, True])
def test_composition_keeps_existing_business_routes_without_optional_workflow(
    tmp_path, monkeypatch, model_enabled
) -> None:
    captured = {}
    repository = object()
    foundation = SimpleNamespace(
        generation_controller=object(),
        repository=repository,
        grants=SimpleNamespace(
            authorization=object(),
            clock=lambda: None,
            identity_factory=lambda _prefix: "test-id",
        ),
        sessions=CompositionSessions(
            repository, CompositionAuthenticator(EmptyAccountGeneration())
        ),
        continuation_owner=SimpleNamespace(signing_key=b"k" * 32),
        close=lambda: None,
    )
    monkeypatch.setattr(
        workbench_bootstrap,
        "build_authority_foundation",
        lambda *args, **kwargs: foundation,
    )

    def capture(
        _sessions,
        _authorizer,
        _policy,
        *,
        grant_administration,
        operations,
        route_installers=(),
    ):
        captured["grant_administration"] = grant_administration
        captured["operations"] = operations
        return capture_default_account_routes(
            foundation, _sessions, _authorizer, _policy, route_installers
        )

    monkeypatch.setattr(workbench_bootstrap, "create_workbench_bff", capture)
    database_url = "postgresql://db.example/platform"
    workbench_bootstrap.build_workbench_composition(
        runtime_configuration_path=runtime_file(tmp_path, database_url),
        allowed_host="console.example",
        allowed_origin="https://console.example",
        owner_database_url=database_url,
        agent_database_url=database_url,
        business_problems=SimpleNamespace(problems=SimpleNamespace()),
        agent_definitions=SimpleNamespace(),
        employee_definitions=SimpleNamespace(),
        digital_employees=SimpleNamespace(),
        model_repository=(
            SimpleNamespace(pool=SimpleNamespace(conninfo=database_url))
            if model_enabled
            else None
        ),
    )

    operations = captured["operations"]
    assert captured["grant_administration"] is foundation.grants
    assert len(operations) == (31 if model_enabled else 29)
    assert (
        any(item.name == "LIST_MODEL_DIRECTORY" for item in operations) is model_enabled
    )
    assert (
        any(item.name == "READ_MODEL_DIRECTORY_REVISION" for item in operations)
        is model_enabled
    )
    assert any(item.name == "LIST_AGENTS" for item in operations)
    assert any(item.name == "READ_AGENT_REVISION" for item in operations)
    assert [
        (item.method, item.path)
        for item in operations
        if item.name == "READ_EMPLOYEE_CAPABILITIES"
    ] == [("GET", "/api/workbench/v1/employees/capabilities")]
    assert any(item.name == "LIST_EMPLOYEES" for item in operations)
    assert any(item.name == "READ_EMPLOYEE_REVISION" for item in operations)
    assert any(item.name == "CREATE_EMPLOYEE_REVISION" for item in operations)
    assert any(item.name == "VALIDATE_EMPLOYEE_REVISION" for item in operations)
    assert any(item.name == "APPROVE_EMPLOYEE_REVISION" for item in operations)
    assert any(item.name == "PUBLISH_EMPLOYEE_REVISION" for item in operations)
    assert any(item.name == "READ_EMPLOYEE_INSTANCE" for item in operations)
    assert any(item.name == "READ_EMPLOYEE_ASSIGNMENT" for item in operations)
    assert any(item.name == "READ_EMPLOYEE_PLACEMENT" for item in operations)
    assert not any(
        item.name in {"LIST_WORKFLOWS", "READ_WORKFLOW_REVISION"} for item in operations
    )


def test_configured_workflow_cannot_silently_degrade_when_service_is_unavailable(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        workbench_bootstrap,
        "build_authority_foundation",
        lambda *args: pytest.fail("authority foundation must not open"),
    )

    with pytest.raises(AuthorityError, match="WORKFLOW_DEFINITION_STORAGE_UNAVAILABLE"):
        workbench_bootstrap.build_workbench_composition(
            runtime_configuration_path=runtime_file(
                tmp_path, "postgresql://db.example/platform"
            ),
            allowed_host="console.example",
            allowed_origin="https://console.example",
            owner_database_url="postgresql://db.example/platform",
            agent_database_url="postgresql://db.example/platform",
            workflow_database_url="postgresql://db.example/platform",
            business_problems=SimpleNamespace(),
            agent_definitions=SimpleNamespace(),
            employee_definitions=SimpleNamespace(),
            digital_employees=SimpleNamespace(),
        )


def test_app_does_not_require_optional_workflow_for_existing_composition(
    monkeypatch,
) -> None:
    built = {}
    application = FastAPI()
    monkeypatch.setenv("WORKBENCH_AUTHORITY_RUNTIME_FILE", "/tmp/authority.json")
    monkeypatch.setenv("WORKBENCH_ALLOWED_HOST", "console.example")
    monkeypatch.setenv("WORKBENCH_ALLOWED_ORIGIN", "https://console.example")
    monkeypatch.setenv("EXECUTION_DATABASE_URL", "postgresql://db.example/platform")
    monkeypatch.setenv(
        "AGENT_DEFINITION_DATABASE_URL", "postgresql://db.example/platform"
    )
    monkeypatch.delenv("WORKFLOW_RUNTIME_DATABASE_URL", raising=False)
    monkeypatch.setattr(console_app, "_business_problem_application", object())
    monkeypatch.setattr(
        console_app,
        "_agent_definition_service",
        SimpleNamespace(repository=object()),
    )
    monkeypatch.setattr(
        console_app,
        "_digital_employee_assembly",
        SimpleNamespace(employee_definitions=object(), repository=object()),
    )
    monkeypatch.setattr(console_app, "_workbench_composition", None)
    monkeypatch.setattr(console_app, "workbench_app", None)
    monkeypatch.setattr(console_app, "_workbench_startup_error", "WORKBENCH_DISABLED")
    monkeypatch.setattr(
        console_app.workflow_definition_api,
        "get_service",
        lambda: pytest.fail("optional Workflow service must not be required"),
    )

    def build(**values):
        built.update(values)
        return SimpleNamespace(application=application)

    monkeypatch.setattr(workbench_bootstrap, "build_workbench_composition", build)

    console_app._configure_workbench()

    assert console_app.workbench_app is application
    assert built["workflow_database_url"] == ""
    assert built["workflows"] is None
    assert built["agent_definitions"] is not None
    assert built["employee_definitions"] is not None
    assert built["digital_employees"] is not None


def test_app_fails_closed_when_configured_workflow_service_is_unavailable(
    monkeypatch,
) -> None:
    monkeypatch.setenv("WORKBENCH_AUTHORITY_RUNTIME_FILE", "/tmp/authority.json")
    monkeypatch.setenv("WORKBENCH_ALLOWED_HOST", "console.example")
    monkeypatch.setenv("WORKBENCH_ALLOWED_ORIGIN", "https://console.example")
    monkeypatch.setenv("EXECUTION_DATABASE_URL", "postgresql://db.example/platform")
    monkeypatch.setenv(
        "AGENT_DEFINITION_DATABASE_URL", "postgresql://db.example/platform"
    )
    monkeypatch.setenv(
        "WORKFLOW_RUNTIME_DATABASE_URL", "postgresql://db.example/platform"
    )
    monkeypatch.setattr(console_app, "_business_problem_application", object())
    monkeypatch.setattr(
        console_app,
        "_agent_definition_service",
        SimpleNamespace(repository=object()),
    )
    monkeypatch.setattr(
        console_app,
        "_digital_employee_assembly",
        SimpleNamespace(employee_definitions=object(), repository=object()),
    )
    monkeypatch.setattr(console_app, "_workbench_composition", None)
    monkeypatch.setattr(console_app, "workbench_app", None)
    monkeypatch.setattr(console_app, "_workbench_startup_error", "WORKBENCH_DISABLED")
    monkeypatch.setattr(
        console_app.workflow_definition_api,
        "get_service",
        lambda: (_ for _ in ()).throw(HTTPException(503)),
    )
    monkeypatch.setattr(
        workbench_bootstrap,
        "build_workbench_composition",
        lambda **values: pytest.fail("composition must not build"),
    )

    console_app._configure_workbench()

    assert console_app.workbench_app is None
    assert console_app._workbench_startup_error == (
        "WORKFLOW_DEFINITION_STORAGE_UNAVAILABLE"
    )


def test_composition_rejects_workflow_database_outside_authorization_transaction(
    tmp_path, monkeypatch
) -> None:
    built = False

    def unexpected(*args):
        nonlocal built
        built = True

    monkeypatch.setattr(workbench_bootstrap, "build_authority_foundation", unexpected)

    with pytest.raises(AuthorityError, match="OWNER_TRANSACTION_UNAVAILABLE") as raised:
        workbench_bootstrap.build_workbench_composition(
            runtime_configuration_path=runtime_file(
                tmp_path, "postgresql://authority:secret@db.example/platform"
            ),
            allowed_host="console.example",
            allowed_origin="https://console.example",
            owner_database_url="postgresql://owner:secret@db.example/platform",
            agent_database_url="postgresql://agent:secret@db.example/platform",
            workflow_database_url="postgresql://workflow:secret@db.example/workflow",
            business_problems=SimpleNamespace(),
            agent_definitions=SimpleNamespace(),
            employee_definitions=SimpleNamespace(),
            digital_employees=SimpleNamespace(),
            workflows=SimpleNamespace(),
        )

    assert not built
    assert "secret" not in str(raised.value)


def test_model_reads_reject_repository_outside_caller_transaction(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        workbench_bootstrap,
        "build_authority_foundation",
        lambda *_: pytest.fail("no authority startup"),
    )
    database_url = "postgresql://db.example/platform"
    with pytest.raises(AuthorityError, match="OWNER_TRANSACTION_UNAVAILABLE"):
        workbench_bootstrap.build_workbench_composition(
            runtime_configuration_path=runtime_file(tmp_path, database_url),
            allowed_host="console.example",
            allowed_origin="https://console.example",
            owner_database_url=database_url,
            agent_database_url=database_url,
            business_problems=SimpleNamespace(),
            agent_definitions=SimpleNamespace(),
            employee_definitions=SimpleNamespace(),
            digital_employees=SimpleNamespace(),
            model_repository=SimpleNamespace(
                pool=SimpleNamespace(conninfo="postgresql://db.example/other")
            ),
        )
