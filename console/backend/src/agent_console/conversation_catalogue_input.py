"""Opt-in, purpose-bound metadata only; not source selection or execution."""

import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime

from .draft_assistance import DraftAssistanceError, DraftScope
from .plan_suggestion_domain import ExactReference
from .private_conversation import digest

REVISION = "v5-catalogue-understanding"
VERSION = "conversation-understanding-wire.v5-catalogue"
KIND = "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V1"
PURPOSE = "FIRST_CONVERSATION_UNDERSTANDING_METADATA"
SCHEMAS = frozenset(
    {
        "document-review-source.v1",
        "tabular-diagnostic-source.v1",
        "sales-diagnostic-source.v1",
        "synthetic-delivery-source.v1",
    }
)
_binding = ContextVar("purpose_admitted_conversation_catalogue", default=None)


def require(value, reason="CATALOGUE_INPUT_INVALID"):
    if not value:
        raise DraftAssistanceError(reason)


@dataclass(frozen=True)
class CataloguePurposePolicy:
    """Explicit operator-owned disclosure permission, separate from exact READ.

    Not a grant writer. The caller must pin this document via normal composition.
    No environment-variable or browser field can enable it.
    """

    enabled: bool
    subject: str
    tenant: str
    domain: str
    profile_revision: str
    profile_digest: str
    authorization_reference_digest: str
    expires_at: datetime
    purpose: str = PURPOSE
    maximum_candidates: int = 8
    maximum_frame_bytes: int = 12000
    statement_timeout_ms: int = 250

    def __post_init__(self):
        require(type(self.enabled) is bool and self.purpose == PURPOSE)
        require(self.expires_at.tzinfo is not None)
        require(
            1 <= self.maximum_candidates <= 8
            and 1024 <= self.maximum_frame_bytes <= 12000
        )
        require(1 <= self.statement_timeout_ms <= 500)
        for value in (self.profile_digest, self.authorization_reference_digest):
            require(
                isinstance(value, str)
                and len(value) == 64
                and all(c in "0123456789abcdef" for c in value)
            )
        require(
            all(
                isinstance(x, str) and 0 < len(x) <= 200
                for x in (self.subject, self.tenant, self.domain, self.profile_revision)
            )
        )

    @property
    def policy_digest(self):
        return digest({**self.__dict__, "expires_at": self.expires_at.isoformat()})

    def permits(self, context, profile, now):
        return bool(
            self.enabled
            and now < self.expires_at
            and (
                context.principal_id,
                context.scope.tenant_id,
                context.scope.security_domain,
                profile.profile_revision_id,
                profile.profile_digest,
            )
            == (
                self.subject,
                self.tenant,
                self.domain,
                self.profile_revision,
                self.profile_digest,
            )
        )


def identity(context, conversation, message, version):
    return {
        "actor": context.principal_id,
        "tenant": context.scope.tenant_id,
        "domain": context.scope.security_domain,
        "conversation": conversation,
        "message": message,
        "journalVersion": version,
    }


def dependency_digest(items):
    return digest(
        [
            {
                k: item[k]
                for k in ("source", "sourceContentDigest", "sourceSchema", "token")
            }
            for item in items
        ]
    )


def token_for(binding, item, policy_digest):
    return digest(
        {
            "version": KIND,
            "binding": binding,
            "candidate": item,
            "purposePolicyDigest": policy_digest,
        }
    )


def project(items, binding, policy, *, status="AVAILABLE"):
    candidates, truncated = [], False
    for item in items:
        if len(candidates) >= policy.maximum_candidates:
            truncated = True
            break
        if item.get("synthetic") is not True or item.get("sourceSchema") not in SCHEMAS:
            continue
        exact = ExactReference.model_validate(item["source"]).model_dump(mode="json")
        content_digest = item["sourceContentDigest"]
        require(
            isinstance(content_digest, str)
            and len(content_digest) == 64
            and all(c in "0123456789abcdef" for c in content_digest)
        )
        entry = {
            "source": exact,
            "sourceContentDigest": content_digest,
            "sourceSchema": item["sourceSchema"],
        }
        for key in ("name", "label"):
            value = item.get(key)
            if isinstance(value, str) and 0 < len(value) <= 400:
                entry[key] = value
            elif value:
                truncated = True
        for key in ("periods", "documentTitles"):
            value = item.get(key)
            if isinstance(value, list):
                bounded = [x for x in value[:4] if isinstance(x, str) and len(x) <= 400]
                if bounded:
                    entry[key] = bounded
                truncated |= len(bounded) != len(value)
        # No body, summary, credentials, system, timestamps, inferred role, invented
        # recommendation or claim of complete/available execution operations.
        entry["token"] = token_for(binding, entry, policy.policy_digest)
        proposed = [*candidates, entry]
        if (
            len(json.dumps(proposed, ensure_ascii=False).encode())
            > policy.maximum_frame_bytes - 1024
        ):
            truncated = True
            break
        candidates = proposed
    frame = {
        "kind": KIND,
        "purpose": PURPOSE,
        "purposePolicyDigest": policy.policy_digest,
        "binding": binding,
        "status": status
        if candidates or status != "AVAILABLE"
        else "EMPTY_OR_NOT_READABLE",
        "coverage": "AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_ONLY",
        "truncated": truncated,
        "candidates": candidates,
        "executionStarted": False,
    }
    frame["frameDigest"] = digest(frame)
    require(
        len(json.dumps(frame, ensure_ascii=False).encode())
        <= policy.maximum_frame_bytes
    )
    return frame


