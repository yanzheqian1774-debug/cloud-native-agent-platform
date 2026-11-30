from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from agent_console.authority_configuration import (
    CredentialConfiguration,
    StaticAuthorityGeneration,
)
from agent_console.authority_contracts import (
    AuthorityError,
    AuthorityScope,
    BrowserSession,
    CredentialId,
    GrantSource,
    SessionId,
    TrustedRequestContext,
)
from agent_console.browser_session_application import (
    BrowserSessionPolicy,
    BrowserSessionService,
    StaticGenerationAuthenticator,
)


class MemorySessionRepository:
    def __init__(self) -> None:
        self.nonces: dict[str, datetime] = {}
        self.sessions: dict[str, tuple[str, BrowserSession]] = {}
        self.revoked: set[SessionId] = set()

    def issue_login_nonce(self, digest: str, expires_at: datetime) -> None:
        self.nonces[digest] = expires_at

    def consume_login_nonce(self, digest: str, *, now: datetime) -> bool:
        expires = self.nonces.pop(digest, None)
        return expires is not None and now < expires

    def create_session(self, session: BrowserSession, secret_digest: str) -> None:
        self.sessions[secret_digest] = (secret_digest, session)

    def touch_current_session(
        self,
        secret_digest: str,
        *,
        now: datetime,
        idle_expires_at: datetime,
        recovery_epoch: int,
    ) -> BrowserSession | None:
        item = self.sessions.get(secret_digest)
        if item is None:
            return None
        session = item[1]
        if (
            session.session_id in self.revoked
            or session.recovery_epoch != recovery_epoch
            or now >= session.idle_expires_at
            or now >= session.absolute_expires_at
        ):
            return None
        session = replace(
            session,
            last_seen_at=now,
            idle_expires_at=min(idle_expires_at, session.absolute_expires_at),
        )
        self.sessions[secret_digest] = (secret_digest, session)
        return session

    def read_current_session(
        self, secret_digest: str, *, now: datetime, recovery_epoch: int
    ) -> BrowserSession | None:
        item = self.sessions.get(secret_digest)
        if item is None:
            return None
        session = item[1]
        if (
            session.session_id in self.revoked
            or session.recovery_epoch != recovery_epoch
            or now >= session.idle_expires_at
            or now >= session.absolute_expires_at
        ):
            return None
        return session

    def rotate_session(
        self,
        current_session_id: SessionId,
        replacement: BrowserSession,
        replacement_secret_digest: str,
        *,
        now: datetime,
    ) -> bool:
        if current_session_id in self.revoked:
            return False
        self.revoked.add(current_session_id)
        self.create_session(replacement, replacement_secret_digest)
        return True

    def revoke_session(self, session_id: SessionId, **_: object) -> bool:
        fresh = session_id not in self.revoked
        self.revoked.add(session_id)
        return fresh

    def revoke_credential_sessions(
        self, credential_id: CredentialId, **_: object
    ) -> int:
        matches = [
            session.session_id
            for _, session in self.sessions.values()
            if session.principal.credential_id == credential_id
            and session.session_id not in self.revoked
        ]
        self.revoked.update(matches)
        return len(matches)

    def current_credential_id(
        self, context: TrustedRequestContext, **_: object
    ) -> CredentialId | None:
        return next(
            (
                session.principal.credential_id
                for _, session in self.sessions.values()
                if session.session_id == context.session_id_or_service_credential_id
                and session.session_id not in self.revoked
            ),
            None,
        )


