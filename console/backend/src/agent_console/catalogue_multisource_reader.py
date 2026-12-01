"""Same owner transaction, availability-aware exact READ metadata discovery."""

import json

from .authority_contracts import AuthorityError, ExactGrant
from .conversation_capability import describe
from .conversation_catalogue_input import SCHEMAS
from .conversation_sources import ReadableSourceValidation
from .plan_suggestion_domain import ExactReference, PlanningError
from .planning_candidates import identities, read_published, require_read
from .resource_automation_policy import source_digest
from .resource_automation_validation import validate
from .workbench_business_problem import OwnerPrincipal
from .workbench_prepared_resources import reference


def explicitly_denied(automation, call, grant):
    """A missing/expired lease is not evidence that this material is irrelevant."""
    from .fixed_chat_grants import grants_on_connection, static_read_revoked
    from .read_access_recovery import current
    from .test_resource_read_access import was_denied

    grants = automation.grants
    bound = grants_on_connection(grants, call.connection)
    state = current(bound, call.context, (grant,))
    if state == "UNAVAILABLE":
        raise AuthorityError("AUTHORIZATION_STATE_UNAVAILABLE")
    return bool(
        state == "REVOKED"
        or was_denied(call.connection, call.context, grant)
        or static_read_revoked(grants.generation, call.context, (grant,))
    )


def discover(automation, call, policy, *, scoped_rows=None, scope_observation=None):
    """Caller is the normal owned-conversation policy entry, not an HTTP target.

    No resource/actor/READ result from the model or browser is accepted here.
    Exact false means a current, successfully-read denial; unavailable identity,
    generation or authority cannot be turned into an empty authorized corpus.
    """
    principal = OwnerPrincipal(
        call.context.principal_id,
        call.context.scope.tenant_id,
        call.context.scope.security_domain,
    )
    scope = automation.bound_app(call).scope(principal)
    observed = dict(
        scanComplete=True,
        authorityState="CURRENT_VERIFIED",
        scanLimitReached=False,
        deniedCount=0,
        sourceUnavailableCount=0,
        readEligibilityUnknownCount=0,
    )
    rows = (
        identities(
            call.connection, scope, "KNOWLEDGE", limit=policy.maximum_scan_rows + 1
        )
        if scoped_rows is None
        else scoped_rows
    )
    observed.update(scope_observation or {})
    if len(rows) > policy.maximum_scan_rows:
        observed.update(scanComplete=False, scanLimitReached=True)
        rows = rows[: policy.maximum_scan_rows]
    refs = [
        ExactReference(
            resource_id=r["identity"],
            revision_id=r["revision"],
            digest=r["digest"].removeprefix("sha256:"),
        )
        for r in rows
    ]
    probes = tuple(
        ExactGrant(
            "KNOWLEDGE",
            "READ_RESOURCE",
            reference("knowledge", r.resource_id, r.revision_id),
        )
        for r in refs
    )
    # Optional probes can wrap SQL errors; rollback their savepoint before
    # the caller performs mandatory fresh context READs in the owner transaction.
    try:
        # Existing require_available=True/current-context owner path. Do not use
        # generic require's false fallback to classify authority availability.
        with call.connection.transaction():
            allowed = call.authority.current_action_grants(probes)
            if len(allowed) != len(refs) or any(type(x) is not bool for x in allowed):
                raise AuthorityError("AUTHORIZATION_STATE_UNAVAILABLE")
    except AuthorityError:
        observed.update(scanComplete=False, authorityState="UNAVAILABLE")
        return [], observed
    result = []
    for ref, readable, probe in zip(refs, allowed, probes, strict=True):
        if not readable:
            try:
                with call.connection.transaction():
                    denied = explicitly_denied(automation, call, probe)
            except (AuthorityError, AttributeError):
                denied = False
                observed["authorityState"] = "UNAVAILABLE"
            if denied:
                observed["deniedCount"] += 1
            else:
                observed["readEligibilityUnknownCount"] += 1
                observed["scanComplete"] = False
            continue  # No hidden name/body, and no uniqueness from expiry.
        try:
            with call.connection.transaction():
                require_read(call.authority, principal, "KNOWLEDGE", ref)
                content, name = read_published(call.connection, scope, "KNOWLEDGE", ref)
                text = content["documents"][0]["chunks"][0]["content"]
                if not isinstance(text, str) or not text.lstrip().startswith("{"):
                    continue
                raw = json.loads(text)
                if (
                    not isinstance(raw, dict)
                    or raw.get("synthetic") is not True
                    or raw.get("schemaVersion") not in SCHEMAS
                ):
                    continue  # Explicitly outside this versioned registered corpus.
                checked = validate(
                    "knowledge",
                    content,
                    ReadableSourceValidation((source_digest(content),)),
                )
                offer = describe(raw, {"state": "UNVERIFIED", "operations": []})
                item = dict(
                    source=ref.model_dump(mode="json"),
                    name=name,
                    label=offer["label"],
                    sourceSchema=checked["sourceSchema"],
                    sourceContentDigest=checked["sourceContentDigest"],
                    synthetic=True,
                    periods=raw.get("periods", []),
                    documentTitles=[
                        d["title"]
                        for d in raw.get("documents", [])
                        if isinstance(d, dict) and isinstance(d.get("title"), str)
                    ],
                )
                if isinstance(raw.get("title"), str):
                    item["sourceTitle"] = raw["title"]
                if checked["sourceSchema"] == "document-review-source.v1":
                    item["documentMetadata"] = [
                        {k: d[k] for k in ("id", "title", "role", "scope") if k in d}
                        for d in raw.get("documents", [])
                        if isinstance(d, dict)
                    ]
                result.append(item)
        except (AuthorityError, PlanningError, ValueError, KeyError, TypeError):
            # A publication/digest/schema race is not a known authorization deny.
            observed["sourceUnavailableCount"] += 1
            observed["scanComplete"] = False
    return result, observed