def validate_frame(frame):
    require(
        isinstance(frame, dict)
        and set(frame)
        == {
            "kind",
            "purpose",
            "purposePolicyDigest",
            "binding",
            "status",
            "coverage",
            "truncated",
            "candidates",
            "executionStarted",
            "frameDigest",
        }
    )
    require(
        frame["kind"] == KIND
        and frame["purpose"] == PURPOSE
        and frame["executionStarted"] is False
    )
    require(
        frame["frameDigest"]
        == digest({k: v for k, v in frame.items() if k != "frameDigest"})
    )
    require(
        frame["coverage"] == "AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_ONLY"
        and type(frame["truncated"]) is bool
    )
    require(
        frame["status"]
        in {"AVAILABLE", "EMPTY_OR_NOT_READABLE", "UNAVAILABLE", "PURPOSE_NOT_ADMITTED"}
    )
    binding = frame["binding"]
    require(
        isinstance(binding, dict)
        and set(binding)
        == {"actor", "tenant", "domain", "conversation", "message", "journalVersion"}
    )
    require(type(binding["journalVersion"]) is int and binding["journalVersion"] >= 0)
    require(
        all(
            isinstance(v, str) and 0 < len(v) <= 200
            for k, v in binding.items()
            if k != "journalVersion"
        )
    )
    require(isinstance(frame["candidates"], list) and len(frame["candidates"]) <= 8)
    if frame["status"] != "AVAILABLE":
        require(not frame["candidates"])
    for item in frame["candidates"]:
        require(
            isinstance(item, dict)
            and set(item)
            <= {
                "source",
                "sourceContentDigest",
                "sourceSchema",
                "name",
                "label",
                "periods",
                "documentTitles",
                "token",
            }
        )
        require(item.get("sourceSchema") in SCHEMAS)
        ExactReference.model_validate(item["source"])
        require(
            item["token"]
            == token_for(
                binding,
                {k: v for k, v in item.items() if k != "token"},
                frame["purposePolicyDigest"],
            )
        )
    require(len(json.dumps(frame, ensure_ascii=False).encode()) <= 12000)
    return frame


@dataclass(frozen=True)
class CatalogueBinding:
    port: object
    context: object
    frame: dict
    snapshot: dict


@contextmanager
def bind_catalogue(value):
    token = _binding.set(value)
    try:
        yield
    finally:
        _binding.reset(token)


def current_catalogue():
    return _binding.get()


