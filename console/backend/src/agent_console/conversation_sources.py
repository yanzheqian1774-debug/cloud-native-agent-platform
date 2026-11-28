"""Readable published analysis sources, independent of historical business plans."""

import json
import time
from dataclasses import dataclass

from .authority_contracts import AuthorityError
from .owned_business_resource_adapter import OwnedResourceWork
from .plan_suggestion_domain import ExactReference, PlanningError
from .planning_candidates import identities, read_owned_published, require_read
from .resource_automation_policy import source_digest
from .resource_automation_validation import validate
from .workbench_business_problem import OwnerPrincipal


@dataclass(frozen=True)
class ReadableSourceValidation:
    """Content validation only; never an execution or policy authorization."""

    sourceContentDigests: tuple[str, ...]


def sources(
    automation,
    call,
    root=None,
    *,
    catalogue_limit=None,
    catalogue_deadline=None,
    catalogue_observation=None,
):
    app = automation.bound_app(call)
    principal = OwnerPrincipal(
        call.context.principal_id,
        call.context.scope.tenant_id,
        call.context.scope.security_domain,
    )
    scope = app.scope(principal)
    # A named task still checks its existing work policy. Browsing sources only
    # needs current exact read grants; it must not require an execution window.
    task_work = (
        automation.work(
            call.context, root, automation.grants.clock(), connection=call.connection
        )
        if root is not None
        else None
    )
    result = []
    seen = set()
    rows = (
        [
            {
                "identity": task_work.businessScope.source.resource_id,
                "revision": task_work.businessScope.source.revision_id,
                "digest": task_work.businessScope.source.digest,
            }
        ]
        if isinstance(task_work, OwnedResourceWork)
        else identities(call.connection, scope, "KNOWLEDGE", limit=catalogue_limit)
        if catalogue_limit is not None
        else identities(call.connection, scope, "KNOWLEDGE")
    )
    if catalogue_observation is not None:
        catalogue_observation["scanComplete"] = True
        catalogue_observation["scanLimitReached"] = bool(
            catalogue_limit is not None and len(rows) >= catalogue_limit
        )
    for item in rows:
        if catalogue_deadline is not None and time.monotonic() >= catalogue_deadline:
            if catalogue_observation is not None:
                catalogue_observation["scanLimitReached"] = True
                catalogue_observation["scanComplete"] = False
            break
        try:
            ref = ExactReference(
                resource_id=item["identity"],
                revision_id=item["revision"],
                digest=item["digest"].removeprefix("sha256:"),
            )
            require_read(call.authority, principal, "KNOWLEDGE", ref)
            content, name = read_owned_published(
                call.connection, scope, task_work, "KNOWLEDGE", ref
            )
            if catalogue_observation is not None and catalogue_observation.get(
                "registeredSchemaScan"
            ):
                text = content["documents"][0]["chunks"][0]["content"]
                if not isinstance(text, str) or not text.lstrip().startswith("{"):
                    # Ordinary non-JSON Knowledge is outside the declared corpus.
                    continue
                declared = json.loads(text)
                if (
                    not isinstance(declared, dict)
                    or declared.get("synthetic") is not True
                    or declared.get("schemaVersion")
                    not in {
                        "document-review-source.v1",
                        "tabular-diagnostic-source.v1",
                        "sales-diagnostic-source.v1",
                        "synthetic-delivery-source.v1",
                    }
                ):
                    continue
            work = task_work or ReadableSourceValidation((source_digest(content),))
            check = validate("knowledge", content, work)
            raw = json.loads(content["documents"][0]["chunks"][0]["content"])
            if raw.get("synthetic") is not True:
                continue
            if check["sourceSchema"] not in {
                "document-review-source.v1",
                "tabular-diagnostic-source.v1",
                "sales-diagnostic-source.v1",
                "synthetic-delivery-source.v1",
            }:
                continue
            identity = (ref.resource_id, ref.revision_id, ref.digest)
            if identity in seen:
                continue
            seen.add(identity)
            from .conversation_capability import describe

            eligibility, observation_scope = None, None
            if catalogue_observation is not None and catalogue_observation.get(
                "registeredSchemaScan"
            ):
                # This purpose discloses Knowledge metadata only. Keep its exact
                # READ/publication/content checks above, but do not repeatedly
                # scan Employee/member execution capabilities that project()
                # never sends to the model. The pure label keeps legacy wording;
                # no capability or execution eligibility is asserted here.
                offer = {
                    "label": describe(
                        raw, {"state": "NOT_CONFIGURED", "operations": []}
                    )["label"]
                }
            else:
                from .question_member_capabilities import observe

                if (
                    getattr(call, "operation", None)
                    == "READ_OWNED_CONVERSATION_SOURCES"
                ):
                    eligibility, observation_scope = source_scope_observation(
                        automation,
                        call,
                        {
                            "source": ref.model_dump(mode="json"),
                            "sourceSchema": check["sourceSchema"],
                            "sourceContentDigest": check["sourceContentDigest"],
                        },
                        content,
                    )
                offer = describe(
                    raw,
                    observe(
                        automation,
                        call,
                        ref,
                        check["sourceSchema"],
                        work,
                        observation_scope=observation_scope,
                    ),
                )
            result.append(
                {
                    **offer,
                    "source": ref.model_dump(mode="json"),
                    "name": name,
                    **({"businessEligibility": eligibility} if eligibility else {}),
                    "sourceSchema": check["sourceSchema"],
                    "sourceContentDigest": check["sourceContentDigest"],
                    "periods": raw.get("periods", []),
                    "documentTitles": [
                        item["title"]
                        for item in raw.get("documents", [])
                        if isinstance(item, dict) and isinstance(item.get("title"), str)
                    ],
                    "synthetic": True,
                    **(
                        {"sourceTitle": raw["title"]}
                        if catalogue_observation is not None
                        and catalogue_observation.get("registeredSchemaScan")
                        and isinstance(raw.get("title"), str)
                        else {}
                    ),
                    **(
                        {
                            "documentMetadata": [
                                {
                                    k: d[k]
                                    for k in ("id", "title", "role", "scope")
                                    if k in d
                                }
                                for d in raw.get("documents", [])
                                if isinstance(d, dict)
                            ]
                        }
                        if catalogue_observation is not None
                        and catalogue_observation.get("registeredSchemaScan")
                        and check["sourceSchema"] == "document-review-source.v1"
                        else {}
                    ),
                }
            )
        except (AuthorityError, PlanningError, ValueError, KeyError, TypeError):
            if catalogue_observation is not None:
                catalogue_observation["scanComplete"] = False
            continue
    return result


class ConversationSources:
    def __init__(self, automation):
        self.automation = automation

    def __call__(self, call):
        return {"items": sources(self.automation, call), "executionStarted": False}


def source_scope_observation(automation, call, metadata, content):
    """Current source scope only, never admission or execution permission."""
    owner = getattr(automation, "owned_business", None)
    if owner is None:
        return {"state": "UNVERIFIED", "executionReady": False}, None
    try:
        owner._policy(call.connection, call.context)
        selected = owner.policy.validate_source(metadata, content)
    except AuthorityError as exc:
        state = (
            "READ_ONLY"
            if exc.reason_code == "OWNED_BUSINESS_SOURCE_NOT_AUTHORIZED"
            else "UNVERIFIED"
        )
        return {"state": state, "executionReady": False}, None
    return {"state": "SOURCE_SCOPE_MATCHED", "executionReady": False}, selected
