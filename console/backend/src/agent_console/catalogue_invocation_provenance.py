"""v5-only non-content codec over the original typed invocation repository/CAS.

No table, raw document, names, summaries, credentials or new lifecycle owner.
"""

import json
from dataclasses import replace

from .conversation_catalogue_input import (
    CatalogueBinding,
    current_catalogue,
    dependency_digest,
    identity,
    project,
    require,
    validate_frame,
)
from .conversation_relation_context import sealed_snapshot
from .private_conversation import digest

VERSION = "catalogue-invocation-provenance.v1"
KEY = "catalogueInputProvenance"
RESUMABLE = {"AUTHORIZATION_PENDING", "REQUESTED", "REQUESTED_AWAITING_CONTENT"}


def provenance(binding):
    if getattr(binding.port, "protocol", None) == "catalogue-multisource.v1":
        from .catalogue_multisource_provenance import (
            provenance as multisource_provenance,
        )

        return multisource_provenance(binding)
    if getattr(binding.port, "protocol", None) == "catalogue-dialogue.v1":
        from .catalogue_dialogue_provenance import provenance as dialogue_provenance

        return dialogue_provenance(binding)
    frame = validate_frame(binding.frame)
    return {
        "version": VERSION,
        "inputVersion": frame["kind"],
        "frameDigest": frame["frameDigest"],
        "dependenciesDigest": dependency_digest(frame["candidates"]),
        "purposePolicyDigest": frame["purposePolicyDigest"],
        "binding": frame["binding"],
        "status": frame["status"],
        "truncated": frame["truncated"],
        "candidates": [
            {
                k: item[k]
                for k in ("source", "sourceContentDigest", "sourceSchema", "token")
            }
            for item in frame["candidates"]
        ],
    }


class CatalogueInvocationRepository:
    """Delegate existing SQL/claim/CAS; only enrich NEW v5 candidate metadata."""

    def __init__(self, repository, profile_revision):
        self.original, self.profile_revision = repository, profile_revision

    def __getattr__(self, name):
        return getattr(self.original, name)

    def claim(self, candidate):
        require(
            candidate.profile_revision_id == self.profile_revision,
            "CATALOGUE_PROFILE_REQUIRED",
        )
        binding = current_catalogue()
        require(binding is not None, "CATALOGUE_PROVENANCE_REQUIRED")
        proof = provenance(binding)
        require(
            candidate.initiating_principal_id == proof["binding"]["actor"]
            and candidate.scope.namespace == proof["binding"]["tenant"]
            and candidate.scope.security_domain == proof["binding"]["domain"],
            "CATALOGUE_CONTEXT_CHANGED",
        )
        require(
            candidate.conversation_context
            and candidate.conversation_context.get("contextDigest")
            == binding.snapshot["contextDigest"],
            "CATALOGUE_CONTEXT_CHANGED",
        )
        metadata = {**candidate.conversation_context, KEY: proof}
        if proof["version"] == "catalogue-invocation-provenance.v2-dialogue":
            from .catalogue_dialogue_context import KEY as DIALOGUE_KEY

            metadata[DIALOGUE_KEY] = proof["dialogue"]
        if proof["version"] == "catalogue-invocation-provenance.v3-multisource":
            from .catalogue_multisource_provenance import CONTEXT_KEY

            metadata[CONTEXT_KEY] = proof["dialogue"]
        recorded = replace(candidate, conversation_context=metadata)
        # Persistence/claim failure occurs BEFORE original service prepare/dispatch.
        current, won = self.original.claim(recorded)
        require(
            current.profile_revision_id == self.profile_revision
            and (current.conversation_context or {}).get(KEY) == proof,
            "CATALOGUE_CLAIM_CONFLICT",
        )
        return current, won


