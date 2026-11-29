"""Fixed non-business acceptance identity, not registration or new account rights."""

import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import test_development_administrator as legacy
from agent_console.account_maintenance import (
    AccountCommand,
    AccountMaintenance,
    ManagementPolicy,
    PasswordChange,
)
from agent_console.account_maintenance_api import install_account_maintenance
from agent_console.authority_configuration import StaticAuthorityLoader
from agent_console.authority_contracts import (
    AuthorityError,
    ControlState,
    ExactGrant,
    GrantSource,
)
from agent_console.authority_foundation import (
    ActivationBarrier,
    AuthorityGenerationController,
    AuthorityReadiness,
)
from agent_console.authority_recovery import HostControlRecord, HostRecoveryControl
from agent_console.browser_session_application import (
    BrowserSessionService,
    StaticGenerationAuthenticator,
)
from agent_console.grant_administration_application import GenerationAuthorizationReader
from agent_console.workbench_bff import WorkbenchBffPolicy, create_workbench_bff
from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization
from fastapi.testclient import TestClient

USER = "account-maintenance-acceptance"
PRINCIPAL = "human:" + USER
ACCOUNT = "local-account:" + USER
PASSWORD = "synthetic-account-acceptance-only-324"
NEW = "synthetic-account-acceptance-new-324"
SCRIPTS = Path(__file__).parents[3] / "scripts/acceptance/s5_324_accounts.py"


def source_credential():
    return {
        "credentialId": "acceptance-bootstrap-only",
        "credentialSha256": "0" * 64,
        "principalId": PRINCIPAL,
        "tenantId": "s5-323-demo",
        "securityDomain": "isolated-real-demo",
        "expiresAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "authenticationSource": "BROWSER_BOOTSTRAP",
        "grants": [],
    }