def build_service() -> tuple[
    BrowserSessionService, MemorySessionRepository, list[datetime]
]:
    now = [datetime(2029, 1, 1, tzinfo=UTC)]
    credential = "browser-credential-value"
    generation = StaticAuthorityGeneration(
        generation=3,
        digest="c" * 64,
        policy_version="policy-3",
        audit_source="test",
        credentials=(
            CredentialConfiguration(
                credential_id=CredentialId("credential-alice"),
                credential_sha256=hashlib.sha256(credential.encode()).hexdigest(),
                principal_id="human:alice",
                scope=AuthorityScope("tenant-a", "quality"),
                expires_at=now[0] + timedelta(days=1),
                authentication_source=GrantSource.BROWSER_BOOTSTRAP,
                grants=(),
            ),
        ),
        requestability=(),
        credential_revocation_tombstones=frozenset(),
    )
    values = iter(("nonce", "session-secret", "one", "replacement", "two"))
    repository = MemorySessionRepository()
    service = BrowserSessionService(
        repository,
        StaticGenerationAuthenticator(generation, source=GrantSource.BROWSER_BOOTSTRAP),
        BrowserSessionPolicy(
            login_nonce_lifetime=timedelta(minutes=5),
            idle_lifetime=timedelta(minutes=30),
            absolute_lifetime=timedelta(hours=8),
            csrf_lifetime=timedelta(minutes=10),
        ),
        csrf_signing_key=b"c" * 32,
        recovery_epoch=7,
        clock=lambda: now[0],
        token_factory=lambda: next(values),
    )
    return service, repository, now


def test_nonce_is_single_use_and_session_secret_is_not_persisted() -> None:
    service, repository, _ = build_service()
    nonce = service.issue_login_nonce()
    secret = service.create_session(nonce, "browser-credential-value")

    assert secret.value == "session-secret"
    assert "session-secret" not in repr(repository.sessions)
    session, context = service.authenticate_session(secret.value)
    assert context.principal_id == "human:alice"
    assert session.recovery_epoch == 7
    with pytest.raises(AuthorityError, match="AUTHENTICATION_REQUIRED"):
        service.create_session(nonce, "browser-credential-value")


def test_rotation_logout_expiry_and_csrf_binding() -> None:
    service, _, now = build_service()
    nonce = service.issue_login_nonce()
    secret = service.create_session(nonce, "browser-credential-value")
    session, _ = service.authenticate_session(secret.value)
    csrf = service.issue_csrf(session)
    service.verify_csrf(csrf, session)

    now[0] += timedelta(minutes=11)
    with pytest.raises(AuthorityError, match="CSRF_VALIDATION_FAILED"):
        service.verify_csrf(csrf, session)

    replacement = service.rotate_session(secret.value)
    with pytest.raises(AuthorityError, match="AUTHENTICATION_REQUIRED"):
        service.authenticate_session(secret.value)
    rotated, _ = service.authenticate_session(replacement.value)
    with pytest.raises(AuthorityError, match="CSRF_VALIDATION_FAILED"):
        service.verify_csrf(csrf, rotated)

    service.logout(replacement.value, actor_id="human:alice")
    with pytest.raises(AuthorityError, match="AUTHENTICATION_REQUIRED"):
        service.authenticate_session(replacement.value)

    now[0] += timedelta(hours=9)
    assert now[0] > secret.expires_at


def test_default_authentication_still_touches_and_renews_idle() -> None:
    service, repository, now = build_service()
    nonce = service.issue_login_nonce()
    secret = service.create_session(nonce, "browser-credential-value")
    original = repository.sessions[service._digest(secret.value)][1]
    now[0] += timedelta(minutes=5)

    current, _ = service.authenticate_session(secret.value)

    assert current.last_seen_at == now[0]
    assert current.idle_expires_at == original.idle_expires_at + timedelta(minutes=5)


def test_readonly_authentication_does_not_touch_or_renew_idle(monkeypatch) -> None:
    service, repository, now = build_service()
    nonce = service.issue_login_nonce()
    secret = service.create_session(nonce, "browser-credential-value")
    original = repository.sessions[service._digest(secret.value)][1]
    now[0] += timedelta(minutes=5)

    def forbidden_touch(*args, **kwargs):
        pytest.fail("read-only status authentication must not take the touch path")

    monkeypatch.setattr(repository, "touch_current_session", forbidden_touch)
    current, context = service.authenticate_session(secret.value, touch=False)

    assert current == original
    assert repository.sessions[service._digest(secret.value)][1] == original
    assert context.session_id_or_service_credential_id == original.session_id