def restore(port, context, invocation, *, conversation, message, read_only=False):
    """Reconstruct only original tuples; never enumerate or take a new catalogue."""
    from .conversation_capability import describe
    from .conversation_source_input import read_selected

    proof = (invocation.conversation_context or {}).get(KEY)
    if (
        isinstance(proof, dict)
        and proof.get("version") == "catalogue-invocation-provenance.v3-multisource"
    ):
        from .catalogue_multisource_restore import restore as multisource_restore

        return multisource_restore(
            port,
            context,
            invocation,
            conversation=conversation,
            message=message,
            read_only=read_only,
        )
    if (
        isinstance(proof, dict)
        and proof.get("version") == "catalogue-invocation-provenance.v2-dialogue"
    ):
        from .catalogue_dialogue_provenance import restore as restore_dialogue

        return restore_dialogue(
            port,
            context,
            invocation,
            conversation=conversation,
            message=message,
            read_only=read_only,
        )
    require(
        isinstance(proof, dict)
        and set(proof)
        == {
            "version",
            "inputVersion",
            "frameDigest",
            "dependenciesDigest",
            "purposePolicyDigest",
            "binding",
            "status",
            "truncated",
            "candidates",
        },
        "CATALOGUE_PROVENANCE_UNAVAILABLE",
    )
    require(
        proof["version"] == VERSION
        and proof["inputVersion"] == "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V1"
    )
    require(
        invocation.profile_revision_id == port.service.profile.profile_revision_id
        and invocation.initiating_principal_id == context.principal_id
    )
    if not read_only:
        require(
            port.policy.permits(context, port.service.profile, port.clock())
            and proof["purposePolicyDigest"] == port.policy.policy_digest,
            "CATALOGUE_PURPOSE_CHANGED",
        )
    require(
        proof["dependenciesDigest"] == dependency_digest(proof["candidates"]),
        "CATALOGUE_PROVENANCE_UNAVAILABLE",
    )
    bound = proof["binding"]
    require(
        bound == identity(context, conversation, message, bound["journalVersion"]),
        "CATALOGUE_CONTEXT_CHANGED",
    )
    require(len(proof["candidates"]) <= port.policy.maximum_candidates)

    def read(call):
        if not read_only:
            require(
                port._version(call, conversation, message) == bound["journalVersion"],
                "CATALOGUE_JOURNAL_CHANGED",
            )
        items = []
        for candidate in proof["candidates"]:
            require(
                set(candidate)
                == {"source", "sourceContentDigest", "sourceSchema", "token"}
            )
            value = json.loads(
                read_selected(
                    port.access.automation, call, candidate, frozen_binding=read_only
                )
            )
            raw = value["originalContent"]
            offer = describe(raw, {"state": "UNVERIFIED", "operations": []})
            items.append(
                {
                    "source": value["source"],
                    "sourceContentDigest": value["sourceContentDigest"],
                    "sourceSchema": value["sourceSchema"],
                    "name": value["name"],
                    "label": offer["label"],
                    "periods": raw.get("periods", []),
                    "documentTitles": [
                        d["title"]
                        for d in raw.get("documents", [])
                        if isinstance(d, dict) and isinstance(d.get("title"), str)
                    ],
                    "synthetic": True,
                }
            )
        frame = project(items, bound, port.policy, status=proof["status"])
        if read_only:
            from .conversation_catalogue_input import token_for

            frame["purposePolicyDigest"] = proof["purposePolicyDigest"]
            for item in frame["candidates"]:
                item["token"] = token_for(
                    bound,
                    {k: v for k, v in item.items() if k != "token"},
                    proof["purposePolicyDigest"],
                )
        frame["truncated"] = proof["truncated"]
        frame["frameDigest"] = digest(
            {k: v for k, v in frame.items() if k != "frameDigest"}
        )
        require(
            frame["frameDigest"] == proof["frameDigest"],
            "CATALOGUE_ORIGINAL_FRAME_UNAVAILABLE",
        )
        require(
            [c["token"] for c in frame["candidates"]]
            == [c["token"] for c in proof["candidates"]],
            "CATALOGUE_ORIGINAL_FRAME_UNAVAILABLE",
        )
        validate_frame(frame)
        return frame

    if read_only:
        from .catalogue_derived_read import execute_exact_history_read

        frame = execute_exact_history_read(
            port, context, conversation, proof["candidates"], read
        )
    else:
        frame = port.access.execute(context, conversation, read)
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
    snapshot["input"]["catalogueFrameDigest"] = frame["frameDigest"]
    snapshot["contextDigest"] = digest(
        {"snapshot": snapshot["contextDigest"], "catalogue": frame["frameDigest"]}
    )
    require(
        snapshot["contextDigest"]
        == invocation.conversation_context.get("contextDigest"),
        "CATALOGUE_CONTEXT_CHANGED",
    )
    return CatalogueBinding(port, context, frame, snapshot)