def private_json(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def admin_context(service):
    secret = legacy.login(service, "devadmin")
    return service.authenticate_session(secret.value)[1]


@pytest.fixture
def target(monkeypatch, tmp_path):
    if not legacy.URL:
        pytest.skip("exclusive PostgreSQL required")
    saved = {}
    parser = StaticAuthorityLoader._parse

    def capture(document, *, digest):
        saved["document"] = copy.deepcopy(document)
        return parser(document, digest=digest)

    with monkeypatch.context() as patch:
        patch.setattr(StaticAuthorityLoader, "_parse", staticmethod(capture))
        generator = legacy.setup.__wrapped__()
        repo, old, old_service, _ = next(generator)
    try:
        with repo.connection_scope() as c:
            rows = c.execute(
                "SELECT * FROM browser_identity.local_accounts ORDER BY account_id"
            ).fetchall()
            hashes = c.execute(
                "SELECT * FROM browser_identity.local_account_passwords "
                "ORDER BY account_id,revision"
            ).fetchall()
            commands = c.execute(
                "SELECT * FROM browser_identity.local_account_commands "
                "ORDER BY command_id"
            ).fetchall()
        control = HostRecoveryControl(tmp_path / "control.json")
        control.replace(
            HostControlRecord(
                1,
                1,
                ControlState.ACTIVE,
                "isolated-target",
                1,
                old.digest,
                "operator:test",
            )
        )
        controller = AuthorityGenerationController(
            ActivationBarrier(old),
            repo,
            control,
            AuthorityReadiness(1, old.digest, 1, "isolated-target"),
        )
        document = copy.deepcopy(saved["document"])
        document["generation"] += 1
        document["credentials"].append(source_credential())
        document["localAccounts"].append(
            {"username": USER, "grantSourceCredentialId": "acceptance-bootstrap-only"}
        )
        generation_path = tmp_path / "generation.json"
        generation_sha = private_json(generation_path, document)
        candidate = StaticAuthorityLoader.load(
            generation_path, expected_digest=generation_sha
        )
        assert all(
            next(
                a
                for a in candidate.local_accounts
                if a.credential_id == b.credential_id
            )
            == b
            for b in old.local_accounts
        )
        controller.activate(
            candidate,
            control_epoch=2,
            operator_id="operator:isolated-account-target",
            now=datetime.now(UTC),
        )
        with repo.connection_scope() as c:
            assert (
                c.execute(
                    "SELECT * FROM browser_identity.local_accounts ORDER BY account_id"
                ).fetchall()
                == rows
            )
            assert (
                c.execute(
                    "SELECT * FROM browser_identity.local_account_passwords "
                    "ORDER BY account_id,revision"
                ).fetchall()
                == hashes
            )
            assert (
                c.execute(
                    "SELECT * FROM browser_identity.local_account_commands "
                    "ORDER BY command_id"
                ).fetchall()
                == commands
            )
        service = BrowserSessionService(
            repo,
            StaticGenerationAuthenticator(
                candidate, source=GrantSource.BROWSER_BOOTSTRAP
            ),
            old_service.policy,
            csrf_signing_key=b"a" * 32,
            recovery_epoch=1,
        )
        reader = GenerationAuthorizationReader(candidate, repo, repo, recovery_epoch=1)
        authorizer = WorkbenchOwnerAuthorization(controller, repo, reader)
        with pytest.raises(AuthorityError):
            legacy.login(service, USER, PASSWORD)
        # Current normal CLI path, with synthetic private files only. The owner
        # creates this already-configured binding; no migration or stage command.
        runtime_path = tmp_path / "runtime.json"
        private_json(
            runtime_path,
            {
                "generationPath": str(generation_path),
                "generationDigest": generation_sha,
                "databaseUrl": repo.pool.conninfo,
                "migrationPath": str(legacy.MIGRATION),
                "operatorId": "operator:isolated-account-target",
            },
        )
        password_file = tmp_path / "password.txt"
        password_file.write_text(PASSWORD)
        password_file.chmod(0o600)
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS),
                "CREATE",
                "--runtime",
                str(runtime_path),
                "--username",
                USER,
                "--password-file",
                str(password_file),
                "--command-id",
                "isolated-target-create",
            ],
            # pytest's configured sys.path is not inherited by a real child.
            # Resolve only the CLI's production package from this candidate;
            # the full runner may deliberately expose only its observer module.
            cwd=SCRIPTS.parents[2],
            env={
                **os.environ,
                "PYTHONPATH": str(SCRIPTS.parents[2] / "console/backend/src"),
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert json.loads(result.stdout)["revision"] == 1
        assert PASSWORD not in result.stdout + result.stderr
        policy = ManagementPolicy(
            schemaVersion="local-account-maintenance.v1",
            enabled=True,
            tenantId="s5-323-demo",
            securityDomain="isolated-real-demo",
            administratorPrincipalId="human:development-admin",
            administratorAccountId="local-account:devadmin",
            targetAccountIds=(ACCOUNT,),
            actions=("RESET", "ENABLE", "DISABLE", "REVOKE_SESSIONS"),
            expiresAt=datetime.now(UTC) + timedelta(hours=1),
            selfPasswordChange=True,
        )
        owner = AccountMaintenance(service, authorizer, policy)
        yield repo, old, candidate, service, reader, authorizer, owner
    finally:
        with suppress(StopIteration):
            next(generator)


def test_fixed_target_real_cli_login_zero_business_rights_and_old_bindings(target):
    _repo, _old, candidate, service, reader, authorizer, owner = target
    app = create_workbench_bff(
        service,
        authorizer,
        WorkbenchBffPolicy("127.0.0.1", "https://127.0.0.1"),
        route_installers=(install_account_maintenance(owner),),
    )
    with TestClient(app, base_url="https://127.0.0.1") as client:
        nonce = service.issue_login_nonce()
        response = client.post(
            "/api/workbench/v1/session",
            data={"loginNonce": nonce, "username": USER, "password": PASSWORD},
            follow_redirects=False,
            headers={"Origin": "https://127.0.0.1"},
        )
        assert response.status_code == 303
        session = client.get("/api/workbench/v1/session")
        assert (
            session.status_code == 200
            and session.json()["principal"]["principalId"] == PRINCIPAL
        )
        directory = client.get("/api/workbench/v1/local-accounts").json()
        assert (
            len(directory["accounts"]) == 1
            and directory["accounts"][0]["allowedActions"] == []
        )
    secret = legacy.login(service, USER, PASSWORD)
    _, ctx = service.authenticate_session(secret.value)
    assert reader.has_current_grants(
        ctx,
        (
            ExactGrant("BUSINESS_PROBLEM", "CREATE", "business-problem:collection"),
            ExactGrant("MODEL_GOVERNANCE", "INVOKE_MODEL", "model:any"),
            ExactGrant("KNOWLEDGE", "READ_RESOURCE", "knowledge:any"),
        ),
        now=service.clock(),
        generation=candidate.generation,
        recovery_epoch=1,
    ) == (False, False, False)
    assert (
        next(a for a in candidate.local_accounts if a.credential_id == ACCOUNT).grants
        == ()
    )
    for user in ("demo324", "reviewer324", "devadmin"):
        legacy.login(service, user, legacy.PASSWORD)
    absent = AccountMaintenance(service, authorizer)
    with pytest.raises(AuthorityError, match="ACCOUNT_ACTION_FORBIDDEN"):
        absent.execute(
            admin_context(service),
            ACCOUNT,
            AccountCommand(commandId=uuid4(), action="DISABLE", expectedRevision=1),
        )


def test_dedicated_target_reset_self_change_disable_enable_revoke_original_owners(
    target,
):
    _, _, _, service, _, _, owner = target
    admin = admin_context(service)
    receipt = owner.execute(
        admin,
        ACCOUNT,
        AccountCommand(
            commandId=uuid4(), action="RESET", expectedRevision=1, newPassword=NEW
        ),
    )
    assert receipt["revision"] == 2
    secret = legacy.login(service, USER, NEW)
    _, ctx = service.authenticate_session(secret.value)
    change = PasswordChange(
        commandId=uuid4(), expectedRevision=2, currentPassword=NEW, newPassword=PASSWORD
    )
    assert owner.execute(ctx, ACCOUNT, change)["action"] == "PASSWORD_CHANGE"
    with pytest.raises(AuthorityError):
        service.authenticate_session(secret.value)
    fresh = legacy.login(service, USER, PASSWORD)
    revoke = AccountCommand(
        commandId=uuid4(), action="REVOKE_SESSIONS", expectedRevision=3
    )
    receipt = owner.execute(admin, ACCOUNT, revoke)
    assert receipt["revision"] == 3 and receipt["revokedSessions"] == 2
    with pytest.raises(AuthorityError):
        service.authenticate_session(fresh.value)
    newer = legacy.login(service, USER, PASSWORD)
    assert owner.execute(admin, ACCOUNT, revoke) == receipt
    service.authenticate_session(newer.value)
    assert (
        owner.execute(
            admin,
            ACCOUNT,
            AccountCommand(commandId=uuid4(), action="DISABLE", expectedRevision=3),
        )["revision"]
        == 4
    )
    with pytest.raises(AuthorityError):
        legacy.login(service, USER, PASSWORD)
    assert (
        owner.execute(
            admin,
            ACCOUNT,
            AccountCommand(commandId=uuid4(), action="ENABLE", expectedRevision=4),
        )["revision"]
        == 5
    )
    with pytest.raises(AuthorityError):
        service.authenticate_session(newer.value)
    legacy.login(service, USER, PASSWORD)


def test_unconfigured_target_cli_rejects_before_database_and_no_arbitrary_binding(
    tmp_path, monkeypatch
):
    # Empty grants are lawful for this fixed identity, not business permission.
    document = {
        "schemaVersion": "static-authority-generation.v1",
        "generation": 1,
        "policyVersion": "test",
        "auditSource": "isolated",
        "credentials": [source_credential()],
        "requestability": [],
        "credentialRevocationTombstones": [],
        "staticGrantRevocationTombstones": [],
        "localAccounts": [],
    }
    path = tmp_path / "old-generation.json"
    sha = private_json(path, document)
    module_spec = importlib.util.spec_from_file_location(
        "fixed_target_account_cli", SCRIPTS
    )
    cli = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(cli)
    runtime = tmp_path / "runtime.json"
    private_json(
        runtime,
        {
            "generationPath": str(path),
            "generationDigest": sha,
            "databaseUrl": "DO_NOT_CONNECT",
        },
    )

    def forbidden(*_, **__):
        raise AssertionError("database must not open")

    monkeypatch.setattr(cli, "PostgresAuthorityRepository", forbidden)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPTS),
            "CREATE",
            "--runtime",
            str(runtime),
            "--username",
            USER,
            "--command-id",
            "not-configured",
        ],
    )
    original_mask = os.umask(0o077)
    try:
        with pytest.raises(ValueError, match="LOCAL_ACCOUNT_BINDING_NOT_CONFIGURED"):
            cli.main()
    finally:
        os.umask(original_mask)
    document["localAccounts"] = [
        {
            "username": "arbitrary-user",
            "grantSourceCredentialId": "acceptance-bootstrap-only",
        }
    ]
    with pytest.raises(AuthorityError, match="AUTHORITY_CONFIGURATION_INVALID"):
        StaticAuthorityLoader._parse(document, digest="a" * 64)
    document["localAccounts"][0]["username"] = USER
    document["credentials"][0]["principalId"] = "human:forged"
    with pytest.raises(AuthorityError, match="AUTHORITY_CONFIGURATION_INVALID"):
        StaticAuthorityLoader._parse(document, digest="a" * 64)