class ConversationCatalogueInput:
    def __init__(self, access, policy, service, *, clock=lambda: datetime.now(UTC)):
        require(
            (service.profile.adapter_revision, service.profile.output_schema_version)
            == (REVISION, VERSION),
            "CATALOGUE_PROFILE_REQUIRED",
        )
        self.access, self.policy, self.service, self.clock = (
            access,
            policy,
            service,
            clock,
        )

    def existing(self, context, key):
        return self.service.repository.get_by_key(
            DraftScope.from_context(context), context.principal_id, key
        )

    def _version(self, call, conversation, message):
        from .conversation_goal_selection import selected_journal

        row = selected_journal(
            call.connection, call.context, conversation, message_id=message
        )
        return row["version"] if row else 0

    def prepare(self, context, conversation, message):
        from .conversation_relation_context import sealed_snapshot
        from .conversation_sources import sources

        snapshot = sealed_snapshot(
            conversation,
            message,
            None,
            {
                "goal": None,
                "scope": None,
                "stage": "INITIAL_UNDERSTANDING",
                "currentQuestion": None,
            },
        )
        base = identity(context, conversation, message, 0)
        if not self.policy.permits(context, self.service.profile, self.clock()):
            frame = project([], base, self.policy, status="PURPOSE_NOT_ADMITTED")
            snapshot["input"]["catalogueFrameDigest"] = frame["frameDigest"]
            snapshot["contextDigest"] = digest(
                {
                    "snapshot": snapshot["contextDigest"],
                    "catalogue": frame["frameDigest"],
                }
            )
            return CatalogueBinding(self, context, frame, snapshot)

        def read(call):
            # Existing access owner proves chat/credential/current generation and
            # every source independently proves published exact READ.
            call.connection.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (str(self.policy.statement_timeout_ms),),
            )
            owned = self.access.records.owned(call.connection, context, conversation)
            require(
                owned["owner_id"] == context.principal_id and not owned["archived_at"]
            )
            original = call.connection.execute(
                "SELECT 1 FROM private_conversation.messages m WHERE tenant_id=%s "
                "AND security_domain=%s AND conversation_id=%s AND message_id=%s "
                "AND author_id=%s AND NOT EXISTS (SELECT 1 FROM "
                "private_conversation.message_facts f WHERE f.tenant_id=m.tenant_id "
                "AND f.security_domain=m.security_domain "
                "AND f.conversation_id=m.conversation_id "
                "AND f.message_id=m.message_id)",
                (
                    context.scope.tenant_id,
                    context.scope.security_domain,
                    conversation,
                    message,
                    context.principal_id,
                ),
            ).fetchone()
            require(bool(original), "CATALOGUE_MESSAGE_CHANGED")
            version = self._version(call, conversation, message)
            base["journalVersion"] = version
            observation = {}
            items = sources(
                self.access.automation,
                call,
                catalogue_limit=self.policy.maximum_candidates + 1,
                catalogue_deadline=time.monotonic()
                + self.policy.statement_timeout_ms / 1000,
                catalogue_observation=observation,
            )
            require(
                version == self._version(call, conversation, message),
                "CATALOGUE_JOURNAL_CHANGED",
            )
            frame = project(
                items, identity(context, conversation, message, version), self.policy
            )
            frame["truncated"] |= observation.get("scanLimitReached", False)
            frame["frameDigest"] = digest(
                {k: v for k, v in frame.items() if k != "frameDigest"}
            )
            return frame

        try:
            frame = self.access.execute(context, conversation, read)
        except DraftAssistanceError:
            raise
        except Exception:
            # Availability is unknown, not evidence of no sources; no error text
            # or protected content enters the model or client.
            frame = project([], base, self.policy, status="UNAVAILABLE")
        snapshot["input"]["catalogueFrameDigest"] = frame["frameDigest"]
        snapshot["contextDigest"] = digest(
            {"snapshot": snapshot["contextDigest"], "catalogue": frame["frameDigest"]}
        )
        return CatalogueBinding(self, context, frame, snapshot)

    def recheck(self, binding, selected, *, all_inputs=False):
        from .conversation_source_input import read_selected

        frame = validate_frame(binding.frame)
        context, key = binding.context, frame["binding"]
        require(
            self.policy.permits(context, self.service.profile, self.clock()),
            "CATALOGUE_PURPOSE_CHANGED",
        )
        require(
            key
            == identity(
                context, key["conversation"], key["message"], key["journalVersion"]
            )
        )
        require(frame["purposePolicyDigest"] == self.policy.policy_digest)
        candidates = {x["token"]: x for x in frame["candidates"]}
        require(
            len(selected) <= (8 if all_inputs else 2)
            and len(set(selected)) == len(selected)
        )

        def read(call):
            require(
                self._version(call, key["conversation"], key["message"])
                == key["journalVersion"],
                "CATALOGUE_JOURNAL_CHANGED",
            )
            for token in selected:
                require(token in candidates, "CATALOGUE_SUGGESTION_INVALID")
                # Re-read the ORIGINAL exact tuple; never refresh catalogue or
                # substitute the latest publication after a prepared request.
                read_selected(self.access.automation, call, candidates[token])

        self.access.execute(context, key["conversation"], read)
        return [
            {
                "token": token,
                "frameDigest": frame["frameDigest"],
                "state": "CURRENT_READ_VERIFIED",
                "source": candidates[token]["source"],
                "sourceContentDigest": candidates[token]["sourceContentDigest"],
            }
            for token in selected
        ]
