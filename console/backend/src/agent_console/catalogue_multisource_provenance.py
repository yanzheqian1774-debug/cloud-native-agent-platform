"""Versioned exact frame and48 dependency proof; no execution/adoption authority."""

import copy

from .catalogue_multisource_protocol import (
    KIND,
    MAX_DEPENDENCIES,
    SCOPE,
    validate_frame,
    validate_scope,
)
from .conversation_catalogue_input import SCHEMAS, dependency_digest, identity, require
from .private_conversation import digest

KEY = "catalogueInputProvenance"
CONTEXT_KEY = "catalogueMultisourceContext"
VERSION = "catalogue-invocation-provenance.v3-multisource"
CONTEXT_VERSION = "catalogue-multisource-context.v1"


def merge_dependencies(*groups):
    result = {}
    for group in groups:
        require(
            isinstance(group, list) and len(group) <= MAX_DEPENDENCIES,
            "MULTISOURCE_DEPENDENCY_INVALID",
        )
        for item in group:
            require(
                isinstance(item, dict)
                and set(item)
                >= {
                    "source",
                    "sourceContentDigest",
                    "sourceSchema",
                    "token",
                },
                "MULTISOURCE_DEPENDENCY_INVALID",
            )
            from .plan_suggestion_domain import ExactReference

            ref = ExactReference.model_validate(item["source"])
            require(
                all(
                    isinstance(item[k], str)
                    and len(item[k]) == 64
                    and all(c in "0123456789abcdef" for c in item[k])
                    for k in ("sourceContentDigest", "token")
                ),
                "MULTISOURCE_DEPENDENCY_INVALID",
            )
            key = (
                ref.resource_id,
                ref.revision_id,
                ref.digest,
                item["sourceContentDigest"],
                item["sourceSchema"],
            )
            require(item["sourceSchema"] in SCHEMAS, "MULTISOURCE_DEPENDENCY_INVALID")
            result[key] = {
                k: copy.deepcopy(item[k])
                for k in (
                    "source",
                    "sourceContentDigest",
                    "sourceSchema",
                    "token",
                )
            }
    require(len(result) <= MAX_DEPENDENCIES, "MULTISOURCE_DEPENDENCY_BOUND_EXCEEDED")
    return list(result.values())


def validate_context(proof, ctx):
    # The same original exact actor/Goal/user-message/prior-fact contract, with
    # an explicit new version and independent48 dependency bound (old16/24 stay).
    from .catalogue_dialogue_context import VERSION as OLD_CONTEXT_VERSION
    from .catalogue_dialogue_context import validate_proof as old_validate

    require(
        isinstance(proof, dict) and proof.get("version") == CONTEXT_VERSION,
        "MULTISOURCE_CONTEXT_INVALID",
    )
    require(
        proof.get("dialogueDigest")
        == digest({k: v for k, v in proof.items() if k != "dialogueDigest"}),
        "MULTISOURCE_CONTEXT_INVALID",
    )
    prior = merge_dependencies(proof.get("priorInputs"))
    require(prior == proof["priorInputs"], "MULTISOURCE_CONTEXT_INVALID")
    structural = copy.deepcopy(proof)
    structural["version"] = OLD_CONTEXT_VERSION
    structural["priorInputs"] = []
    structural["dialogueDigest"] = digest(
        {k: v for k, v in structural.items() if k != "dialogueDigest"}
    )
    old_validate(structural, ctx)
    # A first turn cannot fabricate a dependency from a nonexistent prior.
    require(proof["prior"] is not None or not prior, "MULTISOURCE_CONTEXT_INVALID")
    return proof


