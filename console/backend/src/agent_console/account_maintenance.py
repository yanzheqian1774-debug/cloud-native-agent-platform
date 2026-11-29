"""Default-off, bounded Browser Session Authority account commands.

No request payload or password is persisted. Existing operator commands are
unchanged; this owner validates browser identity in the mutation transaction.
"""

import hashlib
import json
import os
import stat
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .authority_contracts import AuthenticationSource, AuthorityError, SessionId
from .development_administrator import GRANT, authorized, configured
from .local_accounts import password_hash, password_matches

ACTIONS = frozenset({"RESET", "ENABLE", "DISABLE", "REVOKE_SESSIONS"})


class ManagementPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schemaVersion: Literal["local-account-maintenance.v1"]
    enabled: Literal[True]
    tenantId: str = Field(min_length=1, max_length=128)
    securityDomain: str = Field(min_length=1, max_length=128)
    administratorPrincipalId: Literal["human:development-admin"]
    administratorAccountId: Literal["local-account:devadmin"]
    targetAccountIds: tuple[str, ...] = Field(min_length=1, max_length=3)
    actions: tuple[Literal["RESET", "ENABLE", "DISABLE", "REVOKE_SESSIONS"], ...] = (
        Field(min_length=1, max_length=4)
    )
    expiresAt: datetime
    selfPasswordChange: bool = False

    @field_validator("expiresAt")
    @classmethod
    def expiry(cls, value):
        if value.tzinfo is None:
            raise ValueError("timezone required")
        return value

    @field_validator("targetAccountIds", "actions")
    @classmethod
    def unique(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("duplicate")
        return values

    @classmethod
    def load(cls, path, expected_sha):
        p = Path(path)
        if not p.is_absolute() or p.is_symlink():
            raise AuthorityError("ACCOUNT_POLICY_INVALID")
        info = p.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()
        ):
            raise AuthorityError("ACCOUNT_POLICY_INVALID")
        raw = p.read_bytes()
        if not expected_sha or hashlib.sha256(raw).hexdigest() != expected_sha:
            raise AuthorityError("ACCOUNT_POLICY_INVALID")
        try:
            return cls.model_validate_json(raw)
        except ValueError as exc:
            raise AuthorityError("ACCOUNT_POLICY_INVALID") from exc


class AccountCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    commandId: UUID
    action: Literal["RESET", "ENABLE", "DISABLE", "REVOKE_SESSIONS"]
    expectedRevision: int = Field(ge=1, le=9223372036854775807)
    newPassword: SecretStr | None = Field(default=None, max_length=256)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    commandId: UUID
    expectedRevision: int = Field(ge=1, le=9223372036854775807)
    currentPassword: SecretStr = Field(max_length=256)
    newPassword: SecretStr = Field(max_length=256)


