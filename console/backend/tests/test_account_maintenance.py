"""Real isolated account/session owner and browser HTTP, no business models."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
import test_development_administrator as account_cases
from agent_console.account_maintenance import (
    AccountCommand,
    AccountMaintenance,
    ManagementPolicy,
    PasswordChange,
)
from agent_console.account_maintenance_api import install_account_maintenance
from agent_console.authority_contracts import AuthorityError, ControlState
from agent_console.authority_foundation import (
    ActivationBarrier,
    AuthorityGenerationController,
    AuthorityReadiness,
)
from agent_console.authority_recovery import HostControlRecord, HostRecoveryControl
from agent_console.workbench_bff import WorkbenchBffPolicy, create_workbench_bff
from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization
from fastapi.testclient import TestClient
from pydantic import ValidationError

PASSWORD = account_cases.PASSWORD
login = account_cases.login

NEW_PASSWORD = "isolated-new-password-324-only"
PREFIX = "/api/workbench/v1"


@pytest.fixture
def account_setup():
    if not account_cases.URL:
        pytest.skip("exclusive PostgreSQL required")
    yield from account_cases.setup.__wrapped__()


@pytest.fixture
def env(account_setup, tmp_path):
    repo, gen, sessions, reader = account_setup
    control = HostRecoveryControl(tmp_path / "control.json")
    control.replace(
        HostControlRecord(
            1, 1, ControlState.ACTIVE, "isolated", 1, gen.digest, "operator:test"
        )
    )
    ready = AuthorityReadiness(1, gen.digest, 1, "isolated")
    controller = AuthorityGenerationController(
        ActivationBarrier(gen), repo, control, ready
    )
    authorizer = WorkbenchOwnerAuthorization(controller, repo, reader)
    policy = ManagementPolicy(
        schemaVersion="local-account-maintenance.v1",
        enabled=True,
        tenantId="s5-323-demo",
        securityDomain="isolated-real-demo",
        administratorPrincipalId="human:development-admin",
        administratorAccountId="local-account:devadmin",
        targetAccountIds=("local-account:demo324", "local-account:reviewer324"),
        actions=("RESET", "ENABLE", "DISABLE", "REVOKE_SESSIONS"),
        expiresAt=sessions.clock() + timedelta(hours=1),
        selfPasswordChange=True,
    )
    owner = AccountMaintenance(sessions, authorizer, policy)
    return repo, gen, sessions, authorizer, owner


def context(sessions, user="devadmin", password=PASSWORD):
    secret = login(sessions, user, password)
    return sessions.authenticate_session(secret.value)[1], secret


def cmd(action, revision=1, **kwargs):
    return AccountCommand(
        commandId=uuid4(), action=action, expectedRevision=revision, **kwargs
    )


def test_default_off_dual_authorization_scope_and_expiry(env):
    _, gen, sessions, auth, owner = env
    admin, _ = context(sessions)
    ordinary, _ = context(sessions, "demo324")
    assert len(owner.directory(admin)["accounts"]) == 3
    assert owner.directory(ordinary)["accounts"][0]["allowedActions"] == []
    off = AccountMaintenance(sessions, auth)
    assert off.directory(admin)["selfPasswordChange"] is False
    for o, ctx, target in [
        (off, admin, "local-account:demo324"),
        (owner, ordinary, "local-account:reviewer324"),
        (owner, admin, "local-account:devadmin"),
        (
            owner,
            replace(admin, scope=replace(admin.scope, tenant_id="other")),
            "local-account:demo324",
        ),
    ]:
        with pytest.raises(AuthorityError):
            o.execute(ctx, target, cmd("DISABLE"))
    owner.policy = owner.policy.model_copy(
        update={"expiresAt": sessions.clock() - timedelta(seconds=1)}
    )
    with pytest.raises(AuthorityError, match="ACCOUNT_ACTION_FORBIDDEN"):
        owner.execute(admin, "local-account:demo324", cmd("DISABLE"))
    owner.policy = owner.policy.model_copy(
        update={"expiresAt": sessions.clock() + timedelta(hours=1)}
    )
    owner.generation = replace(gen, development_administrator=False)
    with pytest.raises(AuthorityError, match="ACCOUNT_ACTION_FORBIDDEN"):
        owner.execute(admin, "local-account:demo324", cmd("DISABLE"))


def test_reset_enable_disable_revision_and_unknown_readback(env):
    _, _, sessions, _, owner = env
    admin, _ = context(sessions)
    _, old_secret = context(sessions, "demo324")
    command = cmd("RESET", newPassword=NEW_PASSWORD)
    receipt = owner.execute(admin, "local-account:demo324", command)
    assert receipt["revision"] == 2
    assert owner.execute(admin, "local-account:demo324", command) == receipt
    assert (
        owner.read_command(admin, "local-account:demo324", command.commandId) == receipt
    )
    with pytest.raises(AuthorityError, match="AUTHENTICATION_REQUIRED"):
        sessions.authenticate_session(old_secret.value)
    with pytest.raises(AuthorityError, match="IDEMPOTENCY_PAYLOAD_CONFLICT"):
        owner.execute(
            admin,
            "local-account:demo324",
            command.model_copy(update={"expectedRevision": 2}),
        )
    _, new_secret = context(sessions, "demo324", NEW_PASSWORD)
    owner.execute(admin, "local-account:demo324", cmd("DISABLE", 2))
    with pytest.raises(AuthorityError):
        context(sessions, "demo324", NEW_PASSWORD)
    owner.execute(admin, "local-account:demo324", cmd("ENABLE", 3))
    with pytest.raises(AuthorityError):
        sessions.authenticate_session(new_secret.value)
    context(sessions, "demo324", NEW_PASSWORD)


def test_revoke_first_set_empty_and_repeat_never_revoke_future_sessions(env):
    _, _, sessions, _, owner = env
    admin, _ = context(sessions)
    command = cmd("REVOKE_SESSIONS")
    empty = owner.execute(admin, "local-account:demo324", command)
    assert empty["revokedSessions"] == 0
    _, future = context(sessions, "demo324")
    assert owner.execute(admin, "local-account:demo324", command) == empty
    sessions.authenticate_session(future.value)
    revoke = cmd("REVOKE_SESSIONS")
    receipt = owner.execute(admin, "local-account:demo324", revoke)
    assert receipt["revision"] == 1 and receipt["revokedSessions"] == 1
    with pytest.raises(AuthorityError):
        sessions.authenticate_session(future.value)
    _, newer = context(sessions, "demo324")
    assert (
        owner.read_command(admin, "local-account:demo324", revoke.commandId) == receipt
    )
    assert owner.execute(admin, "local-account:demo324", revoke) == receipt
    sessions.authenticate_session(newer.value)
    assert owner.directory(admin)["accounts"][1]["status"] == "ENABLED"


def test_self_change_same_lock_and_receipt_after_new_login(env):
    repo, _, sessions, _, owner = env
    user, old_secret = context(sessions, "demo324")
    with repo.connection_scope() as c:
        before = c.execute(
            "SELECT count(*) AS n FROM browser_identity.local_account_commands"
        ).fetchone()["n"]
    change = PasswordChange(
        commandId=uuid4(),
        expectedRevision=1,
        currentPassword="incorrect-old-password",
        newPassword=NEW_PASSWORD,
    )
    with pytest.raises(AuthorityError, match="ACCOUNT_CURRENT_PASSWORD_INVALID"):
        owner.execute(user, "local-account:demo324", change)
    with repo.connection_scope() as c:
        assert (
            c.execute(
                "SELECT count(*) AS n FROM browser_identity.local_account_commands"
            ).fetchone()["n"]
            == before
        )
    receipt = owner.execute(
        user,
        "local-account:demo324",
        change.model_copy(
            update={"currentPassword": type(change.currentPassword)(PASSWORD)}
        ),
    )
    assert receipt["action"] == "PASSWORD_CHANGE" and receipt["revision"] == 2
    with pytest.raises(AuthorityError):
        sessions.authenticate_session(old_secret.value)
    new_user, _ = context(sessions, "demo324", NEW_PASSWORD)
    assert (
        owner.read_command(new_user, "local-account:demo324", change.commandId)
        == receipt
    )
    with pytest.raises(AuthorityError):
        owner.execute(new_user, "local-account:reviewer324", change)
    with repo.connection_scope() as c:
        text = json.dumps(
            c.execute("SELECT * FROM authorization_admin.audit_events").fetchall(),
            default=str,
        )
        commands = json.dumps(
            c.execute(
                "SELECT * FROM browser_identity.local_account_commands"
            ).fetchall(),
            default=str,
        )
    assert NEW_PASSWORD not in text + commands and PASSWORD not in text + commands


def test_concurrent_revision_only_one_command_commits(env):
    _, _, sessions, _, owner = env
    admin, _ = context(sessions)

    def run(_):
        try:
            return owner.execute(admin, "local-account:demo324", cmd("DISABLE"))[
                "state"
            ]
        except AuthorityError as exc:
            return exc.reason_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, range(2))) == [
            "ACCOUNT_REVISION_CONFLICT",
            "COMMITTED",
        ]


def test_http_csrf_identity_errors_secrets_and_exact_readback(env, caplog):
    _, _, sessions, authorizer, owner = env
    app = create_workbench_bff(
        sessions,
        authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        route_installers=(install_account_maintenance(owner),),
    )
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get(PREFIX + "/local-accounts").status_code == 401
        _, secret = context(sessions)
        client.cookies.set("__Host-workbench_session", secret.value)
        csrf = client.get(PREFIX + "/session").json()["csrfToken"]
        path = PREFIX + "/local-accounts/local-account:demo324/commands"
        body = {
            "commandId": str(uuid4()),
            "action": "RESET",
            "expectedRevision": 1,
            "newPassword": NEW_PASSWORD,
        }
        assert (
            client.post(
                path, json=body, headers={"Origin": "https://testserver"}
            ).status_code
            == 403
        )
        headers = {"Origin": "https://testserver", "X-CSRF-Token": csrf}
        assert (
            client.post(
                path, json={**body, "operator_id": "operator:fake"}, headers=headers
            ).status_code
            == 422
        )
        bad = client.post(
            path, json={**body, "newPassword": [NEW_PASSWORD]}, headers=headers
        )
        assert bad.status_code == 422 and NEW_PASSWORD not in bad.text
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 200 and response.json()["state"] == "COMMITTED"
        assert client.get(path + "/" + body["commandId"]).json() == response.json()
        assert (
            client.post(
                path, json={**body, "commandId": str(uuid4())}, headers=headers
            ).status_code
            == 409
        )
        assert NEW_PASSWORD not in caplog.text


def test_policy_exact_pin_and_secret_validation(tmp_path):
    # Pure: no identity storage, auth or password material is read.
    path = tmp_path / "policy.json"
    path.write_text("{}")
    path.chmod(0o600)
    with pytest.raises(AuthorityError, match="ACCOUNT_POLICY_INVALID"):
        ManagementPolicy.load(path, hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValidationError) as error:
        AccountCommand.model_validate(
            {
                "commandId": str(uuid4()),
                "action": "REVOKE",
                "expectedRevision": 1,
                "newPassword": NEW_PASSWORD,
            }
        )
    assert NEW_PASSWORD not in str(error.value)


def test_http_self_change_uses_actual_password_and_clears_old_cookie(env):
    _, _, sessions, authorizer, owner = env
    app = create_workbench_bff(
        sessions,
        authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        route_installers=(install_account_maintenance(owner),),
    )
    with TestClient(app, base_url="https://testserver") as client:
        _, secret = context(sessions, "demo324")
        client.cookies.set("__Host-workbench_session", secret.value)
        csrf = client.get(PREFIX + "/session").json()["csrfToken"]
        headers = {"Origin": "https://testserver", "X-CSRF-Token": csrf}
        body = {
            "commandId": str(uuid4()),
            "expectedRevision": 1,
            "currentPassword": PASSWORD,
            "newPassword": NEW_PASSWORD,
        }
        result = client.post(PREFIX + "/account/password", json=body, headers=headers)
        assert result.status_code == 200 and "Max-Age=0" in result.headers["set-cookie"]
        assert client.get(PREFIX + "/local-accounts").status_code == 401
        with pytest.raises(AuthorityError):
            context(sessions, "demo324", PASSWORD)
        _, fresh = context(sessions, "demo324", NEW_PASSWORD)
        client.cookies.set("__Host-workbench_session", fresh.value)
        receipt = client.get(
            PREFIX
            + "/local-accounts/local-account:demo324/commands/"
            + body["commandId"]
        )
        assert receipt.json() == result.json()


def test_http_unknown_after_commit_readback_not_second_write(env, monkeypatch, caplog):
    from psycopg import OperationalError

    repo, _, sessions, authorizer, owner = env
    app = create_workbench_bff(
        sessions,
        authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        route_installers=(install_account_maintenance(owner),),
    )
    original = owner.execute
    calls = []

    def lose_response(*args):
        result = original(*args)
        calls.append(result)
        raise OperationalError("synthetic postcommit disconnect")

    monkeypatch.setattr(owner, "execute", lose_response)
    with TestClient(app, base_url="https://testserver") as client:
        _, secret = context(sessions)
        client.cookies.set("__Host-workbench_session", secret.value)
        csrf = client.get(PREFIX + "/session").json()["csrfToken"]
        key = str(uuid4())
        path = PREFIX + "/local-accounts/local-account:demo324/commands"
        response = client.post(
            path,
            json={"commandId": key, "action": "DISABLE", "expectedRevision": 1},
            headers={"Origin": "https://testserver", "X-CSRF-Token": csrf},
        )
        assert response.status_code == 503
        assert client.get(path + "/" + key).json() == calls[0]
        assert len(calls) == 1
        with repo.connection_scope() as c:
            assert (
                c.execute(
                    "SELECT revision FROM browser_identity.local_accounts "
                    "WHERE username='demo324'"
                ).fetchone()["revision"]
                == 2
            )
        sessions.operator_revoke_credential(
            "local-account:devadmin", actor_id="operator:test", reason_category="TEST"
        )
        assert (
            client.post(
                path,
                json={
                    "commandId": str(uuid4()),
                    "action": "ENABLE",
                    "expectedRevision": 2,
                },
                headers={"Origin": "https://testserver", "X-CSRF-Token": csrf},
            ).status_code
            == 401
        )
        assert len(calls) == 1 and "synthetic postcommit disconnect" not in caplog.text


def test_policy_real_file_pin_permissions_and_binding_boundary(env, tmp_path):
    _, _, _, auth, owner = env
    path = tmp_path / "policy.json"
    path.write_text(owner.policy.model_dump_json())
    path.chmod(0o600)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    assert ManagementPolicy.load(path, sha) == owner.policy
    with pytest.raises(AuthorityError):
        ManagementPolicy.load(path, "0" * 64)
    path.chmod(0o644)
    with pytest.raises(AuthorityError):
        ManagementPolicy.load(path, sha)
    with pytest.raises(AuthorityError):
        AccountMaintenance(
            owner.sessions,
            auth,
            owner.policy.model_copy(
                update={"targetAccountIds": ("local-account:unknown",)}
            ),
        )


def test_generation_drift_and_closed_request_stop_before_sql():
    from contextlib import contextmanager
    from types import SimpleNamespace

    touched = []

    @contextmanager
    def generation():
        yield SimpleNamespace(generation=2, digest="b" * 64)

    @contextmanager
    def connection():
        yield SimpleNamespace(execute=lambda *_: touched.append(True))

    original = SimpleNamespace(generation=1, digest="a" * 64, local_accounts=())
    sessions = SimpleNamespace(
        repository=SimpleNamespace(connection_scope=connection),
        authenticator=SimpleNamespace(generation=original),
    )
    authority = SimpleNamespace(
        controller=SimpleNamespace(protected_request=generation)
    )
    owner = AccountMaintenance(sessions, authority)
    ctx = SimpleNamespace(
        authentication_source=__import__(
            "agent_console.authority_contracts", fromlist=["AuthenticationSource"]
        ).AuthenticationSource.BROWSER_SESSION
    )
    with (
        pytest.raises(AuthorityError, match="AUTHORITY_RECOVERY_REQUIRED"),
        owner.transaction(ctx),
    ):
        raise AssertionError("must not enter")
    assert touched == []
    for invalid in [True, "1", 2**63]:
        with pytest.raises(ValidationError):
            AccountCommand.model_validate_json(
                json.dumps(
                    {
                        "commandId": str(uuid4()),
                        "action": "DISABLE",
                        "expectedRevision": invalid,
                    }
                )
            )


def test_exact_command_readback_rejects_foreign_record_and_generation(env):
    from agent_console.account_maintenance import command_identity

    repo, gen, sessions, _, owner = env
    admin, _ = context(sessions)
    command = cmd("DISABLE")
    owner.execute(admin, "local-account:demo324", command)
    key = "browser-account:" + command_identity(
        admin, "local-account:demo324", command.commandId
    )
    with repo.connection_scope() as c:
        c.execute(
            "UPDATE browser_identity.local_account_commands "
            "SET operator_id=%s WHERE command_id=%s",
            ("operator:foreign", key),
        )
    with pytest.raises(AuthorityError, match="ACCOUNT_COMMAND_UNAVAILABLE"):
        owner.read_command(admin, "local-account:demo324", command.commandId)
    owner.generation = replace(gen, generation=2)
    with pytest.raises(AuthorityError, match="AUTHORITY_RECOVERY_REQUIRED"):
        owner.directory(admin)


def test_strict_policy_json_file_validates_without_identity_storage(tmp_path):
    from datetime import UTC, datetime

    doc = {
        "schemaVersion": "local-account-maintenance.v1",
        "enabled": True,
        "tenantId": "s5-323-demo",
        "securityDomain": "isolated-real-demo",
        "administratorPrincipalId": "human:development-admin",
        "administratorAccountId": "local-account:devadmin",
        "targetAccountIds": ["local-account:demo324"],
        "actions": ["RESET"],
        "expiresAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "selfPasswordChange": True,
    }
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(doc))
    path.chmod(0o600)
    value = ManagementPolicy.load(path, hashlib.sha256(path.read_bytes()).hexdigest())
    assert value.targetAccountIds == ("local-account:demo324",)
    for changed in [
        {"selfPasswordChange": "true"},
        {"actions": ["REVOKE"]},
        {"administratorPrincipalId": "human:forged"},
    ]:
        path.write_text(json.dumps({**doc, **changed}))
        with pytest.raises(AuthorityError, match="ACCOUNT_POLICY_INVALID"):
            ManagementPolicy.load(path, hashlib.sha256(path.read_bytes()).hexdigest())


def test_real_http_directory_identity_projection_has_no_account_command_write(env):
    repo, _, sessions, authorizer, owner = env
    app = create_workbench_bff(
        sessions,
        authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        route_installers=(install_account_maintenance(owner),),
    )
    with repo.connection_scope() as c:
        before = c.execute(
            "SELECT count(*) AS n FROM browser_identity.local_account_commands"
        ).fetchone()["n"]
    with TestClient(app, base_url="https://testserver") as client:
        _, secret = context(sessions, "demo324")
        client.cookies.set("__Host-workbench_session", secret.value)
        current = client.get(PREFIX + "/session").json()
        response = client.get(PREFIX + "/local-accounts")
        assert response.status_code == 200
        assert response.json()["principal"] == current["principal"]
        assert len(response.json()["accounts"]) == 1
        assert response.json()["accounts"][0]["own"] is True
        assert response.json()["accounts"][0]["allowedActions"] == []
    with repo.connection_scope() as c:
        assert (
            c.execute(
                "SELECT count(*) AS n FROM browser_identity.local_account_commands"
            ).fetchone()["n"]
            == before
        )