def provenance(binding):
    frame = validate_frame(binding.frame)
    context = validate_context(binding.dialogue, binding.context)
    merge_dependencies(context["priorInputs"], frame["candidates"])
    return dict(
        version=VERSION,
        inputVersion=KIND,
        frameDigest=frame["frameDigest"],
        dependenciesDigest=dependency_digest(frame["candidates"]),
        purposePolicyDigest=frame["purposePolicyDigest"],
        binding=copy.deepcopy(frame["binding"]),
        status=frame["status"],
        truncated=frame["truncated"],
        complete=frame["complete"],
        authorityState=frame["authorityState"],
        scope=frame["scope"],
        scopeBasis=copy.deepcopy(frame["scopeBasis"]),
        enumerationCoverage=copy.deepcopy(frame["enumerationCoverage"]),
        truncationReasons=copy.deepcopy(frame["truncationReasons"]),
        candidates=[
            {
                k: x[k]
                for k in ("source", "sourceContentDigest", "sourceSchema", "token")
            }
            for x in frame["candidates"]
        ],
        dialogue=copy.deepcopy(context),
    )


def dependencies(ctx, invocation):
    value = (invocation.conversation_context or {}).get(KEY)
    require(
        isinstance(value, dict)
        and set(value)
        == {
            "version",
            "inputVersion",
            "frameDigest",
            "dependenciesDigest",
            "purposePolicyDigest",
            "binding",
            "status",
            "truncated",
            "complete",
            "authorityState",
            "scope",
            "scopeBasis",
            "enumerationCoverage",
            "truncationReasons",
            "candidates",
            "dialogue",
        }
        and value["version"] == VERSION
        and value["inputVersion"] == KIND,
        "MULTISOURCE_PROVENANCE_INVALID",
    )
    require(
        type(value["complete"]) is bool
        and type(value["truncated"]) is bool
        and value["authorityState"] in {"CURRENT_VERIFIED", "UNAVAILABLE"}
        and value["scope"] == SCOPE
        and value["status"]
        in {"AVAILABLE", "EMPTY_OR_NOT_READABLE", "UNAVAILABLE", "PURPOSE_NOT_ADMITTED"}
        and (
            not value["complete"]
            or (
                value["authorityState"] == "CURRENT_VERIFIED" and not value["truncated"]
            )
        ),
        "MULTISOURCE_PROVENANCE_INVALID",
    )
    validate_scope(value)
    proof = validate_context(value["dialogue"], ctx)
    require(
        invocation.initiating_principal_id == ctx.principal_id
        and (invocation.conversation_context or {}).get(CONTEXT_KEY) == proof
        and value["binding"]
        == identity(
            ctx, proof["conversationId"], proof["messageId"], proof["journalVersion"]
        )
        and isinstance(value["candidates"], list)
        and len(value["candidates"]) <= 16
        and value["dependenciesDigest"] == dependency_digest(value["candidates"])
        and invocation.input_source is None,
        "MULTISOURCE_PROVENANCE_INVALID",
    )
    if invocation.state.value == "SUCCEEDED":
        route = invocation.conversation_route or {}
        require(
            route.get("candidateFrameDigest") == value["frameDigest"]
            and route.get("candidateDependenciesDigest") == value["dependenciesDigest"]
            and route.get("dialogueDigest") == proof["dialogueDigest"],
            "MULTISOURCE_PROVENANCE_INVALID",
        )
    return proof["conversationId"], merge_dependencies(
        proof["priorInputs"], value["candidates"]
    )


def validate_record(value, invocation):
    """Pure originator data validation, never a viewer/TrustedRequestContext.

    Current permission reads continue to use the real caller. This identity is
    derived only from the immutable stored invocation, not an API parameter.
    """
    from types import SimpleNamespace

    originator = SimpleNamespace(
        principal_id=invocation.initiating_principal_id,
        scope=SimpleNamespace(
            tenant_id=invocation.scope.namespace,
            security_domain=invocation.scope.security_domain,
        ),
    )
    require(
        value == (invocation.conversation_context or {}).get(KEY),
        "MULTISOURCE_PROVENANCE_INVALID",
    )
    dependencies(originator, invocation)
    return value["dialogue"]