def command_identity(ctx, account_id, command_id):
    raw = json.dumps(
        [
            ctx.principal_id,
            ctx.scope.tenant_id,
            ctx.scope.security_domain,
            account_id,
            str(command_id),
        ],
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(raw).hexdigest()


class AccountMaintenance:
    def __init__(self, sessions, authorizer, policy=None):
        self.sessions = sessions
        self.authorizer = authorizer
        self.repository = sessions.repository
        self.policy = policy
        self.generation = sessions.authenticator.generation
        self.bindings = {b.credential_id: b for b in self.generation.local_accounts}
        if policy is not None and (
            policy.administratorAccountId not in self.bindings
            or any(a not in self.bindings for a in policy.targetAccountIds)
            or any(
                (
                    self.bindings[a].scope.tenant_id,
                    self.bindings[a].scope.security_domain,
                )
                != (policy.tenantId, policy.securityDomain)
                for a in (*policy.targetAccountIds, policy.administratorAccountId)
            )
        ):
            raise AuthorityError("ACCOUNT_POLICY_INVALID")

    @contextmanager
    def transaction(self, ctx):
        if ctx.authentication_source is not AuthenticationSource.BROWSER_SESSION:
            raise AuthorityError("AUTHENTICATION_REQUIRED")
        with (
            self.authorizer.controller.protected_request() as generation,
            self.repository.connection_scope() as c,
        ):
            if (generation.generation, generation.digest) != (
                self.generation.generation,
                self.generation.digest,
            ):
                raise AuthorityError("AUTHORITY_RECOVERY_REQUIRED")
            # Existing account-command serialization, account-before-session.
            c.execute("SELECT pg_advisory_xact_lock(3240036)")
            self.authorizer.authorization.require_current_context(
                ctx,
                (GRANT,),
                now=self.sessions.clock(),
                generation=generation.generation,
                recovery_epoch=self.sessions.recovery_epoch,
                connection=c,
            )
            yield c

    def _own_binding(self, c, ctx):
        row = c.execute(
            "SELECT credential_id FROM browser_identity.sessions WHERE session_id=%s",
            (ctx.session_id_or_service_credential_id,),
        ).fetchone()
        b = self.bindings.get(row["credential_id"]) if row else None
        if b is None or b.principal_id != ctx.principal_id or b.scope != ctx.scope:
            raise AuthorityError("AUTHENTICATION_REQUIRED")
        return b

    def _manager(self, c, ctx):
        p = self.policy
        if (
            p is None
            or p.expiresAt <= self.sessions.clock()
            or (ctx.principal_id, ctx.scope.tenant_id, ctx.scope.security_domain)
            != (p.administratorPrincipalId, p.tenantId, p.securityDomain)
        ):
            return False
        b = self._own_binding(c, ctx)
        return bool(
            b.credential_id == p.administratorAccountId
            and configured(self.generation, ctx, b)
            and authorized(
                self.authorizer.authorization,
                ctx,
                generation=self.generation.generation,
                recovery_epoch=self.sessions.recovery_epoch,
                connection=c,
            )
        )

    def _target(self, c, ctx, account_id, action=None, *, own=False):
        b = self.bindings.get(account_id)
        if own:
            if (
                self.policy is None
                or not self.policy.selfPasswordChange
                or self.policy.expiresAt <= self.sessions.clock()
                or self._own_binding(c, ctx) != b
                or (ctx.scope.tenant_id, ctx.scope.security_domain)
                != (self.policy.tenantId, self.policy.securityDomain)
            ):
                raise AuthorityError("ACCOUNT_ACTION_FORBIDDEN")
        elif (
            not self._manager(c, ctx)
            or account_id not in self.policy.targetAccountIds
            or (action is not None and action not in self.policy.actions)
        ):
            raise AuthorityError("ACCOUNT_ACTION_FORBIDDEN")
        if b is None or b.scope != ctx.scope:
            raise AuthorityError("ACCOUNT_ACTION_FORBIDDEN")
        return b

    def _row(self, c, account_id):
        row = c.execute(
            "SELECT "
            "account_id,username,principal_id,tenant_id,security_domain,"
            "status,revision "
            "FROM browser_identity.local_accounts WHERE account_id=%s FOR UPDATE",
            (account_id,),
        ).fetchone()
        binding = self.bindings.get(account_id)
        if row is None or binding is None:
            raise AuthorityError("LOCAL_ACCOUNT_UNAVAILABLE")
        if (
            row["username"],
            row["principal_id"],
            row["tenant_id"],
            row["security_domain"],
        ) != (
            binding.username,
            binding.principal_id,
            binding.scope.tenant_id,
            binding.scope.security_domain,
        ):
            raise AuthorityError("ACCOUNT_BINDING_INVALID")
        return row

    def directory(self, ctx):
        with self.transaction(ctx) as c:
            own = self._own_binding(c, ctx)
            manager = self._manager(c, ctx)
            ids = self.policy.targetAccountIds if manager else ()
            records = []
            for account_id in dict.fromkeys((own.credential_id, *ids)):
                row = self._row(c, account_id)
                records.append(
                    {
                        "accountId": account_id,
                        "username": row["username"],
                        "status": row["status"],
                        "revision": row["revision"],
                        "own": account_id == own.credential_id,
                        "allowedActions": list(self.policy.actions)
                        if manager and account_id in ids and row["status"] != "REVOKED"
                        else [],
                    }
                )
            p = self.policy
            return {
                "schemaVersion": "local-account-directory.v1",
                "principal": {
                    "principalId": ctx.principal_id,
                    "tenantId": ctx.scope.tenant_id,
                    "securityDomain": ctx.scope.security_domain,
                },
                "accounts": records,
                "selfPasswordChange": bool(
                    p
                    and p.selfPasswordChange
                    and p.expiresAt > self.sessions.clock()
                    and (ctx.scope.tenant_id, ctx.scope.security_domain)
                    == (p.tenantId, p.securityDomain)
                ),
            }

    def _receipt(self, c, row):
        result = {
            "schemaVersion": "local-account-command.v1",
            "state": "COMMITTED",
            "accountId": row["account_id"],
            "action": row["action"],
            "revision": row["revision"],
            "actorId": row["operator_id"],
            "recordedAt": row["recorded_at"].isoformat(),
        }
        if row["action"] == "REVOKE_SESSIONS":
            reason = row["command_id"].removeprefix("browser-account:").upper()
            result["revokedSessions"] = c.execute(
                "SELECT count(*) AS n FROM browser_identity.session_revocation_facts r "
                "JOIN browser_identity.sessions s USING(session_id) "
                "WHERE r.reason_category=%s AND r.actor_id=%s AND s.credential_id=%s",
                (reason, row["operator_id"], row["account_id"]),
            ).fetchone()["n"]
        return result

    def read_command(self, ctx, account_id, command_id):
        with self.transaction(ctx) as c:
            own = self._own_binding(c, ctx).credential_id == account_id
            # Reading a committed own-password receipt is identity-bound, not a
            # new password-change permission or a model/authority request.
            if not own:
                self._target(c, ctx, account_id)
            key = "browser-account:" + command_identity(ctx, account_id, command_id)
            row = c.execute(
                "SELECT * FROM browser_identity.local_account_commands WHERE "
                "command_id=%s",
                (key,),
            ).fetchone()
            if row is None:
                return {
                    "schemaVersion": "local-account-command.v1",
                    "state": "NOT_FOUND",
                }
            if (
                row["account_id"] != account_id
                or row["operator_id"] != ctx.principal_id
                or row["action"] not in ACTIONS | {"PASSWORD_CHANGE"}
            ):
                raise AuthorityError("ACCOUNT_COMMAND_UNAVAILABLE")
            return self._receipt(c, row)

    def execute(self, ctx, account_id, command):
        own = isinstance(command, PasswordChange)
        action = "PASSWORD_CHANGE" if own else command.action
        secret = command.newPassword
        password = secret.get_secret_value() if secret is not None else None
        if own or action == "RESET":
            encoded = password_hash(password)
        elif secret is not None:
            raise AuthorityError("LOCAL_ACCOUNT_COMMAND_INVALID")
        else:
            encoded = None
        with self.transaction(ctx) as c:
            self._target(c, ctx, account_id, action, own=own)
            key = "browser-account:" + command_identity(
                ctx, account_id, command.commandId
            )
            replay = c.execute(
                "SELECT * FROM browser_identity.local_account_commands WHERE "
                "command_id=%s",
                (key,),
            ).fetchone()
            if replay:
                expected = replay["revision"] - (
                    0 if action == "REVOKE_SESSIONS" else 1
                )
                valid = (
                    replay["account_id"],
                    replay["action"],
                    replay["operator_id"],
                    expected,
                ) == (account_id, action, ctx.principal_id, command.expectedRevision)
                if encoded:
                    old = c.execute(
                        "SELECT password_hash FROM "
                        "browser_identity.local_account_passwords "
                        "WHERE account_id=%s AND revision=%s",
                        (account_id, replay["revision"]),
                    ).fetchone()
                    valid = bool(
                        valid
                        and old
                        and password_matches(password, old["password_hash"])
                    )
                if not valid:
                    raise AuthorityError("IDEMPOTENCY_PAYLOAD_CONFLICT")
                return self._receipt(c, replay)
            row = self._row(c, account_id)
            if row["status"] == "REVOKED":
                raise AuthorityError("LOCAL_ACCOUNT_UNAVAILABLE")
            if row["revision"] != command.expectedRevision:
                raise AuthorityError("ACCOUNT_REVISION_CONFLICT")
            if own:
                old = c.execute(
                    "SELECT password_hash FROM "
                    "browser_identity.local_account_passwords "
                    "WHERE account_id=%s AND revision=%s",
                    (account_id, row["revision"]),
                ).fetchone()
                if not old or not password_matches(
                    command.currentPassword.get_secret_value(), old["password_hash"]
                ):
                    raise AuthorityError("ACCOUNT_CURRENT_PASSWORD_INVALID")
            now = self.sessions.clock()
            revision = row["revision"]
            if action == "REVOKE_SESSIONS":
                rows = c.execute(
                    "SELECT s.session_id FROM browser_identity.sessions s "
                    "LEFT JOIN browser_identity.session_revocation_facts r "
                    "USING(session_id) "
                    "WHERE s.credential_id=%s AND r.session_id IS NULL FOR UPDATE OF s",
                    (account_id,),
                ).fetchall()
                for session in rows:
                    self.repository._insert_session_revocation(
                        c,
                        SessionId(session["session_id"]),
                        reason=key.removeprefix("browser-account:").upper(),
                        actor_id=ctx.principal_id,
                        now=now,
                    )
            else:
                revision += 1
                status = {"ENABLE": "ENABLED", "DISABLE": "DISABLED"}.get(
                    action, row["status"]
                )
                if encoded is None:
                    encoded = c.execute(
                        "SELECT password_hash FROM "
                        "browser_identity.local_account_passwords "
                        "WHERE account_id=%s AND revision=%s",
                        (account_id, row["revision"]),
                    ).fetchone()["password_hash"]
                c.execute(
                    "UPDATE browser_identity.local_accounts SET status=%s,revision=%s "
                    "WHERE account_id=%s",
                    (status, revision, account_id),
                )
                c.execute(
                    "INSERT INTO browser_identity.local_account_passwords "
                    "VALUES(%s,%s,%s,%s)",
                    (account_id, revision, encoded, now),
                )
            c.execute(
                "INSERT INTO browser_identity.local_account_commands "
                "VALUES(%s,%s,%s,%s,%s,%s)",
                (key, account_id, action, revision, ctx.principal_id, now),
            )
            self.repository._audit(
                c,
                event_type="LOCAL_ACCOUNT_" + action,
                actor_id=ctx.principal_id,
                outcome="COMMITTED",
                reason=action,
                occurred_at=now,
                scope=ctx.scope,
                subject_id=account_id,
                generation=self.generation.generation,
                recovery_epoch=self.sessions.recovery_epoch,
            )
            return self._receipt(
                c,
                {
                    "command_id": key,
                    "account_id": account_id,
                    "action": action,
                    "revision": revision,
                    "operator_id": ctx.principal_id,
                    "recorded_at": now,
                },
            )