@pytest.mark.parametrize("unavailable", ["expired", "revoked"])
def test_readonly_authentication_rechecks_live_session(unavailable) -> None:
    service, repository, now = build_service()
    nonce = service.issue_login_nonce()
    secret = service.create_session(nonce, "browser-credential-value")
    session = repository.sessions[service._digest(secret.value)][1]
    if unavailable == "expired":
        now[0] += timedelta(minutes=31)
    else:
        repository.revoked.add(session.session_id)

    with pytest.raises(AuthorityError, match="AUTHENTICATION_REQUIRED"):
        service.authenticate_session(secret.value, touch=False)


@pytest.mark.parametrize("owner_denied", [False, True])
def test_canonical_status_http_uses_readonly_identity_and_keeps_owner_checks(
    monkeypatch, owner_denied
) -> None:
    from types import SimpleNamespace

    from agent_console import conversation_answer_retention, draft_assistance_api
    from agent_console.draft_assistance_api import install_draft_assistance_routes
    from agent_console.private_conversation import ConversationError
    from agent_console.workbench_bff import (
        PREFIX,
        SESSION_COOKIE,
        WorkbenchBffPolicy,
        create_workbench_bff,
    )
    from fastapi.testclient import TestClient

    service, repository, _ = build_service()
    secret = service.create_session(
        service.issue_login_nonce(), "browser-credential-value"
    )
    calls = []
    read_session = repository.read_current_session

    def fresh_read(*args, **kwargs):
        calls.append("fresh-session")
        return read_session(*args, **kwargs)

    def forbidden_touch(*args, **kwargs):
        pytest.fail("canonical status read must explicitly opt out of session touch")

    monkeypatch.setattr(repository, "read_current_session", fresh_read)
    monkeypatch.setattr(repository, "touch_current_session", forbidden_touch)
    invocation = SimpleNamespace(
        invocation_id="status-invocation", conversation_context=None
    )

    def require_target(actions, context, conversation, message, **kwargs):
        calls.append("resource-owner")
        assert context.principal_id == "human:alice"
        assert (conversation, message, kwargs) == (
            "status-chat",
            "status-message",
            {"allow_archived": True},
        )
        if owner_denied:
            raise ConversationError("CONVERSATION_NOT_FOUND", 404)

    def owner_read(context, identity):
        calls.append("invocation-owner")
        assert context.principal_id == "human:alice" and identity == "status-invocation"
        return {"state": "REQUESTED", "invocationId": identity}

    def retain(actions, context, conversation, value, **kwargs):
        calls.append("retention-owner")
        assert kwargs == {"request_key": "status-key", "message_id": "status-message"}
        return value

    draft = SimpleNamespace(
        repository=SimpleNamespace(
            get_by_key=lambda *args: invocation, get=lambda *args: invocation
        ),
        read=owner_read,
    )
    monkeypatch.setattr(conversation_answer_retention, "require_target", require_target)
    monkeypatch.setattr(conversation_answer_retention, "read_retained", retain)
    monkeypatch.setattr(
        draft_assistance_api, "_payload", lambda value: {"result": value}
    )
    app = create_workbench_bff(
        service,
        SimpleNamespace(),
        WorkbenchBffPolicy("testserver", "https://testserver"),
        route_installers=(install_draft_assistance_routes(draft),),
    )
    app.state.conversation_actions = object()
    with TestClient(app, base_url="https://testserver") as client:
        client.cookies.set(SESSION_COOKIE, secret.value)
        response = client.get(
            PREFIX + "/conversations/status-chat/understanding-results/status-message",
            params={"requestKey": "status-key"},
        )

    if owner_denied:
        assert response.status_code == 404
        assert response.json()["reasonCode"] == "CONVERSATION_NOT_FOUND"
        assert calls == ["fresh-session", "resource-owner"]
    else:
        assert response.status_code == 200
        assert response.json()["result"] == {
            "state": "REQUESTED",
            "invocationId": "status-invocation",
        }
        assert calls == [
            "fresh-session",
            "resource-owner",
            "invocation-owner",
            "retention-owner",
        ]
